"""Programmer session transport. No project code executes in the host namespace."""
import asyncio
from contextlib import contextmanager
import ctypes
from datetime import date, datetime, timezone
import fcntl
import http.client
import io
import ipaddress
import json
import os
import re
import select
from pathlib import Path
import shlex
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import tty

# Each private listener has one package origin. The helper authenticates
# upstream TLS and constructs the HTTP request with that origin's authority.
PACKAGE_HOSTS = {
    'repo.packagist.org': '127.60.0.2',
    'api.github.com': '127.60.0.3',
    'codeload.github.com': '127.60.0.4',
    'registry.npmjs.org': '127.60.0.5',
}
GITHUB_HOSTS = {
    'api.github.com': PACKAGE_HOSTS['api.github.com'],
    'github.com': '127.60.0.6',
    'uploads.github.com': '127.60.0.7',
}
# Native passes XDG_CONFIG_HOME to commands but can filter GH_TOKEN. This
# public placeholder starts gh in API mode. The TLS relay discards it.
GH_CONFIG = {
    'config.yml': 'version: "1"\n',
    'hosts.yml': ('github.com:\n    git_protocol: https\n    user: devstack\n'
                  '    oauth_token: devstack-local-marker\n    users:\n'
                  '        devstack:\n            oauth_token: devstack-local-marker\n'),
}
GITHUB_REPO = rb'/[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*'
GITHUB_REF = rb'(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)+'
GITHUB_ARCHIVES = {
    'api.github.com': rb'/repos' + GITHUB_REPO + rb'/(?:zipball|tarball)' + GITHUB_REF,
    'codeload.github.com': GITHUB_REPO + rb'/(?:legacy\.zip|legacy\.tar\.gz|zip|tar\.gz)' + GITHUB_REF,
}
NET = 0x40000000  # CLONE_NEWNET
WORKER = '/run/programmer/worker.py'


def syscall_ok(value):
    if value < 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    return value


def private_socket_paths():
    """Landlock permits filesystem socket creation only on session-private mounts."""
    libc = ctypes.CDLL(None, use_errno=True)
    make_sock = 1 << 9
    # Landlock implicitly denies cross-directory rename/link without REFER,
    # even in a ruleset that otherwise handles only socket creation. Give
    # ordinary package managers this right within each writable filesystem.
    refer = 1 << 13
    rights = make_sock | refer
    ruleset = syscall_ok(libc.syscall(444, ctypes.byref(ctypes.c_uint64(rights)), 8, 0))
    try:
        for path, allowed in (('/tmp', rights), ('/dev', rights), ('/workspace', refer)):
            fd = os.open(path, os.O_PATH | os.O_DIRECTORY)
            try:
                rule = struct.pack('=Qi', allowed, fd)
                syscall_ok(libc.syscall(445, ruleset, 1, rule, 0))
            finally:
                os.close(fd)
        syscall_ok(libc.syscall(446, ruleset, 0))
    finally:
        os.close(ruleset)


async def copy_stream(reader, writer):
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    finally:
        writer.close()


def package_address(addresses):
    ips = [ipaddress.IPv4Address(address) for address in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
        raise ValueError('Package service did not resolve to public unicast addresses')
    return str(ips[0])


def service_hosts(dependencies, github):
    return (PACKAGE_HOSTS if dependencies else {}) | (GITHUB_HOSTS if github else {})


def package_contexts(work, hosts=None):
    hosts = PACKAGE_HOSTS if hosts is None else hosts
    # This non-CA leaf and its trust store exist only in the session. The
    # private key file disappears before the worker starts. Bound usability
    # to the helper's lifetime, without a second, one-day task deadline.
    # Use -days on older OpenSSL too. Leave room for midnight during signing.
    days = (date.max - datetime.now(timezone.utc).date()).days - 1
    with tempfile.TemporaryDirectory(dir=work) as directory:
        cert, key = (Path(directory) / name for name in ('leaf.pem', 'key.pem'))
        subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'ec', '-noenc', '-days', str(days),
                        '-pkeyopt', 'ec_paramgen_curve:P-256', '-subj', '/CN=DevStack package relay',
                        '-addext', 'basicConstraints=critical,CA:FALSE',
                        '-addext', 'extendedKeyUsage=serverAuth', '-addext', 'keyUsage=critical,digitalSignature',
                        '-addext', 'subjectAltName=' + ','.join('DNS:' + name for name in hosts),
                        '-out', str(cert), '-keyout', str(key)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=5)
        contexts = {}
        for name in hosts:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            context.set_alpn_protocols(['http/1.1'])
            def require_name(_sock, sni, _ctx, expected=name):
                if sni != expected:
                    return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
                return None
            context.set_servername_callback(require_name)
            contexts[name] = context
        return cert.read_text(), contexts


