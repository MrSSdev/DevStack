"""Run the shipped owner recovery entrypoint against a socket-only fixture."""
from contextlib import ExitStack, contextmanager, nullcontext
import datetime
import json
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import pwd
import secrets
import stat
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace


HTTPS_HOST = 'owner-recovery-fixture.invalid'
HTTPS_PORT = 29443
HTTP_PORT = 29080
BROWSER_FIXTURE = Path(__file__).with_name('paperclip-browser-domain-ci.sh')


def prepare_https(root, account):
    subprocess.run(['/usr/bin/bash', str(BROWSER_FIXTURE), '--fixture-certificates', str(root), HTTPS_HOST],
                   check=True, timeout=15)
    (root / f'{HTTPS_HOST}.pem').chmod(0o644)
    os.chown(root / f'{HTTPS_HOST}.key', account.pw_uid, account.pw_gid)


def prepare_core(root, account, env_file, commit):
    home = root / 'core-home'
    home.mkdir(mode=0o700)
    os.chown(home, account.pw_uid, account.pw_gid)
    config = root / 'core.json'
    config.write_text(json.dumps({
        '$meta': {'version': 1, 'source': 'configure', 'updatedAt': datetime.datetime.now(datetime.UTC).isoformat()},
        'database': {'mode': 'postgres', 'backup': {'enabled': False}},
        'logging': {'mode': 'file'},
        'server': {'deploymentMode': 'authenticated', 'exposure': 'private', 'bind': 'loopback',
                   'host': '127.0.0.1', 'port': HTTP_PORT, 'serveUi': False, 'allowedHostnames': [HTTPS_HOST]},
        'auth': {'baseUrlMode': 'explicit', 'publicBaseUrl': f'https://{HTTPS_HOST}:{HTTPS_PORT}', 'disableSignUp': True},
        'telemetry': {'enabled': False}, 'updates': {'checkEnabled': False},
    }))
    config.chmod(0o644)
    with env_file.open('a') as stream:
        stream.write(f'HOME={home}\nPAPERCLIP_HOME={home}/.paperclip\nPAPERCLIP_INSTANCE_ID=owner-recovery-fixture\n'
                     f'PAPERCLIP_CONFIG={config}\nPAPERCLIP_BUILD_COMMIT={commit}\n'
                     'NODE_ENV=production\nHEARTBEAT_SCHEDULER_ENABLED=false\n'
                     'PAPERCLIP_ANNOUNCEMENTS_ENABLED=false\nPAPERCLIP_MIGRATION_PROMPT=never\n'
                     f'BETTER_AUTH_SECRET={secrets.token_hex(32)}\nPAPERCLIP_AGENT_JWT_SECRET={secrets.token_hex(32)}\n')


def bridge_socket(root):
    return f'/run/{root.name}-bridge/health.sock'


def fixture_https_command(args, root, database_pid):
    args = list(args)
    assert args[:2] == ['/usr/bin/curl', '--disable'] and args[-1] == 'https://paperclip.local/api/health'
    args[args.index('--resolve') + 1] = f'{HTTPS_HOST}:{HTTPS_PORT}:127.0.0.1'
    args[args.index('--cacert') + 1] = str(root / 'ca.pem')
    args[args.index('--output') + 1] = str(root / 'health.json')
    args[-1] = f'https://{HTTPS_HOST}:{HTTPS_PORT}/api/health'
    args[2:2] = ['--unix-socket', bridge_socket(root)]
    return ['/usr/bin/nsenter', '--target', database_pid, '--net', '--', *args]


def check_hosted_paths(launcher, root, app, postgres_bin):
    for label, path in (('runtime', root), ('app', app), ('postgres-bin', postgres_bin)):
        if not launcher.SAFE_PATH.fullmatch(str(path)):
            raise SystemExit(f'fixture unit paths: unsupported {label} path')
        for folder in (path, *path.parents):
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise SystemExit(f'fixture unit paths: unprotected {label} directory')
    for command in ('postgres', 'initdb', 'pg_ctl'):
        try:
            launcher.require_safe_file(postgres_bin / command, owner_limit=0, maximum=128 * 1024 * 1024)
        except (OSError, launcher.Refused):
            raise SystemExit('fixture postgres staging: missing or unprotected executable') from None


