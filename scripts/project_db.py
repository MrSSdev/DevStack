"""Owner CLI for backup, rehearsal and recovery of a DevStack-managed MariaDB."""
import argparse
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field
import getpass
import gzip
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import warnings

ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C', 'HOME': '/nonexistent'}
TABLE = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
HEADER = b'-- DevStack MariaDB 1 '
# mariadb-dump emits plain routine headers and versioned comments for views,
# triggers and events. Leave data rows and SQL literals in the staging copy alone.
DEFINER = re.compile(rb'^(CREATE |(?:/\*![0-9]+ CREATE\*/ )?/\*![0-9]+ )'
                     rb'DEFINER=`(?:ds|isu|own)[a-z0-9]+`@`(?:localhost|127\.0\.0\.1)`')
CLIENT = ['/usr/bin/mariadb', '--batch', '--skip-column-names', '--skip-reconnect',
          '--skip-auto-rehash', '--sandbox', '--binary-mode', '--local-infile=0', '--connect-timeout=5']
RESTORE_NOTICE = ('Stop application traffic, queue workers, schedulers and all other writers before restoring. '
                  'Keep them stopped until verification completes. The CLI cannot prevent new SQL connections.')


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


@dataclass(frozen=True)
class Account:
    user: str
    password: str = field(repr=False)
    host: str = 'localhost'

    def __post_init__(self):
        require(re.fullmatch('[a-z0-9]{1,32}', self.user) and self.host in ('localhost', '127.0.0.1')
                and re.fullmatch('[A-Za-z0-9_-]{1,128}', self.password), 'Invalid database credentials.')


@dataclass(frozen=True)
class Target:
    slug: str
    project: str
    schema: str
    account: Account
    reservation: str | None

    def header(self):
        return HEADER + json.dumps([self.slug, self.project, self.schema, self.account.user,
                                    self.account.host, self.reservation]).encode() + b'\n'


def target(core, control, owner, slug):
    slug = core.check_slug(slug)
    registry = control.read_control_json(core.STATE_FILE)
    spec = control.project_spec(control.read_control_json(core.CFG_FILE), registry, slug)
    item = registry[slug]
    require(spec['developer'] == owner.pw_name and spec['identity'] == 'registered'
            and item.get('database') is True and item.get('engine_status', 'ready') == 'ready'
            and 'isolation_publish_pending' not in item
            and 'deletion' not in item
            and not os.path.lexists(core._held_database_path(slug)),
            'A confirmed, ready MariaDB project owned by this developer is required.')
    project = item['project_id']
    secret = control.read_control_json(core.SECRET_FILE, confidential=True).get(slug)
    if 'isolated_database_owner' in item:
        proof = core._registered_isolated_database(slug, project_id=project)
        require(secret == {**proof, 'password': secret['password']}, 'Database reservation changed.')
        return Target(slug, project, proof['name'], Account(proof['user'], secret['password']),
                      proof['reservation_id'])
    name, user = core.db_identifiers(slug)
    require('isolation_id' not in item and (item['db_name'], item['db_user']) == (name, user)
            and isinstance(secret, dict) and set(secret) == {'password'},
            'Database identity does not match the ordinary registration.')
    return Target(slug, project, name, Account(user, secret['password'], '127.0.0.1'), None)


def no_executions(sessions, project):
    journal = sessions.Journal(recover=False)
    sessions.require_tracked_resources(journal, project_id=project)
    for sid, row in journal.records.items():
        if row['request']['project_id'] == project:
            require(row['state'] in sessions.TERMINAL and
                    sessions.paperclip_run(sessions.DurableSession(journal.base, sid, row)) is None,
                    'End project sessions and withdraw project access before restoring.')