def package_request(data, name):
    line, _, fields = data.partition(b'\r\n')
    match = re.fullmatch(rb'(GET|HEAD) (/[!-~]{0,8190}) HTTP/1\.[01]', line)
    if not match or match[2].startswith(b'//') or b'#' in match[2]:
        raise ValueError('Invalid package retrieval')
    if name in GITHUB_ARCHIVES and not re.fullmatch(GITHUB_ARCHIVES[name], match[2]):
        raise ValueError('Expected a public GitHub package archive')
    headers = http.client.parse_headers(io.BytesIO(fields))
    if (headers.defects or headers.get_all('Host') not in ([name], [name + ':443'])
            or any(k in headers for k in ('Upgrade', 'Transfer-Encoding', 'Authorization',
                                           'Proxy-Authorization', 'Cookie'))
            or headers.get_all('Content-Length', ['0']) != ['0']):
        raise ValueError('Invalid package authority or headers')
    parts = [match[1] + b' ' + match[2] + b' HTTP/1.1', b'Host: ' + name.encode(),
             b'User-Agent: DevStack-Programmer/1.0', b'Connection: close']
    for field in ('Accept', 'Range', 'If-None-Match', 'If-Modified-Since'):
        values = headers.get_all(field, [])
        if values:
            if len(values) != 1 or not re.fullmatch(r'[ -~]{1,1024}', values[0]):
                raise ValueError('Invalid package header')
            parts.append(field.encode() + b': ' + values[0].encode())
    return b'\r\n'.join(parts) + b'\r\n\r\n'


def package_error(writer, status):
    # Fixed statuses only. Never return exception text, URLs or response data.
    writer.write(b'HTTP/1.1 ' + status + b'\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')


async def fetch_package(reader, writer, name, trust, *, header=None):
    try:
        data = header if header is not None else await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 10)
        request = package_request(data, name)
    except (ValueError, http.client.HTTPException, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        package_error(writer, b'403 Forbidden')
        await writer.drain()
        return
    # Composer can retry a gateway error, but treats an empty reply as
    # terminal. Once forwarding starts, never append a second HTTP response.
    remote = None
    stage = b'DNS'
    try:
        rows = await asyncio.get_running_loop().getaddrinfo(name, 443, family=socket.AF_INET,
                                                           type=socket.SOCK_STREAM)
        try:
            address = package_address(row[4][0] for row in rows)
        except ValueError:
            # GitHub's 403 path can trigger a Composer authentication prompt.
            package_error(writer, b'400 DevStack address rejected')
            return
        stage = b'connect'
        upstream, remote = await asyncio.wait_for(asyncio.open_connection(
            address, 443, ssl=trust, server_hostname=name), 10)
        stage = b'send'
        remote.write(request)
        await remote.drain()
        stage = b'receive'
        chunk = await asyncio.wait_for(upstream.read(65536), 60)
        if not chunk:
            package_error(writer, b'502 DevStack empty response')
            return
        stage = None
        while chunk:
            writer.write(chunk)
            await writer.drain()
            chunk = await asyncio.wait_for(upstream.read(65536), 60)
    except OSError as error:
        if stage is None:
            raise
        if isinstance(error, ssl.SSLError):
            package_error(writer, b'502 DevStack TLS')
        elif isinstance(error, TimeoutError):
            package_error(writer, b'504 DevStack ' + stage)
        else:
            package_error(writer, b'502 DevStack ' + stage)
    finally:
        if remote is not None:
            remote.close()


async def serve(endpoints, *, package, github=None, dependencies=True):
    active = 0
    trust = ssl.create_default_context(cafile='/etc/ssl/certs/ca-certificates.crt') if package else None
    if github is not None:
        import github_relay
        # Bound the buffered Git/API bodies independently of streamed package downloads.
        transfers = asyncio.Semaphore(2)

    async def forward(reader, writer, destination):
        nonlocal active
        remote = None
        if active >= 128:
            if package:
                package_error(writer, b'503 DevStack busy')
            writer.close()
            return
        active += 1
        try:
            if package and github is not None and destination in GITHUB_HOSTS:
                try:
                    header = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 10)
                except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                    package_error(writer, b'403 Forbidden')
                    return
                if dependencies and destination == 'api.github.com':
                    # Preserve the existing anonymous Composer archive path.
                    # A failed GitHub authorization never falls back to it.
                    try:
                        package_request(header, destination)
                    except (ValueError, http.client.HTTPException):
                        pass
                    else:
                        await fetch_package(reader, writer, destination, trust, header=header)
                        return
                async with asyncio.timeout(90), transfers:
                    await github_relay.forward(reader, writer, destination, github, header=header)
                return
            if package and dependencies:
                await fetch_package(reader, writer, destination, trust)
                return
            if package:
                package_error(writer, b'403 Forbidden')
                return
            peer, remote = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', destination), 10)
            await asyncio.gather(copy_stream(reader, remote), copy_stream(peer, writer))
        except (OSError, ValueError):
            pass
        finally:
            writer.close()
            if remote:
                remote.close()
            active -= 1

    servers = []
    for listener, destination, context in endpoints:
        def connected(reader, writer, dest=destination):
            return forward(reader, writer, dest)
        servers.append(await asyncio.start_server(connected, sock=listener, ssl=context))
    await asyncio.gather(*(server.serve_forever() for server in servers))


