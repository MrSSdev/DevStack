"""Evidence from the two exact installations on disposable hosted runners."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys

LIVE = Path('/opt/devstack')
STATE = Path('/var/lib/devstack')
SESSIONS = STATE / 'executor-sessions'
SLUG = 'core-baseline'
CA = '/usr/local/share/ca-certificates/devstack-activation.crt'


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def root_check(*args):
    return output('sudo', '--preserve-env=GITHUB_ACTIONS,RUNNER_ENVIRONMENT', '/usr/bin/python3',
                  '-I', '-S', '-B', '-X', 'pycache_prefix=/dev/null', __file__, *args)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def payload(revision, checkout, release):
    assert output('git', '-C', checkout, 'rev-parse', 'HEAD') == revision
    assert not output('git', '-C', checkout, 'status', '--porcelain')
    core = runpy.run_path(str(release / 'scripts/core-release.py'))
    mapping = core['files'](core['inventory'](checkout / 'backend/public'))
    # The old installer predates the release record and four new files.
    expected = {name: sha(checkout / src) for name, src in mapping.items() if (checkout / src).is_file()}
    version = json.loads((checkout / 'frontend/package.json').read_bytes())['version']
    if revision == os.environ['CORE_TARGET']:
        build = json.loads((checkout / 'backend/core-build.json').read_bytes())
        record = json.loads((LIVE / 'core-release.json').read_bytes())
        assert version == '0.2.0' and build['release'] == record
        assert (record['source'], record['revision'], record['version']) == ('git', revision, version)
        assert record['indexSha256'] == expected['public/index.html'] and build['files'] == expected
        expected['core-release.json'] = sha(LIVE / 'core-release.json')
    else:
        assert revision == os.environ['CORE_PREVIOUS'] and version == '0.1.0'
        assert not (LIVE / 'core-release.json').exists()
    actual = {str(p.relative_to(LIVE)): sha(p) for p in LIVE.rglob('*') if p.is_file()}
    assert actual == expected, sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
    print(f'Verified {len(actual)} installed files from {version} at {revision}')
    if revision == os.environ['CORE_PREVIOUS']:
        Path('previous-tree').write_text(root_check('fingerprint'))


def browser(revision):
    from playwright.sync_api import expect, sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ['DEVSTACK_CHROMIUM'])
        page = browser.new_page(viewport={'width': 320, 'height': 750})
        response = page.goto('https://devstack.test/')
        assert response.status == 200
        footer = page.locator('main footer')
        expect(footer.get_by_text('PHP 8.5 · localhost', exact=True)).to_be_visible()
        api = page.request.get('https://devstack.test/api/versions')
        if revision == os.environ['CORE_PREVIOUS']:
            assert api.status == 404 and 'x-devstack-core' not in response.headers
            expect(footer.get_by_text('DevStack · 0.1.0', exact=True)).to_be_visible()
        else:
            assert revision == os.environ['CORE_TARGET'] and api.status == 200
            assert 'no-store' in api.headers['cache-control']
            assert response.headers['x-devstack-core'] == sha(LIVE / 'core-release.json')
            result = api.json()
            assert result['ok'] and result['result']['core'] == {
                'version': '0.2.0', 'source': 'git', 'revision': revision}
            label = footer.get_by_text(f'DevStack 0.2.0 · {revision[:7]}', exact=True)
            label.click()
            expect(footer.get_by_text(revision, exact=True)).to_be_visible()
        assert footer.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
        browser.close()
    print(f'Trusted HTTPS and unmocked Chromium footer verified for {revision}')


def seed_account(sid):
    # Model an interrupted disposable reservation with a real locked OS
    # account. The installed stop command writes its finished journal record.
    sys.path.append(str(LIVE / 'daemon'))
    import project_executor_sessions as sessions
    sessions.check_installation()
    with sessions.registry_lock():
        entry = sessions.Journal().records[sid]
        assert entry['state'] == 'recovery_required' and entry['identity'] is None
        directory = SESSIONS / ('session-' + sid)
        directory.mkdir(mode=0o700)
        sessions.provision_registered_session(directory, sid)


def fixture(action, release, *, wait_manager=None):
    smoke = runpy.run_path(str(release / 'tests/project-activation-smoke.py'))
    # The pinned baseline still supplies its original readiness helper.
    (wait_manager or smoke['wait_manager'])()
    project = Path.home() / 'projects' / SLUG
    db_file = project / 'baseline.sqlite'
    if action == 'seed':
        smoke['create'](SLUG)
        smoke['rpc']('set_preferences', theme='dark')
        (project / 'public/proof.txt').write_text('core-baseline\n')
        with sqlite3.connect(db_file) as db:
            db.execute('CREATE TABLE proof(value INTEGER)')
            db.execute('INSERT INTO proof VALUES (63)')
        key = smoke['registry']()[SLUG]['project_id']
        sid = smoke['unconfirmed_fixture'](key)
        root_check('seed-account', sid)
        assert smoke['session_command']('stop', sid)['state'] == 'finished'
        Path('fixture-session').write_text(sid)
        return

    sid = Path('fixture-session').read_text()
    key = smoke['registry']()[SLUG]['project_id']
    assert smoke['pilot']('status', SLUG) == {'project': SLUG, 'project_id': key, 'status': 'not-enrolled'}
    preflight = json.loads(output('sudo', '/usr/bin/python3', '-I', LIVE / 'daemon/project_isolation_preflight.py',
                                  '--project', SLUG))
    assert preflight['status'] == 'blocked' and 'production_runtime_not_connected' in preflight['blockers']
    assert not preflight['sandbox']['approved']
    error = smoke['rpc']('executor_start', success=False)
    assert error == 'Nieobslugiwana operacja.', error
    assert smoke['wait_http']('/proof.txt', slug=SLUG).strip() == 'core-baseline'
    assert smoke['rpc']('get_preferences') == {'theme': 'dark'}
    with sqlite3.connect(db_file.as_uri() + '?mode=ro', uri=True) as db:
        assert db.execute('SELECT value FROM proof').fetchall() == [(63,)]
        assert db.execute('PRAGMA quick_check').fetchone() == ('ok',)
    receipt = smoke['session_command']('status', sid)
    assert (receipt['state'], receipt['project_id']) == ('finished', key)
    smoke['session_cleanup'](sid)
    identity = SESSIONS / ('session-' + sid) / 'identity-s.json'
    account = json.loads(output('sudo', 'cat', identity))
    passwd = output('getent', 'passwd', account['account']).split(':')
    group = output('getent', 'group', account['account']).split(':')
    assert int(passwd[2]) == account['uid'] > 0 and int(group[2]) == int(passwd[3]) == account['gid'] > 0
    assert output('sudo', 'stat', '-c', '%u:%g:%a', identity.parent) == '0:0:700'
    assert output('sudo', 'stat', '-c', '%u:%g:%a', identity) == '0:0:644'
    assert output('sudo', 'stat', '-c', '%u:%g:%a', SESSIONS / 'journal.json') == '0:0:600'
    paths = [STATE / 'projects.json', STATE / 'ui-preferences.json', STATE / 'ca/rootCA.pem',
             Path('/etc/devstack/certs') / (SLUG + '.pem'), db_file, SESSIONS / 'journal.json', identity]
    print(json.dumps([output('sudo', 'sha256sum', *paths), receipt, passwd, group], sort_keys=True))


def protected_trees(args):
    baseline = runpy.run_path(str(LIVE / 'scripts/devstack-baseline.py'))
    fixture_cache = args[-1:] == ['fixture-cache']
    if fixture_cache:
        args = args[:-1]
        assert args[0] in ('fingerprint', 'verify-backups')
    omit = frozenset({'daemon/__pycache__'}) if fixture_cache else frozenset()

    def fingerprint(path, *, omit=frozenset()):
        return baseline['fingerprint'](baseline['protected_tree'](path, omit=omit)[1])

    if args[0] == 'fingerprint':
        print(fingerprint(LIVE, omit=omit))
        return
    if args[0] == 'fingerprint-backup':
        print(fingerprint(baseline['backup_path'](args[1]) / 'installed'))
        return
    backups = sorted(Path('/var/backups/devstack').glob('update-*'))
    count = int(args[1])
    assert len(backups) == count, [p.name for p in backups]
    expected = args[2]
    if count == 1:
        assert fingerprint(LIVE, omit=omit) == expected, 'Rollback did not restore the previous installed tree'
    for backup in backups:
        assert baseline['backup_path'](backup.name) == backup
        assert fingerprint(backup / 'installed') == expected, backup.name
        print(f'Verified protected backup {backup.name} and pre-upgrade payload {expected}')


if __name__ == '__main__':
    if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or 'microsoft' in Path('/proc/sys/kernel/osrelease').read_text().lower()):
        sys.exit('Disposable GitHub-hosted Linux runner required')
    action, *args = sys.argv[1:]
    if os.geteuid() == 0:
        if action == 'seed-account':
            seed_account(*args)
        elif action in ('fingerprint', 'fingerprint-backup', 'verify-backups'):
            protected_trees([action, *args])
        else:
            sys.exit('Unexpected privileged fixture operation')
    else:
        release = Path(os.environ['GITHUB_WORKSPACE']) / 'release'
        if action == 'payload':
            payload(args[0], Path.home() / 'projects/devstack-source', release)
        elif action == 'browser':
            browser(*args)
        elif action == 'backups':
            print(root_check('verify-backups', args[0], Path('previous-tree').read_text()))
        elif action in ('seed', 'verify-state'):
            fixture(action, release)
        else:
            sys.exit('Unexpected fixture operation')