class Server:
    """Every administrative command uses the same pinned system MariaDB socket."""

    def __init__(self, fd, core, read):
        self.fd = fd
        self.core = core
        self.read = read
        # All verify/restore invocations already own the same registry lock.
        self.receipt = core.STATE_FILE.with_name('db-rehearsal.json')

    def execute(self, sql=None, *, account=None, schema=None, source=None, dump=None):
        with ExitStack() as stack:
            options = ['--no-defaults', '--user=root']
            fds = [self.fd]
            if account is not None:
                # The client reads an unnamed, private descriptor. Nothing sensitive in argv or stderr.
                conf = stack.enter_context(tempfile.TemporaryFile())
                conf.write(f'[client]\nuser={account.user}\npassword={account.password}\n'.encode())
                conf.seek(0)
                options = [f'--defaults-file=/proc/self/fd/{conf.fileno()}']
                fds.append(conf.fileno())
            if account is None or account.host == 'localhost':
                options += ['--protocol=socket', f'--socket=/proc/self/fd/{self.fd}']
            else:
                options += ['--protocol=tcp', '--host=127.0.0.1', '--port=3306']
            if dump is not None:
                # --routines requires metadata access unavailable to application users.
                cmd = ['/usr/bin/mariadb-dump', *options, '--single-transaction', '--quick',
                       '--no-tablespaces', '--skip-add-locks', '--skip-lock-tables', '--skip-disable-keys',
                       '--routines', '--events', '--triggers', '--hex-blob', schema]
            else:
                cmd = [CLIENT[0], *options, *CLIENT[1:]]
                if schema:
                    cmd += ['--database=' + schema]
            if source is not None:
                require(account is not None, 'SQL imports require a scoped account.')
                source.seek(0)
            result = subprocess.run(cmd, input=sql.encode() if sql is not None else None,
                                    stdin=source, stdout=dump if dump is not None else
                                    subprocess.DEVNULL if source else subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, env=ENV, pass_fds=fds, timeout=1800)
            require(result.returncode == 0, 'MariaDB command failed. Check service, permissions and SQL compatibility.')
            return (result.stdout or b'').decode().strip()

    def validate(self, schema, account):
        self.core.removal.check_scope(self.fd, schema, account.user, account.host)
        identity = self.execute('SELECT CURRENT_USER(),DATABASE(),@@datadir;', account=account, schema=schema)
        require(identity == f'{account.user}@{account.host}\t{schema}\t' + self.execute('SELECT @@datadir;'),
                'Unexpected MariaDB identity.')
        # Also require positive evidence of access to the expected schema.
        who = f"CONCAT(CHAR(39),'{account.user}',CHAR(39),'@',CHAR(39),'{account.host}',CHAR(39))"
        result = self.execute(f"""
            SELECT COUNT(*) FROM information_schema.SCHEMA_PRIVILEGES
              WHERE GRANTEE={who} AND TABLE_SCHEMA='{schema}' AND PRIVILEGE_TYPE='SELECT';""")
        require(result == '1', 'Unexpected account privileges or schema ownership.')

    def marked_schema(self, name, tag):
        value = self.core.removal.sql(self.fd, f"""SELECT HEX(SCHEMA_COMMENT)
            FROM information_schema.SCHEMATA WHERE SCHEMA_NAME='{name}';""")
        return value == tag.encode().hex().upper()

    def cleanup_rehearsal(self):
        removal = self.core.removal
        record = self.read(self.receipt, confidential=True, missing_ok=True)
        if not record:
            require(not os.path.lexists(self.receipt), 'Invalid rehearsal receipt.')
            return
        require(set(record) == {'id', 'tag', 'stamp', 'sql'} and re.fullmatch('[a-f0-9]{24}', record['id'])
                and re.fullmatch('[a-f0-9]{32}', record['tag']) and re.fullmatch('[a-f0-9]{64}', record['stamp']),
                'Invalid rehearsal identity.')
        name, user = 'devstackverify' + record['id'], 'vfy' + record['id']
        proof = record['sql']
        account = [user, 'localhost', record['stamp']]
        require(proof['datadir'] == removal.datadir_identity(self.fd) and proof['accounts'] in ([], [account]),
                'Rehearsal server or account changed.')

        def checkpoint():
            self.core.write_json_atomic(self.receipt, record)

        schema = removal.schema_stamp(self.fd, name)
        actual = removal.account_stamp(self.fd, user, 'localhost')
        if proof['phase'] == 'preparing':
            # A disconnected CREATE may have committed before we obtained an
            # inode. Only its independently generated DDL comment can bind it.
            if proof['schema'] is None:
                require(not schema or self.marked_schema(name, record['tag']), 'Unconfirmed rehearsal schema.')
                proof['schema'] = schema
            require(proof['schema'] == schema, 'Rehearsal schema changed.')
            require(actual is None or schema and actual == record['stamp'], 'Unconfirmed rehearsal account.')
            proof.update(accounts=[account] if actual else [], phase='database')
            checkpoint()
        require((schema is None or schema == proof['schema'])
                and (actual is None or proof['accounts'] == [[user, 'localhost', actual]]),
                'Rehearsal resources changed.')
        # The same scoped account lock, directory identity checks and durable
        # DROP phases used for project removal cover interrupted cleanup too.
        removal.erase_sql(self.fd, name, proof, checkpoint)
        require(removal.account_stamp(self.fd, user, 'localhost') is None, 'Rehearsal account remains.')
        self.receipt.unlink()
        self.core.sync_parent(self.receipt)

    def finish_rehearsal(self):
        for attempt in range(2):
            try:
                self.cleanup_rehearsal()
                return
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                # Re-read the on-disk checkpoint after a lost DROP reply.
                if attempt:
                    raise Refused('Temporary cleanup unconfirmed. Restore MariaDB availability, '
                                  'then retry verify with a trusted backup. Keep db-rehearsal.json.') from None

    @contextmanager
    def rehearsal(self):
        self.finish_rehearsal()
        removal = self.core.removal
        suffix, tag = secrets.token_hex(12), secrets.token_hex(16)
        name = 'devstackverify' + suffix
        account = Account('vfy' + suffix, secrets.token_urlsafe(36))
        require(removal.schema_stamp(self.fd, name) is None
                and removal.account_stamp(self.fd, account.user, 'localhost') is None,
                'Rehearsal identifiers already exist.')
        # Like the owner account, record only a change detector before DDL.
        verifier, stamp = removal.account_verifier(account.user, account.host, account.password)
        record = dict(id=suffix, tag=tag, stamp=stamp,
                      sql=dict(phase='preparing', schema=None, accounts=[], datadir=removal.datadir_identity(self.fd)))
        self.core.write_json_atomic(self.receipt, record)
        try:
            self.execute(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci COMMENT '{tag}';")
            record['sql']['schema'] = removal.schema_stamp(self.fd, name)
            require(record['sql']['schema'] and self.marked_schema(name, tag), 'Unconfirmed rehearsal schema.')
            self.core.write_json_atomic(self.receipt, record)
            self.execute(f"CREATE USER '{account.user}'@'localhost' IDENTIFIED VIA mysql_native_password USING '{verifier}';")
            require(removal.account_stamp(self.fd, account.user, 'localhost') == stamp, 'Unconfirmed rehearsal account.')
            self.execute(f"GRANT ALL PRIVILEGES ON `{name}`.* TO '{account.user}'@'localhost';")
            if self.execute('SELECT @@event_scheduler;') == 'ON':
                self.execute(f"REVOKE EVENT ON `{name}`.* FROM '{account.user}'@'localhost';")
            self.validate(name, account)
            yield name, account
        finally:
            self.finish_rehearsal()

    def inventory(self, schema):
        # Hex-encoded metadata avoids ambiguity from separators inside SQL identifiers.
        rows = self.execute(f"""
            SELECT TABLE_TYPE, HEX(TABLE_NAME) FROM information_schema.TABLES WHERE TABLE_SCHEMA='{schema}'
            UNION ALL SELECT ROUTINE_TYPE, HEX(ROUTINE_NAME) FROM information_schema.ROUTINES
                 WHERE ROUTINE_SCHEMA='{schema}'
            UNION ALL SELECT 'TRIGGER', HEX(TRIGGER_NAME) FROM information_schema.TRIGGERS
                 WHERE TRIGGER_SCHEMA='{schema}'
            UNION ALL SELECT 'EVENT', HEX(EVENT_NAME) FROM information_schema.EVENTS
                 WHERE EVENT_SCHEMA='{schema}';""")
        objects = []
        for row in rows.splitlines():
            kind, value = row.split('\t')
            name = bytes.fromhex(value).decode()
            require(kind in ('BASE TABLE', 'VIEW', 'FUNCTION', 'PROCEDURE', 'TRIGGER', 'EVENT', 'SEQUENCE')
                    and re.fullmatch(r'[A-Za-z0-9_$-]{1,64}', name),
                    'Unsupported SQL identifier or object type. Review the dump offline.')
            objects.append((kind.removeprefix('BASE '), name))
        return sorted(objects)

    def verify_data(self, schema, account, expected=None):
        objects = self.inventory(schema)
        fingerprints = {}
        for kind, name in objects:
            if kind == 'TABLE':
                result = self.execute(f'SELECT COUNT(*) FROM `{name}`; CHECKSUM TABLE `{name}` EXTENDED;',
                                      schema=schema, account=account)
                count, checksum = result.splitlines()
                fingerprints[name] = (int(count), int(checksum.split('\t')[1]))
        if expected:
            require(expected in fingerprints and fingerprints[expected][0] > 0, 'Expected nonempty table was not restored.')
        return objects, fingerprints

    def check_schema(self, schema, account):
        result = self.execute(f"""
            SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE
            WHERE REFERENCED_TABLE_SCHEMA IS NOT NULL AND TABLE_SCHEMA <> REFERENCED_TABLE_SCHEMA
              AND (TABLE_SCHEMA='{schema}' OR REFERENCED_TABLE_SCHEMA='{schema}');
            SELECT COUNT(*) FROM information_schema.EVENTS
            WHERE EVENT_SCHEMA='{schema}' AND @@event_scheduler='ON';
            SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE DB='{schema}';
            SELECT COUNT(*) FROM (
                SELECT DEFINER FROM information_schema.EVENTS WHERE EVENT_SCHEMA='{schema}'
                UNION SELECT DEFINER FROM information_schema.VIEWS WHERE TABLE_SCHEMA='{schema}'
                UNION SELECT DEFINER FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='{schema}'
                UNION SELECT DEFINER FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA='{schema}'
            ) AS principals WHERE DEFINER <> '{account.user}@{account.host}';""")
        require(result == '0\n0\n0\n0',
                'Check active clients, cross-schema keys, scheduled events and object definers (use --owner if needed).')

    def replace(self, schema, account, source, expected, existing):
        # Keep the database and grants in place even across interrupted imports.
        drops = [f'DROP {kind} `{name}`;' for kind, name in existing if kind != 'TRIGGER']
        self.execute('SET FOREIGN_KEY_CHECKS=0;\n' + '\n'.join(drops), account=account, schema=schema)
        self.execute(account=account, schema=schema, source=source)
        require(self.verify_data(schema, account) == expected, 'Restored objects, row counts or checksums differ.')


@contextmanager
def private_file(path, uid):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o077
                and info.st_uid == uid, 'Use the original owner-only backup and checksum, without links.')
        yield file


