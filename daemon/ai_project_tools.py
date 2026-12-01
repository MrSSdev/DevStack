"""Fixed project tools. Execution occurs inside the registered Bubblewrap session."""
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

SPECS = {
    'project_read': ('Read a UTF-8 project file (up to 8 KiB).', ('path',)),
    'project_write': ('Create or replace a UTF-8 project file.', ('path', 'content')),
    'project_build': ('Build this project with npm run build.', ()),
    'project_test': ('Run PHP tests. Supply an empty filter to run the suite.', ('filter',)),
    'project_browser': ('Open the project homepage in its managed browser.', ()),
}


def definitions(profile):
    return [{'type': 'function', 'function': {
        'name': name, 'description': description,
        'parameters': {'type': 'object', 'additionalProperties': False, 'required': list(keys),
                       'properties': {key: {'type': 'string'} for key in keys}}}}
            for name, (description, keys) in SPECS.items()
            if profile == 'developer' or profile == 'read-only' and name == 'project_read']


def validate(name, args, profile):
    if (name not in SPECS or profile not in ('read-only', 'developer')
            or profile == 'read-only' and name != 'project_read'
            or type(args) is not dict or set(args) != set(SPECS[name][1])):
        raise ValueError('Tool unavailable for this profile')
    if 'path' in args:
        path = args['path']
        if (not isinstance(path, str) or len(path) > 512 or len(path.split('/')) > 24
                or not all(re.fullmatch(r'[A-Za-z0-9._ -]{1,128}', p) and p not in ('.', '..')
                           for p in path.split('/'))):
            raise ValueError('Expected a relative project filename')
    if 'content' in args and (not isinstance(args['content'], str) or len(args['content'].encode()) > 16384):
        raise ValueError('Project edit exceeds the text limit')
    if 'filter' in args and (not isinstance(args['filter'], str) or not re.fullmatch(r'[A-Za-z0-9_]{0,100}', args['filter'])):
        raise ValueError('Expected a test name')


def file_action(name, args):
    components = args['path'].split('/')
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as handles:
        parent = os.open('.', directory)
        handles.callback(os.close, parent)
        for component in components[:-1]:
            parent = os.open(component, directory, dir_fd=parent)
            handles.callback(os.close, parent)
        leaf = components[-1]
        if name == 'project_read':
            fd = os.open(leaf, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
            with os.fdopen(fd, 'rb') as file:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError('Expected a project file')
                data = file.read(8193)
                if len(data) > 8192:
                    raise ValueError('Project read exceeds the text limit')
                return data.decode()
        mode = 0o600
        try:
            info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('Expected a project file')
            mode = stat.S_IMODE(info.st_mode) & 0o777
        except FileNotFoundError:
            pass
        # Rename within the pinned directory. Never truncate a symlink or another hard link.
        tmp = '.ai-edit-' + os.urandom(16).hex()
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, 'wb') as file:
                file.write(args['content'].encode())
                os.fchmod(fd, mode)
            os.replace(tmp, leaf, src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            try:
                os.unlink(tmp, dir_fd=parent)
            except FileNotFoundError:
                pass
        return 'saved'


def execute(batch, profile):
    if os.getuid() == 0 or Path.cwd() != Path('/workspace'):
        raise ValueError('Managed project session required')
    if profile == 'read-only' and not os.statvfs('.').f_flag & os.ST_RDONLY:
        raise ValueError('Read-only mount required')
    if not isinstance(batch, list) or not 1 <= len(batch) <= 8:
        raise ValueError('Invalid tool batch')
    for name, args in batch:
        validate(name, args, profile)
    results = []
    for name, args in batch:
        if name in ('project_read', 'project_write'):
            result = file_action(name, args)
        elif name == 'project_browser':
            with socket.socket(socket.AF_UNIX) as channel:
                channel.settimeout(15)
                channel.connect('/run/programmer/browser/control.sock')
                with channel.makefile('rb') as stream:
                    channel.sendall(b'{"op":"open","path":"/"}\n')
                    reply = json.loads(stream.readline(4096))
                    if not reply.get('value'):
                        raise ValueError('Browser could not open the assigned application')
            result = 'opened'
        else:
            argv = ['/usr/bin/npm', 'run', 'build'] if name == 'project_build' else ['/usr/bin/php', 'artisan', 'test']
            if args.get('filter'):
                argv.append('--filter=' + args['filter'])
            subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=180, check=True)
            result = 'passed'
        results.append({'tool': name, 'result': result})
        if len(json.dumps(results).encode()) > 16384:
            raise ValueError('Tool result exceeds response limit')
    return json.dumps(results, ensure_ascii=False).encode()


def read_worker():
    # stdin is the connected, UID-verified controller channel. No paths on the host are resolved.
    with socket.socket(fileno=os.dup(0)) as channel, channel.makefile('rb') as stream:
        size, = struct.unpack('!I', stream.read(4))
        if not 0 < size <= 32768:
            raise ValueError('Invalid read request size')
        batch = json.loads(stream.read(size))
        print('ready', os.getuid(), os.getgid(), flush=True)
        if os.read(1, 1) != b'K':
            return
        try:
            data = execute(batch, 'read-only')
            channel.sendall(struct.pack('!I', len(data)) + data)
            status = 0
        except (ValueError, OSError):
            status = 1
        print('PASS: agent checkout ro', flush=True)
        if os.read(1, 1) == b'K':
            channel.sendall(struct.pack('!Ii', 0, status))


if __name__ == '__main__':
    if sys.argv[1:] == ['read']:
        read_worker()
    elif len(sys.argv) == 2:
        sys.stdout.buffer.write(execute(json.loads(sys.argv[1]), 'developer'))
