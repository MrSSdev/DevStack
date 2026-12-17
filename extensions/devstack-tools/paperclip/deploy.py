"""First installation only. Operator runs from the reviewed Tools checkout."""
import fcntl
import getpass
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import resource
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
TOOLS = Path('/opt/devstack-paperclip-setup')
CORE = Path('/opt/devstack')
NATIVE = CORE / 'paperclip-native'
SDK = Path('/opt/paperclip-sdk-core-2026.1207.0-d9afd1d')
NODE = Path('/opt/paperclip-node-7fde7b8afa19')
CODEX = Path('/opt/devstack-pc01-codex')
ETC = Path('/etc/devstack')
STATE = Path('/var/lib/devstack')
CONFIG = Path('/etc/paperclip-sdk-check')
DATA = Path('/var/lib/paperclip-sdk-check')
SYSTEM = Path('/etc/systemd/system')
ACCOUNT = 'paperclip-sdk-check'
RUNNERS = ('devstack-paperclip-runner', 'devstack-paperclip-runner2')
UNITS = {role: ACCOUNT + '-' + role + '.service' for role in ('db', 'core', 'tls', 'bridge')}
SOCKETS = ['devstack-paperclip-native.socket', 'devstack-paperclip.socket']
RECEIPT = ETC / 'paperclip-tools-install.json'
PY = ['/usr/bin/python3', '-ISB']
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8', 'HOME': '/'}
COMMIT = '89c6e38ad182962d6deb99f58580b822131316f2'
DB = 'paperclip'
PG = SDK / 'node_modules/.pnpm/@embedded-postgres+linux-x64@18.1.0-beta.16/node_modules/@embedded-postgres/linux-x64/native'
SCRIPTS = CORE / 'scripts'
stage = 'preflight'


def require(ok):
    if not ok:
        raise ValueError('Installation condition not met')


def run(*args, data=b'', env=None, user=None, timeout=100, check=True):
    identity = {}
    if user:
        person = pwd.getpwnam(user)
        require(person.pw_uid > 0 and person.pw_gid > 0)
        identity = dict(user=person.pw_uid, group=person.pw_gid, extra_groups=[])
    return subprocess.run(args, cwd='/', env=env or ENV, timeout=timeout, input=data,
                          capture_output=True, check=check, **identity)


def system(*args):
    return run('/usr/bin/systemctl', *args).stdout.decode().strip()


def phase(value):
    global stage
    stage = value
    print('Tools · ' + stage, flush=True)


def new(path, content, mode=0o600, *, gid=0):
    with path.open('xb') as f:
        os.fchown(f.fileno(), 0, gid)
        os.fchmod(f.fileno(), mode)
        f.write(content if isinstance(content, bytes) else content.encode())
        f.flush()
        os.fsync(f.fileno())
    routing.sync_directory(path.parent)


def folder(path, mode=0o755, uid=0, gid=0):
    path.mkdir()
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def require_missing(*paths):
    for path in paths:
        require(not os.path.lexists(path))


def certificate(name, crt, key):
    require_missing(crt, key)
    run('/usr/bin/mkcert', '-cert-file', crt, '-key-file', key, name,
        env={**ENV, 'CAROOT': str(STATE / 'ca')})
    os.chmod(crt, 0o644)
    os.chmod(key, 0o600)
    run('/usr/bin/openssl', 'verify', '-verify_hostname', name, '-CAfile', panels.CA, crt)