def checked_copy(path, owner, stream, *, trusted=None):
    """Pin one copy before verification. A sidecar alone does not establish trust."""
    stream.seek(0)
    stream.truncate()
    with private_file(str(path) + '.sha256', owner.pw_uid) as checksum:
        expected = checksum.read(128).strip().decode('ascii')
        require(re.fullmatch('[a-f0-9]{64}', expected) and (trusted is None or expected == trusted),
                'Unexpected backup checksum. Confirm the trusted SHA-256 from the original backup.')
    with tempfile.TemporaryFile() as raw:
        with private_file(path, owner.pw_uid) as original:
            shutil.copyfileobj(original, raw)
        raw.seek(0)
        require(hashlib.file_digest(raw, 'sha256').hexdigest() == expected, 'Backup checksum mismatch.')
        raw.seek(0)
        with gzip.GzipFile(fileobj=raw) as src:
            shutil.copyfileobj(src, stream)
    require(stream.tell() > 0, 'Empty backup.')
    stream.seek(0)


@contextmanager
def output_dir(owner):
    home = os.open(owner.pw_dir, os.O_NOFOLLOW | os.O_RDONLY | os.O_DIRECTORY)
    try:
        require(os.fstat(home).st_uid == owner.pw_uid, 'Unsafe developer home.')
        name = 'devstack-backups'
        # Create with the developer's credentials so a rename cannot redirect a root chown.
        original_uid, original_gid = os.geteuid(), os.getegid()
        try:
            os.setegid(owner.pw_gid)
            os.seteuid(owner.pw_uid)
            os.mkdir(name, 0o700, dir_fd=home)
        except FileExistsError:
            pass
        finally:
            os.seteuid(original_uid)
            os.setegid(original_gid)
        directory = os.open(name, os.O_NOFOLLOW | os.O_RDONLY | os.O_DIRECTORY, dir_fd=home)
        try:
            info = os.fstat(directory)
            require(info.st_uid == owner.pw_uid and not info.st_mode & 0o077, 'Backup directory must be private.')
            yield directory
        finally:
            os.close(directory)
    finally:
        os.close(home)