def close_extra_fds(keep):
    for name in os.listdir('/proc/self/fd'):
        fd = int(name)
        if fd > 2 and fd not in keep:
            try:
                os.close(fd)
            except OSError:
                pass


def workspace_output(mapping, *, readonly=False):
    """Only the bounded observer retains the host's writable receipt file."""
    observer, worker = socket.socketpair()
    if os.fork() == 0:
        try:
            close_extra_fds({observer.fileno()})
            from project_executor import drop_credentials
            drop_credentials(mapping)
            with observer.makefile('rb') as stream:
                for expected in (f'ready {mapping.runtime_uid} {mapping.runtime_gid}\n'.encode(),
                                 b'PASS: agent checkout ro\n' if readonly else b'PASS: agent checkout rw\n'):
                    line = stream.readline(512)
                    if line != expected:
                        if line.startswith(b'bwrap:'):
                            os.write(2, line)
                        break
                    os.write(1, expected)
                    observer.sendall(b'K')
        finally:
            os._exit(0)
    observer.close()
    os.dup2(worker.fileno(), 1)
    os.dup2(worker.fileno(), 2)
    worker.close()


def helper(endpoints, mapping, *, original_net=None, tools_lock=None, github=None, dependencies=True):
    """Unprivileged helpers inherit only listeners, never the registry flock or terminal."""
    if os.fork() == 0:
        try:
            if original_net is not None:
                syscall_ok(ctypes.CDLL(None, use_errno=True).setns(original_net, NET))
            keep = {sock.fileno() for sock, _, _ in endpoints}
            if tools_lock is not None:
                keep.add(tools_lock)
            null = os.open('/dev/null', os.O_RDWR)
            for fd in range(3):
                os.dup2(null, fd)
            close_extra_fds(keep)
            os.chdir('/')
            os.environ.clear()
            channel = None
            if github is not None:
                if original_net is None or tools_lock is not None:
                    raise ValueError('GitHub requires the private TLS helper')
                from github_channel import start
                channel = start(github)
            from project_executor import drop_credentials
            drop_credentials(mapping)
            # Even a same-UID debugger must not read the TLS context.
            syscall_ok(ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0))
            asyncio.run(serve(endpoints, package=original_net is not None, github=channel, dependencies=dependencies))
        finally:
            os._exit(1)
    for listener, _, _ in endpoints:
        listener.close()