def installed():
    if not os.path.lexists(RECEIPT):
        return False
    # Never re-bootstrap, reopen the owner's fence or replace changed credentials.
    receipt = pp.private(RECEIPT)
    require(receipt['version'] == 1 and receipt['commit'] == COMMIT)
    require(receipt['entrypoint'] == digest(SDK / 'server/dist-runtime/index.mjs'))
    require(receipt['bundle'] == digest(SDK / 'SERVER-BUNDLE-SHA256SUMS'))
    require(receipt['runner'] == digest(NATIVE / 'paperclip-runnerd'))
    require(receipt['policy'] == pp.pc.load_policy()['native_environment_id'])
    require(pp.admin.owner_recovery_available() and panels.observe_paperclip())
    print('Tools · Paperclip already provisioned. No account or service changes.')
    return True


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def preflight():
    import project_pilot as pilot
    import devstackd as daemon
    import paperclip_native_exec as native
    require(pwd.getpwuid(int(os.environ['SUDO_UID'])).pw_name == daemon.config()['dev_user'])
    for d in (CORE, CORE / 'daemon', TOOLS.parent, SYSTEM, ETC, ETC / 'certs', STATE, STATE / 'ca'):
        pp.protected_parents(d)
        info = d.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022)
    pp.admin.require_admin_mode()
    pp.sessions.check_installation()
    require(system('is-active', 'devstackd') == 'active')
    panels.verify_required_browser()
    if installed():
        return False
    native.require_local_prp_name()
    workspace = Path('/workspace')
    if os.path.lexists(workspace):
        require(workspace.resolve(strict=True) == workspace and workspace.is_dir()
                and workspace.stat().st_uid == 0 and not workspace.stat().st_mode & 0o022
                and not any(workspace.iterdir()))
    if sys.argv[1] == 'install':
        for path in ('/usr/bin/socat', '/usr/bin/nsenter', '/usr/bin/pg_isready'):
            require(Path(path).is_file() and os.access(path, os.X_OK))
        pilot.require_backend()
    require_missing(CONFIG, DATA, TOOLS, NATIVE, SDK, NODE, CODEX, panels.PAPERCLIP_SITE,
                    ETC / 'certs/paperclip.local.pem', ETC / 'certs/paperclip.local-key.pem',
                    panels.PAPERCLIP_ENABLED_SITE, panels.PAPERCLIP_REGISTRATION,
                    pp.BOARD, pp.PENDING, pp.admin.RECOVERY_ENROLLMENT, pp.pc.CONFIG,
                    ETC / 'paperclip-native.json', ETC / 'paperclip-owner-recovery-runtime.json',
                    STATE / 'paperclip-setup.json', pp.admission.STATE)
    for unit in (*UNITS.values(), *SOCKETS, *(s.replace('.socket', '@.service') for s in SOCKETS)):
        require_missing(SYSTEM / unit, SYSTEM / (unit + '.d'))
        name = unit.replace('@.', '@devstack-preflight.')
        require(system('show', '-p', 'LoadState', '--value', '--', name) == 'not-found')
    for lookup, names in ((pwd.getpwnam, (ACCOUNT, ACCOUNT + '-tls', *RUNNERS)),
                          (grp.getgrnam, (ACCOUNT, 'devstack-paperclip', *RUNNERS))):
        for name in names:
            try:
                lookup(name)
            except KeyError:
                continue
            raise ValueError('Name already in use')
    for port in (17310, 17443, 43127, 43128):
        with socket.socket() as test:
            test.bind(('127.0.0.1', port))
    require(routing.MANAGER_LINK.is_symlink() and routing.MANAGER_LINK.readlink() == routing.MANAGER_SITE)
    site, _ = routing.read_owned(routing.MANAGER_SITE)
    require(routing.manager_route(site, private=True) == site and b'devstack-paperclip-native' not in site)
    require(pp.admin.owner_settled())
    pp.sessions.assert_idle()
    require(not pp.read_control_json(pp.REGISTRY, missing_ok=True))
    return True