def dump(server, db, owner, stream):
    server.execute(schema=db.schema, dump=stream)
    require(stream.tell() > 0, 'Empty database dump.')
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    file = f'{db.slug}-{stamp}-{secrets.token_hex(4)}.sql.gz'
    path = Path(owner.pw_dir) / 'devstack-backups' / file
    with output_dir(owner) as directory:
        created = []
        try:
            for name in (file, file + '.sha256'):
                fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_EXCL, 0o600, dir_fd=directory)
                created.append(name)
                with os.fdopen(fd, 'w+b') as out:
                    if name == file:
                        stream.seek(0)
                        with gzip.GzipFile(fileobj=out, mode='wb') as zipped:
                            zipped.write(db.header())
                            shutil.copyfileobj(stream, zipped)
                        out.seek(0)
                        digest = hashlib.file_digest(out, 'sha256').hexdigest()
                    else:
                        out.write((digest + '\n').encode())
                    out.flush()
                    os.fchown(fd, owner.pw_uid, owner.pw_gid)
                    os.fsync(fd)
            os.fsync(directory)
            checked_copy(path, owner, stream, trusted=digest)
        except BaseException:
            for name in created:
                os.unlink(name, dir_fd=directory)
            raise
    print(f'Backup: {path}\nTrusted SHA-256: {digest}', flush=True)
    return path, digest


