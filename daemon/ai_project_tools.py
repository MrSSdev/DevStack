"""Fixed project tools. Execution occurs inside the registered Bubblewrap session."""
import fcntl
import json
import os
import re
import socket
import stat
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from contextlib import ExitStack, nullcontext
from pathlib import Path

SPECS = {
    'project_read': ('Read a UTF-8 project file (up to 8 KiB).', ('path',)),
    'project_write': ('Create or replace a UTF-8 project file.', ('path', 'content')),
    'project_build': ('Build this project with npm run build.', ()),
    'project_test': ('Run PHP tests. Supply an empty filter to run the suite.', ('filter',)),
    'project_browser': ('Open the project homepage in its managed browser.', ()),
}

TOOL_EXIT = {'project_read': 41, 'project_write': 42, 'project_build': 43, 'project_test': 44, 'project_browser': 45}


class ToolFailed(Exception):
    def __init__(self, name):
        self.status = TOOL_EXIT[name]


def definitions(profile, services=('browser',)):
    return [{'type': 'function', 'function': {
        'name': name, 'description': description,
        'parameters': {'type': 'object', 'additionalProperties': False, 'required': list(keys),
                       'properties': {key: {'type': 'string'} for key in keys}}}}
            for name, (description, keys) in SPECS.items()
            if (profile == 'developer' and (name != 'project_browser' or 'browser' in services) or
                profile == 'read-only' and name == 'project_read')]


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


