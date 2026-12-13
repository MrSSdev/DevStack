"""Read installed release and persistent-state evidence on the hosted test VM."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import sqlite3
import sys

from playwright.sync_api import expect, sync_playwright


if (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
        or os.geteuid() == 0 or 'microsoft' in Path('/proc/sys/kernel/osrelease').read_text().lower()):
    sys.exit('Disposable hosted Linux runner and ordinary installer account required')

ROOT = Path(os.environ['GITHUB_WORKSPACE'])
EVIDENCE = Path(os.environ['RUNNER_TEMP']) / 'core-evidence'
PREVIOUS = os.environ['CORE_PREVIOUS']
TARGET = os.environ['CORE_TARGET']
CHECKOUT = Path.home() / 'projects/devstack-source'
baseline = runpy.run_path(str(ROOT / 'tests/core-baseline.py'))
smoke = runpy.run_path(str(ROOT / 'tests/project-activation-smoke.py'))
LIVE, STATE, SLUG = (baseline[key] for key in ('LIVE', 'STATE', 'SLUG'))
output, sha, root_check = (baseline[key] for key in ('output', 'sha', 'root_check'))


def evidence(name, data):
    record = json.dumps(data, sort_keys=True, indent=2) + '\n'
    (EVIDENCE / name).write_text(record)
    print(name, record, flush=True)


def installed(phase, revision):
    assert revision in (PREVIOUS, TARGET), revision
    legacy = revision == PREVIOUS
    smoke['wait_manager'](legacy=legacy)
    services = ['devstackd', 'nginx', 'php8.5-fpm', 'mariadb', 'redis-server', 'devstack-notifications.timer']
    for unit in services:
        assert output('systemctl', 'is-active', unit) == 'active', unit
    fingerprint = root_check('fingerprint')
    if revision == PREVIOUS:
        version = '0.1.0'
        assert not (LIVE / 'core-release.json').exists()
        if phase == 'previous':
            baseline['payload'](revision, CHECKOUT, Path.cwd() / 'legacy-layout')
        else:
            assert phase in ('mismatch', 'restored') and Path('previous-tree').read_text() == fingerprint
    else:
        assert revision == TARGET == output('git', '-C', CHECKOUT, 'rev-parse', 'HEAD')
        assert not output('git', '-C', CHECKOUT, 'status', '--porcelain')
        version = json.loads((CHECKOUT / 'frontend/package.json').read_bytes())['version']
        core = runpy.run_path(str(CHECKOUT / 'scripts/core-release.py'))
        mapping = core['files'](core['inventory'](CHECKOUT / 'backend/public'))
        expected = {dest: sha(CHECKOUT / src) for dest, src in mapping.items()}
        build = json.loads((CHECKOUT / 'backend/core-build.json').read_bytes())
        release = json.loads((LIVE / 'core-release.json').read_bytes())
        assert build['files'] == expected and build['release'] == release
        assert release == {'schema': 1, 'source': 'git', 'version': version, 'revision': revision,
                           'indexSha256': expected['public/index.html']}
        expected['core-release.json'] = sha(LIVE / 'core-release.json')
        if phase in ('upgraded', 'later', 'later2'):
            expected['paperclip-native/dist/ui/index.js'] = hashlib.sha256(b'// fixture provider UI\n').hexdigest()
        actual = {str(path.relative_to(LIVE)): sha(path) for path in LIVE.rglob('*') if path.is_file()}
        assert actual == expected, sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which('google-chrome'), chromium_sandbox=True)
        page = browser.new_page()
        origin = smoke['panel_origin'](legacy=legacy)
        dashboard = page.goto(origin + '/')
        assert dashboard.status == 200 and dashboard.security_details()['protocol'].startswith('TLS')
        footer = page.locator('main footer')
        expect(footer.get_by_text('PHP 8.5 · localhost', exact=True)).to_be_visible()
        api = page.request.get(origin + '/api/versions')
        if revision == PREVIOUS:
            assert api.status == 404 and 'x-devstack-core' not in dashboard.headers
            expect(footer.get_by_text('DevStack · 0.1.0', exact=True)).to_be_visible()
        else:
            assert api.status == 200 and 'no-store' in api.headers['cache-control']
            result = api.json()
            assert result['ok'] and result['result']['core'] == {
                'version': version, 'source': 'git', 'revision': revision}
            assert dashboard.headers['x-devstack-core'] == expected['core-release.json']
            footer.get_by_text(f'DevStack {version} · {revision[:7]}', exact=True).click()
            expect(footer.get_by_text(revision, exact=True)).to_be_visible()
        browser_panel = {}
        if phase in ('fresh', 'fresh-updated', 'upgraded', 'later', 'later2'):
            for retired in ('/', '/api/session', '/manifest.webmanifest', '/sw.js'):
                assert page.request.get('https://devstack.test' + retired).status == 404, retired
            assert page.request.get('http://devstack.test/', max_redirects=0).status == 404
            assert dashboard.headers['x-devstack-core'] == expected['core-release.json']
            expect(footer.get_by_text(f'DevStack {version} · {revision[:7]}', exact=True)).to_be_visible()
            # This reserved browser hostname must not proxy the native Runner path.
            runner_path = '/api/runner/v1/connect/12345678-1234-1234-1234-123456789abc'
            assert page.request.get('https://devstack.local' + runner_path).status == 404
            browser_panel = {'browserPanel': 'https://devstack.local',
                             'browserTls': dashboard.security_details()['protocol'],
                             'legacyDashboardAbsent': True, 'browserRunnerRouteRejected': True}
        evidence(phase + '.json', {'installedRevision': revision, 'version': version, 'payloadFingerprint': fingerprint,
                                   'services': services, 'tls': dashboard.security_details()['protocol'],
                                   'dashboardStatus': dashboard.status, 'versionsStatus': api.status, **browser_panel})
        browser.close()


def state(phase):
    assert phase in ('before', 'mismatch', 'restored', 'upgraded', 'later', 'later2'), phase
    smoke['wait_manager'](legacy=phase in ('before', 'mismatch', 'restored'))
    project = Path.home() / 'projects' / SLUG
    db_file = project / 'baseline.sqlite'
    assert smoke['wait_http']('/proof.txt', slug=SLUG).strip() == 'core-baseline'
    assert smoke['rpc']('get_preferences')['theme'] == 'dark'
    with sqlite3.connect(db_file.as_uri() + '?mode=ro', uri=True) as db:
        assert db.execute('SELECT value FROM proof').fetchall() == [(63,)]
        assert db.execute('PRAGMA quick_check').fetchone() == ('ok',)
    sid = Path('fixture-session').read_text()
    project_id = smoke['registry']()[SLUG]['project_id']
    receipt = smoke['session_command']('status', sid)
    assert (receipt['project_id'], receipt['state']) == (project_id, 'finished')
    smoke['session_cleanup'](sid)
    sessions = STATE / 'executor-sessions'
    identity = sessions / ('session-' + sid) / 'identity-s.json'
    assert output('sudo', 'stat', '-c', '%u:%g:%a', identity.parent, identity, sessions / 'journal.json'
                  ).splitlines() == ['0:0:700', '0:0:644', '0:0:600']
    # Keep only hashes of the owned fixtures and public certificates in artifacts.
    paths = [STATE / 'projects.json', STATE / 'ui-preferences.json', STATE / 'ca/rootCA.pem',
             Path('/etc/devstack/certs/devstack.pem'), Path('/etc/devstack/certs') / (SLUG + '.pem'),
             db_file, identity, sessions / 'journal.json']
    hashes = {p.name: output('sudo', 'sha256sum', p).split()[0] for p in paths}
    evidence('state-' + phase + '.json', {'projectId': project_id, 'session': sid, 'receiptState': receipt['state'],
                                         'sha256': hashes})


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['installed', phase, revision]:
            installed(phase, revision)
        case ['seed']:
            baseline['fixture']('seed', ROOT, wait_manager=lambda: smoke['wait_manager'](legacy=True))
        case ['state', phase]:
            state(phase)
        case ['backups', count]:
            verified = root_check('verify-backups', count, Path('previous-tree').read_text())
            evidence('backups-' + count + '.json', {'previous': PREVIOUS, 'verified': verified.splitlines()})
        case ['pc01-backup', phase, identifier]:
            prior, report = {'later': ('upgraded.json', 'pc01-backup.json'),
                             'later2': ('later.json', 'pc01-backup-later2.json')}[phase]
            previous = json.loads((EVIDENCE / prior).read_text())
            fingerprint = root_check('fingerprint-backup', identifier)
            assert fingerprint == previous['payloadFingerprint']
            evidence(report, {'installedRevision': previous['installedRevision'],
                              'payloadFingerprint': fingerprint, 'backup': identifier})
        case _:
            sys.exit('Unexpected acceptance command')