def rehearse(server, stream, expected_table=None):
    # Only the disposable copy changes. The destination import uses the untouched archive
    # with its original DEFINER and the real project-scoped account.
    with server.rehearsal() as (schema, account), tempfile.TemporaryFile() as staged:
        stream.seek(0)
        for line in stream:
            staged.write(DEFINER.sub(rb'\1DEFINER=CURRENT_USER', line, count=1))
        server.execute(account=account, schema=schema, source=staged)
        return server.verify_data(schema, account, expected_table)


def restore(server, db, owner, source, account):
    source.seek(0)
    require(source.readline(1024) == db.header(), 'Backup does not match this registration, transport and schema.')
    server.check_schema(db.schema, account)
    expected = rehearse(server, source)
    with tempfile.TemporaryFile() as previous:
        print('Creating and checking pre-restore safety snapshot.', flush=True)
        dump(server, db, owner, previous)
        original = rehearse(server, previous)
        if db.reservation and account == db.account:
            require(all(kind == 'TABLE' for kind, _ in original[0] + expected[0]),
                    'Extended SQL objects require --owner and the confirmed project owner account.')
        require(server.verify_data(db.schema, account) == original,
                'Live data changed or safety snapshot is incomplete. Pause writers and retry.')
        server.check_schema(db.schema, account)
        try:
            server.replace(db.schema, account, source, expected, original[0])
        except BaseException:
            try:
                server.check_schema(db.schema, account)
                server.replace(db.schema, account, previous, original, server.inventory(db.schema))
            except BaseException:
                raise Refused('Recovery incomplete! Keep writers stopped and use the pre-restore backup above.') from None
            raise Refused('Restore failed. Previous data restored from the verified safety snapshot.') from None
    print('Restored and checked project database. Keep the pre-restore snapshot until application acceptance.')