@contextmanager
def hosted_units(launcher, root, app, node, postgres_bin, data, socket, port, env_files, commit):
    units = {role: f'{root.name}-{role}.service' for role in ('core', 'db', 'bridge', 'tls')}
    launcher.bind_units(units)
    unit_dir = Path('/etc/systemd/system')
    bridge_dir = units['bridge'].removesuffix('.service')
    relay_socket = bridge_socket(root)
    account = pwd.getpwnam('nobody')
    prepare_https(root, account)
    prepare_core(root, account, env_files[1], commit)
    created = []

    def wait_for_listener(listener_port, hold=None):
        skip_while_held = f'test ! -e {hold} || exit 0; ' if hold is not None else ''
        return (f"ExecStartPost=/usr/bin/sh -c '{skip_while_held}while ! /usr/bin/ss -Hltn "
                f"sport = :{listener_port} | /usr/bin/grep -Fq 127.0.0.1:{listener_port}; "
                "do /usr/bin/sleep 0.02; done'\n")

    try:
        for role, name in units.items():
            deps = {
                'db': '',
                'core': f'Requires={units["db"]}\nAfter={units["db"]}\nJoinsNamespaceOf={units["db"]}\n',
                'bridge': (f'BindsTo={units["core"]}\nAfter={units["core"]} {units["db"]}\n'
                           f'JoinsNamespaceOf={units["db"]}\n'),
                'tls': (f'BindsTo={units["core"]}\nAfter={units["core"]} {units["db"]}\n'
                        f'JoinsNamespaceOf={units["db"]}\n'),
            }[role]
            start = '/usr/bin/sleep infinity'
            config = ''
            if role == 'db':
                start = f"{postgres_bin / 'postgres'} -D {data} -c listen_addresses= -k {socket} -p {port}"
            elif role == 'core':
                hold = root / 'hold-core'
                start = (f"/usr/bin/sh -c 'while test -e {hold}; do /usr/bin/sleep 0.02; done; "
                         f"exec {node} {app}/server/dist-runtime/index.mjs'")
                config = (f'WorkingDirectory={app}\nTimeoutStartSec=20s\n'
                          + ''.join(f'EnvironmentFile={path}\n' for path in env_files)
                          + wait_for_listener(HTTP_PORT, hold))
            elif role == 'bridge':
                start = f'/usr/bin/socat UNIX-LISTEN:{relay_socket},fork TCP4:127.0.0.1:{HTTPS_PORT}'
                config = (f'RuntimeDirectory={bridge_dir}\nTimeoutStartSec=3s\nTimeoutStopSec=3s\n'
                          f"ExecStartPost=/usr/bin/sh -c 'while ! test -S {relay_socket}; do /usr/bin/sleep 0.02; done'\n")
            elif role == 'tls':
                # The client authenticates the synthetic TLS server using its private CA.
                start = (f'/usr/bin/socat OPENSSL-LISTEN:{HTTPS_PORT},bind=127.0.0.1,pf=ip4,reuseaddr,fork,'
                         f'cert={root}/{HTTPS_HOST}.pem,key={root}/{HTTPS_HOST}.key,verify=0 TCP4:127.0.0.1:{HTTP_PORT}')
                config = 'TimeoutStartSec=3s\nTimeoutStopSec=3s\n' + wait_for_listener(HTTPS_PORT)
            path = unit_dir / name
            with path.open('x') as stream:
                created.append(path)
                stream.write(f'[Unit]\n{deps}[Service]\nType=exec\nUser=nobody\nPrivateNetwork=yes\n'
                             f'KillMode=control-group\n{config}ExecStart={start}\n')
            path.chmod(0o644)
        launcher.systemctl('daemon-reload')
        launcher.systemctl('start', units['db'])
        yield
    finally:
        if created:
            launcher.systemctl('stop', *[path.name for path in created])
            for path in created:
                path.unlink()
            launcher.systemctl('daemon-reload')


