"""Disposable hosted runner only. Run both public installers, never recovery."""
import hashlib
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import resource
import secrets
import selectors
import socket
import ssl
import subprocess
import sys
import time
import urllib.request


OWNER = 'paperclip@devstack.local'
TOOLS = ['bash', 'extensions/devstack-tools/install.sh', '--with-deps', '--with-paperclip']
COMMIT = '89c6e38ad182962d6deb99f58580b822131316f2'
stage = 'host'


def require(condition):
    if not condition:
        raise ValueError('check failed')


def begin(label):
    global stage
    stage = label
    print(label, flush=True)


def command(*args, timeout=30):
    return subprocess.run(args, check=True, timeout=timeout, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def install_core(password):
    # configure-auth.php reads the choice before a separate set-password.php
    # process reads the password. Synchronize on the prompts to avoid read-ahead.
    begin('Core install with an independent password')
    with subprocess.Popen(['sudo', '-n', 'bash', 'scripts/install.sh', '--core-only'],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          bufsize=0) as proc, selectors.DefaultSelector() as selector:
        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            deadline = time.monotonic() + 1200
            prompts = [(b'Choose [1/2]: ', b'1'), (b'Nowe haslo do panelu DevStack: ', password),
                       (b'Powtorz haslo: ', password)]
            tail = b''
            while True:
                require(selector.select(deadline - time.monotonic()))
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                tail = (tail + chunk)[-16384:]
                if prompts and prompts[0][0] in tail:
                    _, answer = prompts.pop(0)
                    proc.stdin.write(answer + b'\n')
                    tail = b''
            require(not prompts and proc.wait(timeout=15) == 0)
        finally:
            if proc.poll() is None:
                proc.kill()
    require(command('sudo', '-n', 'cat', '/etc/devstack/auth.mode').strip() == b'required')
    require(not Path('/opt/devstack-paperclip-setup').exists())


def install_tools(password=None):
    # Only the first installation has a private input pipe. Re-running the
    # same public command with EOF must verify setup without a new password.
    begin('Paperclip build and first Tools install' if password else 'Repeat Tools install with no password')
    # Forward only these literal stage names, never the build output.
    steps = ('Verify staged binaries and runtime', 'Close admission and prepare private service accounts',
             'Initialize private PostgreSQL', 'Start in a private network',
             'Enroll the first local owner and close signup', 'Confirm canonical browser routing',
             'Register and confirm the Native environment', 'Verified existing Paperclip installation.')
    labels = {('Tools · ' + name).encode(): name for name in steps}
    for name in ('preflight', *steps):
        for error in ('ValueError', 'OSError', 'KeyError', 'FileNotFoundError', 'PermissionError',
                      'FileExistsError', 'CalledProcessError', 'TimeoutExpired', 'TimeoutError', 'RuntimeError'):
            line = f'Installation stopped at {name} ({error}). Check the protected state before any retry.'
            labels[line.encode()] = f'{name} ({error})'
    with subprocess.Popen(TOOLS, stdin=subprocess.PIPE if password else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          bufsize=0) as proc, selectors.DefaultSelector() as selector:
        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            if password:
                proc.stdin.write(password + b'\n')
                proc.stdin.close()
            deadline = time.monotonic() + 4800
            next_notice = time.monotonic() + 90
            tail = b''
            while True:
                now = time.monotonic()
                require(now < deadline)
                if now >= next_notice:
                    print('Tools installer still running', flush=True)
                    next_notice = now + 90
                if not selector.select(min(next_notice, deadline) - now):
                    continue
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                lines = (tail + chunk).split(b'\n')
                tail = lines.pop()[-256:]
                for line in lines:
                    if line in labels:
                        begin(labels[line])
            require(proc.wait(timeout=15) == 0)
        finally:
            if proc.poll() is None:
                proc.kill()
    require(Path('/opt/devstack-tools/current/BUILD').is_file())


class Panel:
    """Only direct loopback TLS, verified host and real owner sessions."""
    def __init__(self, host, ca):
        self.host = host
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls.hostname_checks_common_name = False
        self.tls.load_verify_locations(cadata=ca)
        self.cookies = http.cookiejar.CookieJar()

    def call(self, endpoint, data=None, csrf=None):
        origin = 'https://' + self.host
        headers = {'Accept': 'application/json', 'Origin': origin, 'Content-Type': 'application/json'}
        if csrf:
            headers['X-CSRF-Token'] = csrf
        req = urllib.request.Request(origin + '/api/' + endpoint, headers=headers,
                                     data=json.dumps(data).encode() if data is not None else None)
        self.cookies.add_cookie_header(req)
        conn = http.client.HTTPSConnection(self.host, timeout=20, context=self.tls)
        try:
            with socket.create_connection(('127.0.0.1', 443), timeout=20) as raw:
                conn.sock = self.tls.wrap_socket(raw, server_hostname=self.host)
            conn.request(req.get_method(), req.selector, req.data, dict(req.header_items()))
            with conn.getresponse() as response:
                require(response.status in (200, 201) and response.headers.get_content_type() == 'application/json')
                self.cookies.extract_cookies(response, req)
                require(all(cookie.secure and cookie.domain == self.host for cookie in self.cookies))
                raw = response.read(2_000_001)
                require(len(raw) <= 2_000_000)
                return json.loads(raw)
        finally:
            conn.close()


def core_panel(ca, password):
    begin('Core session, empty catalogue and two authenticated idle Native channels')
    app = Panel('devstack.local', ca)
    before = app.call('session')
    require(before['password_required'] is True and before['authenticated'] is False)
    session = app.call('login', {'password': password.decode()}, before['csrf'])
    require(session['authenticated'] is True)
    try:
        require(app.call('state')['result']['projects'] == [])
        catalogue = app.call('paperclip/admin/projects')['result']
        require(catalogue['state'] == 'ready' and catalogue['companies'] == [] and catalogue['gate'] == 'open')
        deadline = time.monotonic() + 65
        while True:
            view = app.call('paperclip/admin/state')['result']
            if (view['active'] == {'state': 'confirmed', 'runs': []} and view['admission']['mode'] == 'open'
                    and view['integration'].get('channels') == 2 and view['integration'].get('channel') == 'recent'
                    and view.get('owner_recovery_available') is True and view['projects'] == []):
                break
            require(time.monotonic() < deadline)
            time.sleep(2)
    finally:
        require(app.call('logout', {}, session['csrf'])['authenticated'] is False)


def paperclip_panel(ca, password):
    begin('Paperclip owner login, empty instance, plugin health and default environment')
    app = Panel('paperclip.local', ca)
    signed = app.call('auth/sign-in/email', {'email': OWNER, 'password': password.decode()})
    try:
        account = app.call('auth/get-session')['user']
        require(account['id'] == signed['user']['id'] and account['email'] == OWNER)
        health = app.call('health')
        require(health['status'] == 'ok' and health['commit'] == COMMIT and health['authReady'] is True
                and health['bootstrapStatus'] == 'ready' and health['bootstrapInviteActive'] is False
                and health['deploymentMode'] == 'authenticated' and health['deploymentExposure'] == 'private')
        users = app.call('admin/users')
        require(len(users) == 1 and users[0]['id'] == account['id'] and users[0]['email'] == OWNER
                and users[0]['isInstanceAdmin'] is True and users[0]['activeCompanyMembershipCount'] == 0)
        require(app.call('companies') == [] and app.call('companies?scope=accessible') == [])
        plugins = [p for p in app.call('plugins') if p['pluginKey'] == 'devstack.native-environment']
        require(len(plugins) == 1 and plugins[0]['status'] == 'ready' and not plugins[0].get('lastError'))
        plugin = plugins[0]['id']
        require(app.call('plugins/' + plugin + '/health')['healthy'] is True)
        eid = app.call('instance/settings')['defaultEnvironmentId']
        environment = app.call('environments/' + eid)
        require(environment['id'] == eid and environment['status'] == 'active'
                and environment['pluginDriver'] == {'pluginKey': 'devstack.native-environment',
                                                    'driverKey': 'devstack-native'})
        require(app.call('environments/' + eid + '/leases') == [])
        return account['id'], plugin, eid
    finally:
        require(app.call('auth/sign-out', {})['success'] is True)


def verify(password, owner_password):
    begin('Private PostgreSQL, bridge and installed provisioning checks')
    for role in ('db', 'core', 'tls', 'bridge'):
        unit = 'paperclip-sdk-check-' + role + '.service'
        require(command('systemctl', 'is-active', unit).strip() == b'active')
        # Core and TLS leave the private signup namespace only after closing signup.
        network = command('systemctl', 'show', '-p', 'PrivateNetwork', '--value', unit).strip()
        require(network == (b'yes' if role == 'db' else b'no'))
        if role in ('tls', 'bridge'):
            settings = command('systemctl', 'cat', unit).splitlines()
            require(all(line in settings for line in (b'IPAddressDeny=any', b'IPAddressAllow=localhost',
                                                       b'RestrictAddressFamilies=AF_UNIX AF_INET')))
    config = json.loads(command('sudo', '-n', 'cat', '/etc/paperclip-sdk-check/config.json'))
    require(config['auth']['disableSignUp'] is True and config['auth']['publicBaseUrl'] == 'https://paperclip.local')
    listeners = [line.split()[3] for line in command('ss', '-H', '-ltn').splitlines()]
    for port in (b':17310', b':17443'):
        require([addr for addr in listeners if addr.endswith(port)] == [b'127.0.0.1' + port])
    require(not any(addr.endswith(b':17432') for addr in listeners))
    account = ('sudo', '-n', '-u', 'paperclip-sdk-check', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin',
               'PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=5000')
    target = ('-h', '/run/paperclip-sdk-check-db', '-p', '17432', '-d', 'paperclip', '-U', 'paperclip-sdk-check')
    command(*account, '/usr/bin/pg_isready', '-q', '-t', '5', *target)
    # Disposable database only. Check also for unlinked rows invisible to the
    # empty organization catalogue. Do not fetch any record or password data.
    counts = command(*account, '/usr/bin/psql', '-XAtqw', '-v', 'ON_ERROR_STOP=1', *target, '-c', '''
        SELECT current_setting('transaction_read_only'), (SELECT count(*) FROM public."user"),
               (SELECT count(*) FROM public."account"), (SELECT count(*) FROM public.companies),
               (SELECT count(*) FROM public.projects), (SELECT count(*) FROM public.agents),
               (SELECT count(*) FROM public.issues), (SELECT count(*) FROM public.ai_connection_pools),
               (SELECT count(*) FROM public.ai_subscription_connections),
               (SELECT count(*) FROM public.tool_connections WHERE connection_purpose = 'ai');
    ''')
    require(counts.strip() == b'on|1|1|0|0|0|0|0|0|0')
    begin('Native localhost name, local TLS and protected empty workspace')
    command('sudo', '-n', '/usr/bin/python3', '-ISB', '-c',
            'import sys; sys.path.insert(0,"/opt/devstack/daemon"); '
            'import paperclip_native_owner; paperclip_native_owner.verify_local_profile()')
    begin('Installed package, Board and two Native channels')
    # verify is part of provisioning while admission is closed. After installation
    # inspect validates the installed package and the live Board, without closing it.
    installed = json.loads(command('sudo', '-n', '/usr/bin/python3', '-I', '-S', '-B',
                                   '/opt/devstack-paperclip-setup/provision_native.py', 'inspect', timeout=60))
    require(installed['protected_package'] is True and installed['owner'] is True
            and installed['gate'] == 'open' and installed['organizations'] == 0
            and installed['plugin_ready'] is True and installed['channels'] == 2 and installed['settled'] is True)
    ca = command('sudo', '-n', 'cat', '/var/lib/devstack/ca/rootCA.pem').decode('ascii')
    core_panel(ca, password)
    identity = paperclip_panel(ca, owner_password)
    begin('Compare protected owner enrollment and credentials without printing their values')
    protected = ('/etc/devstack/paperclip-board.json', '/etc/devstack/paperclip-owner-recovery.json',
                 '/etc/devstack/paperclip-pc01.json', '/etc/devstack/auth.hash',
                 '/etc/paperclip-sdk-check/core-secret.env', '/etc/devstack/paperclip-tools-install.json')
    for path in protected[:2]:
        require(command('sudo', '-n', 'stat', '-c', '%F %u %a %h', path).strip() == b'regular file 0 600 1')
    fingerprint = hashlib.sha256(command('sudo', '-n', 'sha256sum', *protected)).digest()
    return identity, fingerprint


def main():
    require(os.geteuid() != 0 and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
            and os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == 'MrSSdev/DevStack'
            and not os.path.lexists('/etc/devstack') and not os.path.lexists('/var/lib/devstack')
            and not os.path.lexists('/opt/devstack') and not os.path.lexists('/opt/devstack-tools')
            and not os.path.lexists('/etc/paperclip-sdk-check') and not os.path.lexists('/var/lib/paperclip-sdk-check'))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    password = secrets.token_urlsafe(36).encode()
    owner_password = secrets.token_urlsafe(36).encode()
    require(password != owner_password)
    install_core(password)
    install_tools(owner_password)
    before = verify(password, owner_password)
    install_tools()
    after = verify(password, owner_password)
    begin('Verify unchanged identity and credentials')
    require(after == before)
    print('PASS: real installation and repeat, one unchanged owner, empty catalogue, Native ready, 0/2 runs')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # Never include urllib errors, subprocess output, cookies or API payloads.
        sys.exit('Failed during ' + stage)