def owner_account(core, removal, db, fd, password):
    require(db.reservation, 'Owner recovery requires an isolated project.')
    _, item = removal.owner_record(core.STATE_FILE.parent, db.project, db.schema)
    require(item and item['phase'] == 'ready' and removal.account_stamp(fd, item['user'], '127.0.0.1') == item['stamp'],
            'Confirmed project owner account required.')
    return Account(item['user'], password, '127.0.0.1')


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='operation', required=True)
    actions.add_parser('backup').add_argument('slug')
    verify = actions.add_parser('verify')
    verify.add_argument('archive', type=Path)
    verify.add_argument('table', nargs='?')
    replace = actions.add_parser('restore', description=RESTORE_NOTICE)
    replace.add_argument('slug')
    replace.add_argument('archive', type=Path)
    replace.add_argument('--confirm', required=True, help='Repeat the project slug to approve replacing all SQL data.')
    replace.add_argument('--sha256', required=True, help='Trusted SHA-256 recorded at backup.')
    replace.add_argument('--owner', action='store_true', help='Use the isolated project owner for extended SQL objects.')
    args = parser.parse_args(argv)
    if args.operation != 'verify':
        require(re.fullmatch('[a-z][a-z0-9-]{1,39}', args.slug), 'Invalid project slug.')
    if args.operation == 'restore':
        require(args.confirm == args.slug and re.fullmatch('[a-f0-9]{64}', args.sha256),
                'Confirm the exact project slug and trusted checksum.')
    if args.operation == 'verify' and args.table:
        require(TABLE.fullmatch(args.table), 'Invalid expected table.')
    return args


def main(args):
    os.umask(0o077)
    require(os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site,
            'Use sudo and the DevStack backup scripts from a trusted checkout.')
    owner = pwd.getpwnam(os.environ.get('SUDO_USER', 'root'))
    require(owner.pw_uid and owner.pw_dir == '/home/' + owner.pw_name,
            'Run with sudo from the developer account.')
    sys.path.insert(0, '/opt/devstack/daemon')
    import devstackd as core
    import project_executor_sessions as sessions
    import project_isolation_preflight as control
    from project_pilot import registry_lock

    with ExitStack() as stack:
        if args.operation == 'restore':
            print(RESTORE_NOTICE, file=sys.stderr, flush=True)
        if args.operation != 'backup':
            stream = stack.enter_context(tempfile.TemporaryFile())
            checked_copy(args.archive, owner, stream, trusted=getattr(args, 'sha256', None))
        if args.operation == 'restore' and args.owner:
            require(sys.stdin.isatty(), 'Use an interactive terminal to confirm owner credentials.')
            warnings.simplefilter('error', getpass.GetPassWarning)
            password = getpass.getpass('Project owner MariaDB password: ')
        stack.enter_context(sessions.update_read_lock())
        stack.enter_context(registry_lock())
        require(not core.engine_busy(), 'Installer is busy.')
        require(not core.managed_services.action_pending(), 'A service action is pending.')
        fd, _ = stack.enter_context(core._isolated_mariadb_pin())
        server = Server(fd, core, control.read_control_json)
        if args.operation == 'verify':
            objects, rows = rehearse(server, stream, args.table)
            print(f'Restore test passed. Verified {len(objects)} SQL objects and {len(rows)} tables.')
            return
        db = target(core, control, owner, args.slug)
        server.validate(db.schema, db.account)
        if args.operation == 'backup':
            dump(server, db, owner, stack.enter_context(tempfile.TemporaryFile()))
        else:
            no_executions(sessions, db.project)
            account = owner_account(core, core.removal, db, fd, password) if args.owner else db.account
            if args.owner:
                server.validate(db.schema, account)
            restore(server, db, owner, stream, account)


if __name__ == '__main__':
    def interrupted(*_):
        raise Refused('Database operation interrupted.')

    for interrupted_by in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(interrupted_by, interrupted)
    try:
        main(parse(sys.argv[1:]))
    except Refused as exc:
        sys.exit(str(exc))
    except Exception:
        # Do not expose a SQL diagnostic, application data or credentials in terminal output.
        sys.exit('Backup operation stopped. Check input files, registered project state and local MariaDB.')
