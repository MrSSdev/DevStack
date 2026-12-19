"""One invocation of Git or gh over a project-authorized local relay.

The process running this client is trusted to read ONE local project capability.
The tool child receives only an ephemeral proxy password and a public TLS leaf.
Use the client's existing sandbox for untrusted code and repository contents.
"""
import argparse
import asyncio
import base64
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile


SOCKET = '/run/devstack-tools-github/relay.sock'
HOSTS = ('github.com', 'api.github.com', 'uploads.github.com')
URL = re.compile(r'https://github\.com/[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+/?')
API = re.compile(r'(?:https://(?:api|uploads)\.github\.com/|/?)repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:[/?][!-~]*)?')
ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}


def require(ok):
    if not ok:
        raise ValueError('unsupported command or unsafe project context')


def credential(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        # systemd can grant the service user read access through an ACL on
        # a root-owned 0440 file. Only accept that mode on its read-only mount.
        mode = stat.S_IMODE(info.st_mode)
        systemd = (info.st_uid == 0 and mode == 0o440 and info.st_gid == 0
                   and Path(path).resolve(strict=True).parent.parent == Path('/run/credentials')
                   and os.fstatvfs(fd).f_flag & os.ST_RDONLY)
        require(stat.S_ISREG(info.st_mode) and info.st_uid in (0, os.geteuid())
                and (mode in (0o400, 0o600) or systemd)
                and info.st_nlink == 1 and info.st_size <= 1024)
        value = json.loads(stream.read(1025))
    require(isinstance(value, dict) and value.keys() == {'project', 'secret'}
            and re.fullmatch('[a-f0-9]{32}', value['project'])
            and re.fullmatch('[a-f0-9]{64}', value['secret']))
    return value


def contexts(directory):
    # The leaf and its trust setting disappear with the invocation. No CA
    # installation, no certificate for any destination chosen by the caller.
    cert, key = directory / 'leaf.pem', directory / 'key.pem'
    subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'ec', '-noenc', '-days', '1',
                    '-pkeyopt', 'ec_paramgen_curve:P-256', '-subj', '/CN=DevStack Tools',
                    '-addext', 'basicConstraints=critical,CA:FALSE',
                    '-addext', 'extendedKeyUsage=serverAuth', '-addext', 'keyUsage=critical,digitalSignature',
                    '-addext', 'subjectAltName=' + ','.join('DNS:' + h for h in HOSTS),
                    '-out', cert, '-keyout', key], env=ENV, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=5)
    result = {}
    for host in HOSTS:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        ctx.set_alpn_protocols(['http/1.1'])

        def verify_sni(_sock, name, _ctx, expected=host):
            if name != expected:
                return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

        ctx.set_servername_callback(verify_sni)
        result[host] = ctx
    key.unlink()
    return result


def destination(header, password):
    require(len(header) <= 8192 and header.endswith(b'\r\n\r\n'))
    first, *lines = header[:-4].decode('ascii').split('\r\n')
    method, target, version = first.split(' ')
    host, port = target.split(':')
    require(method == 'CONNECT' and version == 'HTTP/1.1' and host in HOSTS and port == '443')
    fields = {}
    for line in lines:
        k, sep, v = line.partition(':')
        k = k.lower()
        require(sep and re.fullmatch('[a-z0-9-]+', k) and k not in fields)
        fields[k] = v.strip()
    expected = b'Basic ' + base64.b64encode(b'local:' + password.encode('ascii'))
    require(fields.get('host') == target and not fields.keys() & {'content-length', 'transfer-encoding'}
            and hmac.compare_digest(fields.get('proxy-authorization', '').encode('ascii'), expected))
    return host


async def pump(reader, writer):
    while chunk := await reader.read(65536):
        writer.write(chunk)
        await writer.drain()


async def tunnel(reader, writer, *, path, auth, tls, password):
    remote = None
    tasks = set()
    try:
        async with asyncio.timeout(12):
            host = destination(await reader.readuntil(b'\r\n\r\n'), password)
            writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
            await writer.drain()
            await writer.start_tls(tls[host], ssl_handshake_timeout=6)
            upstream, remote = await asyncio.open_unix_connection(path)
            sock = remote.get_extra_info('socket')
            _, uid, _ = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            require(uid == 0 or (path != SOCKET and uid == os.geteuid()))
            remote.write(json.dumps(dict(auth, host=host), separators=(',', ':')).encode() + b'\n')
            await remote.drain()
        # The trusted service parses and serves exactly one HTTP request per
        # channel and returns Connection: close. Never retry a disputed write.
        async with asyncio.timeout(180):
            tasks = {asyncio.create_task(pump(reader, remote)), asyncio.create_task(pump(upstream, writer))}
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        if remote:
            remote.close()
        writer.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def check_git(args, env):
    # No git -c, alternate helper binaries, template repositories, command
    # hooks, arbitrary protocols or redirects. Local commits need no relay.
    require(args and args[0] in ('clone', 'ls-remote', 'fetch', 'pull', 'push'))
    opts = iter(args[1:])
    positional = []
    for arg in opts:
        if arg == '--':
            positional.extend(opts)
            break
        if not arg.startswith('-'):
            positional.append(arg)
        elif arg in ('--branch', '-b', '--depth'):
            require(arg == '--depth' or args[0] == 'clone')
            value = next(opts, '')
            require(value and not value.startswith('-'))
        elif arg == '-u':
            # clone/fetch/ls-remote interpret -u as an executable path.
            require(args[0] == 'push')
        else:
            require(arg in ('--no-checkout', '-n', '--quiet', '-q', '--verbose', '-v', '--single-branch',
                            '--tags', '--no-tags', '--dry-run', '--porcelain', '--progress', '--no-progress',
                            '--prune', '--atomic', '--heads', '--branches', '--refs', '--symref', '--exit-code',
                            '--ff-only', '--set-upstream', '--follow-tags', '--delete', '-d', '--all')
                    or re.fullmatch(r'--depth=[1-9][0-9]*', arg))
    if args[0] == 'clone':
        require(len(positional) in (1, 2) and URL.fullmatch(positional[0]))
        if len(positional) == 2:
            dest = Path(positional[1])
            require(not dest.is_absolute() and '..' not in dest.parts and not positional[1].startswith('-'))
    elif positional:
        require(URL.fullmatch(positional[0]) or re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_.-]*', positional[0]))
    settings = subprocess.run(['/usr/bin/git', 'config', '--null', '--list', '--no-includes'],
                              stdin=subprocess.DEVNULL, env=env, capture_output=True, timeout=5, check=True)
    for entry in settings.stdout.decode().split('\0'):
        if not entry:
            continue
        key, _, value = entry.partition('\n')
        if re.fullmatch(r'remote\.[^.]+\.(?:push)?url', key):
            require(URL.fullmatch(value))
        else:
            require(re.fullmatch(
                r'core\.(?:repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|autocrlf|symlinks)'
                r'|user\.(?:name|email)|init\.defaultbranch|extensions\.(?:objectformat|worktreeconfig)'
                r'|branch\..+\.(?:remote|merge|pushremote|description)|remote\..+\.(?:fetch|push)'
                r'|push\.default|pull\.(?:ff|rebase)', key))


