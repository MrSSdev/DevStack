"""Run the shipped check-idle command against a new, socket-only fixture."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import tempfile


def main():
    app, node, postgres_bin = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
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

    with tempfile.TemporaryDirectory(prefix='pc214-owner-', dir='/run') as temp:
        root = Path(temp)
        root.chmod(0o755)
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
            pg('pg_ctl', '-D', data, '-l', db_root / 'pg.log', '-w', '-t', '10', 'start',
               '-o', f"-c listen_addresses= -c unix_socket_directories={socket} -c unix_socket_permissions=0700 -p {port}")
            started = True
            main_env, extra_env = root / 'core.env', root / 'core-extra.env'
            main_env.write_text(f'DATABASE_URL=postgresql:///postgres\nPGHOST={socket}\nPGPORT={port}\nPGUSER=pc214_fixture\n')
            extra_env.write_text('TZ=UTC\n'
                                 f'TSX_TSCONFIG_PATH={root}/unused-tsconfig.json\n'
                                 f'ESBUILD_BINARY_PATH={root}/unused-esbuild\n')
            main_env.chmod(0o640)
            extra_env.chmod(0o600)
            seed = root / 'seed.mts'
            seed.write_text('''
import { migratePostgresIfEmpty } from "'''+str(app)+'''/packages/db/src/client.ts";
import postgres from "'''+str(app)+'''/packages/db/node_modules/postgres/src/index.js";
const url = process.env.DATABASE_URL;
if (!(await migratePostgresIfEmpty(url)).migrated) process.exit(1);
const db = postgres(url, { max: 1 });
try {
  const [check] = await db`select inet_server_addr() is null and current_setting('listen_addresses') = '' as isolated`;
  if (!check.isolated) process.exit(1);
  await db.begin(async tx => {
    await tx`insert into "user"(id,name,email,created_at,updated_at)
      values ('fixture_owner','Fixture owner','old@example.invalid',now(),now())`;
    await tx`insert into instance_user_roles(user_id,role) values ('fixture_owner','instance_admin')`;
    await tx`insert into account(id,account_id,provider_id,user_id,password,created_at,updated_at)
      values ('fixture_credential','fixture_owner','credential','fixture_owner','synthetic-presence-marker',now(),now())`;
  });
} finally { await db.end(); }
''')
            seed.chmod(0o644)
            ctl = ['/usr/bin/systemd-run', '--quiet', '--pipe', '--wait', '--collect', '--no-ask-password',
                   '--uid=nobody', '--property=PrivateNetwork=yes', '--property=RuntimeMaxSec=90s',
                   '--property=EnvironmentFile=' + str(main_env)]
            subprocess.run([*ctl, str(node), '--import', str(launcher.recovery_loader({'working_directory': str(app)})),
                            str(seed)], stdin=subprocess.DEVNULL, check=True, timeout=95)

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
            receipt = launcher.native_job(config, b'{"email":"new@example.invalid"}\n', preflight=True)
            assert receipt == launcher.READY
            print('Protected released owner-recovery entrypoint: ready')
        finally:
            if started:
                pg('pg_ctl', '-D', data, '-w', '-t', '10', '-m', 'fast', 'stop')


if __name__ == '__main__':
    main()
