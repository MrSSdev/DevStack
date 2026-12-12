"""Run the shipped owner recovery entrypoint against a socket-only fixture."""
from contextlib import ExitStack, contextmanager, nullcontext
import json
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace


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
def hosted_units(launcher, root, app, postgres_bin, data, socket, port, env_files):
    units = {role: f'{root.name}-{role}.service' for role in ('core', 'db', 'bridge', 'tls')}
    launcher.bind_units(units)
    unit_dir = Path('/etc/systemd/system')
    created = []
    try:
        for role, name in units.items():
            deps = {
                'db': '',
                'core': f'Requires={units["db"]}\nAfter={units["db"]}\n',
                'bridge': f'BindsTo={units["core"]}\nAfter={units["core"]}\n',
                'tls': f'BindsTo={units["core"]}\nAfter={units["core"]}\n',
            }[role]
            start = '/usr/bin/sleep infinity'
            config = ''
            if role == 'db':
                start = f"{postgres_bin / 'postgres'} -D {data} -c listen_addresses= -k {socket} -p {port}"
            elif role == 'core':
                config = f'WorkingDirectory={app}\n' + ''.join(f'EnvironmentFile={path}\n' for path in env_files)
            elif role == 'tls':
                runtime_name = name.removesuffix('.service')
                relay = f'/run/{runtime_name}/relay.sock'
                start = f'/usr/bin/socat UNIX-LISTEN:{relay} OPEN:/dev/null'
                config = (f'RuntimeDirectory={runtime_name}\nTimeoutStartSec=3s\nTimeoutStopSec=3s\n'
                          f"ExecStartPost=/usr/bin/sh -c 'while ! test -S {relay}; do /usr/bin/sleep 0.02; done'\n")
            path = unit_dir / name
            with path.open('x') as stream:
                created.append(path)
                stream.write(f'[Unit]\n{deps}[Service]\nType=exec\nUser=nobody\nPrivateNetwork=yes\n'
                             f'KillMode=control-group\n{config}ExecStart={start}\n')
            path.chmod(0o644)
        launcher.systemctl('daemon-reload')
        launcher.systemctl('start', units['core'], units['bridge'], units['tls'])
        yield
    finally:
        if created:
            launcher.systemctl('stop', *[path.name for path in created])
            for path in created:
                path.unlink()
            launcher.systemctl('daemon-reload')


def orchestrate(launcher, root, config):
    runtime = root / 'runtime'
    runtime.mkdir(mode=0o700)
    launcher.RUNTIME = runtime
    launcher.WITNESS = runtime / 'restore.json'
    config = {**config, 'tls_user': 'nobody'}
    graph = launcher.capture(config)
    assert launcher.running_socat(graph[launcher.TLS])
    endpoint = launcher.database_endpoint(config, graph[launcher.DB])
    admission = SimpleNamespace(
        operation_lock=lambda _: nullcontext(),
        read=lambda: {'mode': 'off', 'revision': '4' * 32, 'targets': []},
        inventory=lambda _: [],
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

    def observe_native_job(cfg, payload, preflight):
        if not preflight:
            assert receipts == [launcher.READY, launcher.READY]
            assert all(launcher.properties(unit)['ActiveState'] == 'inactive' for unit in (launcher.CORE, launcher.BRIDGE))
            tls = launcher.properties(launcher.TLS, stop_result=True)
            assert (tls['ActiveState'], tls['Result'], tls['ExecMainStatus']) == ('failed', 'exit-code', '143')
            assert all(launcher.cgroup_empty('/system.slice/' + unit) for unit in launcher.STOPPABLE)
            assert launcher.database_endpoint(cfg, launcher.properties(launcher.DB)) == endpoint
        result = original_native_job(cfg, payload, preflight)
        receipts.append(result)
        return result

    # Observe the synthetic Unix relay; browser HTTPS is tested separately.
    relay = Path('/run') / launcher.TLS.removesuffix('.service') / 'relay.sock'
    launcher.healthy = lambda: launcher.require(relay.is_socket())
    # The real compiled worker must reject this input before any transaction.
    launcher.payload_from_pipe = lambda: b'{"email":"new@example.invalid","new_password":""}\n'
    launcher.read_runtime = lambda: config
    launcher.native_job = observe_native_job
    launcher.report_failure = lambda stage, write: diagnostics.append((stage, write))
    try:
        launcher.execute(admission, sessions, pilot)
    except launcher.Refused:
        pass
    else:
        raise AssertionError('The synthetic write payload should have been refused.')
    assert receipts == [launcher.READY, launcher.READY]
    assert diagnostics == [('write_dispatch_or_receipt', 'unconfirmed')]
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
    assert launcher.running_socat(restored[launcher.TLS])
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
                cleanup.enter_context(hosted_units(launcher, root, app, postgres_bin, data, socket, port, env_files))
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
                orchestrate(launcher, root, config)
            else:
                receipt = launcher.native_job(config, b'{"email":"new@example.invalid"}\n', preflight=True)
                assert receipt == launcher.READY
            assert snapshot() == before, 'Owner recovery modified a synthetic record.'
            if orchestration:
                print('Two read-only receipts, three PID1 starts, stable DB, restore, and unchanged fixture: PASS')
            else:
                print('Protected released owner-recovery entrypoint: ready, synthetic records unchanged')
        finally:
            if started:
                pg('pg_ctl', '-D', data, '-w', '-t', '10', '-m', 'fast', 'stop')


if __name__ == '__main__':
    main()
