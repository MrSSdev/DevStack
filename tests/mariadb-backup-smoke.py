"""Exercise both MariaDB transports using only fresh, randomly named SQL fixtures."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import os
import secrets
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import project_db as db


@contextmanager
def grant(server, schema, user, host, privileges):
    account = db.Account(user, secrets.token_urlsafe(36), host)
    server.execute(f"CREATE USER '{user}'@'{host}' IDENTIFIED BY '{account.password}'")
    try:
        server.execute(f"GRANT {privileges} ON `{schema}`.* TO '{user}'@'{host}'")
        server.validate(schema, account)
        yield account
    finally:
        server.execute(f"DROP USER '{user}'@'{host}'")


@contextmanager
def project(server, core, isolated, privileges):
    slug = 'db-check-' + secrets.token_hex(10)
    name, user = (core._isolated_db_identifiers if isolated else core.db_identifiers)(slug)
    server.execute(f'CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;')
    try:
        with grant(server, name, user, 'localhost' if isolated else '127.0.0.1', privileges) as account:
            yield db.Target(slug, secrets.token_hex(16), name, account, secrets.token_hex(16) if isolated else None)
    finally:
        server.execute(f'DROP DATABASE `{name}`;')


def check(server, target, owner, account, *, extended, fault=False):
    def sql(statement):
        return server.execute(statement, schema=target.schema, account=account)

    if extended:
        sql('CREATE VIEW snapshot_view AS SELECT id FROM sample; '
            'CREATE PROCEDURE snapshot_proc() SELECT 1; '
            'CREATE TRIGGER snapshot_trig BEFORE INSERT ON sample FOR EACH ROW SET NEW.id = NEW.id + 1;')
        if sql('SELECT @@event_scheduler;') != 'ON':
            sql('CREATE EVENT snapshot_event ON SCHEDULE EVERY 1 YEAR DISABLE DO SELECT 1;')
    with tempfile.TemporaryFile() as stream:
        path, digest = db.dump(server, target, owner, stream)
        assert path.stat().st_mode & 0o777 == 0o600
        db.checked_copy(path, owner, stream, trusted=digest)
        assert db.rehearse(server, stream, 'sample')[1]['sample'][0] == 1
        sql('INSERT INTO sample VALUES (4, 0xDEADBEEF); CREATE TABLE extra (n INT);')
        if fault:
            execute = server.execute
            first = True

            def fail_once(*args, **kwargs):
                nonlocal first
                if first and kwargs.get('schema') == target.schema and 'source' in kwargs:
                    first = False
                    raise db.Refused('Deliberate fixture error.')
                return execute(*args, **kwargs)

            with patch.object(server, 'execute', fail_once):
                try:
                    db.restore(server, target, owner, stream, account)
                except db.Refused as exc:
                    assert 'Previous data restored' in str(exc)
                else:
                    raise AssertionError('Expected interrupted restore.')
            assert sql('SELECT COUNT(*) FROM sample;') == '2'
        db.restore(server, target, owner, stream, account)
        assert sql('SELECT id, HEX(payload) FROM sample;') == '1\t00FF01'
        assert ('TABLE', 'extra') not in server.inventory(target.schema)
        if extended:
            assert sql('SELECT * FROM snapshot_view; CALL snapshot_proc();') == '1\n1'
            sql('INSERT INTO sample VALUES (4, 0xCAFE);')
            assert sql('SELECT MAX(id) FROM sample;') == '5'
        server.validate(target.schema, target.account)


def main():
    if os.geteuid() or not sys.flags.isolated or sys.argv[1:] != ['--disposable-schemas']:
        sys.exit('Use sudo python3 -ISB tests/mariadb-backup-smoke.py --disposable-schemas')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
    import devstackd as core
    from project_isolation_preflight import read_control_json

    os.umask(0o077)
    with ExitStack() as stack:
        owner = SimpleNamespace(pw_dir=stack.enter_context(tempfile.TemporaryDirectory()), pw_uid=0, pw_gid=0)
        fd, _ = stack.enter_context(core._isolated_mariadb_pin())
        private = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/run')))
        server = db.Server(fd, core, read_control_json)
        server.receipt = private / 'db-rehearsal.json'
        local = stack.enter_context(project(server, core, False, 'ALL PRIVILEGES'))
        isolated = stack.enter_context(project(server, core, True, ', '.join(core.ISOLATED_MARIADB_PRIVILEGES)))
        for target in local, isolated:
            server.execute('CREATE TABLE sample (id INT PRIMARY KEY, payload BLOB); '
                           'INSERT INTO sample VALUES (1, 0x00FF01);', schema=target.schema, account=target.account)
        check(server, local, owner, local.account, extended=True)
        check(server, isolated, owner, isolated.account, extended=False, fault=True)
        with grant(server, isolated.schema, 'own' + isolated.schema[3:], '127.0.0.1', 'ALL PRIVILEGES') as user:
            server.validate(isolated.schema, user)
            check(server, isolated, owner, user, extended=True)
    print('PASS: TCP and socket, binary data, rollback, restore, owner views, triggers and routines.')


if __name__ == '__main__':
    main()