def copy_build(source, receipt):
    # Stage without following symbolic links. No executable from the build
    # runs while privileged. Check the complete, private copy before publishing.
    require(source.resolve(strict=True) == source and source.is_dir() and source.stat().st_uid == int(os.environ['SUDO_UID']))
    require(re.fullmatch('[a-f0-9]{64}', receipt))
    with tempfile.TemporaryDirectory(dir='/opt', prefix='.paperclip-install-') as name:
        target = Path(name)
        run('/usr/bin/rsync', '-rltp', '--safe-links', '--chown=root:root', '--chmod=go-w',
            '--', str(source) + '/', str(target) + '/', timeout=1200)
        os.chmod(target, 0o700)
        require(digest(target / 'PAPERCLIP-BUILD.json') == receipt)
        run(*PY, HERE / 'build/verify-paperclip.py', 'verify', target, timeout=900)
        build = json.loads((target / 'PAPERCLIP-BUILD.json').read_bytes())
        require(build['upstream'] == COMMIT and build['sdk'] == str(SDK) and build['postgres'] == str(PG))
        for dest in (SDK, NODE, NATIVE, CODEX):
            require_missing(dest)
            sub = target / dest.relative_to('/')
            require(stat.S_ISDIR(sub.lstat().st_mode))
            sub.rename(dest)
        folder(TOOLS)
        for script in ('bootstrap_owner.py', 'provision_native.py'):
            new(TOOLS / script, (HERE / script).read_bytes())
        new(TOOLS / 'PAPERCLIP-BUILD.json', (target / 'PAPERCLIP-BUILD.json').read_bytes())
        return build


def create_accounts():
    if not os.path.lexists('/workspace'):
        folder(Path('/workspace'))
    run('/usr/sbin/groupadd', '--system', 'devstack-paperclip')
    for name in (ACCOUNT, *RUNNERS):
        run('/usr/sbin/useradd', '--system', '--user-group', '--no-create-home',
            '--home-dir', '/nonexistent', '--shell', '/usr/sbin/nologin', name)
    u = pwd.getpwnam(ACCOUNT)
    folder(CONFIG, 0o750, gid=u.pw_gid)
    folder(DATA, 0o750, gid=u.pw_gid)
    for item in ('state', 'storage', 'secrets', 'logs', 'pgdata'):
        folder(DATA / item, 0o700, u.pw_uid, u.pw_gid)
    return u


def initdb():
    # Only the privileged PG bootstrap role exists at initdb. No server
    # accessible to the application starts until local peer rules are final.
    role = ACCOUNT
    location = DATA / 'pgdata'
    env = dict(ENV, LD_LIBRARY_PATH=str(PG / 'lib'), HOME=str(DATA / 'state'))
    run(PG / 'bin/initdb', '-U', 'postgres', '-D', location, '--encoding=UTF8', '--locale=C.UTF-8',
        '--auth-local=peer', '--auth-host=reject', user=role, env=env)
    for query in ('CREATE ROLE "' + role + '" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE',
                  'CREATE DATABASE ' + DB + ' WITH OWNER "' + role + '" TEMPLATE template0'):
        proc = run(PG / 'bin/postgres', '--single', '-D', location, 'postgres',
                   user=role, env=env, data=(query + ';\n').encode())
        require(not re.search(rb'(ERROR|FATAL|PANIC):', proc.stderr + proc.stdout))
    hba = location / 'pg_hba.conf'
    with hba.open('wb') as stream:
        stream.write(f'local {DB} "{role}" peer\nlocal all all reject\n'.encode())
        stream.flush()
        os.fsync(stream.fileno())


def application(disable):
    return {'$meta': {'version': 1, 'source': 'configure', 'updatedAt': time.strftime('%Y-%m-%d')},
            'database': {'mode': 'postgres', 'backup': {'enabled': False}},
            'logging': {'mode': 'file', 'logDir': str(DATA / 'logs')},
            'server': {'deploymentMode': 'authenticated', 'exposure': 'private', 'host': '127.0.0.1',
                       'bind': 'loopback', 'port': 17443, 'serveUi': True, 'allowedHostnames': ['devstack.test']},
            'auth': {'baseUrlMode': 'explicit', 'publicBaseUrl': 'https://paperclip.local',
                     'disableSignUp': disable},
            'updates': {'checkEnabled': False}, 'telemetry': {'enabled': False},
            'storage': {'provider': 'local_disk', 'localDisk': {'baseDir': str(DATA / 'storage')}},
            'secrets': {'provider': 'local_encrypted', 'strictMode': True,
                        'localEncrypted': {'keyFilePath': str(DATA / 'secrets/master.key')}}}