def check_gh(args):
    require(args and args[0] == 'api')
    values = iter(args[1:])
    endpoint = None
    for value in values:
        # The relay does not pass upstream Link headers. Require explicit
        # ?page=N&per_page=M to avoid silently returning one page as all.
        if value in ('--silent', '--include', '-i'):
            continue
        if value in ('-X', '--method'):
            require(next(values, '') in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD'))
        elif value in ('-f', '--raw-field', '-F', '--field'):
            field = next(values, '')
            require('=' in field and not field.partition('=')[2].startswith('@'))
        elif value in ('-q', '--jq'):
            require(next(values, ''))
        elif value == '--input':
            require(next(values, '') == '-')
        else:
            require(endpoint is None and API.fullmatch(value) and not set('{}#\\').intersection(value))
            endpoint = value
    require(endpoint)


async def execute(args):
    command, *params = args.command
    require(command in ('git', 'gh') and os.path.isabs(args.socket))
    auth = credential(args.credential)
    with tempfile.TemporaryDirectory(prefix='dsg-') as name:
        work = Path(name)
        empty = work / 'empty'
        empty.mkdir()
        env = dict(ENV, HOME=name, XDG_CONFIG_HOME=name, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                   GIT_ATTR_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false',
                   GIT_ALLOW_PROTOCOL='https', GIT_TEMPLATE_DIR=str(empty), GIT_PAGER='cat',
                   GH_CONFIG_DIR=name, GH_TOKEN='devstack-local-marker', GH_PROMPT_DISABLED='1',
                   GH_NO_UPDATE_NOTIFIER='1', GH_NO_EXTENSION_UPDATE_NOTIFIER='1', GH_PAGER='cat')
        if command == 'git':
            check_git(params, env)
            params = ['-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-c', 'credential.helper=',
                      '-c', 'gc.auto=0', '-c', 'maintenance.auto=false',
                      '-c', 'submodule.recurse=false', '-c', 'fetch.recurseSubmodules=false',
                      '-c', 'push.recurseSubmodules=no', '-c', 'pull.ff=only',
                      '-c', 'http.sslVerify=true', '-c', 'http.followRedirects=false',
                      '-c', 'http.proxyAuthMethod=basic', '-c', 'http.version=HTTP/1.1', *params]
        else:
            check_gh(params)
        tls = contexts(work)
        password = secrets.token_hex(32)

        async def handler(reader, writer):
            await tunnel(reader, writer, path=args.socket, auth=auth, tls=tls, password=password)

        async with await asyncio.start_server(handler, '127.0.0.1', 0, limit=8192) as server:
            port = server.sockets[0].getsockname()[1]
            proxy = f'http://local:{password}@127.0.0.1:{port}'
            cert = str(work / 'leaf.pem')
            env.update(https_proxy=proxy, HTTPS_PROXY=proxy, SSL_CERT_FILE=cert, SSL_CERT_DIR=str(empty),
                       GIT_SSL_CAINFO=cert, GIT_SSL_CAPATH=str(empty))
            child = await asyncio.create_subprocess_exec('/usr/bin/' + command, *params, env=env,
                                                         cwd=empty if command == 'gh' else None, start_new_session=True)
            try:
                return await child.wait()
            finally:
                if child.returncode is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await child.wait()


def main():
    parser = argparse.ArgumentParser(
        usage='%(prog)s --credential FILE [--socket PATH] -- {git,gh api} ...', prog='devstack-github',
        description='Run git clone, ls-remote, fetch, pull (fast-forward) or push over HTTPS, '
                    'or gh api repos/OWNER/REPO/... with -X, -f, -F, --input - or --jq. '
                    'For paginated requests use ?page=N&per_page=M. '
                    'Use ordinary local Git for branches, worktrees and commits.')
    parser.add_argument('--version', action='version', version='devstack-github 1.0.0')
    parser.add_argument('--credential', required=True, help='private project capability file')
    parser.add_argument('--socket', default=SOCKET, help='trusted relay socket')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ['--']:
        args.command.pop(0)
    os.umask(0o077)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    signal.signal(signal.SIGHUP, signal.default_int_handler)
    try:
        return asyncio.run(execute(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        return 130
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        print('DevStack GitHub: check operation, project grant, local configuration and relay.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