def publish_edit(parent, source, fd, leaf, directories, receipt):
    # The controller owns the output descriptor and drains the worker under
    # this same lock. A Stop either precedes publication or waits for rename.
    tmp = '.ai-edit-' + os.urandom(16).hex()
    if receipt is not None:
        fcntl.flock(receipt, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        if receipt is not None:
            info = os.fstat(parent)
            pending = json.dumps([directories, tmp, info.st_dev, info.st_ino, os.fstat(fd).st_ino]).encode()
            offset = os.fstat(receipt).st_size
            if offset >= 4096 or os.pwrite(receipt, pending, 4096) != len(pending):
                raise ValueError('Unconfirmed edit receipt')
            os.fsync(receipt)
        os.link(source, tmp, dst_dir_fd=parent, follow_symlinks=True)
        try:
            os.replace(tmp, leaf, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            pending = os.stat(tmp, dir_fd=parent, follow_symlinks=False)
            if os.path.samestat(os.fstat(fd), pending):
                os.unlink(tmp, dir_fd=parent)
            raise
        os.fsync(parent)
        if receipt is not None:
            os.ftruncate(receipt, offset)
            os.fsync(receipt)
    finally:
        if receipt is not None:
            fcntl.flock(receipt, fcntl.LOCK_UN)


def file_action(name, args, *, receipt=None):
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
        previous = None
        try:
            info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('Expected a project file')
            previous = info
            mode = stat.S_IMODE(info.st_mode) & 0o777
        except FileNotFoundError:
            pass
        # No pathname (and no cleanup after SIGKILL) while writing the content.
        # Fail closed on filesystems without O_TMPFILE instead of staging in /tmp.
        fd = os.open('.', os.O_WRONLY | os.O_TMPFILE, 0o600, dir_fd=parent)
        with os.fdopen(fd, 'wb') as file:
            file.write(args['content'].encode())
            file.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
            source = '/proc/self/fd/' + str(fd)
            if previous is None:
                # A concurrent creator wins. Never replace their file.
                os.link(source, leaf, dst_dir_fd=parent, follow_symlinks=True)
            else:
                current = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
                if not os.path.samestat(previous, current) or current.st_ctime_ns != previous.st_ctime_ns:
                    raise ValueError('Project file changed during edit')
                publish_edit(parent, source, fd, leaf, components[:-1], receipt)
            if previous is None:
                os.fsync(parent)
        return 'saved'


FIXTURE_HOMEPAGE = (
    '<!doctype html><title>DevStack Paperclip browser fixture</title><p>Private fixture</p>'
    '<script>setTimeout(() => { document.documentElement.dataset.ready = "yes"; }, 6000);</script>\n'
)


def open_project(*, fixture_homepage=False):
    # E2.3 gives each terminal a fresh network namespace. Its trusted project
    # HTTPS listener forwards only to this private Laravel development port.
    argv = ['/usr/bin/php', '-S', '127.0.0.1:8000', '-t']
    with TemporaryDirectory() if fixture_homepage else nullcontext() as docroot:
        if fixture_homepage:
            # Stage only the fixed bytes from the checked-out synthetic page.
            # Neither the real application's router nor its secrets are read.
            page = file_action('project_read', {'path': 'public/paperclip-browser.html'})
            if page != FIXTURE_HOMEPAGE:
                raise ValueError('Fixed Paperclip homepage is unavailable')
            (Path(docroot) / 'index.html').write_text(page, encoding='utf-8')
            return visit_homepage([*argv, docroot], b'{"op":"open_fixture_home"}\n')
        return visit_homepage([*argv, 'public', '/run/programmer/laravel-router.php'],
                              b'{"op":"open","path":"/"}\n')


def visit_homepage(argv, request):
    server = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 5
        while True:
            if server.poll() is not None or time.monotonic() >= deadline:
                raise ValueError('Project web server unavailable')
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', 8000)) == 0:
                    break
            time.sleep(.05)
        with socket.socket(socket.AF_UNIX) as channel:
            channel.settimeout(20)
            channel.connect('/run/programmer/browser/control.sock')
            with channel.makefile('rb') as stream:
                channel.sendall(request)
                reply = json.loads(stream.readline(4096))
                if not reply.get('value'):
                    raise ValueError('Managed browser could not open the project')
        return 'opened'
    finally:
        server.terminate()
        try:
            server.wait(timeout=2)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def execute_one(name, args, *, receipt=None):
    if name in ('project_read', 'project_write'):
        return file_action(name, args, receipt=receipt)
    if name == 'project_browser':
        return open_project()
    argv = ['/usr/bin/npm', 'run', 'build'] if name == 'project_build' else ['/usr/bin/php', 'artisan', 'test']
    if args.get('filter'):
        argv.append('--filter=' + args['filter'])
    subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=180, check=True)
    return 'passed'


def execute(batch, profile, *, receipt=None):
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
        try:
            result = execute_one(name, args, receipt=receipt)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ToolFailed(name) from exc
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
        except ToolFailed as exc:
            status = exc.status
        except (ValueError, OSError):
            status = 1
        print('PASS: agent checkout ro', flush=True)
        if os.read(1, 1) == b'K':
            channel.sendall(struct.pack('!Ii', 0, status))


def paperclip_worker(profile):
    # This is the existing private worker lease. The checkout receives only
    # validated tool requests. No model connection, API credential or shell.
    if profile == 'conversation':
        if (os.getuid() == 0 or Path.cwd() != Path('/workspace') or os.listdir('.')
                or not os.statvfs('.').f_flag & os.ST_RDONLY):
            raise ValueError('Expected empty conversation')
        with socket.socket(fileno=os.dup(0)) as channel:
            print('ready', os.getuid(), os.getgid(), flush=True)
            channel.sendall(b'+')
            if channel.recv(1):
                raise ValueError('Unexpected conversation request')
        return
    if (os.getuid() == 0 or profile not in ('read-only', 'developer') or Path.cwd() != Path('/workspace')
            or bool(os.statvfs('.').f_flag & os.ST_RDONLY) != (profile == 'read-only')):
        raise ValueError('Unexpected checkout')
    with socket.socket(fileno=os.dup(0)) as channel, channel.makefile('rb') as stream:
        print('ready', os.getuid(), os.getgid(), flush=True)
        channel.sendall(b'+')
        while line := stream.readline(32770):
            if not line.endswith(b'\n') or len(line) > 32769:
                raise ValueError('Invalid tool request')
            try:
                reply = execute(json.loads(line), profile, receipt=1)
            except ToolFailed as exc:
                reply = json.dumps({'failed': exc.status}).encode()
            channel.sendall(reply + b'\n')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == 'paperclip':
        paperclip_worker(sys.argv[2])
    elif sys.argv[1:] == ['read']:
        read_worker()
    elif len(sys.argv) == 2:
        try:
            sys.stdout.buffer.write(execute(json.loads(sys.argv[1]), 'developer'))
        except ToolFailed as exc:
            sys.exit(exc.status)