def listener(ip, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((ip, port))
    sock.listen(128)
    return sock


def prepare_network(mapping, slug, domain, tools_lock, work, *, browser=False, dependencies=True, github=None):
    from project_isolation_preflight import DOMAIN, SLUG, protected_control, protected_parents
    if not SLUG.fullmatch(slug) or not DOMAIN.fullmatch(domain) or domain == 'devstack.test':
        raise ValueError('Invalid project TLS identity')
    host_net = os.open('/proc/self/ns/net', os.O_RDONLY | os.O_CLOEXEC)
    try:
        syscall_ok(ctypes.CDLL(None, use_errno=True).unshare(NET))
        if os.path.samestat(os.fstat(host_net), os.stat('/proc/self/ns/net')):
            raise RuntimeError('Missing session network namespace')
        subprocess.run(['/usr/sbin/ip', 'link', 'set', 'lo', 'up'], check=True,
                       env={'PATH': '/usr/bin:/bin'}, close_fds=True)
        package_cert = None
        hosts = service_hosts(dependencies, github is not None)
        if hosts:
            package_cert, contexts = package_contexts(work, hosts)
            helper([(listener(ip, 443), name, contexts[name]) for name, ip in hosts.items()],
                   mapping, original_net=host_net, github=github, dependencies=dependencies)
    finally:
        os.close(host_net)
    # Only the TLS helper retains the installed leaf key after exec.
    certs = Path('/etc/devstack/certs')
    cert, key = certs / (slug + '.pem'), certs / (slug + '-key.pem')
    for path in (cert, key):
        protected_parents(path)
        protected_control(path, directory=False)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    def require_domain(_socket, hostname, _context):
        if hostname != domain:
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
        return None
    context.set_servername_callback(require_domain)
    def routes():
        return [(listener('127.0.0.1', 443), 8000, context),
                (listener('127.0.0.1', 5174), 5173, context)]
    endpoints = routes()
    browser_net = None
    if browser:
        # The browser gets no package relay, mailbox, terminal or default route.
        # Both sets of TLS listeners terminate in the same project-only helper.
        project_net = os.open('/proc/self/ns/net', os.O_RDONLY | os.O_CLOEXEC)
        try:
            syscall_ok(ctypes.CDLL(None, use_errno=True).unshare(NET))
            subprocess.run(['/usr/sbin/ip', 'link', 'set', 'lo', 'up'], check=True,
                           env={'PATH': '/usr/bin:/bin'}, close_fds=True)
            endpoints.extend(routes())
            browser_net = os.open('/proc/self/ns/net', os.O_RDONLY | os.O_CLOEXEC)
        finally:
            syscall_ok(ctypes.CDLL(None, use_errno=True).setns(project_net, NET))
            os.close(project_net)
    helper(endpoints, mapping, tools_lock=tools_lock)
    return browser_net, package_cert


def file_data(data, mounts):
    fd = os.memfd_create('devstack-session-config', os.MFD_CLOEXEC)
    mounts.fds.append(fd)
    os.write(fd, data.encode())
    os.lseek(fd, 0, os.SEEK_SET)
    return str(fd)


def terminal_descriptor(session):
    fd = os.open(session.record / 'terminal.sock', os.O_PATH | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0:
        os.close(fd)
        raise ValueError('Invalid terminal endpoint')
    return fd


def connect_terminal(fd):
    # Connect with the verified session UID to the pinned inode. Bubblewrap
    # inherits this connected stream as stdin and never resolves the protected
    # host record path inside the new user namespace.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
        channel.connect('/proc/self/fd/' + str(fd))
        os.dup2(channel.fileno(), 0)
    os.close(fd)


@contextmanager
def tools_release():
    from project_isolation_preflight import protected_control, protected_parents
    base = Path('/opt/devstack-tools')
    if not os.path.lexists(base):
        yield None, None
        return
    path = base / '.lock'
    protected_parents(path)
    protected_control(path, directory=False)
    with path.open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        release = (base / 'current').resolve(strict=True)
        if release.parent != base / 'releases' or not re.fullmatch('release-[a-zA-Z0-9]{8}', release.name):
            raise ValueError('Invalid Tools release')
        protected_parents(release)
        protected_control(release, directory=True)
        # The TLS helper holds the shared publication lock until stop. The
        # workspace wrappers get a private lock inode and cannot lock the host.
        yield release, lock.fileno()


def private_mail_files():
    from project_isolation_preflight import protected_control, protected_parents
    base = Path('/opt/devstack-mailpit')
    if not (base / 'mailpit').is_file():
        return ()
    paths = (base / 'mailpit', base / 'VERSION')
    for path in paths:
        protected_parents(path)
        protected_control(path, directory=False)
    return paths


def start_private_mail(*, in_memory=False):
    database = ':memory:' if in_memory else '/tmp/mailpit.db'
    with open(os.devnull if in_memory else '/tmp/devstack-mailpit.log', 'wb') as log:
        return subprocess.Popen(['/opt/devstack-mailpit/mailpit', '--listen', '127.0.0.1:8025',
                                 '--smtp', '127.0.0.1:1025', '--database', database,
                                 '--disable-version-check', '--smtp-disable-rdns'],
                                cwd='/tmp' if in_memory else None,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)


def start_native_mail():
    # The worker is already inside the session-only network. There is no
    # forwarding to the project's web mailbox or the host's Mailpit.
    import time
    process = start_private_mail(in_memory=True)
    until = time.monotonic() + 3
    while process.poll() is None and time.monotonic() < until:
        try:
            for port in (1025, 8025):
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    pass
            if process.poll() is None:
                return
        except OSError:
            time.sleep(.05)
    raise ValueError('Private Mailpit startup failed')


def verify_private_test_message():
    from contextlib import closing
    from email.message import EmailMessage
    from email.parser import BytesParser
    from email.policy import default
    import secrets
    import smtplib
    import time

    sender, recipient = 'paperclip-fixture@sender.invalid', 'private-inbox@recipient.invalid'
    message = EmailMessage()
    message['From'], message['To'] = sender, recipient
    message['Subject'] = 'DevStack private test inbox'
    message['Message-ID'] = '<' + secrets.token_hex(16) + '@paperclip-fixture.invalid>'
    message.set_content('This message belongs to the disposable private inbox.\n')
    # The fixed worker keeps the existing 64 KiB file limit. Mailpit still
    # creates an empty database name in its working directory in memory mode.
    mailpit = start_private_mail(in_memory=True)
    deadline = time.monotonic() + 5

    # Retry readiness only. Submission itself happens once.
    while True:
        if mailpit.poll() is not None or time.monotonic() >= deadline:
            raise ValueError('Private Mailpit did not become ready')
        try:
            smtp = smtplib.SMTP('127.0.0.1', 1025, local_hostname='localhost', timeout=1)
            break
        except ConnectionRefusedError:
            time.sleep(0.05)
    with smtp:
        if smtp.send_message(message, sender, [recipient]):
            raise ValueError('Private Mailpit refused the fixture')

    # This inbox belongs to a new loopback namespace and tmpfs. Compare the
    # raw captured message with our nonce rather than reporting mail contents.
    with closing(http.client.HTTPConnection('127.0.0.1', 8025, timeout=2)) as inbox:
        inbox.request('GET', '/api/v1/message/latest/raw')
        with inbox.getresponse() as response:
            capture = response.read(4097)
            if response.status != 200 or len(capture) > 4096:
                raise ValueError('Private Mailpit capture is unavailable')
    received = BytesParser(policy=default).parsebytes(capture)
    if (any(received[field] != message[field] for field in ('From', 'To', 'Subject', 'Message-ID'))
            or received.get_content_type() != 'text/plain'
            or received.get_content().replace('\r\n', '\n') != message.get_content()):
        raise ValueError('Private Mailpit capture did not match the exact message')


def laravel_router(*, private_inbox):
    # Only the private HTTP worker receives these application defaults.
    # Do not rewrite the checkout or configure the ordinary PHP-FPM site.
    mail = """$_SERVER['MAIL_MAILER'] = 'smtp';
$_SERVER['MAIL_URL'] = 'smtp://127.0.0.1:1025';
$_SERVER['MAIL_HOST'] = '127.0.0.1';
$_SERVER['MAIL_PORT'] = '1025';
$_SERVER['QUEUE_CONNECTION'] = 'sync';
""" if private_inbox else ''
    return f"""<?php
$_SERVER['HTTPS'] = 'on';
$_SERVER['SERVER_PORT'] = '443';
{mail}chdir('/workspace/public');
return require '/workspace/vendor/laravel/framework/src/Illuminate/Foundation/resources/server.php';
"""


def workspace_args(mounts, view, mapping, binding, release, package_cert, browser_dir=None, *,
                   private_mail=True, paperclip_deadline=None, native_mounts=None, project_tools=False, github=False):
    from project_executor import sandbox_argv, socket_filter
    from project_isolation_preflight import protected_control, protected_parents
    domain, mail = binding['routing']
    extra = []
    def data(path, content):
        extra.extend(['--ro-bind-data', file_data(content, mounts), path])

    if github:
        if native_mounts is None or project_tools or paperclip_deadline is not None or not package_cert:
            raise ValueError('GitHub requires the Native project workspace')
        for name, contents in GH_CONFIG.items():
            data('/tmp/home/.config/gh/' + name, contents)
        extra += ['--setenv', 'GH_PROMPT_DISABLED', '1', '--setenv', 'GH_NO_UPDATE_NOTIFIER', '1']

    # The private TLS listener terminates HTTPS before forwarding to port
    # 8000. Set the request scheme at the PHP SAPI, without trusting headers.
    # Delegate local static file handling to Laravel's own development router.
    data('/run/programmer/laravel-router.php', laravel_router(private_inbox=native_mounts is not None and private_mail))
    uid, gid = mapping.runtime
    if package_cert is not None:
        data('/run/programmer/package-leaf.pem', package_cert)
    data('/etc/passwd', f'programmer:x:{uid}:{gid}::/tmp/home:/bin/bash\n')
    data('/etc/group', f'programmer:x:{gid}:\n')
    hosts = f'127.0.0.1 localhost {domain}\n::1 localhost\n'
    if package_cert is not None:
        names = service_hosts(not github or 'dependencies' in binding['services'], github)
        hosts += ''.join(f'{ip} {name}\n' for name, ip in names.items())
    data('/etc/hosts', hosts)
    data('/etc/nsswitch.conf', 'hosts: files\npasswd: files\ngroup: files\n')
    sources = [(Path(__file__), WORKER),
               (Path('/var/lib/devstack/ca/rootCA.pem'), '/run/programmer/ca.pem'),
               (Path(__file__).with_name('wsl_ca.py'), '/run/programmer/trust.py')]
    if paperclip_deadline is not None:
        sources.append((Path(__file__).with_name('ai_project_tools.py'), '/run/programmer/homepage.py'))
    for source, dest in sources:
        protected_parents(source)
        protected_control(source, directory=False)
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
        mounts.fds.append(fd)
        extra += ['--ro-bind-data', str(fd), dest]
    for path in ('/etc/ssl/certs/ca-certificates.crt', '/usr/share/ca-certificates',
                 '/usr/share/fonts', '/etc/fonts', '/usr/share/fontconfig',
                 '/usr/share/mime', '/usr/share/icu', '/usr/share/npm',
                 '/usr/share/dpkg', '/etc/ld.so.cache'):
        if Path(path).exists():
            extra += ['--ro-bind', path, path]
    # Distro PHP module defaults, including the clients used by Composer.
    for module in ('curl', 'zip', 'bcmath', 'sockets', 'openssl', 'filter'):
        path = f'/etc/php/8.5/mods-available/{module}.ini'
        if Path(path).is_file():
            extra += ['--ro-bind', path, f'/etc/php/devstack-cli/80-{module}.ini']
    if release is not None:
        base = release.parents[1]
        data(str(base / '.lock'), '')
        extra += ['--ro-bind', str(release), str(release),
                  '--symlink', 'releases/' + release.name, str(base / 'current')]
        for name in ('skills', 'bin'):
            extra += ['--symlink', 'current/' + name, str(base / name)]
    if browser_dir is not None:
        from project_data_views import mount_command
        # Bubblewrap resolves even --ro-bind-fd through a real path after
        # dropping privileges. Publish this view only in the executor's
        # verified private mount namespace. The host sees an empty directory.
        view_path = mounts.path / 'browser-view'
        view_path.mkdir(mode=0o700)
        mount_command('/usr/bin/mount', '-n', '--bind', str(browser_dir), str(view_path))
        mount_command('/usr/bin/mount', '-n', '-o', 'remount,bind,ro,nosuid,nodev,noexec', str(view_path))
        mounts.fds.append(os.open(view_path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW))
        extra += ['--ro-bind-fd', str(mounts.fds[-1]), '/run/programmer/browser']
        if paperclip_deadline is None:
            extra += ['--ro-bind', str(Path(__file__).with_name('programmer_browser_client.cjs')),
                      '/run/programmer/browser.cjs']
    if private_mail and (mail or native_mounts is not None):
        mail_files = private_mail_files()
        if native_mounts is not None and not mail_files:
            raise ValueError('Private Mailpit is unavailable')
        for path in mail_files:
            extra += ['--ro-bind', str(path), str(path)]
    extra += ['--setenv', 'DEVSTACK_PROJECT_DOMAIN', domain,
              '--setenv', 'SSL_CERT_FILE', '/etc/ssl/certs/ca-certificates.crt']
    mounts.fds.append(socket_filter(developer=True))
    argv = ['/usr/bin/python3', '-I', '-S', WORKER, 'worker']
    if native_mounts is not None:
        services = binding['services']
        if (paperclip_deadline is not None or release is None
                or ('dependencies' in services or github) != bool(package_cert)
                or ('browser' in services) != (browser_dir is not None)
                or ('private_mail' in services) != private_mail):
            raise ValueError('Native workspace does not match the grant')
        extra.extend(native_mounts)
        argv[-1] = 'project-tools' if project_tools else 'native-exec'
        if private_mail:
            argv.append('private-mail')
    if paperclip_deadline is not None:
        from paperclip_pc01 import BROWSER_MODE, WORKER as LEASE_WORKER

        if release is not None or package_cert is not None or private_mail or browser_dir is None:
            raise ValueError('Browser lease requires a browser-only workspace')
        argv = ['/usr/bin/python3', '-I', '-S', '-c', LEASE_WORKER, BROWSER_MODE, 'ro',
                str(Path(binding['path']).parent), str(paperclip_deadline)]
    return sandbox_argv(view, None, None, mounts.fds[-1], {'profile': 'developer', 'argv': argv,
                        'readonly_workspace': paperclip_deadline is not None}, extra_mounts=extra)


def receive(stream, size):
    data = bytearray()
    while len(data) < size:
        part = stream.read(size - len(data))
        if not part:
            raise EOFError('Terminal disconnected')
        data.extend(part)
    return bytes(data)


def receipt(line):
    print(line, flush=True)
    if os.read(1, 1) != b'K':
        raise RuntimeError('Session observer disconnected')


def run_command(channel):
    private_socket_paths()
    syscall_ok(ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0))
    # Read exactly the header. The requested program inherits the same socket
    # for stdin, so a buffered reader here could swallow immediate shell input.
    with channel.makefile('rb', buffering=0) as incoming:
        length = int.from_bytes(receive(incoming, 4), 'big')
        if not 0 < length <= 65664:
            raise ValueError('Invalid terminal argument size')
        request = json.loads(receive(incoming, length))
    argv = request['argv']
    if request['tty']:
        columns, rows = request['tty']
        line = f'stty rows {int(rows)} cols {int(columns)}; exec ' + shlex.join(argv)
        argv = ['/usr/bin/script', '--quiet', '--return', '--flush', '--command', line, '/dev/null']
    prepare_trust()
    if Path('/opt/devstack-mailpit/mailpit').is_file():
        start_private_mail()
    receipt(f'ready {os.getuid()} {os.getgid()}')
    status = execute(channel, argv)
    receipt('PASS: agent checkout rw')
    return status


def prepare_trust():
    ca = Path('/run/programmer/ca.pem')
    bundle = Path('/tmp/programmer-ca.pem')
    certificates = Path('/etc/ssl/certs/ca-certificates.crt').read_bytes() + b'\n' + ca.read_bytes()
    package_leaf = Path('/run/programmer/package-leaf.pem')
    if package_leaf.is_file():
        certificates += package_leaf.read_bytes()
    bundle.write_bytes(certificates)
    os.environ.update(SSL_CERT_FILE=str(bundle), CURL_CA_BUNDLE=str(bundle),
                      GIT_SSL_CAINFO=str(bundle), COMPOSER_CAFILE=str(bundle),
                      npm_config_cafile=str(bundle), NODE_EXTRA_CA_CERTS=str(bundle))
    if Path('/opt/devstack-tools/bin/playwright').is_file():
        with open('/run/programmer/ca.pem', 'rb') as pem:
            subprocess.run(['/usr/bin/python3', '-I', '-S', '/run/programmer/trust.py'],
                           stdin=pem, stdout=subprocess.DEVNULL, check=True)


def execute(channel, argv):
    # Project output has no descriptor for the controller's proof record.
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, close_fds=True, bufsize=0) as command:
        # Give the command plain pipes. Only this worker can frame a reply or
        # signal an exit status to the controller.
        def copy_input():
            try:
                with command.stdin as sink:
                    while data := channel.recv(32768):
                        remaining = memoryview(data)
                        while remaining:
                            remaining = remaining[sink.write(remaining):]
            except (OSError, ValueError):
                pass
        sender = threading.Thread(target=copy_input, daemon=True)
        sender.start()
        while chunk := os.read(command.stdout.fileno(), 32768):
            channel.sendall(struct.pack('!I', len(chunk)) + chunk)
        status = command.wait()
        channel.shutdown(socket.SHUT_RD)
        sender.join(timeout=1)
    return status