def orchestrate(launcher, root, config, commit):
    runtime = root / 'runtime'
    runtime.mkdir(mode=0o700)
    launcher.RUNTIME = runtime
    launcher.WITNESS = runtime / 'restore.json'
    config = {**config, 'tls_user': 'nobody'}
    launcher.systemctl('start', *launcher.RESTARTABLE, seconds=23)
    graph = launcher.capture(config)
    relays = (launcher.TLS, launcher.BRIDGE)
    assert all(launcher.running_socat(unit, graph[unit]) for unit in relays)
    endpoint = launcher.database_endpoint(config, graph[launcher.DB])
    database_pid = graph[launcher.DB]['MainPID']
    namespace = f'/proc/{database_pid}/ns/net'
    assert all(os.path.samefile(namespace, f'/proc/{graph[unit]["MainPID"]}/ns/net')
               for unit in (*relays, launcher.CORE))
    assert not os.path.samefile(namespace, '/proc/self/ns/net')
    https_checks = []
    state = {'mode': 'open', 'revision': '4' * 32, 'targets': []}

    def save(next_state):
        nonlocal state
        if next_state['mode'] == 'open':
            assert https_checks == [('open', b'200'), ('off', b'000'), ('off', b'200')]
        state = next_state

    admission = SimpleNamespace(
        operation_lock=lambda _: nullcontext(),
        read=lambda: state.copy(), save=save,
        inventory=lambda _, **kwargs: [],
    )
    sessions = SimpleNamespace(
        update_read_lock=nullcontext,
        private_directory=lambda path: launcher.require(path == runtime and path.is_dir()),
        replace_private=lambda path, value: path.write_bytes(value),
        private_file=lambda path, size: os.open(path, os.O_RDONLY | os.O_NOFOLLOW),
        sync_directory=lambda path: None,
        encoded=lambda value: json.dumps(value).encode(),
        Journal=lambda **kwargs: object(),
    )
    pilot = SimpleNamespace(load_policy=dict, json_object=json.loads)
    diagnostics, receipts = [], []
    original_native_job = launcher.native_job
    original_run = launcher.run
    require_health = launcher.require_healthy_before_reopen
    health_started = []
    hold = root / 'hold-core'
    health_body = root / 'health.json'
    saw_starting = False
    https = None

    def observe_health_wait(deadline):
        assert state['mode'] == 'off' and launcher.WITNESS.is_file()
        health_started.append(time.monotonic())
        require_health(deadline)

    def run(args, *, seconds=5, request=None):
        nonlocal https, saw_starting
        if args[0] == '/usr/bin/curl':
            https = fixture_https_command(args, root, database_pid)
            # Keep the actual listener absent during the first window. During
            # restoration only, let the same pinned Node entrypoint start after
            # the previous 8-second window, without intercepting curl's result.
            if len(health_started) == 2 and time.monotonic() - health_started[-1] >= 8.25:
                hold.unlink(missing_ok=True)
            health_body.unlink(missing_ok=True)
            result = original_run(https, seconds=seconds, request=request)
            if result != b'200':
                return result
            if health_started:
                elapsed = time.monotonic() - health_started[-1]
                assert 8 < elapsed < launcher.RESTORE_HEALTH_SECONDS
            check = subprocess.run(['/usr/bin/bash', str(BROWSER_FIXTURE), '--fixture-health', '/usr/bin/python3',
                                    str(health_body), commit], check=False, timeout=3)
            if check.returncode == os.EX_TEMPFAIL:
                # The pinned listener can serve HTTP 200 before startup recovery finishes.
                if not saw_starting:
                    print('Fixture Core health: status=starting, pinned identity matched', flush=True)
                    saw_starting = True
                raise launcher.Refused('Fixture Core startup is still in progress')
            assert check.returncode == 0, 'Fixture Core health validation failed'
            if not https_checks:
                wrong_sni = [v.replace(HTTPS_HOST, 'other-owner-fixture.invalid') for v in https]
                refused = subprocess.run(wrong_sni, cwd='/', env=launcher.ENV, stdin=subprocess.DEVNULL,
                                         capture_output=True, timeout=3)
                assert refused.returncode == 60 and refused.stdout == b'000'
            https_checks.append((state['mode'], result))
            return result
        return original_run(args, seconds=seconds, request=request)

    def observe_native_job(cfg, payload, preflight):
        if not preflight:
            assert receipts == [launcher.READY, launcher.READY]
            assert launcher.properties(launcher.CORE)['ActiveState'] == 'inactive'
            for unit in relays:
                relay = launcher.properties(unit, stop_result=True)
                assert (relay['ActiveState'], relay['Result'], relay['ExecMainStatus']) == ('failed', 'exit-code', '143')
                assert relay['InvocationID'] == graph[unit]['InvocationID'] and relay['ExecMainPID'] == graph[unit]['MainPID']
                assert relay['MainPID'] == relay['ControlPID'] == '0'
            assert all(launcher.cgroup_empty('/system.slice/' + unit) for unit in launcher.STOPPABLE)
            assert launcher.database_endpoint(cfg, launcher.properties(launcher.DB)) == endpoint
            assert https_checks == [('open', b'200')] and state['mode'] == 'off' and https is not None
            result = subprocess.run(https, cwd='/', env=launcher.ENV, stdin=subprocess.DEVNULL,
                                    capture_output=True, timeout=3)
            assert result.returncode == 7 and result.stdout == b'000'
            https_checks.append((state['mode'], result.stdout))
            hold.touch(exist_ok=False)
        result = original_native_job(cfg, payload, preflight)
        receipts.append(result)
        return result

    launcher.run = run
    # The real compiled worker must reject this input before any transaction.
    launcher.payload_from_pipe = lambda: b'{"email":"new@example.invalid","new_password":""}\n'
    launcher.read_runtime = lambda: config
    launcher.native_job = observe_native_job
    launcher.report_failure = lambda stage, write: diagnostics.append((stage, write))
    launcher.require_healthy_before_reopen = observe_health_wait
    try:
        launcher.execute(admission, sessions, pilot)
    except launcher.Refused:
        pass
    else:
        raise AssertionError('The synthetic write payload should have been refused.')
    assert receipts == [launcher.READY, launcher.READY]
    assert diagnostics == [('write_dispatch_or_receipt', 'unconfirmed'), ('restore', 'unconfirmed')]
    assert len(health_started) == 1 and time.monotonic() - health_started[0] >= launcher.RESTORE_HEALTH_SECONDS
    assert hold.is_file() and launcher.WITNESS.is_file() and state['mode'] == 'off'
    assert https_checks == [('open', b'200'), ('off', b'000')]
    assert launcher.database_endpoint(config, launcher.properties(launcher.DB)) == endpoint

    # This is the existing restore-only path used by ExecStopPost. It must
    # never call the native write worker again.
    launcher.restore(admission, sessions, pilot)
    assert len(health_started) == 2 and not hold.exists()
    # Started is systemd's UNIT_STARTED message. A failed exec or a reused
    # invocation cannot satisfy the third distinct start.
    journal = subprocess.check_output(
        ['/usr/bin/journalctl', '-b', '--no-pager', '-o', 'json',
         '_PID=1', 'UNIT=' + launcher.NATIVE_JOB, 'MESSAGE_ID=39f53479d3a045ac8e11786248231fbf'], text=True)
    starts = [json.loads(row)['INVOCATION_ID'] for row in journal.splitlines()]
    assert len(starts) == len(set(starts)) == 3
    restored = launcher.capture(config)
    assert launcher.database_endpoint(config, restored[launcher.DB]) == endpoint
    for role in launcher.RESTARTABLE:
        assert restored[role]['InvocationID'] != graph[role]['InvocationID']
    assert all(launcher.running_socat(unit, restored[unit]) for unit in relays)
    assert https_checks == [('open', b'200'), ('off', b'000'), ('off', b'200')]
    assert state['mode'] == 'open' and state['revision'] != '4' * 32
    assert not launcher.WITNESS.exists()


