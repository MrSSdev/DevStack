"""Destructive test on a new GitHub runner only, never on a workstation."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

if os.environ.get('GITHUB_ACTIONS') != 'true' or os.geteuid() != 0 or sys.argv[1:] not in (['seed'], ['check']):
    sys.exit('Use only on the disposable hosted runner')
owner = os.environ['SUDO_USER']
base = Path('/home') / owner / 'projects'
old = base / 'before-update'
state = Path('/var/lib/devstack')
receipt = Path('/run/devstack-transition.json')
assert owner == 'runner' and base.is_dir()


def rpc(op, **payload):
    data = subprocess.check_output(['runuser', '-u', 'devstackweb', '--', 'php', '-r',
        'require "/opt/devstack/security.php";echo json_encode(devstack_rpc($argv[1],json_decode($argv[2],true)));',
        op, json.dumps(payload)])
    return json.loads(data)


def payload(slug, **values):
    return dict(slug=slug, name=slug, domain=slug + '.test', webroot='public', https=True,
                engine='none', **values)


def snapshot():
    import hashlib
    paths = [state / 'projects.json', state / 'ui-preferences.json', state / 'credentials.json',
             Path('/etc/devstack/auth.mode'), Path('/etc/devstack/certs/before-update.pem'),
             Path('/etc/devstack/certs/before-update-key.pem'), state / 'ca/rootCA.pem',
             old / 'public/index.php', old / 'existing.sqlite']
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


if sys.argv[1] == 'seed':
    assert not old.exists()
    rpc('create', **payload(old.name, database=False))
    rpc('set_preferences', theme='dark')
    # A Beta installation can contain a standard TCP account inherited
    # from an earlier release. Provision it with Beta's own helper.
    sys.path.insert(0, '/opt/devstack/daemon')
    import devstackd as beta
    name, user, password = beta.create_db(old.name)
    beta.mariadb_execute(f'CREATE TABLE `{name}`.proof AS SELECT 17 AS n;')
    registry = beta.read_json(beta.STATE_FILE)
    registry[old.name].update(database=True, db_name=name, db_user=user)
    beta.write_json_atomic(beta.SECRET_FILE, {old.name: {'password': password}})
    beta.write_json_atomic(beta.STATE_FILE, registry)
    (old / 'public/index.php').write_text('<?php echo "retained";')
    with sqlite3.connect(old / 'existing.sqlite') as db:
        db.execute('CREATE TABLE proof AS SELECT 42 AS n')
    receipt.write_text(json.dumps(snapshot()))
else:
    assert snapshot() == json.loads(receipt.read_text())
    assert not Path('/opt/devstack/daemon/project_executor_sessions.py').exists()
    assert not Path('/etc/nginx/sites-enabled/devstack-manager.conf').is_symlink()
    assert rpc('status')['preferences']['theme'] == 'dark'
    rpc('test_project_database', slug=old.name)
    schema = json.loads((state / 'projects.json').read_text())[old.name]['db_name']
    assert subprocess.check_output(['mariadb', '-BN', schema, '-e', 'SELECT n FROM proof']).strip() == b'17'
    with sqlite3.connect(old / 'existing.sqlite') as db:
        assert db.execute('SELECT n FROM proof').fetchone() == (42,)
    for _ in range(30):
        result = subprocess.run(['curl', '-fsS', '--cacert', str(state / 'ca/rootCA.pem'), '--resolve',
            'before-update.test:443:127.0.0.1', 'https://before-update.test/'], capture_output=True)
        if result.stdout == b'retained':
            break
        time.sleep(1)
    else:
        sys.exit('Existing HTTPS project unavailable')
    for slug in ['new-site', 'import-site']:
        root = base / slug
        if slug == 'import-site':
            subprocess.run(['runuser', '-u', owner, '--', 'mkdir', '-p', str(root / 'public')], check=True)
            subprocess.run(['runuser', '-u', owner, '--', 'tee', str(root / 'AGENTS.md')], input=b'own', check=True)
        result = rpc('create', **payload(slug, database=True, local_mail=True))
        assert 'Sprawdź' not in result['message'], result['message']
        project = json.loads((state / 'projects.json').read_text())[slug]
        assert not project.keys() & {'isolation_id', 'agent_grants', 'isolated_database_owner'}
        assert 'DB_HOST=127.0.0.1' in (root / '.env').read_text()
        assert 'DB_USERNAME=' + project['db_user'] in (root / '.env').read_text()
        assert (root / '.env').stat().st_mode & 0o777 == 0o600
        assert 'devstack-mail wait' in (root / 'DEVSTACK-MAIL.md').read_text()
        assert 'DEVSTACK-MAIL.md' in (root / 'AGENTS.md').read_text()
        rpc('test_project_database', slug=slug)
        for enabled in (False, True, True, False):
            rpc('set_project_mail', slug=slug, enabled=enabled)
            assert (root / 'DEVSTACK-MAIL.md').exists() == enabled
        if slug == 'import-site':
            assert (root / 'AGENTS.md').read_bytes() == b'own'
        assert 'MAIL_MAILER=log' in (root / '.env').read_text()
        revision = next(p['deletion_revision'] for p in rpc('status')['projects'] if p['slug'] == slug)
        kwargs = dict(slug=slug, confirmation=slug, delete_database=True, deletion_revision=revision)
        if slug == 'import-site':
            rpc('delete_project', **kwargs)
            assert root.is_dir()
        else:
            # Exercise password-only file removal over the daemon on the hosted runner.
            mode = Path('/etc/devstack/auth.mode')
            previous = mode.read_bytes()
            try:
                mode.write_text('required\n')
                git = rpc('local_git_status', slug=slug)
                assert git['state'] == 'absent'
                assert rpc('initialize_local_git', slug=slug, revision=git['revision'])['state'] == 'created'
                assert rpc('local_git_status', slug=slug)['state'] == 'existing'
                assert (root / '.git/HEAD').read_text().strip() == 'ref: refs/heads/main'
                (root / 'outside').symlink_to(old)
                rpc('delete_project', **kwargs, delete_files=True, confirm_files=slug)
                assert not root.exists() and (old / 'existing.sqlite').exists()
            finally:
                mode.write_bytes(previous)
    print('PASS: existing settings, HTTPS, SQLite, create/import, per-project MariaDB, mail switch and deletion')