def configure(build, gid):
    new(CONFIG / 'config.json', json.dumps(application(False)), 0o640, gid=gid)
    new(CONFIG / 'devstack-public-ca.pem', routing.read_owned(panels.CA)[0], 0o644)
    certificate('devstack.test', CONFIG / 'tls.crt', CONFIG / 'tls.key')
    new(CONFIG / 'core-secret.env', 'BETTER_AUTH_SECRET=' + secrets.token_urlsafe(48) + '\n')
    env = dict(PAPERCLIP_BUILD_COMMIT=COMMIT, PAPERCLIP_CONFIG=str(CONFIG / 'config.json'), PAPERCLIP_HOME=str(DATA / 'state'),
               PAPERCLIP_INSTANCE_ID='sdk-check', NODE_ENV='production', HEARTBEAT_SCHEDULER_ENABLED='true',
               PAPERCLIP_OPEN_ON_LISTEN='false', PAPERCLIP_MIGRATION_PROMPT='never',
               PAPERCLIP_MIGRATION_AUTO_APPLY='true', DATABASE_URL='postgresql:///' + DB,
               PGHOST='/run/paperclip-sdk-check-db', PGPORT='17432', PGUSER=ACCOUNT)
    new(CONFIG / 'core.env', ''.join(f'{key}={value}\n' for key, value in env.items()), 0o640, gid=gid)
    settings = dict(core_user=ACCOUNT, core_unit=UNITS['core'], runner_user=RUNNERS[0],
                    second_runner_user=RUNNERS[1], version='0.0.0', runner=str(NATIVE / 'paperclip-runnerd'),
                    digest='sha256:' + build['runner_sha256'])
    new(ETC / 'paperclip-native.json', json.dumps(settings))
    recovery = dict(units=UNITS, service_user=ACCOUNT, tls_user=ACCOUNT + '-tls', working_directory=str(SDK),
                    module=str(SDK / 'server/dist/devstack-recover-owner.js'), node=str(NODE / 'bin/node'),
                    sha256=build['recovery_sha256'], pg_socket=env['PGHOST'], pg_port=env['PGPORT'],
                    environment_files=[str(CONFIG / name) for name in ('core.env', 'core-secret.env')])
    new(ETC / 'paperclip-owner-recovery-runtime.json', json.dumps(recovery))


def units():
    for role, name in UNITS.items():
        template = (HERE / 'system' / (role + '.service')).read_text()
        new(SYSTEM / name, template.replace('@PG@', str(PG)), 0o644)
    for name in SOCKETS:
        new(SYSTEM / name, (SCRIPTS / name).read_bytes(), 0o644)
        source = SCRIPTS / name.replace('.socket', '-instance.service')
        new(SYSTEM / name.replace('.socket', '@.service'), source.read_bytes(), 0o644)
    for suffix in ('socket', 'service'):
        unit = 'devstack-paperclip.' + suffix if suffix == 'socket' else 'devstack-paperclip@.service'
        dest = SYSTEM / (unit + '.d')
        folder(dest)
        new(dest / 'qwen.conf', (SCRIPTS / ('paperclip-qwen-' + suffix + '.conf')).read_bytes(), 0o644)
    # Persistent overrides. A crash or reboot during enrollment cannot expose signup.
    for role in ('core', 'tls'):
        dest = SYSTEM / (UNITS[role] + '.d')
        folder(dest)
        extra = ('[Unit]\nJoinsNamespaceOf=' + UNITS['core'] + '\n') if role == 'tls' else ''
        new(dest / 'bootstrap.conf', extra + '[Service]\nPrivateNetwork=yes\n', 0o644)
    system('daemon-reload')
    system('add-wants', 'devstackd.service', *SOCKETS)
    system('start', *SOCKETS, UNITS['core'], UNITS['tls'])