def main():
    args = sys.argv[1:]
    orchestration = args[-1:] == ['--orchestration']
    if orchestration:
        if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
                or 'microsoft' in Path('/proc/sys/kernel/osrelease').read_text().lower()):
            raise SystemExit('Orchestration requires a disposable hosted systemd runner.')
        args = args[:-1]
    app, node, postgres_bin = (Path(arg).resolve(strict=True) for arg in args)
    repo = Path(__file__).resolve().parents[3]
    commit, = (line.split()[1] for line in (repo / 'integrations/paperclip/native-readiness.pin').read_text().splitlines()
               if line.startswith('upstream '))
    loader = SourceFileLoader('recovery_entrypoint_fixture', str(repo / 'integrations/paperclip/recover-owner'))
    launcher = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(launcher)
    assert os.geteuid() == 0
    module = app / 'server/dist/devstack-recover-owner.js'
    try:
        launcher.require_safe_file(module, owner_limit=0, maximum=4 * 1024 * 1024, exact_mode=0o644)
    except launcher.Refused:
        for index, path in enumerate((module, *module.parents)):
            info = path.lstat()
            print(f'fixture path[{index}]: uid={info.st_uid}, gid={info.st_gid}, '
                  f'mode={stat.S_IMODE(info.st_mode):04o}, type={stat.S_IFMT(info.st_mode):o}',
                  file=sys.stderr)
        raise
    account = pwd.getpwnam('nobody')
    safe_env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': '/nonexistent'}
    port = '28214'

    def pg(command, *args):
        return subprocess.run(
            ['/usr/sbin/runuser', '-u', account.pw_name, '--', '/usr/bin/env', '-i',
             *[f'{key}={value}' for key, value in safe_env.items()], str(postgres_bin / command), *map(str, args)],
            cwd='/', stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=25,
        )

    with tempfile.TemporaryDirectory(prefix='pc214-owner-', dir='/run') as temp, ExitStack() as cleanup:
        root = Path(temp)
        root.chmod(0o755)
        if orchestration:
            check_hosted_paths(launcher, root, app, postgres_bin)
        db_root = root / 'pg'
        db_root.mkdir(mode=0o700)
        os.chown(db_root, account.pw_uid, account.pw_gid)
        socket = db_root / 'socket'
        socket.mkdir(mode=0o700)
        os.chown(socket, account.pw_uid, account.pw_gid)
        data = db_root / 'data'
        # Enrollment's socket path components must use the launcher's safe path grammar.
        started = False
        try:
            pg('initdb', '-D', data, '--no-locale', '--encoding=UTF8', '-A', 'trust', '-U', 'pc214_fixture')
            main_env, extra_env = root / 'core.env', root / 'core-extra.env'
            main_env.write_text(f'DATABASE_URL=postgresql:///postgres\nPGHOST={socket}\nPGPORT={port}\nPGUSER=pc214_fixture\n')
            extra_env.write_text('TZ=UTC\n'
                                 f'TSX_TSCONFIG_PATH={root}/unused-tsconfig.json\n'
                                 f'ESBUILD_BINARY_PATH={root}/unused-esbuild\n')
            main_env.chmod(0o640)
            extra_env.chmod(0o600)
            env_files = [main_env, extra_env]
            if orchestration:
                cleanup.enter_context(hosted_units(launcher, root, app, node, postgres_bin, data, socket, port,
                                                   env_files, commit))
            else:
                pg('pg_ctl', '-D', data, '-l', db_root / 'pg.log', '-w', '-t', '10', 'start',
                   '-o', f"-c listen_addresses= -c unix_socket_directories={socket} -c unix_socket_permissions=0700 -p {port}")
                started = True
            seed = root / 'seed.mts'
            seed.write_text('''
import { migratePostgresIfEmpty } from "'''+str(app)+'''/packages/db/src/client.ts";
import postgres from "'''+str(app)+'''/packages/db/node_modules/postgres/src/index.js";
const url = process.env.DATABASE_URL;
const db = postgres(url, { max: 1, connect_timeout: 2 });
try {
  const deadline = Date.now() + 10_000;
  let check;
  while (!check) {
    try {
      [check] = await db`select inet_server_addr() is null and current_setting('listen_addresses') = ''
        and current_user = 'pc214_fixture' as isolated`;
    } catch (error) {
      if (Date.now() >= deadline) throw error;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
  if (!check.isolated) process.exit(1);
  if (process.argv[2] === '--snapshot') {
    const snapshot = await db.begin('read only', async tx => {
      const [row] = await tx`select
        (select to_jsonb(u) from "user" u where id = 'fixture_owner') as owner,
        (select to_jsonb(r) from instance_user_roles r where user_id = 'fixture_owner') as role,
        (select to_jsonb(a) from account a where id = 'fixture_credential') as credential,
        (select to_jsonb(s) from "session" s where id = 'fixture_browser_session') as browser_session`;
      if (Object.values(row).some(value => value === null)) throw new Error('Missing fixture record');
      return row;
    });
    console.log(JSON.stringify(snapshot));
  } else {
    if (!(await migratePostgresIfEmpty(url)).migrated) process.exit(1);
    await db.begin(async tx => {
      await tx`insert into "user"(id,name,email,created_at,updated_at)
        values ('fixture_owner','Fixture owner','old@example.invalid',now(),now())`;
      await tx`insert into instance_user_roles(user_id,role) values ('fixture_owner','instance_admin')`;
      await tx`insert into account(id,account_id,provider_id,user_id,password,created_at,updated_at)
        values ('fixture_credential','fixture_owner','credential','fixture_owner','synthetic-presence-marker',now(),now())`;
      await tx`insert into "session"(id,user_id,token,expires_at,created_at,updated_at)
        values ('fixture_browser_session','fixture_owner','synthetic-session-marker',now()+interval '1 hour',now(),now())`;
    });
  }
} finally { await db.end(); }
''')
            seed.chmod(0o644)
            ctl = ['/usr/bin/systemd-run', '--quiet', '--pipe', '--wait', '--collect', '--no-ask-password',
                   '--uid=nobody', '--property=PrivateNetwork=yes', '--property=RuntimeMaxSec=90s',
                   '--property=EnvironmentFile=' + str(main_env)]
            seed_command = [*ctl, str(node), '--import',
                            str(launcher.recovery_loader({'working_directory': str(app)})), str(seed)]
            subprocess.run(seed_command, stdin=subprocess.DEVNULL, check=True, timeout=95)

            def snapshot():
                return json.loads(subprocess.check_output([*seed_command, '--snapshot'],
                                                         stdin=subprocess.DEVNULL, timeout=95))

            enrollment = root / 'enrollment.json'
            enrollment.write_text('{"owner_user_id":"fixture_owner"}\n')
            enrollment.chmod(0o600)
            launcher.ENROLLMENT = enrollment
            launcher.NATIVE_JOB = root.name + '.service'
            inode = (socket / ('.s.PGSQL.' + port)).stat()
            config = {'working_directory': str(app), 'service_user': account.pw_name,
                      'node': str(node), 'module': str(module), 'pg_socket': str(socket),
                      'pg_port': port, 'socket_id': f'{inode.st_dev}:{inode.st_ino}',
                      'environment_files': [str(main_env), str(extra_env)]}
            before = snapshot()
            if orchestration:
                orchestrate(launcher, root, config, commit)
            else:
                receipt = launcher.native_job(config, b'{"email":"new@example.invalid"}\n', preflight=True)
                assert receipt == launcher.READY
            assert snapshot() == before, 'Owner recovery modified a synthetic record.'
            if orchestration:
                print('Verified HTTPS: 200 before Stop, unavailable through restore deadline, 200 after 8s on restore only')
                print('Two read-only receipts, three PID1 starts, stable DB, restored relays and unchanged records: PASS')
            else:
                print('Protected released owner-recovery entrypoint: ready, synthetic records unchanged')
        finally:
            if started:
                pg('pg_ctl', '-D', data, '-w', '-t', '10', '-m', 'fast', 'stop')


if __name__ == '__main__':
    main()