def watch_disconnect(channel):
    # EOF on stdin is a normal half-close. Linux POLLHUP marks a fully
    # disconnected Unix stream, even when the quiet command writes nothing.
    # Exiting the worker ends the Bubblewrap PID namespace and its descendants.
    monitor = select.poll()
    monitor.register(channel, select.POLLHUP | select.POLLERR)
    if monitor.poll():
        os._exit(125)


def worker():
    with socket.socket(fileno=os.dup(0)) as channel:
        threading.Thread(target=watch_disconnect, args=(channel,), daemon=True).start()
        try:
            status = run_command(channel)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            message = f'Programmer workspace: {exc}\n'.encode()[:2048]
            channel.sendall(struct.pack('!I', len(message)) + message)
            status = 125
        channel.sendall(struct.pack('!Ii', 0, status))


@contextmanager
def terminal_mode():
    if not (os.isatty(0) and os.isatty(1)):
        yield None
        return
    previous = termios.tcgetattr(0)
    try:
        tty.setraw(0)
        yield os.get_terminal_size(0)
    finally:
        termios.tcsetattr(0, termios.TCSANOW, previous)


def terminal_client(listener_socket, argv, identity):
    with listener_socket.accept()[0] as channel:
        _, uid, gid = struct.unpack('3i', channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if [uid, gid] != identity:
            raise ValueError('Terminal peer does not match the registered session')
        with terminal_mode() as size:
            return stream_terminal(channel, json.dumps({'argv': argv, 'tty': size}).encode())


def stream_terminal(channel, payload):
    with channel.makefile('rb') as incoming:
        channel.sendall(struct.pack('!I', len(payload)) + payload)
        def send_input():
            try:
                while chunk := os.read(0, 32768):
                    channel.sendall(chunk)
                channel.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        threading.Thread(target=send_input, daemon=True).start()
        while length := int.from_bytes(receive(incoming, 4), 'big'):
            if length > 32768:
                raise ValueError('Invalid terminal output length')
            sys.stdout.buffer.write(receive(incoming, length))
            sys.stdout.buffer.flush()
        status, = struct.unpack('!i', receive(incoming, 4))
        return status if 0 <= status <= 255 else 128 + min(abs(status), 127)


if __name__ == '__main__':
    if sys.argv[1:] == ['worker']:
        worker()
    elif sys.argv[1:] in (['native-exec'], ['native-exec', 'private-mail'], ['project-tools'], ['project-tools', 'private-mail']):
        private_socket_paths()
        syscall_ok(ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0))
        prepare_trust()
        if sys.argv[2:]:
            start_native_mail()
        if sys.argv[1] == 'project-tools':
            os.execv('/usr/bin/python3', ['/usr/bin/python3', '-I', '-S', '/run/programmer/project-tools.py',
                                          'paperclip', 'developer'])
        os.execv('/opt/pc01-codex', ['/opt/pc01-codex', 'exec-server', '--listen', 'stdio'])