def wait_for(fn, *, seconds=120):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if fn():
            return
        time.sleep(1)
    raise TimeoutError('No verified readiness')


def enroll(password):
    pid = system('show', '--value', '-p', 'MainPID', UNITS['core'])
    require(pid.isdecimal() and int(pid) > 1)
    cmd = ['/usr/bin/nsenter', '--target', pid, '--net', '--', *PY, TOOLS / 'bootstrap_owner.py']
    wait_for(lambda: run(*cmd, 'check', check=False).returncode == 0)
    result = run(*cmd, 'create', '--confirm', 'CREATE-SOLE-OWNER-AND-ENABLE-DEVSTACK-BOARD', data=password)
    require(json.loads(result.stdout) == {'state': 'enrolled'})
    system('stop', UNITS['tls'], UNITS['core'])
    for role in ('core', 'tls'):
        require(system('show', '-p', 'ActiveState', '--value', UNITS[role]) == 'inactive')
    path = CONFIG / 'config.json'
    body, info = routing.read_owned(path, 0o640)
    require(json.loads(body)['auth']['disableSignUp'] is False)
    routing.replace_owned(path, body, info, json.dumps(application(True)).encode())
    require(json.loads(routing.read_owned(path, 0o640)[0])['auth']['disableSignUp'] is True)
    for role in ('core', 'tls'):
        (SYSTEM / (UNITS[role] + '.d') / 'bootstrap.conf').unlink()
    system('daemon-reload')
    system('start', UNITS['core'], UNITS['tls'], UNITS['bridge'])


def browser(build):
    crt, key = ETC / 'certs/paperclip.local.pem', ETC / 'certs/paperclip.local-key.pem'
    certificate('paperclip.local', crt, key)
    # Use Core's tested renderer. No public backend port or alternate canonical origin.
    renderer = HERE / 'render-browser-domain.py'
    command = [*PY, '-c', "import sys,runpy; sys.path.append('/opt/devstack/daemon'); "
               "import panel_domains; sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')",
               renderer, '--backend-port', '17310', '--certificate', crt, '--certificate-key', key,
               '--paperclip-commit', COMMIT, '--server-bundle-digest', build['manifests']['SERVER-BUNDLE-SHA256SUMS']]
    site = run(*command).stdout
    record = run(*command, '--registration').stdout
    require(hashlib.sha256(site).hexdigest() == json.loads(record)['vhostSha256'])
    previous, info = routing.read_owned(routing.MANAGER_SITE)
    require(routing.manager_route(previous, private=True) == previous
            and b'devstack-paperclip-native' not in previous)
    block = routing.PRIVATE_GUARD
    updated = previous.replace(block, block + b'    include /opt/devstack/scripts/devstack-paperclip-native-nginx.conf;\n')
    require(updated != previous and previous.count(block) == 1)
    new(panels.PAPERCLIP_REGISTRATION, record, 0o644)
    new(panels.PAPERCLIP_SITE, site, 0o644)
    panels.PAPERCLIP_ENABLED_SITE.symlink_to(panels.PAPERCLIP_SITE)
    routing.replace_owned(routing.MANAGER_SITE, previous, info, updated)
    try:
        run('/usr/sbin/nginx', '-t')
        system('reload', 'nginx')
        wait_for(panels.observe_paperclip)
        panels.verify_required_browser()
    except Exception:
        actual, now = routing.read_owned(routing.MANAGER_SITE)
        require(actual == updated and routing.read_owned(panels.PAPERCLIP_SITE)[0] == site
                and panels.PAPERCLIP_ENABLED_SITE.readlink() == panels.PAPERCLIP_SITE)
        routing.replace_owned(routing.MANAGER_SITE, actual, now, previous)
        panels.PAPERCLIP_ENABLED_SITE.unlink()
        run('/usr/sbin/nginx', '-t')
        system('reload', 'nginx')
        raise


