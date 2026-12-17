"""Recovery evidence for one registered project. Caller owns the project registry lock."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile


def ensure(ok, text='Nie potwierdzono tożsamości zasobów projektu.'):
    if not ok:
        raise ValueError(text)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def identity(path):
    info = path.lstat()
    ensure(stat.S_ISDIR(info.st_mode) and path.resolve(strict=True) == path)
    # Device numbers may change on WSL startup. Include birth time to detect inode reuse.
    created = subprocess.check_output(['/usr/bin/stat', '-c', '%w', '--', str(path)],
                                      env={'TZ': 'UTC', 'LC_ALL': 'C'}, text=True, timeout=3).strip()
    ensure(created not in ('', '-'))
    return [os.statvfs(path).f_fsid, info.st_ino, info.st_uid, created]


def revision(project):
    if 'deletion' in project:
        return project['deletion']['revision']
    try:
        folder = identity(Path(project['path']))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        folder = None
    return digest([project, folder])


def mount_id(fd):
    for line in Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines():
        if line.startswith('mnt_id:'):
            return int(line.split()[1])
    raise ValueError('Nie rozpoznano montowania.')


DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC


def walk(fd, mount, *, remove):
    # All operations are descriptor-relative and run as the developer. Never follow
    # a symlink, including at the tree root. A bind mount can have the same st_dev.
    ensure(mount_id(fd) == mount, 'Katalog zawiera inne montowanie.')
    for leaf in os.listdir(fd):
        st = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            sub = os.open(leaf, DIR, dir_fd=fd)
            try:
                ensure(os.path.samestat(st, os.fstat(sub)))
                walk(sub, mount, remove=remove)
            finally:
                os.close(sub)
            if remove:
                os.rmdir(leaf, dir_fd=fd)
        elif remove:
            os.unlink(leaf, dir_fd=fd)
    if remove:
        os.fsync(fd)


def files_worker(slug, key, expected, *, remove):
    user = pwd.getpwuid(os.getuid())
    ensure(user.pw_uid != 0 and user.pw_dir == '/home/' + user.pw_name)
    ensure(re.fullmatch('[a-z][a-z0-9-]{1,39}', slug) and re.fullmatch('[a-f0-9]{32}', key))
    ensure(slug not in {'devstack-source', 'devstack-integration', 'devstack', 'asusdevdoc'})
    base = Path(user.pw_dir) / 'projects'
    ensure(base.resolve(strict=True) == base and expected[2] == user.pw_uid)
    hold = '.devstack-delete-' + key
    parent = os.open(base, DIR)
    try:
        original, parked = os.path.lexists(base / slug), os.path.lexists(base / hold)
        ensure(not (original and parked))
        if not original and not parked:
            ensure(remove)
            return
        leaf = slug if original else hold
        ensure((remove or original) and identity(base / leaf) == expected)
        fd = os.open(leaf, DIR, dir_fd=parent)
        try:
            ensure(os.fstat(fd).st_ino == expected[1] and mount_id(fd) == mount_id(parent))
            if remove and original:
                rename = ctypes.CDLL(None, use_errno=True).renameat2
                ensure(rename(parent, os.fsencode(slug), parent, os.fsencode(hold), 1) == 0)
                os.fsync(parent)
                leaf = hold
            ensure(os.path.samestat(os.stat(leaf, dir_fd=parent, follow_symlinks=False), os.fstat(fd)))
            walk(fd, mount_id(parent), remove=remove)
            if remove:
                ensure(os.path.samestat(os.stat(leaf, dir_fd=parent, follow_symlinks=False), os.fstat(fd)))
                os.rmdir(leaf, dir_fd=parent)
                os.fsync(parent)
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def files(cfg, slug, key, expected, *, remove):
    user = pwd.getpwnam(cfg['dev_user'])
    ensure(user.pw_uid > 0 and user.pw_gid > 0 and user.pw_dir == '/home/' + user.pw_name
           and cfg['projects_dir'] == user.pw_dir + '/projects' and re.fullmatch('[a-f0-9]{32}', key)
           and re.fullmatch('[a-z][a-z0-9-]{1,39}', slug) and expected)
    # As in project_frameworks, let PID 1 apply the developer identity. The
    # hardened daemon cannot reliably change groups in a forked child.
    # A pending worker also excludes a concurrent retry for this registration.
    command = [
        '/usr/bin/systemd-run', '--quiet', '--wait', '--pipe', '--collect',
        '--service-type=exec', '--unit=devstack-removal-' + key,
        '--uid=' + str(user.pw_uid), '--gid=' + str(user.pw_gid),
        '--working-directory=/', '--setenv=PATH=/usr/bin:/bin',
        '--property=NoNewPrivileges=yes', '--property=CapabilityBoundingSet=',
        '--property=ProtectSystem=strict', '--property=PrivateNetwork=yes',
        '--property=PrivateDevices=yes', '--property=PrivateTmp=yes',
        '--property=ProtectKernelTunables=yes', '--property=ProtectKernelModules=yes',
        '--property=ProtectControlGroups=yes', '--property=RestrictSUIDSGID=yes',
        '--property=InaccessiblePaths=-/etc/devstack -/var/lib/devstack -/var/lib/devstack-web -/run/devstack -/mnt/c',
        '--property=PartOf=devstackd.service', '--property=TimeoutStartSec=6s',
        '--property=TimeoutStopSec=3s', '--property=RuntimeMaxSec=75s', '--property=UMask=0077',
    ]
    if remove:
        command.append('--property=ReadWritePaths=' + cfg['projects_dir'])
    command.extend(['/usr/bin/python3', '-ISB', str(Path(__file__).resolve()),
                    'remove' if remove else 'check', slug, key])
    try:
        result = subprocess.run(command, text=True, input=json.dumps(expected), capture_output=True,
                                env={'LANG': 'C', 'PATH': '/usr/bin:/bin'}, cwd='/', timeout=90)
    except subprocess.TimeoutExpired:
        raise ValueError('Przekroczono czas obsługi katalogu. Ponów usuwanie.') from None
    except OSError:
        raise ValueError('Nie można uruchomić sprawdzania katalogu projektu.') from None
    # A clean systemd stop alone does not prove that the worker reached
    # the end of the walk, or even that it checked the directory.
    ensure(result.returncode == 0 and result.stdout == 'complete\n',
           'Nie potwierdzono katalogu, jego praw lub montowań. Sprawdź projekt i ponów.')


def sql(fd, statement, *, account=None):
    """The trusted local client is bound to the exact service selected by Core."""
    with tempfile.TemporaryDirectory(prefix='devstack-sql-') as tmp:
        opts = '--no-defaults'
        login = ['--user=root']
        if account:
            username, password, tcp = account
            ensure(re.fullmatch('[a-z0-9]+', username) and re.fullmatch('[A-Za-z0-9_-]{1,128}', password))
            config = Path(tmp) / 'client.cnf'
            with open(os.open(config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as f:
                f.write(f'[client]\nuser={username}\npassword={password}\n')
            opts, login = '--defaults-file=' + str(config), []
        via = (['--protocol=tcp', '--host=127.0.0.1', '--port=3306'] if account and tcp else
               ['--protocol=socket', f'--socket=/proc/self/fd/{fd}'])
        try:
            r = subprocess.run(['/usr/bin/mariadb', opts, *login, *via, '--skip-reconnect', '--batch',
                                '--skip-column-names', '--connect-timeout=3'], input=statement,
                               pass_fds=(fd,), env={'PATH': '/usr/bin:/bin', 'LANG': 'C'},
                               text=True, capture_output=True, timeout=12, check=True)
        except (OSError, subprocess.SubprocessError):
            raise ValueError('Nie potwierdzono operacji MariaDB. Sprawdź usługę i aktywne połączenia.') from None
        return r.stdout.strip()


def schema_stamp(fd, name):
    ensure(re.fullmatch('[a-z0-9]+', name))
    root = Path(sql(fd, 'SELECT @@datadir;'))
    ensure(root.is_absolute() and root.resolve(strict=True) == root)
    count = sql(fd, f"SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='{name}';")
    if count == '0':
        ensure(not os.path.lexists(root / name))
        return None
    ensure(count == '1')
    return identity(root / name)


def account_stamp(fd, user, host):
    ensure(re.fullmatch('[a-z0-9]+', user) and host in ('localhost', '127.0.0.1'))
    # Return a change detector only. Never transfer login data to the journal.
    stamp = sql(fd, f"""SELECT SHA2(CONCAT_WS(':',User,Host,JSON_VALUE(Priv,'$.plugin'),
        JSON_VALUE(Priv,'$.authentication_string')),256)
        FROM mysql.global_priv WHERE User='{user}' AND Host='{host}';""")
    ensure(not stamp or re.fullmatch('[0-9a-f]{64}', stamp))
    return stamp or None


def check_scope(fd, name, user, host):
    ensure(re.fullmatch('[a-z0-9]+', name) and re.fullmatch('[a-z0-9]+', user)
           and host in ('localhost', '127.0.0.1'))
    match = f"User='{user}' AND Host='{host}'"
    result = sql(fd, f"""
        SELECT (SELECT COUNT(*) FROM information_schema.USER_PRIVILEGES
                 WHERE GRANTEE=CONCAT(QUOTE('{user}'),'@',QUOTE('{host}')) AND PRIVILEGE_TYPE <> 'USAGE') +
               (SELECT COUNT(*) FROM mysql.db WHERE {match} AND (Db <> '{name}' OR Grant_priv='Y')) +
               (SELECT COUNT(*) FROM mysql.tables_priv WHERE {match} AND Db <> '{name}') +
               (SELECT COUNT(*) FROM mysql.columns_priv WHERE {match} AND Db <> '{name}') +
               (SELECT COUNT(*) FROM mysql.procs_priv WHERE {match} AND Db <> '{name}') +
               (SELECT COUNT(*) FROM mysql.roles_mapping WHERE {match}) +
               (SELECT COUNT(*) FROM mysql.proxies_priv WHERE {match});
    """)
    ensure(result == '0', 'Konto MariaDB wykracza poza schemat projektu.')


def account_proof(fd, name, user, host, password):
    stamp = account_stamp(fd, user, host)
    ensure(stamp and re.fullmatch('[a-z0-9]+', name))
    check_scope(fd, name, user, host)
    result = sql(fd, f"USE `{name}`; SELECT CURRENT_USER(),DATABASE(),@@datadir;",
                 account=(user, password, host == '127.0.0.1'))
    ensure(result == f"{user}@{host}\t{name}\t" + sql(fd, 'SELECT @@datadir;'))
    return [user, host, stamp]


def lock_account(fd, name, entry):
    user, host, expected = entry
    ensure(account_stamp(fd, user, host) == expected and expected)
    check_scope(fd, name, user, host)
    sql(fd, f"ALTER USER '{user}'@'{host}' ACCOUNT LOCK;")
    ensure(account_stamp(fd, user, host) == expected)
    ensure(sql(fd, f"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER='{user}';") == '0',
           'Zamknij połączenia klienta SQL i ponów usuwanie.')


def drop_account(fd, name, entry):
    user, host, expected = entry
    actual = account_stamp(fd, user, host)
    if actual:
        ensure(actual == expected)
        lock_account(fd, name, entry)
        sql(fd, f"DROP USER '{user}'@'{host}';")
        ensure(account_stamp(fd, user, host) is None)


def datadir_identity(fd):
    return identity(Path(sql(fd, 'SELECT @@datadir;')))


def erase_sql(fd, name, proof, checkpoint):
    # After DROP there may be no schema left to identify the server. An
    # empty replacement instance must never count as completed cleanup.
    ensure(proof.get('datadir') == datadir_identity(fd), 'Katalog danych MariaDB zmienił się.')
    if proof['phase'] == 'lock':
        ensure(proof['schema'] and schema_stamp(fd, name) == proof['schema'])
        for account in proof['accounts']:
            lock_account(fd, name, account)
        proof['phase'] = 'database'
        checkpoint()
    if proof['phase'] == 'database':
        current = schema_stamp(fd, name)
        for account in proof['accounts']:
            lock_account(fd, name, account)
        if current:
            ensure(current == proof['schema'])
            sql(fd, f"DROP DATABASE `{name}`;")
        ensure(schema_stamp(fd, name) is None)
        proof['phase'] = 'accounts'
        checkpoint()
    if proof['phase'] == 'accounts':
        ensure(schema_stamp(fd, name) is None)
        for entry in proof['accounts']:
            drop_account(fd, name, entry)
        proof['phase'] = 'removed'
        checkpoint()
    ensure(proof['phase'] == 'removed' and schema_stamp(fd, name) is None)
    for entry in proof['accounts']:
        ensure(account_stamp(fd, *entry[:2]) is None)


def owner_record(base, key, name):
    from project_isolation_preflight import read_control_json

    ensure(re.fullmatch('[a-f0-9]{32}', key))
    path = base / ('db-owner-' + key + '.json')
    if not os.path.lexists(path):
        return path, None
    record = read_control_json(path, confidential=True)
    ensure(record.get('project_id') == key and record.get('name') == name and name.startswith('iso')
           and record.get('user') == 'own' + name[3:] and record.get('phase') in ('ready', 'preparing', 'locked')
           and re.fullmatch('[a-f0-9]{64}', record.get('stamp', '')))
    return path, record


def database_proof(fd, base, project, secret):
    name, user = project['db_name'], project['db_user']
    isolated = 'isolated_database_owner' in project
    host = 'localhost' if isolated else '127.0.0.1'
    schema = schema_stamp(fd, name)
    ensure(schema)
    accounts = [account_proof(fd, name, user, host, secret['password'])]
    if isolated:
        _, owner = owner_record(base, project['project_id'], name)
        stamp = account_stamp(fd, 'own' + name[3:], '127.0.0.1')
        ensure(owner and owner['phase'] in ('ready', 'locked') and owner['stamp'] == stamp
               or not owner and not stamp, 'Najpierw rozlicz konto właściciela MariaDB.')
        if owner:
            check_scope(fd, name, owner['user'], '127.0.0.1')
            accounts.append([owner['user'], '127.0.0.1', owner['stamp']])
    return dict(datadir=datadir_identity(fd), schema=schema, accounts=accounts,
                phase='lock', credential=digest(secret))


def resource_stamp(path):
    if not os.path.lexists(path):
        return None
    if path.is_symlink():
        return digest(['link', str(path.readlink())])
    ensure(path.is_file())
    return digest(['file', hashlib.sha256(path.read_bytes()).hexdigest()])


def remove_checked(path, stamp):
    current = resource_stamp(path)
    if current is not None:
        ensure(stamp and current == stamp, 'Pliki hostingu zmieniły się podczas usuwania.')
        path.unlink()
        fd = os.open(path.parent, DIR)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def check_detached(key):
    from paperclip_admin import pilot_policy
    from paperclip_project_cap import records

    policy = pilot_policy()
    ensure(not policy or key not in policy['projects'].values(),
           'Najpierw usuń powiązanie z Paperclip w szczegółach projektu. Zdalny projekt pozostanie zachowany.')
    current, pending = records(key)
    ensure(not pending and current['profile'] == 'none', 'Najpierw potwierdź cofnięcie dostępu Paperclip.')


def retire_bindings(key):
    from github_connection import ROOT, forget
    from paperclip_project_cap import state_path
    from project_executor_sessions import sync_directory

    check_detached(key)
    if ROOT.exists():
        for suffix in ('.participant', '.decision', '.policy'):
            forget(key + suffix)
    for suffix in ('.restart', '.json'):
        path = state_path(key, suffix)
        if path.exists():
            path.unlink()
            sync_directory(path.parent)


def retire_pilot(key):
    """Only retire the exact locked project identity after stopping both services."""
    import grp
    from project_pilot import journal
    from project_runtime_identity import read_record, verify_account, exists, sync_directory

    base = journal(key)
    if not os.path.lexists(base):
        return
    ensure(base.resolve(strict=True) == base and base.stat().st_uid == 0 and not base.stat().st_mode & 0o077)
    ensure({p.name for p in base.iterdir()} <= {'identity-p.json', 'lifecycle.lock'})
    identity_file = base / 'identity-p.json'
    if os.path.lexists(identity_file):
        record = read_record(base, 'p')
        user = record['account']
        ensure(record['state'] == 'ready' and record['project_id'] == key)
        if exists(pwd.getpwnam, user):
            verify_account(record, password_lock=True)
            result = subprocess.run(['/usr/sbin/userdel', '--', user], timeout=10,
                                    capture_output=True, env={'PATH': '/usr/sbin:/usr/bin', 'LANG': 'C'})
            ensure(result.returncode == 0)
        ensure(not exists(pwd.getpwnam, user) and not exists(grp.getgrnam, user))
        identity_file.unlink()
    (base / 'lifecycle.lock').unlink(missing_ok=True)
    base.rmdir()
    sync_directory(base.parent)


def account_verifier(user, host, password):
    # Encode the MariaDB mysql_native_password verifier locally. No cleartext
    # password in statements (including the server's general query log).
    first = hashlib.sha1(password.encode()).digest()
    verifier = '*' + hashlib.sha1(first).hexdigest().upper()
    stamp = hashlib.sha256(f'{user}:{host}:mysql_native_password:{verifier}'.encode()).hexdigest()
    return verifier, stamp


def owner_access(core, fd, project, action):
    """The owner can opt into loopback TCP. Never put this login into the workspace."""
    import secrets

    base = core.STATE_FILE.parent
    key, name = project['project_id'], project['db_name']
    ensure(re.fullmatch('iso[a-z0-9]+', name) and schema_stamp(fd, name))
    user, host = 'own' + name[3:], '127.0.0.1'
    path, saved = owner_record(base, key, name)
    stamp = account_stamp(fd, user, host)
    if saved and saved['phase'] == 'preparing':
        # The protected receipt predates SQL. A lost DDL reply can leave either
        # credential installed. Accept only the recorded old or intended stamp.
        ensure(stamp in (saved['previous'], saved['stamp']))
    else:
        ensure(stamp == (saved['stamp'] if saved else None))
    ensure(action in ('enable', 'disable'))
    if stamp:
        lock_account(fd, name, [user, host, stamp])
    if action == 'disable':
        if stamp:
            # Preserve the DEFINER of existing views, routines and triggers.
            core.write_json_atomic(path, dict(project_id=key, name=name, user=user, stamp=stamp, phase='locked'))
        elif saved:
            path.unlink()
            core.sync_parent(path)
        return
    ensure(sql(fd, 'SELECT @@bind_address, @@port, @@skip_networking;') == '127.0.0.1\t3306\t0',
           'Dostęp właściciela wymaga lokalnej usługi TCP na 127.0.0.1:3306.')
    login = f"'{user}'@'{host}'"
    password = secrets.token_urlsafe(36)
    verifier, planned = account_verifier(user, host, password)
    receipt = dict(project_id=key, name=name, user=user, stamp=planned)
    core.write_json_atomic(path, dict(receipt, previous=stamp, phase='preparing'))
    operation = 'ALTER' if stamp else 'CREATE'
    sql(fd, f"{operation} USER {login} IDENTIFIED VIA mysql_native_password USING '{verifier}' ACCOUNT LOCK;")
    ensure(account_stamp(fd, user, host) == planned)
    check_scope(fd, name, user, host)
    sql(fd, f"GRANT ALL PRIVILEGES ON `{name}`.* TO {login};")
    core.write_json_atomic(path, dict(receipt, phase='ready'))
    sql(fd, f"ALTER USER {login} ACCOUNT UNLOCK;")
    ensure(account_proof(fd, name, user, host, password)[2] == planned)
    return user, password


def owner_main(slug, action):
    ensure(os.getuid() == 0 and sys.flags.isolated and Path(__file__) == Path('/opt/devstack/daemon/project_removal.py'))
    ensure(action == 'disable' or sys.stdout.isatty(), 'Hasło można wyświetlić wyłącznie w lokalnym terminalu.')
    sys.path.insert(0, '/opt/devstack/daemon')
    import devstackd as core
    from project_isolation_preflight import read_control_json
    from project_pilot import registry_lock

    with registry_lock():
        ensure(os.environ.get('SUDO_USER') == core.config()['dev_user'])
        project = read_control_json(core.STATE_FILE)[core.check_slug(slug)]
        ensure('deletion' not in project and 'isolated_database_owner' in project)
        core._registered_isolated_database(slug, project_id=project['project_id'])
        with core._isolated_mariadb_pin() as (fd, _):
            result = owner_access(core, fd, project, action)
        if result:
            print('127.0.0.1:3306', project['db_name'], result[0])
            print('Hasło właściciela (wyświetlane raz, nie zapisuj go w projekcie):', result[1])
        else:
            print('Dostęp właściciela przez dodatkowe konto TCP wyłączony.')


if __name__ == '__main__':
    try:
        ensure(len(sys.argv) == 4)
        if sys.argv[1] == 'owner':
            owner_main(*sys.argv[2:])
        else:
            ensure(sys.argv[1] in ('check', 'remove'))
            files_worker(sys.argv[2], sys.argv[3], json.load(sys.stdin), remove=sys.argv[1] == 'remove')
            print('complete', flush=True)
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error) if isinstance(error, ValueError) else 'Nie potwierdzono operacji.', file=sys.stderr)
        sys.exit(1)
