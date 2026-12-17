"""Real, uniquely named temporary schemas only. Never read or edit the host registry."""
from copy import deepcopy
from pathlib import Path
import os
import secrets
import sys
import tempfile
from unittest.mock import patch


def check(core, fd, isolated):
    api = core.removal
    slug = 'remove-smoke-' + secrets.token_hex(8)
    name, user = (core._isolated_db_identifiers if isolated else core.db_identifiers)(slug)
    host = 'localhost' if isolated else '127.0.0.1'
    assert not api.schema_stamp(fd, name) and not api.account_stamp(fd, user, host)
    assert not api.account_stamp(fd, 'own' + name[3:], '127.0.0.1')
    if isolated:
        _, _, pwd = core._create_isolated_db(slug, fd)
    else:
        _, _, pwd = core.create_db(slug)
    project = dict(project_id=secrets.token_hex(16), db_name=name, db_user=user)
    if isolated:
        project['isolated_database_owner'] = secrets.token_hex(16)
    holders = []
    try:
        app = user, pwd, not isolated
        api.sql(fd, f"USE `{name}`; CREATE TABLE sample(id INT); INSERT INTO sample VALUES (1);", account=app)
        if isolated:
            holders.append(('own' + name[3:], '127.0.0.1'))
            real = api.sql

            def lose_create(sock, query, **kwargs):
                result = real(sock, query, **kwargs)
                if query.startswith('CREATE USER'):
                    raise TimeoutError('Lost owner account receipt')
                return result

            with patch.object(api, 'sql', side_effect=lose_create):
                try:
                    api.owner_access(core, fd, project, 'enable')
                except TimeoutError:
                    pass
                else:
                    raise AssertionError('Fault was not injected')
            owner, password = api.owner_access(core, fd, project, 'enable')
            api.sql(fd, f"USE `{name}`; CREATE VIEW v AS SELECT * FROM sample; "
                    "CREATE PROCEDURE p() SELECT 1; CREATE TRIGGER t BEFORE INSERT ON sample "
                    "FOR EACH ROW SET NEW.id = NEW.id + 1;", account=(owner, password, True))
            try:
                api.sql(fd, f"USE `{name}`; CREATE VIEW extra AS SELECT * FROM sample;", account=app)
            except ValueError:
                pass
            else:
                raise AssertionError('The app inherited owner privileges')
            api.owner_access(core, fd, project, 'disable')
            assert api.account_stamp(fd, owner, '127.0.0.1')
            assert api.sql(fd, f"USE `{name}`; SELECT * FROM v;", account=app) == '1'
            try:
                api.sql(fd, 'SELECT 1;', account=(owner, password, True))
            except ValueError:
                pass
            else:
                raise AssertionError('The disabled login was accepted')
            api.owner_access(core, fd, project, 'enable')
        # A grant outside the project is a scope change. Only the disposable
        # account is modified, and the extra schema need not exist.
        other = 'unused' + secrets.token_hex(12)
        api.sql(fd, f"GRANT SELECT ON `{other}`.* TO '{user}'@'{host}';")
        try:
            api.database_proof(fd, core.STATE_FILE.parent, project, {'password': pwd})
        except ValueError:
            pass
        else:
            raise AssertionError('Unexpected grant accepted')
        api.sql(fd, f"REVOKE SELECT ON `{other}`.* FROM '{user}'@'{host}';")
        proof = api.database_proof(fd, core.STATE_FILE.parent, project, {'password': pwd})
        saved = deepcopy(proof)

        def checkpoint():
            nonlocal saved
            saved = deepcopy(proof)

        for point in ['DROP DATABASE', 'DROP USER']:
            real = api.sql

            def lose_reply(sock, query, **kwargs):
                result = real(sock, query, **kwargs)
                if query.startswith(point):
                    raise TimeoutError('Lost receipt')
                return result

            with patch.object(api, 'sql', side_effect=lose_reply):
                try:
                    api.erase_sql(fd, name, proof, checkpoint)
                except TimeoutError:
                    pass
                else:
                    raise AssertionError('Fault was not injected')
            proof = deepcopy(saved)
        api.erase_sql(fd, name, proof, checkpoint)
        assert not api.schema_stamp(fd, name) and not api.account_stamp(fd, user, host)
        assert not any(api.account_stamp(fd, *pair) for pair in holders)
        # Reuse the slug and prove a replay cannot remove the replacement.
        if isolated:
            core._create_isolated_db(slug, fd)
        else:
            core.create_db(slug)
        try:
            api.erase_sql(fd, name, proof, checkpoint)
        except ValueError:
            pass
        else:
            raise AssertionError('An old receipt accepted a new schema')
        assert api.schema_stamp(fd, name)
    finally:
        api.sql(fd, f'DROP DATABASE IF EXISTS `{name}`;')
        for u, h in holders + [(user, host)]:
            api.sql(fd, f"DROP USER IF EXISTS '{u}'@'{h}';")


if __name__ == '__main__':
    if os.getuid() or not sys.flags.isolated or sys.argv[1:] != ['--disposable-schemas']:
        sys.exit('Use sudo python3 -ISB tests/mariadb-removal-smoke.py --disposable-schemas')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
    import devstackd as core
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/run') as work, core._isolated_mariadb_pin() as (fd, _):
        core.STATE_FILE = Path(work) / 'projects.json'
        for isolated in (False, True):
            check(core, fd, isolated)
    print('PASS: both transports, separate loopback owner, SQL objects, lost DDL receipts, slug reuse')