def admission(action):
    mode = pp.admin.maintenance(dict(action=action, previous_revision=pp.admission.read()['revision']))
    require(mode['state'] == 'confirmed' and mode['mode'] == pp.admission.ACTIONS[action])


def finish(build):
    import paperclip_native_owner as owner
    owner.verify_local_profile()
    phase('Register and confirm the Native environment')
    cmd = [*PY, TOOLS / 'provision_native.py']
    run(*cmd, 'prepare', '--confirm', 'REGISTER-NATIVE-ON-EMPTY-INSTANCE', timeout=200)
    run(*cmd, 'verify')
    require(pp.admin.owner_recovery_available() and pp.admin.idle_channel_observed() == 2)
    require(pp.admin.owner_settled() and not pp.pc.load_policy()['projects'])
    pp.sessions.assert_idle()
    run(*PY, CORE / 'daemon/devstackd.py', '--refresh-panel-domains',
        env=dict(ENV, SUDO_USER=pwd.getpwuid(int(os.environ['SUDO_UID'])).pw_name))
    system('enable', UNITS['core'], UNITS['tls'], UNITS['bridge'])
    admission('enable')
    new(RECEIPT, json.dumps(dict(version=1, commit=COMMIT, runner=build['runner_sha256'],
        bundle=build['manifests']['SERVER-BUNDLE-SHA256SUMS'],
        entrypoint=build['entrypoint_sha256'], policy=pp.pc.load_policy()['native_environment_id'])))
    print('Tools · Verified one owner, zero organizations and two Native channels.')


def main():
    global pp, panels, routing
    require(os.getuid() == os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
    if sys.argv[1:2] == ['install']:
        require(HERE.parent == Path('/run') and HERE.name.startswith('devstack-paperclip-')
                and HERE.stat().st_uid == 0 and stat.S_IMODE(HERE.stat().st_mode) == 0o700)
    require(os.environ['SUDO_UID'].isdecimal() and int(os.environ['SUDO_UID']) > 0)
    require(sys.argv[1:] == ['preflight'] or len(sys.argv) == 4 and sys.argv[1] == 'install')
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    sys.path.insert(0, str(CORE / 'daemon'))
    import paperclip_projects as pp
    import panel_domains as panels
    import panel_routing as routing
    lock = os.open('/run/devstack-paperclip-install.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not preflight():
        return
    if sys.argv[1] == 'preflight':
        print('fresh')
        return
    if sys.stdin.isatty():
        password = getpass.getpass('Choose the initial Paperclip owner password: ')
        require(password == getpass.getpass('Confirm the password: '))
        password = password.encode()
    else:
        require(stat.S_ISFIFO(os.fstat(0).st_mode))
        password = sys.stdin.buffer.read(515).removesuffix(b'\n')
    require(8 <= len(password.decode('utf-8').encode('utf-16-le')) // 2 <= 128 and
            not re.search(rb'[\x00-\x1f\x7f]', password))
    phase('Verify staged binaries and runtime')
    build = copy_build(Path(sys.argv[2]), sys.argv[3])
    phase('Close admission and prepare private service accounts')
    admission('disable')
    user = create_accounts()
    phase('Initialize private PostgreSQL')
    initdb()
    configure(build, user.pw_gid)
    phase('Start in a private network')
    units()
    phase('Enroll the first local owner and close signup')
    enroll(password)
    del password
    phase('Confirm canonical browser routing')
    browser(build)
    finish(build)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Never log a subprocess argument, response, terminal input or credential.
        print(f'Installation stopped at {stage} ({type(exc).__name__}). Check the protected state before any retry.',
              file=sys.stderr)
        sys.exit(1)
