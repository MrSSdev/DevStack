"""Destructive acceptance tests for a disposable, fully installed DevStack.

The app, PHP session boundary, Unix helper, Nginx, databases, and Mailpit are
real. The dedicated notification lifecycle scenario replays only engine_job in a state response. The context guards every external HTTP(S) request; only the two controlled image fixtures are fulfilled during explicit image opt-in. Mailbox requests and writes are real. Never use a personal inbox.
"""
import argparse
import base64
import json
import os
import pathlib
import re
import secrets
import smtplib
import subprocess
import time
import unittest
import urllib.request
import urllib.parse
from email.message import EmailMessage

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, expect, sync_playwright

BASE = 'https://devstack.local'
EXTERNAL_HTTP = re.compile(rf'^(?!{re.escape(BASE)}(?:[/?#]|$))https?://', re.I)
OUT = pathlib.Path('browser-results')
HTML_SUBJECT = 'HTML fixture — Zażółć gęślą jaźń'
FIXTURE_LINK = 'https://example.invalid/reset?token=a%2Fb&signature=c%3D'
FIXTURE_IMAGES = {'https://example.invalid/tracker', 'https://example.invalid/css-pixel.png'}
FIXTURE_PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6uoAAAAASUVORK5CYII=')
CSP_FAILURES = {'csp', 'net::ERR_BLOCKED_BY_CSP'}
HTML = '''<!doctype html><html lang="pl"><head><style>
body{background:rgb(248,250,252);color:rgb(17,24,39)}
.mail-card{width:560px;max-width:100%;margin:auto;background:white;padding:24px}
.mail-button{display:inline-block;background:rgb(22,22,22);color:white;padding:12px 20px;border-radius:5px;text-decoration:none}
.remote-probe{background-image:url(https://example.invalid/css-pixel.png);width:5px;height:5px}
@media(max-width:500px){.mail-card{padding:10px}}
</style><meta http-equiv="refresh" content="0;url=https://example.invalid/redirect"><base href="https://example.invalid/"></head>
<body><div class="remote-probe"></div><div class="mail-card"><h1>Potwierdzenie rezerwacji</h1><p>Cześć <strong>Łukasz</strong>! Zażółć gęślą jaźń.</p>
<table><tr><th>Usługa</th><th>Cena</th></tr><tr><td>Serwis</td><td>123,45 zł</td></tr></table>
<ul><li>Pierwszy punkt</li><li>Drugi punkt</li></ul><blockquote>Treść cytowana</blockquote>
<a class="mail-button" href="https://example.invalid/reset?token=a%2Fb&amp;signature=c%3D" target="_top" ping="https://example.invalid/ping">Potwierdź</a><a href="javascript:alert(1)">Niedozwolony link</a>
<img src="https://example.invalid/tracker" alt="Remote" onerror="window.mailAttack=1">
<img src="cid:fixture-logo@test" alt="Fixture logo" width="24" height="24">
<script>window.mailAttack=1</script><iframe srcdoc="bad"></iframe>
<svg onload="window.mailAttack=1"></svg><form action="https://example.invalid"><input autofocus></form>
</div></body></html>'''


def mailpit(method='GET', path='/messages', data=None):
    req = urllib.request.Request('http://127.0.0.1:8025/api/v1' + path,
        data=json.dumps(data).encode() if data is not None else None,
        method=method, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=5) as response:
        body = response.read()
        return json.loads(body) if body[:1] in (b'{', b'[') else body


def send(subject, html=None):
    m = EmailMessage()
    m['From'] = 'Demo application <hello@browser-fixture.test>'
    m['To'] = 'Developer <recipient@example.test>'
    m['Subject'] = subject
    m.set_content('Plain fixture body — Zażółć gęślą jaźń')
    if html:
        m.add_alternative(html, subtype='html')
        m.get_payload()[-1].add_related(FIXTURE_PNG, maintype='image', subtype='png', cid='<fixture-logo@test>', filename='logo.png')
        m.add_attachment(b'Exact fixture bytes\n', maintype='text', subtype='plain', filename='fixture.txt')
    try:
        with smtplib.SMTP('127.0.0.1', 1025, timeout=5) as smtp:
            smtp.send_message(m)
    except (TimeoutError, smtplib.SMTPServerDisconnected) as exc:
        # DATA can have committed before the connection failed. Never resend.
        try:
            matches = sum(row['Subject'] == subject for row in mailpit()['messages'])
            exc.add_note(f'Mailpit messages with this fixture subject after SMTP failure: {matches}')
        except Exception as diagnostic:
            exc.add_note(f'Mailpit observation failed: {type(diagnostic).__name__}')
        raise


class BrowserAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('DEVSTACK_E2E_ISOLATED') != '1' or not os.environ.get('DEVSTACK_E2E_PASSWORD'):
            raise RuntimeError('Disposable installation and DEVSTACK_E2E_PASSWORD required; mailbox WILL be cleared.')
        OUT.mkdir(exist_ok=True)
        cls.pw = sync_playwright().start()
        kwargs = {'executable_path': os.environ['DEVSTACK_CHROMIUM']} if os.environ.get('DEVSTACK_CHROMIUM') else {}
        cls.browser = cls.pw.chromium.launch(**kwargs)
        cls.screens = []

    @classmethod
    def tearDownClass(cls):
        (OUT / 'screens.json').write_text(json.dumps(cls.screens, ensure_ascii=False, indent=2))
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        # Exercise the production network-only service worker in every
        # scenario. Playwright 1.60's service_workers='block' installs an init
        # script that reads navigator.serviceWorker in every frame. That getter
        # throws in our intentionally opaque, script-disabled mail iframe.
        # Do not inject that shim or weaken the iframe/CSP to accommodate it.
        # The worker handles only same-origin root navigations, not API calls
        # or images; the independent context network guard stays in force.
        self.context = self.browser.new_context(viewport={'width':853, 'height':950}, locale='pl-PL', service_workers='allow')
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.errors = []
        self.external = []
        self.unexpected_network = []
        self.fixture_image_requests = []
        self.fixture_link_requests = []
        self.external_link_allowed = False
        self.external_images_enabled = False
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        # Chromium can emit a request event for a CSS url() even when CSP
        # blocks it before the network. Keep Request objects to examine their
        # final failure, not merely the URL in the initial event.
        self.context.on('request', lambda req: self.external.append(req) if not req.url.startswith((BASE + '/', 'data:')) else None)
        # Independent network guard. Nothing external is allowed to leave
        # this browser context, even if the application's CSP regresses.
        # Context routing also covers requests from sandboxed child frames.
        self.context.route(EXTERNAL_HTTP, self.guard_external_request)
        self.csrf = self.context.request.get(BASE + '/api/session').json()['csrf']
        login = self.post('/api/login', {'password':os.environ['DEVSTACK_E2E_PASSWORD']})
        self.assertEqual(login.status, 200, login.text())
        self.csrf = login.json()['csrf']
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.addCleanup(lambda: self.context.tracing.stop(path=str(OUT / (self._testMethodName+'.zip'))))
        mailpit('DELETE', data={'IDs':[]})
        # Wait for Mailpit's search index, not a fixed delay.
        self.wait_total(0)

    def tearDown(self):
        self.page.screenshot(path=str(OUT / (self._testMethodName+'-last.png')), full_page=True)
        self.assertEqual(self.errors, [], 'Browser runtime errors')
        self.assert_mail_network()

    def guard_external_request(self, route):
        req = route.request
        if self.external_images_enabled and req.resource_type == 'image' and req.url in FIXTURE_IMAGES:
            self.fixture_image_requests.append(req)
            route.fulfill(status=200, content_type='image/png', body=FIXTURE_PNG)
        elif self.external_link_allowed and req.is_navigation_request() and req.resource_type == 'document' and req.url == FIXTURE_LINK:
            self.fixture_link_requests.append(req)
            route.fulfill(status=200, content_type='text/html', body='<!doctype html><title>Verified link</title><h1>Verified link</h1>')
        else:
            self.unexpected_network.append((req.url, req.resource_type))
            route.abort()

    def assert_mail_network(self):
        self.assertEqual(self.unexpected_network, [], 'Unexpected request reached the network interception boundary')
        # Allow only a browser-confirmed CSP rejection, or a specific image
        # request fulfilled by the fixture guard after explicit opt-in.
        # DNS failures, generic aborts, pending requests and successes that
        # bypassed the guard are not evidence of CSP protection.
        unexpected = [(req.url, req.failure) for req in self.external
                      if req not in self.fixture_image_requests and req not in self.fixture_link_requests and req.failure not in CSP_FAILURES]
        self.assertEqual(unexpected, [], 'External requests not proven blocked by CSP or explicitly fulfilled')

    def post(self, path, data, **kwargs):
        return self.context.request.post(BASE + path, data=data,
            headers={'X-CSRF-Token':self.csrf, 'Origin':BASE}, **kwargs)

    def wait_total(self, count):
        for _ in range(100):
            if mailpit()['total'] == count:return
            time.sleep(.1)
        self.fail(f'Mailpit did not reach {count} messages')

    def wait_notification_cycle(self):
        # Observe a new, successful run of the installed 8-second timer.
        # Never issue a burst of manual starts alongside that timer: systemd
        # correctly limits those bursts, which are not a product workflow.
        service = 'devstack-notifications.service'
        subprocess.run(['systemctl','is-active','--quiet','devstack-notifications.timer'],check=True)
        def snapshot():
            output = subprocess.check_output([
                'systemctl','show','-p','ExecMainStartTimestampMonotonic',
                '-p','ExecMainExitTimestampMonotonic','-p','ActiveState',
                '-p','Result','-p','ExecMainStatus',service],text=True)
            return dict(line.split('=',1) for line in output.splitlines() if '=' in line)
        previous = int(snapshot()['ExecMainStartTimestampMonotonic'])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = snapshot()
            if state['ActiveState'] == 'failed':
                self.fail(f'Notification collector failed: {state}')
            started = int(state['ExecMainStartTimestampMonotonic'])
            ended = int(state['ExecMainExitTimestampMonotonic'])
            if started > previous and ended >= started and state['ActiveState'] == 'inactive':
                self.assertEqual(state['Result'],'success',state)
                self.assertEqual(state['ExecMainStatus'],'0',state)
                return
            self.page.wait_for_timeout(200)
        self.fail(f'No new successful timer-driven notification collection: {snapshot()}')

    def goto(self, route):
        target=BASE + '/#/' + route
        # An in-memory project detail deliberately retains its source hash.
        # Navigating to that same URL must reload to exercise a direct entry.
        if self.page.url==target:
            self.page.reload()
        else:
            self.page.goto(target)
        expect(self.page.locator('main')).to_be_visible()

    def theme(self, theme):
        dark = self.page.locator('html').evaluate("e=>e.classList.contains('dark')")
        if dark != (theme=='dark'):
            self.page.get_by_role('button', name='Włącz jasny motyw' if dark else 'Włącz ciemny motyw').click()
        if theme=='dark':
            expect(self.page.locator('html')).to_have_class(re.compile(r'\bdark\b'))
        else:
            expect(self.page.locator('html')).not_to_have_class(re.compile(r'\bdark\b'))
        self.dismiss_visible_toasts()

    def dismiss_visible_toasts(self):
        # Layout preparation only: close real cards, including those behind
        # the frontmost one. A collector response may arrive asynchronously.
        # Do not break on an empty snapshot and then assert the entire live
        # queue stays empty: that races a legitimate new notification.
        active = self.page.locator('[data-slot="toast"]:not([data-ending-style])')
        close = active.locator('button[aria-label="Zamknij powiadomienie"]')
        deadline = time.monotonic() + 15
        empty_since = None
        while time.monotonic() < deadline:
            if not close.count():
                now = time.monotonic()
                if empty_since is None:
                    empty_since = now
                if now - empty_since >= .25:
                    self.page.mouse.move(1,1)
                    return
                self.page.wait_for_timeout(100)
                continue
            empty_since = None
            try:
                active.first.hover(timeout=3000)
                if close.count():
                    close.first.click(timeout=5000)
            except PlaywrightTimeoutError:
                # An expiring card can disappear during the hover/click.
                # An existing blocked control is still a test failure.
                if close.count():
                    raise
        self.fail('Closable toast stack did not become quiet before layout check')

    def click_layout_control(self, control):
        # Only for the layout walk, after the notification assertion. A real
        # toast may overlap a control at a narrow viewport. Close it using
        # the same UI as a user, not force=True or CSS/DOM manipulation.
        for attempt in range(3):
            self.dismiss_visible_toasts()
            try:
                control.click(timeout=5000)
                return
            except PlaywrightTimeoutError as exc:
                message = str(exc)
                toast_intercepted = 'intercepts pointer events' in message and (
                    'toast-host' in message or 'data-slot="toast"' in message
                    or 'data-slot="toast-content"' in message)
                if attempt == 2 or not toast_intercepted:
                    raise

    def shot(self, name):
        self.page.evaluate('document.fonts.ready')
        # Wait for the navigation transition before measuring the hidden drawer.
        self.page.wait_for_timeout(200)
        self.page.screenshot(path=str(OUT / (name+'.png')), full_page=True)
        self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), self.page.evaluate('innerWidth'), name)
        self.screens.append(name)

    def message_button(self, subject):
        return self.page.locator('main button').filter(has_text=subject)

    @unittest.skipUnless(os.environ.get('DEVSTACK_E2E_ISOLATED_MARIADB') == '1'
                         and os.environ.get('GITHUB_ACTIONS') == 'true'
                         and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted',
                         'Requires a disposable hosted installation with stock MariaDB and the Laravel installer')
    def test_00_laravel_isolated_mariadb_from_normal_project_form(self):
        # No shell project provisioning or fake backend. Exact fixture
        # resources live only for this disposable hosted runner.
        self.assertNotRegex(pathlib.Path('/proc/sys/kernel/osrelease').read_text().lower(), r'microsoft|wsl')
        self.assertEqual(os.environ.get('DEVSTACK_BROWSER_GROUP'), 'isolated-mariadb')
        import platform
        image = platform.freedesktop_os_release()
        self.assertEqual((image['ID'], image['VERSION_ID']), ('ubuntu', '26.04'))
        slug = 'browser-db-' + secrets.token_hex(4)
        self.goto('new')
        form = self.page.locator('#new-project-form')
        expect(form).to_be_visible()
        form.get_by_role('textbox',name='Nazwa projektu',exact=True).fill(slug)
        database = form.get_by_role('combobox',name='Baza danych',exact=True)
        expect(database).to_have_value('none')
        expect(database.locator('option[value="mariadb"]')).to_be_disabled()
        form.get_by_role('combobox',name='Framework',exact=True).select_option('laravel')
        expect(database.locator('option')).to_have_text(['SQLite', 'MariaDB'])
        database.select_option('mariadb')
        auto_ssl = form.get_by_role('switch',name='Włącz Auto SSL',exact=True)
        if not auto_ssl.is_checked():
            auto_ssl.click()
        expect(auto_ssl).to_be_checked()
        form.get_by_role('checkbox', name='Lokalna poczta testowa', exact=True).check()
        submit = form.get_by_role('button',name='Utwórz projekt',exact=True)
        # Framework selection reloads the installed starter-kit choices. Wait
        # on the real form's readiness, not the duplicate header submit.
        expect(submit).to_be_enabled(timeout=45_000)
        with self.page.expect_response(lambda r:r.url == BASE + '/api/projects' and r.request.method == 'POST') as sent:
            submit.click()
        response = sent.value
        self.assertEqual(response.status, 200)
        self.assertEqual(response.request.post_data_json['database'], 'mariadb')
        self.assertNotIn('database_transport', response.request.post_data_json)
        result = response.json()
        self.assertTrue(result['ok'])
        expected_job = result['result']['job_id']
        options = response.request.post_data_json.get('installer_options') or {}

        def installed(job_id, target):
            self.assertRegex(job_id, r'^[0-9a-f]{32}$')
            deadline = time.monotonic() + 780
            while time.monotonic() < deadline:
                current = self.context.request.get(BASE + '/api/state').json()['result']
                job = current['engine_job']
                if job and job['id'] == job_id and job['state'] in ('succeeded','failed'):
                    self.assertEqual(job['state'], 'succeeded', 'Normal Laravel installer did not verify migrations')
                    break
                self.page.wait_for_timeout(500)
            else:
                self.fail('No terminal receipt for the job created by the web form')
            return next(p for p in current['projects'] if p['slug'] == target)

        project = installed(expected_job, slug)
        self.assertIs(project['local_mail'], True)
        self.assertEqual((project['isolated_database'], project['isolated_https'], project['engine_status']),
                         (True, True, 'ready'))
        self.assertNotIn('isolated_database_owner', project)
        self.assertNotIn('isolated_database_run_boot', project)
        self.assertNotIn('password', project)
        def database_probe(target):
            for _ in range(40):
                result = self.post('/api/projects/test-db', {'slug':target}).json()
                if result.get('error') != 'Trwa inna operacja. Powtórz test połączenia za chwilę.':
                    return result
                self.page.wait_for_timeout(250)
            self.fail('Project registry still busy after publication')

        check = database_probe(slug)
        self.assertTrue(check['ok'], 'Installed API failed the scoped Unix FPM socket read/write check')
        self.assertIn('gniazdo izolowanego PHP',check['result']['message'])

        # Installed code only. The runner supplies a previous boot ID in this one
        # protected registration, never in the kernel or the live database pin.
        def fixture(step):
            result = subprocess.run(['/usr/bin/sudo', '-n', '/usr/bin/python3', '-I', '-S', '-B', '-',
                                     step, slug, expected_job], text=True, capture_output=True, timeout=60, input=r"""
import hashlib, json, os, pathlib, re, secrets, subprocess, sys, time, uuid
sys.pycache_prefix = '/dev/null'
sys.path.insert(0, '/opt/devstack/daemon')
import devstackd as d
import project_pilot as pilot
from project_lifecycle import stop_component, unit_state
from project_isolation_preflight import read_control_json as read
from project_registered_executor import runtime_invocation

step, slug, owner = sys.argv[1:]
assert re.fullmatch('browser-db-[0-9a-f]{8}', slug) and re.fullmatch('[0-9a-f]{32}', owner)
assert not re.search('microsoft|wsl', os.uname().release, re.I)
boot = pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip()
previous = str(uuid.uuid5(uuid.NAMESPACE_DNS, slug + '.test'))
assert previous != boot
intent = 'isolated_database_run_boot'
failed, legacy = slug + '-failed', slug + '-legacy'
held = d._held_database_path(failed)
proof = None

def starts(unit):
    # Only PID 1's UNIT_STARTED metadata, never journal messages.
    raw = subprocess.check_output(['/usr/bin/journalctl', '-b', '-q', '--no-pager', '-o', 'json',
        '--output-fields=INVOCATION_ID', '_PID=1', 'UNIT=' + unit,
        'MESSAGE_ID=39f53479d3a045ac8e11786248231fbf'], timeout=5)
    return [json.loads(row)['INVOCATION_ID'] for row in raw.splitlines()]

def absent():
    for part in (pair.php, pair.http):
        deadline = time.monotonic() + 4
        while unit_state(part) != 'absent' or os.path.lexists(pilot.runtime_dir(key, part.kind)):
            assert time.monotonic() < deadline
            time.sleep(.1)
    assert pair.status() == 'stopped'

with pilot.registry_lock():
    state = read(d.STATE_FILE)
    spec, key, account = pilot.registered(slug)
    assert account.pw_uid == int(os.environ['SUDO_UID']) > 0
    assert d._registered_isolated_database(slug, project_id=key)['reservation_id'] == owner
    project = state[slug]
    assert project['domain'] == slug + '.test' and 'isolation_publish_pending' not in project
    assert d.isolated_route_matches(slug, key, d.project_host_configs(slug, project, key)[1])
    assert not d.engine_busy() and not d.managed_services.action_pending()
    pair = pilot.pair_for(spec, key)
    if step == 'negative':
        assert project[intent] == boot and pair.status() == 'running'
        php = runtime_invocation(pair.php.unit)
        with pair.locked():
            stop_component(pair.http)
        assert pair.status() == 'degraded'
        counts_before = [len(starts(unit)) for unit in pair.units]
        for stamp in (previous, boot):
            project[intent] = stamp
            d.write_json_atomic(d.STATE_FILE, state)
            snapshot = {}
            d.recover_registered_mariadb_sites(snapshot)
            assert (key, owner) in snapshot['attempted'] and read(d.STATE_FILE) == state
            if stamp == previous:
                assert pair.status() == 'degraded' and runtime_invocation(pair.php.unit) == php
                assert pair.stop() == 'stopped'
            absent()
        assert [len(starts(unit)) for unit in pair.units] == counts_before
    elif step == 'seed':
        absent()
        assert project[intent] == boot
        project[intent] = previous
        d.write_json_atomic(d.STATE_FILE, state)
    elif step == 'waiting':
        absent()
        assert project[intent] == previous
    elif step == 'restored':
        assert project[intent] == boot
        with d._isolated_mariadb_pin() as (_, witness):
            d._require_project_fpm_database(slug, key, witness)
    elif step == 'stop':
        assert project[intent] == boot and pair.status() == 'running'
        assert pilot.control('stop', slug)['status'] == 'stopped'
        assert read(d.STATE_FILE)[slug][intent] is None
        absent()
    elif step == 'dark':
        assert project[intent] is None
        absent()
    elif step in ('fail', 'retained'):
        assert project[intent] is None and failed not in state
        absent()
        assert not os.path.lexists(d.ENGINE_DB_FILE)
        if step == 'fail':
            # Enter at the reservation boundary with an already occupied
            # synthetic destination. The real developer scaffold must refuse it.
            prior = read(d.ENGINE_JOB_FILE, confidential=True)
            assert prior['id'] == owner and prior['state'] == 'succeeded' and prior['slug'] == slug
            assert not os.path.lexists(held) and failed not in read(d.SECRET_FILE, confidential=True)
            occupied = pathlib.Path(account.pw_dir) / 'projects' / failed
            assert occupied.resolve(strict=True) == occupied and occupied.stat().st_uid == account.pw_uid
            assert occupied.is_dir() and not any(occupied.iterdir())
            request = dict(slug=failed, engine='laravel', webroot='public', database=True,
                           https=True, database_transport='isolated-unix')
            job = dict(id=secrets.token_hex(16), project_id=d.new_project_id(state), action='create',
                       engine='laravel', slug=failed, installer_uid=account.pw_uid, request=request)
            job.update(state='preparing', message='CI')
            d.write_json_atomic(d.ENGINE_JOB_FILE, job)
            name, user, password = d.reserve_engine_database(job, isolated=True)
            original = read(d.ENGINE_DB_FILE, confidential=True)
            raw = d.ENGINE_DB_FILE.read_bytes()
            d.start_engine_phase(job, 'scaffolding', 'scaffold', [failed, 'none', 'mariadb'], 'CI',
                dict(url='https://' + failed + '.test', database_transport='isolated-unix',
                     db_name=name, db_user=user, db_password=password, installer_options={}))
            deadline = time.monotonic() + 30
            while d.engine_busy() and time.monotonic() < deadline:
                d.poll_engine_results()
                time.sleep(.1)
            terminal = read(d.ENGINE_JOB_FILE, confidential=True)
            assert terminal['state'] == 'failed' and terminal['slug'] == failed and terminal['log']
            assert terminal['id'] == job['id'] == original['id'] and terminal['engine'] == 'laravel'
            assert terminal['project_id'] == job['project_id'] and terminal['installer_uid'] == account.pw_uid
            assert not os.path.lexists(d.ENGINE_DB_FILE) and d.engine_database_record(job, confidential=True) == original
            assert held.read_bytes() == raw
        claim = read(held, confidential=True)
        assert claim['slug'] == failed and claim['phase'] == 'ready' and claim['transport'] == 'isolated-unix'
        assert claim['installer_uid'] == account.pw_uid and claim['project_id'] != key and claim['id'] != owner
        with d._isolated_mariadb_pin(expected=claim['socket_witness']):
            credentials = read(d.SECRET_FILE, confidential=True)
            assert failed not in credentials and failed not in read(d.STATE_FILE)
            assert claim['password'] != credentials[slug]['password']
            if step == 'retained':
                other = state[legacy]
                assert other['isolated_database_owner'] not in (claim['id'], owner)
                assert other['project_id'] not in (key, claim['project_id'])
                assert other['engine_status'] == 'ready' and other['database'] is True
                assert (other['db_name'], other['db_user']) == d._isolated_db_identifiers(legacy)
                assert other['db_name'] != claim['name'] and other['db_user'] != claim['user']
                assert credentials[legacy]['password'] != claim['password']
        proof = hashlib.sha256(held.read_bytes()).hexdigest()
    else:
        raise ValueError('unknown fixture stage')
    counts = []
    for unit in (*pair.units, 'mariadb.service'):
        events = starts(unit)
        assert events and len(events) == len(set(events))
        if step == 'restored':
            assert events[-1] == runtime_invocation(unit)
        counts.append(len(events))
    print(json.dumps([counts, proof]))
""")
            self.assertTrue(result.returncode == 0 and 'recovery deferred' not in result.stderr,
                            'Installed MariaDB fixture refused stage ' + step)
            return json.loads(result.stdout)

        name = slug + '.test'
        # The installed API test is not a PHP-FPM query. In this disposable
        # project only, exercise Laravel's real scoped PDO connection from a
        # temporary owned PHP entry point, then remove exactly that file.
        root = pathlib.Path.home() / 'projects' / slug
        self.assertEqual(root.resolve(strict=True), root)
        self.assertEqual(root.stat().st_uid, os.geteuid())
        routes = root / 'routes' / 'web.php'
        fd = os.open(routes, os.O_RDWR | os.O_NOFOLLOW)
        route = 'devstack-db-' + secrets.token_hex(8)
        code = (r"""
\Illuminate\Support\Facades\Route::get('/__FIXTURE_ROUTE__', static function () {
    $pdo = \Illuminate\Support\Facades\DB::connection('mariadb')->getPdo();
    if ((int) $pdo->query('SELECT COUNT(*) FROM migrations')->fetchColumn() < 1) { abort(500); }
    $pdo->exec('CREATE TEMPORARY TABLE devstack_fpm_acceptance (v INTEGER NOT NULL)');
    $pdo->exec('INSERT INTO devstack_fpm_acceptance VALUES (73)');
    if ((int) $pdo->query('SELECT v FROM devstack_fpm_acceptance')->fetchColumn() !== 73) { abort(500); }
    $pdo->exec('DROP TEMPORARY TABLE devstack_fpm_acceptance');
    if (request()->boolean('mail')) {
        if (config('mail.default') !== 'smtp' || config('mail.mailers.smtp.host') !== '127.0.0.1' ||
            (int) config('mail.mailers.smtp.port') !== 1025) { abort(500); }
        \Illuminate\Support\Facades\Mail::raw('DevStack mail and MariaDB', static function ($message) {
            $message->to('acceptance@example.test')->subject('__FIXTURE_ROUTE__');
        });
    }
    return 'ISOLATED_LARAVEL_DB=PASS';
});
""").replace('__FIXTURE_ROUTE__', route).encode()
        with os.fdopen(fd, 'r+b') as file:
            self.assertEqual(os.fstat(file.fileno()).st_uid, os.geteuid())
            original = file.read(1 << 20)
            self.assertTrue(original.startswith(b'<?php') and b'?>' not in original and len(original) < (1 << 20))
            file.write(code)
            file.flush()
            def assert_pdo_inside_fpm(*, mail=False):
                # Match normal Laravel's public/index.php route, not a second
                # PHP file. Standard local CA, host, and no redirect fallback.
                page = subprocess.run(['/usr/bin/curl','--silent','--show-error','--fail','--max-time','15',
                                       '--resolve',name+':443:127.0.0.1','https://' + name + '/' + route +
                                       ('?mail=1' if mail else '')],
                                      capture_output=True, check=True, timeout=16)
                self.assertTrue(page.stdout == b'ISOLATED_LARAVEL_DB=PASS',
                                'Isolated Laravel FPM did not run the scoped MariaDB probe')

            def invocation(service):
                return subprocess.check_output(['/usr/bin/systemctl','show','--property=InvocationID',
                                                '--value',service], text=True, timeout=4).strip()

            def stop_database():
                stopped = self.post('/api/services/control', {'service':'mariadb','action':'stop','confirmed':True})
                self.assertEqual(stopped.status, 200)
                self.assertTrue(stopped.json()['result']['accepted'])
                for _ in range(120):
                    status = self.context.request.get(BASE + '/api/services/status')
                    self.assertEqual(status.status, 200, 'Core must remain available while optional MariaDB is down')
                    s = status.json()['result']
                    if s['services']['mariadb'] == 'inactive' and not s['service_action_pending']:
                        break
                    self.page.wait_for_timeout(250)
                else:
                    self.fail('Optional MariaDB stop was not confirmed')
                self.assertEqual(invocation('devstackd.service'),core)
                self.assertFalse(self.post('/api/projects/test-db',{'slug':slug}).json()['ok'])

            def http_status():
                outage = subprocess.run(['/usr/bin/curl','--silent','--max-time','8',
                                         '--resolve',name+':443:127.0.0.1','--output','/dev/null',
                                         '--write-out','%{http_code}','https://' + name + '/' + route],
                                        capture_output=True, check=True, timeout=9)
                return outage.stdout

            def start_database():
                started = self.post('/api/services/control', {'service':'mariadb','action':'start','confirmed':True})
                self.assertEqual(started.status, 200)
                self.assertTrue(started.json()['result']['accepted'])
                for _ in range(160):
                    s = self.context.request.get(BASE + '/api/services/status').json()['result']
                    current = invocation('mariadb.service')
                    if (s['services']['mariadb'] == 'active' and not s['service_action_pending']
                            and re.fullmatch(r'[0-9a-f]{32}', current) and current != before
                            and self.post('/api/projects/test-db',{'slug':slug}).json()['ok']):
                        break
                    self.page.wait_for_timeout(250)
                else:
                    self.fail('Registered isolated FPM did not bind the replacement MariaDB invocation')
                self.assertEqual(invocation('devstackd.service'),core)

            def restart_core_while_dark(database):
                old = invocation('devstackd.service')
                subprocess.run(['/usr/bin/sudo', '-n', '/usr/bin/systemctl', 'restart', 'devstackd.service'],
                               capture_output=True, check=True, timeout=40)
                new = invocation('devstackd.service')
                self.assertTrue(re.fullmatch('[0-9a-f]{32}', new) and new != old)
                # Type=simple can be active before the first RPC. Observe two
                # complete recovery intervals after the first successful read.
                for _ in range(60):
                    if self.context.request.get(BASE + '/api/services/status', timeout=5000).status == 200:
                        break
                    self.page.wait_for_timeout(250)
                else:
                    self.fail('Core did not resume after restart')
                self.page.wait_for_timeout(7500)
                status = self.context.request.get(BASE + '/api/services/status', timeout=5000).json()['result']
                self.assertEqual(status['services']['mariadb'], database)
                self.assertFalse(status['service_action_pending'])
                self.assertEqual(invocation('devstackd.service'), new)
                self.assertFalse(self.post('/api/projects/test-db', {'slug':slug}).json()['ok'])
                self.assertIn(http_status(), (b'502', b'503', b'504'))
                return new

            before = invocation('mariadb.service')
            core = invocation('devstackd.service')
            self.assertRegex(before, r'^[0-9a-f]{32}$')
            self.assertRegex(core, r'^[0-9a-f]{32}$')
            try:
                assert_pdo_inside_fpm(mail=True)
                self.wait_total(1)
                self.assertEqual(mailpit()['messages'][0]['Subject'], route)
                stop_database()
                self.assertIn(http_status(), (b'500', b'502', b'503', b'504'),
                              'Registered FPM must not succeed while the optional endpoint is down')
                start_database()
                assert_pdo_inside_fpm()

                # Preserve the running-pair rebind above. Only now simulate a
                # previous boot, with both real transient units collected.
                self.page.goto('about:blank')
                before = invocation('mariadb.service')
                baseline, _ = fixture('negative')
                stop_database()
                self.assertEqual(fixture('seed')[0], baseline)
                core = restart_core_while_dark('inactive')
                self.assertEqual(fixture('waiting')[0], baseline)
                start_database()
                assert_pdo_inside_fpm()
                self.page.wait_for_timeout(7500)
                recovered = [count + 1 for count in baseline]
                self.assertEqual(fixture('restored')[0], recovered)
                self.assertEqual(invocation('devstackd.service'), core)
                assert_pdo_inside_fpm()
                self.assertEqual(fixture('stop')[0], recovered)
                restart_core_while_dark('active')
                self.assertEqual(fixture('dark')[0], recovered)
            finally:
                file.seek(0)
                self.assertTrue(file.read(len(original)+len(code)+1) == original+code,
                                'Fixture route changed concurrently; will not overwrite it')
                file.truncate(len(original))

        # The directory belongs to this runner and must stay empty. A refused
        # retry must be due to the protected claim, not this directory.
        failed, legacy = slug + '-failed', slug + '-legacy'
        occupied = root.parent / failed
        occupied.mkdir(mode=0o700)
        _, digest = fixture('fail')
        self.assertTrue(isinstance(digest, str) and len(digest) == 64)
        occupied.rmdir()
        selection = dict(database=True, https=True, webroot='public', engine='laravel', starter_kit='none')
        for choice in ({'engine':'none', 'database':'none'}, {'database':'mariadb'}, {'database':True}):
            retry = dict(selection, **choice, slug=failed, name=failed, domain=failed + '.test')
            refused = self.post('/api/projects', retry)
            self.assertEqual(refused.status, 422)
            self.assertTrue(refused.json().get('error') == 'Ten projekt ma zachowaną rezerwację MariaDB.')
            self.assertFalse(os.path.lexists(occupied))
        for engine, https in (('none', True), ('laravel', False)):
            for value in (True, 'mariadb'):
                invalid = dict(selection, engine=engine, database=value, https=https,
                               slug=legacy, name=legacy, domain=legacy + '.test')
                refused = self.post('/api/projects', invalid)
                self.assertEqual(refused.status, 422)
                self.assertIn('MariaDB wymaga Laravel', refused.json()['error'])
                self.assertFalse(os.path.lexists(root.parent / legacy))
        # A legacy Boolean request must reserve another isolated schema,
        # leaving the failed project's private reservation untouched.
        if 'assets' in options:
            selection['installer_options'] = {'assets':'no'}
        created = self.post('/api/projects', dict(selection, slug=legacy, name=legacy, domain=legacy + '.test'))
        self.assertEqual(created.status, 200)
        neighbor = installed(created.json()['result']['job_id'], legacy)
        self.assertTrue(neighbor['database'] and neighbor['isolated_https'] and neighbor['isolated_database'])
        self.assertTrue(database_probe(legacy)['ok'])
        final_counts, retained = fixture('retained')
        self.assertTrue(retained == digest, 'Second installer changed the retained claim')
        self.assertEqual(final_counts, recovered)
        # A failed installer never owns the pre-existing directory. Its
        # verified SQL reservation can be reconciled separately, even after
        # an unrelated successful scaffold has replaced the current job.
        cleanup = ['/usr/bin/sudo', '-n', '/usr/bin/python3', '-ISB',
                   '/opt/devstack/scripts/cleanup-failed-db.py', failed]
        preview = subprocess.run(cleanup, capture_output=True, text=True, timeout=30, check=True)
        release = re.search(r'--confirm ([a-f0-9]{64})\s*$', preview.stdout)
        self.assertIsNotNone(release)
        refused = subprocess.run([*cleanup, '--confirm', 'invalid'], capture_output=True, timeout=30)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(fixture('retained')[1], digest)
        subprocess.run([*cleanup, '--confirm', release[1]], capture_output=True, check=True, timeout=60)
        self.assertFalse(os.path.lexists(occupied))
        self.assertNotEqual(subprocess.run(cleanup, capture_output=True, timeout=30).returncode, 0)

        # The stopped pair and its files belong only to this random project
        # on a disposable runner. A stale revision or missing file consent
        # must leave both the project and directory intact.
        def projects():
            return {p['slug']: p for p in self.context.request.get(BASE + '/api/state').json()['result']['projects']}

        revision = projects()[slug]['deletion_revision']
        self.assertRegex(revision, '^[0-9a-f]{64}$')
        payload = dict(slug=slug, confirmation=slug, delete_database=True, delete_files=True,
                       confirm_files=slug, deletion_revision=revision)
        stale = ('f' if revision[0] != 'f' else 'e') + revision[1:]
        for invalid in (dict(payload, confirm_files=''), dict(payload, deletion_revision=stale)):
            self.assertFalse(self.post('/api/projects/delete', invalid).json()['ok'])
            self.assertEqual(projects()[slug]['deletion_revision'], revision)
            self.assertTrue(routes.is_file())
        self.goto('project/' + slug)
        self.page.get_by_role('button', name='Usuń projekt z DevStack', exact=True).click()
        self.page.get_by_role('checkbox', name=re.compile('Potwierdzam trwałe usunięcie bazy MariaDB')).check()
        self.page.get_by_role('checkbox', name=re.compile('Usuń trwale cały katalog')).check()
        self.page.get_by_label('Wpisz identyfikator projektu ' + slug, exact=True).fill(slug)
        remove = self.page.get_by_role('button', name='Usuń projekt i pliki', exact=True)
        expect(remove).to_be_disabled()
        self.page.get_by_label('Aby usunąć pliki, wpisz ponownie ' + slug, exact=True).fill(slug)
        with self.page.expect_response(lambda r:r.url == BASE + '/api/projects/delete', timeout=60_000) as sent:
            remove.click()
        self.assertEqual(sent.value.request.post_data_json, payload)
        self.assertTrue(sent.value.json()['ok'], sent.value.json().get('error'))
        expect(self.page).to_have_url(BASE + '/#/projects')
        self.assertFalse(os.path.lexists(root))
        after = projects()
        self.assertNotIn(slug, after)
        self.assertIn(legacy, after)
        self.assertTrue(database_probe(legacy)['ok'])

    def test_01_real_project_and_all_views(self):
        response = self.post('/api/projects', dict(slug='browser-fixture', name='Browser fixture', domain='browser-fixture.test', webroot='public', database='none', https=True, local_mail=True, engine='none', starter_kit='none', installer_options={}))
        self.assertEqual(response.status, 200, response.text())
        # Simulate an existing manually provisioned project with actual Composer
        # installed-metadata format. The installed daemon reads it as this user.
        metadata = pathlib.Path.home() / 'projects/browser-fixture/vendor/composer/installed.json'
        metadata.parent.mkdir(parents=True, exist_ok=True)
        metadata.write_text(json.dumps({'packages':[{'name':'laravel/framework','version':'v13.42.0'}]}))
        # Verify the actual daemon RPC before exercising client-side search.
        state = self.context.request.get(BASE + '/api/state')
        self.assertEqual(state.status, 200, state.text())
        project = next(p for p in state.json()['result']['projects'] if p['slug']=='browser-fixture')
        self.assertEqual(project.get('detected_framework'), {'name':'Laravel','version':'13.42.0'},
                         'Installed daemon did not return the Composer version')
        self.goto('projects')
        search = self.page.get_by_role('searchbox',name='Szukaj projektów',exact=True)
        search.fill('laravel 13.42')
        row = self.page.locator('main button').filter(has_text='Browser fixture')
        expect(row.get_by_text('Laravel 13.42.0',exact=True)).to_be_visible()
        search.fill('does-not-exist.test')
        expect(self.page.get_by_text('Brak projektów pasujących do wyszukiwania.',exact=True)).to_be_visible()
        self.page.get_by_role('button',name='Wyczyść wyszukiwanie projektów',exact=True).click()
        expect(search).to_have_value('')
        search.fill('browser-fixture.test')
        expect(row).to_be_visible()
        search.fill('')
        metadata.write_text(json.dumps({'packages':[{'name':'laravel/framework','version':'v13.43.0'}]}))
        state = self.context.request.get(BASE + '/api/state')
        self.assertEqual(state.status, 200, state.text())
        project = next(p for p in state.json()['result']['projects'] if p['slug']=='browser-fixture')
        self.assertEqual(project.get('detected_framework'), {'name':'Laravel','version':'13.43.0'})
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(row.get_by_text('Laravel 13.43.0',exact=True)).to_be_visible()
        # Seed a project using the former two-field API, then open and save it
        # using the single editor. The real helper must retain both rule types.
        flux = (r'location ~* ^/flux/flux\.js$ {'
                ' expires off; try_files $uri $uri/ /index.php?$query_string; }')
        legacy = self.post('/api/config', {'slug':'browser-fixture','overrides':'client_max_body_size 64m;','extra_locations':flux})
        self.assertEqual(legacy.status, 200, legacy.text())
        self.goto('projects')
        self.page.locator('main button').filter(has_text='Browser fixture').click()
        editor = self.page.get_by_role('textbox',name='Dodatkowe reguły Nginx',exact=True)
        expect(editor).to_have_count(1)
        legacy_rules = legacy.json()['result']
        expect(editor).to_have_value(legacy_rules['overrides'] + '\n\n' + legacy_rules['extra_locations'])
        expect(self.page.get_by_text('Dodatkowe reguły — location /',exact=True)).to_have_count(0)
        expect(self.page.get_by_text('Dodatkowe lokalizacje zasobów JS/CSS',exact=True)).to_have_count(0)
        editor.fill('client_max_body_size 128m;\n\n' + flux)
        self.page.get_by_role('button',name='Sprawdź i zastosuj',exact=True).click()
        expect(self.page.locator('[data-slot="toast"]').filter(has_text='Konfiguracja przetestowana')).to_be_visible()
        expected_rules = 'client_max_body_size 128m;\n\n' + legacy_rules['extra_locations']
        expect(editor).to_have_value(expected_rules)
        invalid = self.post('/api/config', {'slug':'browser-fixture','rules':'include /etc/shadow;'})
        self.assertEqual(invalid.status,422)
        # Verify actual persisted state and the generated vhost, independent
        # of the React draft. An invalid edit must not change either region.
        persisted = self.context.request.get(BASE + '/api/state').json()['result']
        saved = next(p for p in persisted['projects'] if p['slug']=='browser-fixture')
        self.assertEqual(saved['overrides'], 'client_max_body_size 128m;')
        self.assertEqual(saved['extra_locations'], legacy_rules['extra_locations'])
        self.assertIn('client_max_body_size 128m;', saved['nginx_config'])
        self.assertIn('location ~* ^/flux/', saved['nginx_config'])
        self.goto('projects')
        self.page.locator('main button').filter(has_text='Browser fixture').click()
        expect(editor).to_have_value(expected_rules)
        long_slug='long-'+'a'*35
        response=self.post('/api/projects',dict(slug=long_slug,name='A'*70,domain=long_slug+'.test',webroot='public',database='none',https=False,local_mail=False,engine='none',starter_kit='none',installer_options={}))
        self.assertEqual(response.status,200,response.text())
        # This second layout fixture was created outside the browser UI.
        # Its PHP-FPM pool is activated by a deferred reload. A background
        # /api/state poll can be interrupted by that reload, and the next
        # regular poll is not guaranteed to finish before the first layout
        # assertion. Observe the actual pool readiness, then load the real
        # project list afresh rather than rely on the 30-second polling phase.
        pool = pathlib.Path('/run/php') / ('devstack-' + long_slug + '.sock')
        deadline = time.monotonic() + 30
        while not pool.is_socket() and time.monotonic() < deadline:
            time.sleep(.2)
        self.assertTrue(pool.is_socket(), 'Long-name fixture PHP-FPM pool did not become ready')
        self.goto('projects')
        expect(self.page.locator('main button').filter(has_text='A'*70)).to_be_visible()
        send(HTML_SUBJECT, HTML)
        self.wait_total(1)
        self.dismiss_visible_toasts()
        for width in [640, 853, 1024, 1280, 1920]:
            self.page.set_viewport_size({'width':width, 'height':950})
            for theme in ['light','dark']:
                self.goto('dashboard');self.theme(theme)
                header_origin = None
                for route in ['dashboard','projects','new','mail','settings']:
                    with self.subTest(width=width, theme=theme, route=route):
                        self.goto(route)
                        self.dismiss_visible_toasts()
                        prefix=f'{width}-{theme}-'
                        if route=='mail':expect(self.message_button(HTML_SUBJECT)).to_be_visible()
                        if route=='new':self.page.get_by_role('combobox',name='Framework',exact=True).select_option('none')
                        self.shot(prefix+route)
                        # All primary views use the same title origin and
                        # page width, including on platforms with classic scrollbars.
                        header = self.page.locator('[data-slot="page-header"]')
                        expect(header).to_have_count(1)
                        expect(self.page.locator('main h1')).to_have_count(1)
                        origin = header.evaluate('e=>{const r=e.getBoundingClientRect();return [r.x,r.y+scrollY,r.width]}')
                        if header_origin is None:
                            header_origin = origin
                        else:
                            for expected, actual in zip(header_origin, origin):
                                self.assertAlmostEqual(expected, actual, delta=1, msg=prefix+route)
                        self.assertTrue(self.page.locator('main footer').evaluate("""e=>{const padding=parseFloat(getComputedStyle(e.closest('main')).paddingBottom);return e.getBoundingClientRect().bottom+scrollY+padding>=innerHeight-2}"""), prefix+route+' footer')
                        if route=='mail':
                            expect(header.get_by_role('button',name='Konfiguracja poczty')).to_be_visible()
                            expect(header.get_by_role('button',name='Opróżnij',exact=True)).to_be_visible()
                        if route=='settings':
                            expect(header.get_by_role('navigation',name='Kategorie ustawień')).to_be_visible()
                        if route=='dashboard':
                            self.page.locator('main button').filter(has_text='Nginx').click()
                            self.shot(prefix+'service-dialog')
                            self.page.locator('dialog:modal').get_by_role('button',name='Zamknij',exact=True).click()
                        if route=='projects':
                            self.page.locator('main button').filter(has_text='Browser fixture').click()
                            expect(self.page.get_by_role('heading',name='Browser fixture',exact=True)).to_be_visible()
                            self.shot(prefix+'project')
                            config=self.page.get_by_role('button',name=re.compile('pełną konfigurację'))
                            if config.get_attribute('aria-expanded')!='true':
                                self.click_layout_control(config)
                            expect(config).to_have_attribute('aria-expanded','true')
                            self.shot(prefix+'project-nginx')
                            self.goto('projects')
                            self.page.locator('main button').filter(has_text='A'*70).click()
                            self.shot(prefix+'project-long-name')
                        if route=='new':
                            self.page.get_by_role('combobox',name='Framework',exact=True).select_option('laravel')
                            expect(self.page.get_by_role('combobox',name='Technologia frontendowa')).to_be_enabled(timeout=60000)
                            self.page.get_by_role('combobox',name='Technologia frontendowa').select_option('livewire')
                            self.shot(prefix+'new-laravel')
                        if route=='mail':
                            self.page.get_by_role('button',name='Konfiguracja poczty').click()
                            self.page.get_by_text('Istniejący projekt Laravel (.env)',exact=True).click()
                            self.shot(prefix+'mail-settings')
                            self.page.get_by_role('button',name='Zamknij konfigurację').click()
                            self.message_button(HTML_SUBJECT).click()
                            expect(self.page.frame_locator('iframe[title="Podgląd wiadomości HTML"]').get_by_role('heading',name='Potwierdzenie rezerwacji')).to_be_visible()
                            self.shot(prefix+'mail-html')
                            self.page.get_by_role('button',name='Tekst',exact=True).click();self.shot(prefix+'mail-text')
                            self.page.get_by_role('button',name='Źródło HTML',exact=True).click();self.shot(prefix+'mail-source')
                        if route=='settings':
                            for label in ['Środowisko','Instalatory','Windows','Widżety','Powiadomienia','Bezpieczeństwo']:
                                self.page.get_by_role('navigation',name='Kategorie ustawień').get_by_role('button',name=label,exact=True).click()
                                if label=='Instalatory':
                                    expect(self.page.locator('section[aria-label="Instalatory"]').get_by_text('Odczytywanie…',exact=True)).to_be_hidden(timeout=60000)
                                self.shot(prefix+'settings-'+label)
        self.goto('dashboard');self.page.reload()
        expect(self.page.locator('html')).to_have_class(re.compile(r'\bdark\b'))

    def test_01b_wsl_ca_button_installs_only_public_ca(self):
        # The existing browser fixture already trusts the CA under another
        # nickname. Exercise the real authenticated button and fixed helper,
        # without touching the Windows download or duplicating the CA.
        self.goto('settings')
        self.page.get_by_role('navigation', name='Kategorie ustawień').get_by_role('button', name='Bezpieczeństwo', exact=True).click()
        expect(self.page.get_by_role('button', name='Pobierz publiczny certyfikat CA (.cer)')).to_be_visible()
        before = self.context.request.get(BASE + '/api/ca').body()
        fingerprint = self.context.request.get(BASE + '/api/ca/info').json()['result']['sha256']
        rejected = self.post('/api/ca/wsl', {'path': '/var/lib/devstack/ca/rootCA-key.pem'})
        self.assertEqual(rejected.status, 422)
        no_csrf = self.context.request.post(BASE + '/api/ca/wsl', data={})
        self.assertEqual(no_csrf.status, 403)
        button = self.page.get_by_role('button', name='Skopiuj do WSL', exact=True)
        expect(button).to_be_enabled()
        with self.page.expect_response(lambda r: r.url.endswith('/api/ca/wsl') and r.request.method == 'POST') as pending:
            button.click()
        result = pending.value
        self.assertEqual(result.status, 200, result.text())
        self.assertEqual(result.json()['result']['sha256'], fingerprint)
        expect(self.page.get_by_text(re.compile('Certyfikat CA DevStack jest (juz )?zaufany w WSL\\.'))).to_be_visible()
        self.assertEqual(self.context.request.get(BASE + '/api/ca').body(), before)
        # Reuse the same real button scenario for the persistent operation.
        # The response must allocate one journal ID; the visible toast is
        # linked to that exact ID rather than creating a second event.
        event_id = result.json()['result']['notification_id']
        self.assertRegex(event_id, r'^op-[a-f0-9]{32}$')
        ca_toast = self.page.locator('[data-slot="toast"]').filter(
            has_text=re.compile(r'Certyfikat CA DevStack jest (juz )?zaufany w WSL\.'))
        expect(ca_toast).to_have_count(1)
        # The global bell and settings category are both in <header>
        # elements. The bell controls the actual history popover via
        # aria-controls; the category button has aria-pressed instead.
        bell = self.page.get_by_role('button', name='Powiadomienia', exact=True).and_(
            self.page.locator('button[aria-label="Powiadomienia"][aria-controls][aria-expanded]'))
        expect(bell).to_have_count(1)
        bell.click()
        history = self.page.get_by_role('region', name='Historia powiadomień')
        expect(history).to_be_visible()
        expect(history).to_have_attribute('id', bell.get_attribute('aria-controls'))
        event = history.locator('[data-notification-id="' + event_id + '"]')
        expect(event).to_have_count(1)
        expect(event.get_by_text('Certyfikat CA w WSL', exact=True)).to_be_visible()
        expect(event.locator('[aria-label="Nieprzeczytane"]')).to_have_count(1)
        history.get_by_role('button', name='Zamknij historię').click()
        # The actual close button must be usable even if an unrelated
        # automatic notice has arrived in front of this operation toast.
        self.page.locator('[data-slot="toast"]:not([data-ending-style])').first.hover()
        close = ca_toast.get_by_role('button', name='Zamknij powiadomienie')
        expect(close).to_be_visible()
        close.click()
        expect(ca_toast).to_have_count(0, timeout=5000)
        bell.click()
        expect(history).to_be_visible()
        expect(event).to_have_count(1)
        expect(event.locator('[aria-label="Nieprzeczytane"]')).to_have_count(0, timeout=10000)
        expect(history.locator('[data-notification-id]').filter(has_text='Certyfikat CA w WSL')).to_have_count(1)

    def test_02_mail_rendering_download_search_pagination_and_deletion(self):
        for i in range(42):send(f'Pagination fixture {i:02}')
        send(HTML_SUBJECT, HTML)
        self.wait_total(43)
        self.goto('mail')
        # Regression: verify mail rendering and the external image guard
        # while the main document really is controlled by the PWA worker.
        self.page.wait_for_function("navigator.serviceWorker.controller !== null")
        self.assertEqual(self.page.evaluate('caches.keys()'),[])
        expect(self.page.get_by_text('1–40 / 43',exact=True)).to_be_visible()
        for theme in ['light','dark']:
            self.theme(theme)
            self.shot('853-'+theme+'-mail-populated')
        single=self.page.get_by_role('checkbox',name='Zaznacz: '+HTML_SUBJECT,exact=True)
        single.check()
        self.assertTrue(self.page.get_by_role('checkbox',name='Zaznacz wszystkie wiadomości na stronie',exact=True).evaluate('e=>e.indeterminate'))
        single.uncheck()
        self.page.get_by_role('button',name='Dalej',exact=True).click()
        expect(self.page.get_by_text('41–43 / 43',exact=True)).to_be_visible()
        self.page.get_by_role('button',name='Wstecz',exact=True).click()
        self.message_button(HTML_SUBJECT).click()
        expect(self.page.frame_locator('iframe[title="Podgląd wiadomości HTML"]').get_by_role('heading',name='Potwierdzenie rezerwacji')).to_be_visible()
        article=self.page.locator('article')
        iframe = article.locator('iframe[title="Podgląd wiadomości HTML"]')
        expect(iframe).to_have_attribute('sandbox','allow-popups allow-popups-to-escape-sandbox')
        expect(iframe).to_have_attribute('referrerpolicy','no-referrer')
        preview = self.page.frame_locator('iframe[title="Podgląd wiadomości HTML"]')
        expect(preview.get_by_role('cell',name='123,45 zł')).to_be_visible()
        expect(preview.locator('strong').filter(has_text='Łukasz')).to_be_visible()
        expect(preview.locator('script,iframe,svg,math,form,base,link,meta[http-equiv]')).to_have_count(0)
        expect(preview.locator('a[href]')).to_have_count(1)
        expect(preview.locator('a.mail-button')).to_have_attribute('href',FIXTURE_LINK)
        expect(preview.locator('a.mail-button')).to_have_attribute('target','_blank')
        expect(preview.locator('a.mail-button')).to_have_attribute('rel','noopener noreferrer')
        expect(preview.get_by_text('Niedozwolony link',exact=True)).to_have_attribute('aria-disabled','true')
        expect(preview.locator('a.mail-button')).to_have_css('background-color','rgb(22, 22, 22)')
        expect(preview.locator('a.mail-button')).to_have_css('color','rgb(255, 255, 255)')
        expect(preview.locator('body')).to_have_css('background-color','rgb(248, 250, 252)')
        expect(preview.locator('.mail-card')).to_have_css('background-color','rgb(255, 255, 255)')
        logo=preview.locator('img[alt="Fixture logo"]')
        expect(logo).to_have_attribute('src',re.compile('^data:image/png;base64,'))
        expect(logo).to_be_visible()
        for _ in range(50):
            if logo.evaluate('e=>e.complete&&e.naturalWidth===1'):break
            self.page.wait_for_timeout(100)
        self.assertTrue(logo.evaluate('e=>e.complete&&e.naturalWidth===1'))
        expect(preview.locator('img[alt="Remote"]')).not_to_have_attribute('src',re.compile('.+'))
        self.assertTrue(iframe.evaluate('e=>e.contentDocument===null'))
        self.assertIsNone(self.page.evaluate('window.mailAttack'))
        self.assert_mail_network()
        self.assertEqual(self.fixture_image_requests, [], 'Default preview must not load external images')
        self.assertEqual(self.fixture_link_requests, [], 'No automatic link request')
        # Enable only the exact explicitly clicked fixture URL. The context
        # guard still blocks all other external requests including ping.
        self.external_link_allowed = True
        try:
            with self.context.expect_page() as opened:
                preview.get_by_role('link',name='Potwierdź',exact=True).click()
            popup=opened.value
            try:
                expect(popup.get_by_role('heading',name='Verified link')).to_be_visible()
                expect(popup).to_have_url(FIXTURE_LINK)
                self.assertTrue(popup.evaluate('window.opener === null && document.referrer === ""'))
                self.assertEqual(len(self.fixture_link_requests),1)
                self.assertNotIn('referer',self.fixture_link_requests[0].headers)
            finally:
                popup.close()
        finally:
            self.external_link_allowed = False
        expect(preview.get_by_role('heading',name='Potwierdzenie rezerwacji')).to_be_visible()
        self.assertTrue(iframe.evaluate('e=>e.contentDocument===null'))
        self.assert_mail_network()
        self.shot('853-original-styles-mail')
        # Only the exact fixture image URLs may reach the context guard after
        # opt-in. No network access or blanket allowance of failed requests.
        self.external_images_enabled = True
        self.page.get_by_role('button',name='Wczytaj obrazy zewnętrzne').click()
        remote=preview.locator('img[alt="Remote"]')
        expect(remote).to_have_attribute('src','https://example.invalid/tracker')
        expect(remote).to_be_visible()
        for _ in range(100):
            if ({req.url for req in self.fixture_image_requests} == FIXTURE_IMAGES
                    and remote.evaluate('e=>e.complete&&e.naturalWidth===1')):break
            self.page.wait_for_timeout(100)
        self.assertEqual({req.url for req in self.fixture_image_requests}, FIXTURE_IMAGES)
        self.assertTrue(remote.evaluate('e=>e.complete&&e.naturalWidth===1'))
        self.assert_mail_network()
        approved_count=len(self.fixture_image_requests)
        self.external_images_enabled = False
        self.page.get_by_role('button',name='Ukryj obrazy zewnętrzne').click()
        expect(remote).not_to_have_attribute('src',re.compile('.+'))
        expect(preview.locator('body')).to_have_css('background-color','rgb(248, 250, 252)')
        self.assertEqual(len(self.fixture_image_requests), approved_count, 'Disabling images must stop new external requests')
        self.assert_mail_network()
        with self.page.expect_download() as download:
            article.get_by_role('link').filter(has_text='fixture.txt').click()
        self.assertEqual(pathlib.Path(download.value.path()).read_bytes(),b'Exact fixture bytes\n')
        message_id=next(m['ID'] for m in mailpit()['messages'] if m['Subject']==HTML_SUBJECT)
        message=self.context.request.get(BASE+'/api/mail/message/'+message_id).json()['result']
        part=next(a['PartID'] for a in message['Attachments'] if a['FileName']=='fixture.txt')
        attachment=self.context.request.get(BASE+'/api/mail/message/'+message_id+'/part/'+part)
        self.assertEqual(attachment.headers['content-type'],'application/octet-stream')
        self.assertEqual(attachment.headers['content-disposition'],'attachment')
        response=self.context.request.get(BASE+'/api/mail/message/'+message_id+'/preview')
        self.assertEqual(response.status,200)
        self.assertIn("sandbox allow-popups allow-popups-to-escape-sandbox; script-src 'none'",response.headers['content-security-policy'])
        self.assertIn('img-src data:;',response.headers['content-security-policy'])
        enabled=self.context.request.get(BASE+'/api/mail/message/'+message_id+'/preview?images=1')
        self.assertEqual(enabled.status,200)
        self.assertIn('img-src data: https:;',enabled.headers['content-security-policy'])
        self.assertIn("script-src 'none'",enabled.headers['content-security-policy'])
        self.assertEqual(response.headers['x-frame-options'],'SAMEORIGIN')
        self.assertIn("frame-ancestors 'none'",self.context.request.get(BASE+'/api/state').headers['content-security-policy'])
        self.assertEqual(self.context.request.get(BASE+'/api/state').headers['x-frame-options'],'DENY')
        self.page.get_by_role('button',name='Tekst',exact=True).click()
        expect(article.get_by_text('Plain fixture body — Zażółć gęślą jaźń',exact=False)).to_be_visible()
        self.page.get_by_role('button',name='Źródło HTML',exact=True).click()
        source=article.get_by_role('textbox',name='Kod źródłowy HTML wiadomości')
        expect(source).to_have_attribute('readonly','')
        expect(source).to_have_value(message['HTML'].replace('\r\n','\n').replace('\r','\n'))
        source.click()
        source.press('Control+a')
        self.assertTrue(source.evaluate('e=>e.selectionStart===0&&e.selectionEnd===e.value.length&&document.activeElement===e'))
        # Chromium also exposes the focused textarea selection through the
        # document Selection API. It must contain only the source, not the
        # surrounding mail reader or dashboard. The range and focus checks
        # above independently verify that Ctrl+A selected the entire field.
        self.assertEqual(self.page.evaluate('window.getSelection().toString()'),
                         source.input_value())
        self.page.get_by_role('button',name='Usuń',exact=True).click()
        self.page.get_by_role('button',name='Anuluj',exact=True).click()
        self.assertEqual(mailpit()['total'],43)
        self.page.get_by_role('button',name='Usuń',exact=True).click()
        self.page.get_by_role('button',name='Potwierdź',exact=True).click()
        expect(self.page.locator('[data-slot="toast"]').get_by_text('Usunięto wiadomość.',exact=True)).to_be_visible()
        expect(self.page.locator('main').get_by_text('Usunięto wiadomość.',exact=True)).to_have_count(0)
        self.wait_total(42)
        self.page.get_by_role('textbox',name='Szukaj wiadomości').fill('Pagination fixture 00')
        self.page.get_by_role('button',name='Szukaj',exact=True).click()
        expect(self.page.get_by_text('1 wyników',exact=True)).to_be_visible()
        self.page.get_by_role('button',name='Wyczyść wyszukiwanie',exact=True).click()
        expect(self.page.get_by_role('textbox',name='Szukaj wiadomości')).to_have_value('')
        expect(self.page.get_by_text('1–40 / 42',exact=True)).to_be_visible()
        self.page.get_by_role('textbox',name='Szukaj wiadomości').fill('Pagination fixture 00')
        self.page.get_by_role('button',name='Szukaj',exact=True).click()
        expect(self.page.get_by_text('1 wyników',exact=True)).to_be_visible()
        self.page.get_by_role('checkbox',name='Zaznacz wszystkie wiadomości na stronie').check()
        self.page.get_by_role('button',name='Usuń (1)',exact=True).click()
        self.page.get_by_role('button',name='Potwierdź',exact=True).click()
        expect(self.page.get_by_text('Brak wyników.',exact=True)).to_be_visible()
        self.wait_total(41)
        # Clearing is global even when the current search has no results.
        self.page.get_by_role('button',name='Opróżnij',exact=True).click()
        expect(self.page.get_by_text('Trwale usunąć wszystkie wiadomości ze wszystkich projektów, także poza aktualnym wyszukiwaniem?',exact=True)).to_be_visible()
        self.page.get_by_role('button',name='Anuluj',exact=True).click()
        self.assertEqual(mailpit()['total'],41)
        self.page.get_by_role('button',name='Opróżnij',exact=True).click()
        self.page.get_by_role('button',name='Potwierdź',exact=True).click()
        expect(self.page.get_by_text('Skrzynka jest pusta.',exact=True)).to_be_visible()
        self.wait_total(0)
        send('Polling fixture')
        expect(self.message_button('Polling fixture')).to_be_visible(timeout=22000)

    def test_03_session_csrf_origin_validation_and_rate_limit(self):
        send('Security fixture')
        self.wait_total(1)
        anonymous=self.browser.new_context()
        self.addCleanup(anonymous.close)
        for path in ['/api/mail/messages','/api/mail/message/'+'A'*22,'/api/services/status']:
            self.assertEqual(anonymous.request.get(BASE+path).status,401)
        token=anonymous.request.get(BASE+'/api/session').json()['csrf']
        self.assertEqual(anonymous.request.post(BASE+'/api/mail/clear',data={'confirmation':'delete-all'},headers={'Origin':BASE,'X-CSRF-Token':token}).status,401)
        for headers in [{'Origin':BASE},{'Origin':'https://evil.invalid','X-CSRF-Token':self.csrf}]:
            self.assertEqual(self.context.request.post(BASE+'/api/mail/clear',data={'confirmation':'delete-all'},headers=headers).status,403)
        for path,data in [('/api/mail/clear',{}),('/api/mail/clear',{'confirmation':True}),('/api/mail/delete-many',{'ids':[]}),('/api/mail/delete-many',{'ids':['latest']}),('/api/mail/delete-many',{'ids':['A'*22]*41}),('/api/mail/delete',{'id':'../messages'})]:
            self.assertEqual(self.post(path,data).status,422)
        self.assertEqual(self.context.request.get(BASE+'/api/mail/messages?query=%00').status,422)
        self.assertEqual(self.post('/api/mail/clear',[]).status,400)
        self.assertEqual(self.post('/api/mail/clear',{'confirmation':'x'*17000}).status,413)
        self.assertEqual(self.context.request.get(BASE+'/api/mail/message/latest').status,404)
        self.assertEqual(self.context.request.get(BASE+'/api/mail/relay').status,404)
        response=self.context.request.get(BASE+'/api/mail/messages')
        self.assertIn("default-src 'none'",response.headers['content-security-policy'])
        self.assertIn('no-store',response.headers['cache-control'])
        message_id=mailpit()['messages'][0]['ID']
        self.assertEqual(self.context.request.get(BASE+'/api/mail/message/'+message_id+'/part/..%2Fraw').status,404)
        self.assertEqual(mailpit()['total'],1)
        # A successful login must rotate both the session cookie and CSRF token.
        token=anonymous.request.get(BASE+'/api/session').json()['csrf']
        cookies=anonymous.cookies()
        self.assertTrue(all(c['secure'] and c['httpOnly'] and c['sameSite']=='Strict' for c in cookies))
        before=cookies[0]['value']
        login=anonymous.request.post(BASE+'/api/login',data={'password':os.environ['DEVSTACK_E2E_PASSWORD']},headers={'Origin':BASE,'X-CSRF-Token':token})
        self.assertEqual(login.status,200,login.text())
        self.assertNotEqual(login.json()['csrf'],token)
        self.assertNotEqual(anonymous.cookies()[0]['value'],before)
        anonymous.request.post(BASE+'/api/logout',data={},headers={'Origin':BASE,'X-CSRF-Token':login.json()['csrf']})
        token=anonymous.request.get(BASE+'/api/session').json()['csrf']
        for _ in range(8):
            self.assertEqual(anonymous.request.post(BASE+'/api/login',data={'password':'incorrect-fixture-password'},headers={'Origin':BASE,'X-CSRF-Token':token}).status,401)
        self.assertEqual(anonymous.request.post(BASE+'/api/login',data={'password':'incorrect-fixture-password'},headers={'Origin':BASE,'X-CSRF-Token':token}).status,429)

    def test_04_navigation_forms_widgets_and_service_confirmation(self):
        self.goto('dashboard')
        expect(self.page.get_by_role('button',name='Nowy projekt',exact=True)).to_have_count(0)
        icon = self.page.locator('link[rel="icon"]').get_attribute('href')
        self.assertTrue(icon.startswith('/assets/') and icon.endswith('.svg'), icon)
        icon_response = self.context.request.get(BASE + icon)
        self.assertEqual(icon_response.status,200)
        self.assertIn('image/svg+xml',icon_response.headers['content-type'])
        self.assertIn('M10 22V7',icon_response.text())
        opener=self.page.get_by_role('button',name='Otwórz menu')
        opener.click()
        expect(self.page.get_by_role('dialog',name='Menu główne')).to_be_visible()
        self.page.keyboard.press('Shift+Tab')
        self.assertTrue(self.page.locator('aside').evaluate('e=>e.contains(document.activeElement)'))
        self.page.keyboard.press('Escape')
        expect(opener).to_be_focused()
        self.assertTrue(self.page.locator('aside').evaluate('e=>e.inert'))
        opener.click()
        self.page.get_by_role('navigation',name='Nawigacja główna').get_by_role('button',name='Projekty',exact=False).click()
        expect(self.page.get_by_role('heading',name='Projekty',exact=True)).to_be_visible()
        self.page.get_by_role('link',name='DevStack',exact=True).click()
        expect(self.page.get_by_role('heading',name='Przegląd',exact=True)).to_be_visible()
        expect(self.page.get_by_role('button',name='Nowy projekt',exact=True)).to_have_count(0)
        self.goto('projects')
        self.page.get_by_role('button',name='Nowy projekt',exact=True).click()
        self.page.get_by_role('textbox',name='Nazwa projektu',exact=True).fill('New browser fixture')
        expect(self.page.get_by_role('textbox',name='Identyfikator katalogu')).to_have_value('new-browser-fixture')
        expect(self.page.get_by_role('textbox',name='Domena .test')).to_have_value('new-browser-fixture.test')
        expect(self.page.get_by_role('checkbox',name='Lokalna poczta testowa',exact=True)).not_to_be_checked()
        self.page.get_by_role('checkbox',name='Lokalna poczta testowa',exact=True).check()
        # Exercise the compact page-header submit button outside the form.
        self.page.get_by_role('button',name='Utwórz projekt',exact=True).first.click()
        expect(self.page.get_by_role('heading',name='New browser fixture',exact=True)).to_be_visible(timeout=30000)
        self.goto('new')
        self.page.get_by_role('combobox',name='Framework',exact=True).select_option('laravel')
        self.page.get_by_role('button',name='Zarządzaj oficjalnym instalatorem w ustawieniach').click()
        expect(self.page.get_by_role('heading',name='Narzędzia instalacyjne')).to_be_visible()
        self.page.get_by_role('navigation',name='Kategorie ustawień').get_by_role('button',name='Widżety',exact=True).click()
        box=self.page.get_by_role('checkbox').last
        checked=box.is_checked();box.set_checked(not checked)
        self.page.get_by_role('button',name='Zapisz wybór').click()
        expect(self.page.locator('[data-slot="toast"]').get_by_text('Zapisano wybór usług.',exact=True)).to_be_visible()
        self.page.reload()
        self.page.get_by_role('navigation',name='Kategorie ustawień').get_by_role('button',name='Widżety',exact=True).click()
        self.assertEqual(self.page.get_by_role('checkbox').last.is_checked(),not checked)
        self.goto('dashboard')
        self.page.locator('main button').filter(has_text='Redis').click()
        dialog=self.page.locator('dialog:modal')
        dialog.get_by_role('button',name='Zatrzymaj',exact=True).click()
        dialog.get_by_role('button',name='Anuluj',exact=True).click()
        dialog.get_by_role('button',name='Zatrzymaj',exact=True).click()
        dialog.get_by_role('button',name='Potwierdź',exact=True).click()
        expect(dialog.locator('[data-slot="toast"]').filter(has_text='Polecenie przyjęte:')).to_be_visible()
        expect(dialog.get_by_text('Zatrzymana',exact=True)).to_be_visible(timeout=12000)
        dialog.get_by_role('button',name='Uruchom',exact=True).click()
        dialog.get_by_role('button',name='Potwierdź',exact=True).click()
        expect(dialog.get_by_text('Działa',exact=True)).to_be_visible(timeout=12000)

    def test_04a_access_settings_moves_paperclip_recovery(self):
        state_url = BASE + '/api/paperclip/admin/state'
        recovery_url = BASE + '/api/paperclip/admin/recover-owner'
        availability = 'omitted'
        submissions = []

        def state(route):
            if availability == 'error':
                route.fulfill(status=503, json={'ok': False})
                return
            result = {
                'integration': {'state': 'unknown'},
                'projects': [], 'active': {'state': 'unknown'},
            }
            if availability == 'ready':
                result['owner_recovery_available'] = True
            route.fulfill(json={'ok': True, 'result': result})

        def recover(route):
            req = route.request
            submissions.append((req.method, req.headers.get('x-csrf-token') == self.csrf, req.post_data_json))
            route.fulfill(json={'ok': True, 'result': {'state': 'unconfirmed'}})

        self.page.route(state_url, state)
        self.page.route(recovery_url, recover)
        self.page.set_viewport_size({'width': 1280, 'height': 900})
        self.goto('dashboard')
        self.page.get_by_role('button', name='Ustawienia', exact=True).click()
        self.page.get_by_role('button', name='Dostęp', exact=True).click()
        expect(self.page.get_by_role('heading', name='Dostęp do panelu')).to_be_visible()
        unavailable = 'Odzyskiwanie konta Paperclip jest niedostępne w tej instalacji.'
        expect(self.page.get_by_text(unavailable)).to_be_visible()
        trigger = self.page.get_by_role('button', name='Odzyskiwanie konta Paperclip', exact=True)
        dialog = self.page.get_by_role('dialog', name='Odzyskiwanie konta Paperclip')
        trigger.click()
        expect(dialog.get_by_text(unavailable)).to_be_visible()
        expect(dialog.locator('form')).to_have_count(0)
        dialog.get_by_role('button', name='Zamknij').click()
        expect(dialog).to_be_hidden()

        availability = 'ready'
        self.page.set_viewport_size({'width': 360, 'height': 720})
        self.page.reload()
        expect(self.page).to_have_url(BASE + '/#/settings/access')
        expect(self.page.get_by_role('button', name='Dostęp', exact=True)).to_have_attribute('aria-pressed', 'true')
        expect(self.page.get_by_text('Odzyskiwanie konta Paperclip jest dostępne.')).to_be_visible()
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'))
        trigger.click()
        expect(dialog).to_be_visible()
        dialog.get_by_label('Alias logowania Paperclip (adres e-mail)').fill('fixture@example.invalid')
        dialog.get_by_label('Nowe hasło Paperclip', exact=True).fill('fixture-new-password')
        dialog.get_by_label('Powtórz nowe hasło Paperclip').fill('fixture-new-password')
        dialog.get_by_label('Aktualne hasło administratora DevStack').fill('fixture-admin-password')
        dialog.get_by_role('button', name='Ustaw nowe dane logowania').click()
        expect(dialog.get_by_role('alert')).to_contain_text('Nie udało się potwierdzić wyniku.')
        self.assertEqual(submissions, [('POST', True, {
            'email': 'fixture@example.invalid', 'new_password': 'fixture-new-password',
            'devstack_password': 'fixture-admin-password',
        })])
        expect(dialog.get_by_label('Aktualne hasło administratora DevStack')).to_have_value('')
        availability = 'error'
        expect(dialog.get_by_text('Nie udało się potwierdzić gotowości odzyskiwania konta Paperclip.')).to_be_visible()
        expect(dialog.get_by_text(unavailable)).to_have_count(0)
        expect(dialog.locator('form')).to_have_count(0)
        self.assertEqual(len(submissions), 1)
        self.goto('extensions/local-ai')
        expect(self.page.get_by_role('heading', name='Paperclip', exact=True)).to_be_visible()
        expect(self.page.get_by_role('button', name='Odzyskiwanie konta Paperclip')).to_have_count(0)

    def test_04d_ai_panel_separates_connection_execution_and_local_admission(self):
        path = '/api/paperclip/admin/state'
        maintenance = '/api/paperclip/admin/maintenance'
        overview = '/api/paperclip/admin/panel'
        organizations = '/api/paperclip/admin/organizations'
        result = {
            'integration': {'state': 'unknown'},
            'admission': {'mode': 'off', 'revision': 'a' * 32, 'action': None},
            'active': {'state': 'confirmed', 'runs': []},
            'projects': [],
            'executors': {'model_free': 'unknown', 'codex': 'unknown', 'qwen': 'unknown'},
        }
        seen, changes, queue_requests = [], [], []
        unavailable = False

        def respond(route):
            request = route.request
            record = (request.method, urllib.parse.urlparse(request.url).path)
            seen.append(record)
            if record == ('POST', overview):
                self.assertEqual(request.post_data_json, {'action': 'overview'})
                self.assertEqual(request.headers.get('x-csrf-token'), self.csrf)
            if not unavailable and record == ('POST', maintenance):
                changes.append((request.headers.get('x-csrf-token') == self.csrf, request.post_data_json))
                result['admission'] = {'mode': 'open', 'revision': 'e' * 32, 'action': None}
                route.fulfill(json={'ok': True, 'result': {'state': 'confirmed', 'mode': 'open', 'revision': 'e' * 32}})
                return
            if unavailable or record != ('GET', path):
                route.fulfill(status=503, json={'ok': False})
                return
            route.fulfill(json={'ok': True, 'result': result})

        def refuse_queue_request(route):
            queue_requests.append(route.request.method)
            route.abort()

        self.page.route(BASE + '/api/paperclip/admin/**', respond)
        self.page.route('**/api/instance/task-drain**', refuse_queue_request)
        self.page.set_viewport_size({'width': 1280, 'height': 900})
        self.goto('extensions/local-ai')
        panel = self.page.get_by_role('region', name='Integracja Paperclip')
        link = panel.get_by_role('link', name=re.compile(r'^Otwórz Paperclip'))
        expect(link).to_have_attribute('href', 'https://paperclip.local/')
        expect(link).to_have_attribute('rel', 'noopener noreferrer')
        expect(link).to_have_attribute('target', '_blank')
        connection = panel.get_by_role('status', name='Połączenie wykonawcze Paperclip')
        execution = panel.get_by_role('status', name='Stan wykonania Paperclip')
        models = panel.get_by_role('status', name='Gotowość modeli')
        admission = panel.get_by_role('status', name='Blokada lokalna (DevStack)')
        expect(connection).to_contain_text('Brak potwierdzenia połączenia')
        expect(execution).to_contain_text('Brak aktywnych sesji')
        expect(models).to_have_count(0)
        expect(admission).to_contain_text('Wstrzymane, zatrzymanie potwierdzone')
        expect(panel.get_by_text('Paperclip może nadal osobno wstrzymywać swoją kolejkę.')).to_be_visible()
        unblock = panel.get_by_role('button', name='Zdejmij lokalną blokadę', exact=True)
        expect(unblock).to_have_count(0)
        result['admission']['action'] = 'enable'
        unblock.click()
        dialog = self.page.get_by_role('alertdialog', name='Zdjąć lokalną blokadę DevStack?', exact=True)
        expect(dialog.get_by_text('Ta zmiana nie wznawia kolejki Paperclip.', exact=False)).to_be_visible()
        self.assertEqual(changes, [])
        dialog.get_by_role('button', name='Potwierdź zdjęcie lokalnej blokady', exact=True).click()
        expect(admission).to_contain_text('Brak lokalnej blokady')
        expect(self.page.get_by_text('Zdjęto lokalną blokadę DevStack. Nie zmieniono kolejki Paperclip.', exact=True)).to_be_visible()
        self.assertEqual(changes, [(True, {'action': 'enable', 'previous_revision': 'a' * 32})])

        self.page.set_viewport_size({'width': 360, 'height': 720})
        result['integration'] = {'state': 'verified'}
        result['active'] = {'state': 'confirmed', 'runs': [{
            'project_id': 'a' * 32, 'session_id': 'b' * 32,
            'run_id': '40000000-0000-4000-8000-000000000001', 'state': 'running', 'can_stop': False,
            'profile': 'developer', 'executor': 'native_runner',
        }]}
        result['admission'] = {'mode': 'draining', 'revision': 'c' * 32, 'action': 'disable'}
        expect(connection).to_contain_text('Potwierdzone dla aktywnej sesji')
        expect(execution).to_contain_text('Wykonanie potwierdzone')
        expect(self.page.get_by_text('Profil sesji: Odczyt i zapis', exact=True)).to_be_visible()
        expect(self.page.get_by_text('Wykonawca: Paperclip Runner', exact=True)).to_be_visible()
        expect(models).to_have_count(0)
        expect(admission).to_contain_text('Wstrzymane, zatrzymanie niepotwierdzone')
        expect(panel.get_by_role('button', name='Ponów zatrzymanie sesji w DevStack')).to_be_visible()
        self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'))

        # The next outside observation is a failed state read, not an idle one.
        unavailable = True
        expect(panel.get_by_text('Stan połączenia i blokady niedostępny.', exact=True)).to_be_visible()
        expect(link).to_be_visible()
        expect(execution).to_contain_text('Niepotwierdzone')
        expect(panel.get_by_role('button', name='Ponów zatrzymanie sesji w DevStack')).to_have_count(0)
        self.assertEqual(seen.count(('POST', maintenance)), 1)
        self.assertIn(('POST', overview), seen)
        self.assertTrue(all(record in {('GET', path), ('POST', maintenance), ('GET', organizations),
                                       ('POST', overview)} for record in seen))
        self.assertEqual(queue_requests, [])

    def test_04e_monitor_excludes_project_configuration(self):
        self.goto('extensions/local-ai')
        panel = self.page.get_by_role('region', name='Integracja Paperclip')
        expect(panel.get_by_role('heading', name='Paperclip', exact=True)).to_be_visible()
        expect(panel.get_by_role('combobox')).to_have_count(0)
        expect(panel.get_by_role('textbox')).to_have_count(0)
        expect(panel.get_by_role('checkbox')).to_have_count(0)
        expect(panel.get_by_text('Powiązanie projektu Paperclip')).to_have_count(0)
        expect(panel.get_by_role('button', name='Historia', exact=True)).to_be_visible()
        self.goto('extensions/qwen')
        expect(self.page.get_by_role('heading', name='llama.cpp', exact=True)).to_be_visible()
        expect(self.page.get_by_text('Modele lokalne', exact=True)).to_be_visible()
        expect(self.page.get_by_role('textbox')).to_have_count(0)

    def test_05b_password_change_invalidates_two_browser_contexts(self):
        endpoint = BASE + '/api/admin/change-password'
        protected = BASE + '/api/services/status'
        old = os.environ['DEVSTACK_E2E_PASSWORD']
        new = secrets.token_hex(4)
        too_short = new[:-1]
        payload = {'current_password': old, 'new_password': new, 'confirmation': new}
        other = self.browser.new_context()
        self.addCleanup(other.close)

        def login(context, password):
            csrf = context.request.get(BASE + '/api/session').json()['csrf']
            return context.request.post(BASE + '/api/login', data={'password': password},
                                        headers={'Origin': BASE, 'X-CSRF-Token': csrf})

        second = login(other, old)
        self.assertEqual(second.status, 200)
        other_csrf = second.json()['csrf']
        headers = {'Origin': BASE, 'X-CSRF-Token': self.csrf}
        self.assertEqual(self.context.request.post(endpoint, data=payload, headers={'Origin': BASE}).status, 403)
        self.assertEqual(self.context.request.post(endpoint, data={**payload, 'new_password': too_short,
                                                   'confirmation': too_short}, headers=headers).status, 422)
        self.assertEqual(self.context.request.post(endpoint, data={**payload, 'confirmation': ''}, headers=headers).status, 422)
        self.assertEqual(self.context.request.post(endpoint, data={**payload, 'current_password': secrets.token_urlsafe(24)},
                                                   headers=headers).status, 401)

        # Narrow the synthetic hash file permissions. Reads still work and the
        # protected writer must refuse this unexpected store metadata.
        hash_path = '/etc/devstack/auth.hash'
        self.assertEqual(subprocess.check_output(['sudo', '-n', 'stat', '-c', '%a', hash_path], text=True).strip(), '640')
        subprocess.run(['sudo', '-n', 'chmod', '0440', hash_path], check=True)
        try:
            self.assertEqual(self.context.request.post(endpoint, data=payload, headers=headers).status, 503)
            self.assertEqual(self.context.request.get(protected).status, 200)
            self.assertEqual(other.request.get(protected).status, 200)
        finally:
            subprocess.run(['sudo', '-n', 'chmod', '0640', hash_path], check=True)

        # A separate administrator already holds the real shared write lock.
        with subprocess.Popen(
            ['sudo', '-n', 'flock', '-w', '3', '-x', '/etc/devstack', 'sh', '-c', 'echo locked; read -r line'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ) as writer:
            try:
                self.assertEqual(writer.stdout.readline().strip(), 'locked')
                self.assertEqual(other.request.post(endpoint, data=payload,
                    headers={'Origin': BASE, 'X-CSRF-Token': other_csrf}).status, 409)
            finally:
                writer.stdin.close()
        self.assertEqual(self.context.request.get(protected).status, 200)
        self.assertEqual(other.request.get(protected).status, 200)

        self.goto('settings/access')
        form = self.page.get_by_role('form', name='Zmiana hasła DevStack')
        form.get_by_label('Aktualne hasło DevStack', exact=True).fill(old)
        form.get_by_label('Nowe hasło DevStack', exact=True).fill(too_short)
        form.get_by_label('Powtórz nowe hasło DevStack', exact=True).fill(too_short)
        form.get_by_role('button', name='Zmień hasło DevStack').click()
        expect(form.get_by_role('alert')).to_contain_text('8–200 bajtów')
        form.get_by_label('Nowe hasło DevStack', exact=True).fill(new)
        form.get_by_label('Powtórz nowe hasło DevStack', exact=True).fill(new)
        with self.page.expect_response(endpoint) as change:
            form.get_by_role('button', name='Zmień hasło DevStack').click()
        reply = change.value
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.json(), {'ok': True, 'result': {'state': 'confirmed'}})
        # The platform group uses this disposable installation for its later login tests.
        os.environ['DEVSTACK_E2E_PASSWORD'] = new
        expect(self.page.get_by_text('Hasło DevStack zostało zmienione. Zaloguj się nowym hasłem.')).to_be_visible()
        self.assertEqual(self.context.request.get(protected).status, 401)
        self.assertEqual(other.request.get(protected).status, 401)
        fresh = self.browser.new_context()
        self.addCleanup(fresh.close)
        self.assertEqual(login(fresh, old).status, 401)
        self.assertEqual(login(fresh, new).status, 200)
        self.assertEqual(fresh.request.get(protected).status, 200)

    def test_04b_live_external_service_status(self):
        # Use real systemd, outside the panel RPC, as the Windows bridge does.
        # A successful command is not evidence that the displayed state changed.
        requests=[]
        self.page.on('request',lambda req: requests.append(req.url))
        self.goto('dashboard')
        row=self.page.locator('main button[data-service-id="redis"]')
        expect(row.get_by_text('Działa',exact=True)).to_be_visible()
        self.page.wait_for_function("""()=>performance.getEntriesByType('resource').some(e=>e.name.endsWith('/api/services/status')&&e.responseEnd>0)""")
        response=self.context.request.get(BASE+'/api/services/status')
        self.assertEqual(response.status,200,response.text())
        self.assertIn('no-store',response.headers['cache-control'])
        initial=response.json()['result']
        self.assertEqual(set(initial),{'services','managed_services','service_action_pending','mailpit'})
        initial_redis=next(r for r in initial['managed_services'] if r['id']=='redis')
        full_reads=requests.count(BASE+'/api/state')
        try:
            subprocess.run(['sudo','systemctl','stop','redis-server.service'],check=True,timeout=20)
            expect(row.get_by_text('Zatrzymana',exact=True)).to_be_visible(timeout=6000)
            row.click()
            dialog=self.page.locator('dialog:modal')
            expect(dialog.get_by_text('Zatrzymana',exact=True)).to_be_visible()
            subprocess.run(['sudo','systemctl','start','redis-server.service'],check=True,timeout=20)
            expect(dialog.get_by_text('Działa',exact=True)).to_be_visible(timeout=6000)
            dialog.get_by_role('button',name='Zamknij',exact=True).click()
            expect(row.get_by_text('Działa',exact=True)).to_be_visible()
            current=self.context.request.get(BASE+'/api/services/status').json()['result']
            redis=next(r for r in current['managed_services'] if r['id']=='redis')
            self.assertEqual(redis['autostart'],initial_redis['autostart'])
            self.assertEqual(requests.count(BASE+'/api/state'),full_reads,'Fast status must not depend on full state refresh')
            # Separately exercise an unavailable read, without changing the
            # real service or the successful start/stop checks above.
            def unavailable(route):
                route.fulfill(status=503,json={'ok':False,'error':'Unavailable service snapshot'})
            self.page.route('**/api/services/status',unavailable)
            try:
                expect(row.get_by_text('Brak danych',exact=True)).to_be_visible(timeout=6000)
                expect(self.page.get_by_text('Nie można odczytać aktualnego stanu usług.',exact=False)).to_be_visible()
                row.click()
                expect(dialog.get_by_role('button',name='Uruchom ponownie',exact=True)).to_be_disabled()
                dialog.get_by_role('button',name='Zamknij',exact=True).click()
            finally:
                self.page.unroute('**/api/services/status',unavailable)
            expect(row.get_by_text('Działa',exact=True)).to_be_visible(timeout=10000)
            self.assertEqual(subprocess.run(['systemctl','is-active','--quiet','redis-server.service']).returncode,0)
        finally:
            subprocess.run(['sudo','systemctl','start','redis-server.service'],check=True,timeout=20)

    def test_04c_live_unexpected_service_failure(self):
        # The suite runs only on a disposable isolated installation.
        # Disable automatic process restart TEMPORARILY, so a real crash
        # has a persistent failed state instead of immediately recovering.
        # Never alter the service's persistent autostart configuration.
        unit='redis-server.service'
        directory='/run/systemd/system/'+unit+'.d'
        subprocess.run(['sudo','mkdir','-p',directory],check=True)
        override=subprocess.check_output(['sudo','mktemp','--suffix=.conf',directory+'/zz-devstack-browser-crash-XXXXXX'],text=True).strip()
        try:
            subprocess.run(['sudo','tee',override],input='[Service]\nRestart=no\n',text=True,stdout=subprocess.DEVNULL,check=True)
            subprocess.run(['sudo','systemctl','daemon-reload'],check=True,timeout=20)
            self.assertEqual(subprocess.check_output(['systemctl','show','-p','Restart','--value',unit],text=True).strip(),'no')
            self.goto('dashboard')
            row=self.page.locator('main button[data-service-id="redis"]')
            expect(row.get_by_text('Działa',exact=True)).to_be_visible()
            # A real signal to the running unit, not a panel command or fake
            # API response. The panel must independently observe the crash.
            subprocess.run(['sudo','systemctl','kill','--signal=SIGKILL',unit],check=True,timeout=10)
            expect(row.get_by_text('Błąd',exact=True)).to_be_visible(timeout=6000)
            self.assertEqual(subprocess.check_output(['systemctl','show','-p','ActiveState','--value',unit],text=True).strip(),'failed')
            row.click()
            dialog=self.page.locator('dialog:modal')
            expect(dialog.get_by_text('Błąd',exact=True)).to_be_visible()
            self.assertTrue(dialog.get_by_role('button',name='Uruchom',exact=True).is_enabled())
        finally:
            subprocess.run(['sudo','rm','-f',override],check=True)
            subprocess.run(['sudo','systemctl','daemon-reload'],check=True,timeout=20)
            subprocess.run(['sudo','systemctl','reset-failed',unit],check=False,timeout=10)
            subprocess.run(['sudo','systemctl','start',unit],check=True,timeout=20)
        expect(dialog.get_by_text('Działa',exact=True)).to_be_visible(timeout=6000)
        dialog.get_by_role('button',name='Zamknij',exact=True).click()
        expect(row.get_by_text('Działa',exact=True)).to_be_visible()

    def test_07_global_toasts_and_job_presentation(self):
        # Real operations for the shared renderer; separately replay only a
        # synthetic job status through GET /api/state for deterministic UI
        # lifecycle coverage. All writes and authentication are real.
        self.goto('dashboard')
        self.page.set_viewport_size({'width':640,'height':800})
        toasts=self.page.locator('[data-slot="toast"]')
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(toasts.get_by_text('Odświeżono dane.',exact=True)).to_be_visible()
        self.page.get_by_role('button',name=re.compile('Włącz (jasny|ciemny) motyw')).click()
        expect(toasts.filter(has_text='Zapisano').first).to_be_visible()
        expect(toasts.get_by_text('Odświeżono dane.',exact=True)).to_be_visible()
        self.page.get_by_role('button',name='Otwórz menu').click()
        self.page.get_by_role('navigation',name='Nawigacja główna').get_by_role('button',name='Projekty',exact=False).click()
        expect(self.page.get_by_role('heading',name='Projekty',exact=True)).to_be_visible()
        expect(toasts.get_by_text('Odświeżono dane.',exact=True)).to_be_visible()
        self.assertTrue(toasts.first.evaluate("e=>{const r=e.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&r.bottom<=innerHeight}"))
        expect(self.page.locator('main').get_by_text('Odświeżono dane.',exact=True)).to_have_count(0)

        # Actual API state remains the basis; override the job alone to test
        # long-running and failed/completed rendering without fetching packages.
        job={'id':'a'*32,'engine':'laravel','action':'create','state':'scaffolding','message':'Instalacja testowa w toku…','slug':'browser-fixture'}
        def job_response(route):
            response=route.fetch()
            body=response.json()
            body['result']['engine_job']=dict(job)
            route.fulfill(response=response,json=body)
        self.page.route('**/api/state',job_response)
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        installer=toasts.filter(has_text='Instalacja projektu')
        expect(installer).to_have_count(1)
        expect(installer.get_by_text('Instalacja testowa w toku…',exact=False)).to_be_visible()
        expect(installer).to_have_attribute('data-toast-type','loading')
        expect(installer.get_by_role('button',name='Zamknij powiadomienie')).to_have_count(0)
        installer.evaluate("e=>e.dataset.lifecycleTest='same-node'")
        # The running toast outlives the ordinary six-second timeout, even
        # when the user is not hovering/focusing it. Escape cannot dismiss it.
        installer.focus()
        self.page.keyboard.press('Escape')
        self.page.locator('main h1').first.evaluate("e=>{e.tabIndex=-1;e.focus()}")
        self.page.mouse.move(1,1)
        self.page.wait_for_timeout(6800)
        expect(installer).to_be_visible()
        job.update(state='configuring',message='Konfiguracja projektu w toku…')
        expect(installer.get_by_text('Konfiguracja projektu w toku…',exact=False)).to_be_visible(timeout=12000)
        expect(installer).to_have_attribute('data-lifecycle-test','same-node')
        job.update(state='succeeded',message='Środowisko testowe gotowe.')
        expect(installer.get_by_text('Środowisko testowe gotowe.',exact=False)).to_be_visible(timeout=12000)
        expect(installer).to_have_attribute('data-toast-type','success')
        expect(installer).to_have_attribute('data-lifecycle-test','same-node')
        expect(installer).to_have_count(1)
        expect(installer.get_by_role('button',name='Przejdź do projektu')).to_be_visible()
        self.page.wait_for_timeout(2500)
        expect(installer).to_be_visible()
        # Repeated reads of the same completed job must not restart its timer.
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        self.page.mouse.move(1,1)
        expect(installer).to_have_count(0,timeout=5500)
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(installer).to_have_count(0)
        # A distinct success still exposes the existing project action.
        job.update(id='d'*32,state='succeeded',message='Drugi wynik testowy gotowy.')
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(installer.get_by_text('Drugi wynik testowy gotowy.',exact=False)).to_be_visible()
        # Refresh has its own independent success notice. The installer can
        # be behind it in the collapsed stack; expand as a real user would.
        self.page.locator('[data-slot="toast"]:not([data-ending-style])').first.hover()
        expect(installer).to_have_attribute('data-expanded','')
        expect(installer.locator('[data-slot="toast-content"]')).to_have_css('opacity','1')
        installer.get_by_role('button',name='Przejdź do projektu').click()
        expect(self.page.get_by_role('heading',name='Browser fixture',exact=True)).to_be_visible()
        self.page.reload()
        expect(self.page.locator('main')).to_be_visible()
        expect(installer).to_have_count(0)
        job.update(id='b'*32,state='failed',message='Instalacja testowa nieudana.',log='fixture.log')
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(installer.get_by_text('Instalacja testowa nieudana.',exact=False)).to_be_visible()
        expect(installer.get_by_text('fixture.log',exact=False)).to_be_visible()
        self.page.reload()
        expect(installer.get_by_text('Instalacja testowa nieudana.',exact=False)).to_be_visible()
        # A newer job replaces the previous installer toast, not other
        # independent notices. The previous failure is not acknowledged.
        job.update(id='c'*32,state='failed',message='Nowszy błąd instalacji.',log='new-fixture.log')
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(installer.get_by_text('Nowszy błąd instalacji.',exact=False)).to_be_visible()
        expect(installer).to_have_count(1)
        # The frontmost card's visible close remains accessible without
        # hover. If another independent notice is in front, expand the stack
        # with keyboard focus to reveal the installer's real close control.
        self.page.mouse.move(1,1)
        if installer.locator('[data-slot="toast-content"]').get_attribute('data-behind') is not None:
            installer.focus()
            expect(installer).to_have_attribute('data-expanded','')
        close = installer.get_by_role('button',name='Zamknij powiadomienie',exact=True)
        expect(close).to_be_visible()
        expect(close).to_have_attribute('aria-hidden','false')
        close.focus()
        expect(close).to_be_focused()
        self.page.keyboard.press('Enter')
        expect(installer).to_have_count(0)
        self.assertEqual(self.page.evaluate("localStorage.getItem('devstack.engine-job-notice.v1')"), 'failed:'+'c'*32)
        self.page.reload()
        expect(self.page.locator('main')).to_be_visible()
        expect(installer).to_have_count(0)
        self.page.unroute('**/api/state',job_response)

    def test_08a_pwa_deployed_versions_and_widget_refresh(self):
        real = self.context.request.get(BASE + '/api/versions')
        self.assertEqual(real.status, 200)
        self.assertIn('no-store', real.headers['cache-control'])
        expected = real.json()['result']['core']
        self.assertEqual((expected['version'], expected['source']), ('0.2.0', 'git'))
        revision = expected['revision']
        self.assertRegex(revision, '^[a-f0-9]{40}$')
        self.page.set_viewport_size({'width': 320, 'height': 750})
        self.page.clock.install()
        fixture = {'core': expected, 'widgets': {'status': 'installed', 'version': '4.12.3.8'}}
        self.page.route('**/api/versions', lambda route: route.fulfill(json={'ok': True, 'result': fixture}))
        self.goto('dashboard')
        self.page.wait_for_function('navigator.serviceWorker.controller !== null')
        footer = self.page.locator('main footer')
        label = footer.get_by_text(f'DevStack 0.2.0 · {revision[:7]}', exact=True)
        expect(label).to_be_visible()
        expect(footer.get_by_text('PHP 8.5 · localhost', exact=True)).to_be_visible()
        expect(footer.get_by_text('Widgets 4.12.3.8', exact=True)).to_be_visible()
        label.click()
        expect(footer.get_by_text(revision, exact=True)).to_be_visible()
        self.assertTrue(footer.evaluate('el => el.scrollWidth <= el.clientWidth + 1'))

        for widgets, text in (
                ({'status': 'installed', 'version': '4.12.4.0'}, 'Widgets 4.12.4.0'),
                ({'status': 'absent'}, 'Widgets · niezainstalowane'),
                ({'status': 'unavailable'}, 'Widgets · odczyt niedostępny'),
                ({'status': 'stale'}, 'Widgets · odczyt nieaktualny'),
                ({'status': 'installed', 'version': 'invalid'}, 'Widgets · odczyt niedostępny')):
            fixture['widgets'] = widgets
            self.page.clock.fast_forward(31_000)
            expect(footer.get_by_text(text, exact=True)).to_be_visible()
            expect(label).to_be_visible()
        fixture['core'] = {'version': '0.2.0', 'source': 'modified', 'revision': None}
        self.page.reload()
        expect(footer.get_by_text('DevStack 0.2.0 · źródła zmodyfikowane', exact=True)).to_be_visible()
        fixture['core'] = {'version': '0.2.0', 'source': 'unknown', 'revision': None}
        self.page.clock.fast_forward(31_000)
        expect(footer.get_by_text('DevStack 0.2.0 · rewizja nieznana', exact=True)).to_be_visible()
        fixture.pop('core')
        self.page.clock.fast_forward(31_000)
        expect(footer.get_by_text('DevStack · wersja nieznana', exact=True)).to_be_visible()

    def test_08_pwa_and_notification_history(self):
        manifest=self.context.request.get(BASE+'/manifest.webmanifest')
        self.assertEqual(manifest.status,200)
        info=manifest.json()
        self.assertEqual(info['display'],'standalone')
        # The installed manifest requests reuse of an existing app window.
        # Native Windows/Edge window reuse is verified on the device, not here.
        self.assertEqual(info['launch_handler'],{'client_mode':'navigate-existing'})
        self.assertEqual(info['scope'],'/')
        self.assertEqual(info['id'],'/')
        self.assertEqual(info['start_url'],'/#/dashboard')
        self.assertEqual(info['protocol_handlers'], [{'protocol':'web+devstack','url':'/#/protocol?uri=%s'}])
        for icon in info['icons']:
            response=self.context.request.get(BASE+icon['src'])
            self.assertEqual(response.status,200)
            if icon['type']=='image/png':self.assertTrue(response.body().startswith(b'\x89PNG\r\n\x1a\n'))
        self.goto('dashboard')
        self.page.wait_for_function("navigator.serviceWorker.controller !== null")
        self.assertTrue(self.page.evaluate("navigator.serviceWorker.getRegistration('/').then(r=>!!r?.active)"))
        self.assertEqual(self.page.evaluate('caches.keys()'),[])
        # The widget's two fixed launch destinations use the same manifest
        # mapping as the native notification transport, with no notice ID.
        for route,title in [('new','Nowy projekt'),('projects','Projekty')]:
            uri='web+devstack://open/'+route
            self.page.goto(BASE+info['protocol_handlers'][0]['url'].replace('%s',urllib.parse.quote(uri,safe='')))
            expect(self.page.get_by_role('heading',name=title,exact=True)).to_be_visible()
            expect(self.page).to_have_url(BASE+'/#/'+route)
        self.goto('settings')
        self.page.locator('main').get_by_role('button',name='Powiadomienia',exact=True).click()
        settings=self.page.get_by_role('region',name='Powiadomienia',exact=True)
        expect(settings.get_by_text('Powiadomienia systemowe Windows',exact=True)).to_be_visible()
        expect(settings.get_by_text('Transport nie jest jeszcze włączony w Ubuntu.',exact=True)).to_be_visible()
        expect(settings.get_by_role('button',name='Włącz Web Push',exact=True)).to_have_count(0)
        expect(settings.get_by_role('switch',name='Systemowe: Nowa poczta')).to_be_checked()
        for endpoint in ['push-key','subscribe']:
            self.assertEqual(self.post('/api/notifications/'+endpoint,{}).status,410)
        self.goto('dashboard')
        # Establish the empty-mailbox baseline and finish any prior worker
        # pass before clearing the independent event history.
        self.wait_notification_cycle()
        self.assertEqual(self.post('/api/notifications/manage',{'action':'clear'}).status,200)
        self.page.get_by_role('button',name='Powiadomienia',exact=True).click()
        panel=self.page.get_by_role('region',name='Historia powiadomień')
        expect(panel.get_by_text('Brak powiadomień',exact=True)).to_be_visible()
        # The mailbox baseline is established even when Mailpit returns null
        # instead of an empty messages array.
        send('Notification fixture alpha')
        self.wait_total(1)
        item=panel.locator('[data-notification-id]').filter(has_text='Notification fixture alpha')
        expect(item).to_have_count(1,timeout=20000)
        expect(self.page.locator('[data-slot="toast"]').filter(has_text='Notification fixture alpha')).to_be_visible(timeout=10000)
        second=self.context.new_page()
        external_delivery=None
        try:
            second.goto(BASE+'/#/dashboard')
            expect(second.locator('main')).to_be_visible()
            second.get_by_role('button',name='Powiadomienia',exact=True).click()
            other=second.get_by_role('region',name='Historia powiadomień')
            expect(other.locator('[data-notification-id]').filter(has_text='Notification fixture alpha')).to_have_count(1)
            expect(second.locator('[data-slot="toast"]').filter(has_text='Notification fixture alpha')).to_have_count(0)
            item.get_by_role('button',name='Usuń powiadomienie: Nowa wiadomość e-mail').click()
            expect(item).to_have_count(0)
            expect(other.locator('[data-notification-id]').filter(has_text='Notification fixture alpha')).to_have_count(0,timeout=10000)
            self.assertEqual(mailpit()['total'],1)
            self.wait_notification_cycle()
            # Wait for an actual authenticated poll after the completed
            # collector cycle before asserting that deletion did not replay.
            with self.page.expect_response(lambda response: response.url.endswith('/api/notifications/poll') and response.ok, timeout=12000) as collected:
                self.page.wait_for_timeout(100)
            self.assertEqual(collected.value.json()['result']['items'],[])
            expect(panel.get_by_text('Brak powiadomień',exact=True)).to_be_visible()
            second.close()
            send('Notification fixture beta')
            self.wait_total(2)
            item=panel.locator('[data-notification-id]').filter(has_text='Notification fixture beta')
            expect(item).to_have_count(1,timeout=20000)
            item.get_by_role('button').filter(has_text='Notification fixture beta').click()
            expect(self.page.get_by_role('heading',name='Notification fixture beta')).to_be_visible()
            self.page.get_by_role('button',name='Powiadomienia',exact=True).click()
            expect(panel.get_by_text('0 nowych',exact=True)).to_be_visible()
            # The browser-only fixture cannot deliver native Windows toasts.
            # Simulate events whose delivery happened outside this document:
            # keep real SQLite history, claims and authentication, but do not
            # present these returned toasts in the panel. Otherwise a visible
            # toast timeout can legitimately read them before the explicit
            # click/cold-login assertions. Other toasts are untouched.
            external_subjects={'Notification fixture gamma','Notification fixture delta',
                               'Notification fixture epsilon','Notification fixture eta'}
            def external_delivery(route):
                response=route.fetch()
                payload=response.json()
                if response.ok and isinstance(payload.get('result'),dict):
                    state=payload['result']
                    state['toast']=[n for n in state.get('toast',[]) if n['description'] not in external_subjects]
                    route.fulfill(response=response,json=payload)
                else:route.fulfill(response=response)
            self.page.route('**/api/notifications/poll',external_delivery)
            # Simulate the exact same-origin fragment produced by the actual
            # notificationclick handler (unit tested separately). No fake
            # provider delivery or OS banner is claimed by this browser test.
            send('Notification fixture gamma')
            self.wait_total(3)
            gamma=panel.locator('[data-notification-id]').filter(has_text='Notification fixture gamma')
            expect(gamma).to_have_count(1,timeout=20000)
            gamma_id=gamma.get_attribute('data-notification-id')
            send('Notification fixture delta')
            self.wait_total(4)
            delta=panel.locator('[data-notification-id]').filter(has_text='Notification fixture delta')
            expect(delta).to_have_count(1,timeout=20000)
            delta_id=delta.get_attribute('data-notification-id')
            expect(panel.get_by_text('2 nowych',exact=True)).to_be_visible()
            panel.get_by_role('button',name='Zamknij historię').click()
            self.page.goto(BASE+'/#/mail/'+gamma_id[5:]+'?notice='+gamma_id)
            expect(self.page.get_by_role('heading',name='Notification fixture gamma')).to_be_visible()
            expect(self.page).to_have_url(BASE+'/#/mail/'+gamma_id[5:])
            self.page.get_by_role('button',name='Powiadomienia',exact=True).click()
            expect(panel.get_by_text('1 nowych',exact=True)).to_be_visible()
            expect(gamma.locator('[aria-label="Nieprzeczytane"]')).to_have_count(0)
            expect(delta.locator('[aria-label="Nieprzeczytane"]')).to_have_count(1)
            # A cold launch without a session must preserve the click across
            # password login; it must not mark the event before authentication.
            cold=self.browser.new_context()
            try:
                launch=cold.new_page()
                launch.goto(BASE+'/#/mail/'+delta_id[5:]+'?notice='+delta_id)
                expect(launch.get_by_role('heading',name='Logowanie',exact=True)).to_be_visible()
                expect(delta.locator('[aria-label="Nieprzeczytane"]')).to_have_count(1)
                launch.get_by_label('Hasło administratora',exact=True).fill(os.environ['DEVSTACK_E2E_PASSWORD'])
                launch.get_by_role('button',name='Zaloguj się',exact=True).click()
                expect(launch.get_by_role('heading',name='Notification fixture delta')).to_be_visible()
                expect(launch).to_have_url(BASE+'/#/mail/'+delta_id[5:])
                launch.get_by_role('button',name='Powiadomienia',exact=True).click()
                expect(launch.get_by_role('region',name='Historia powiadomień').get_by_text('0 nowych',exact=True)).to_be_visible()
                expect(panel.get_by_text('0 nowych',exact=True)).to_be_visible(timeout=10000)
            finally:
                cold.close()
            # Opening a real toast, not the history entry, marks only that
            # event read and navigates to its mail. Keep an unrelated unread
            # whose toast was not presented to this document.
            send('Notification fixture epsilon')
            self.wait_total(5)
            epsilon=panel.locator('[data-notification-id]').filter(has_text='Notification fixture epsilon')
            expect(epsilon).to_have_count(1,timeout=20000)
            send('Notification fixture zeta')
            self.wait_total(6)
            zeta=panel.locator('[data-notification-id]').filter(has_text='Notification fixture zeta')
            expect(zeta).to_have_count(1,timeout=20000)
            expect(panel.get_by_text('2 nowych',exact=True)).to_be_visible()
            panel.get_by_role('button',name='Zamknij historię').click()
            zeta_toast=self.page.locator('[data-slot="toast"]').filter(has_text='Notification fixture zeta')
            zeta_toast.get_by_role('button',name='Otwórz',exact=True).click()
            expect(self.page.get_by_role('heading',name='Notification fixture zeta')).to_be_visible()
            self.page.get_by_role('button',name='Powiadomienia',exact=True).click()
            expect(panel.get_by_text('1 nowych',exact=True)).to_be_visible()
            expect(epsilon.locator('[aria-label="Nieprzeczytane"]')).to_have_count(1)
            expect(zeta.locator('[aria-label="Nieprzeczytane"]')).to_have_count(0)
            # Simulate the manifest URL mapping, not Windows protocol
            # registration itself. Exercise a hash change in a live page
            # and the same authenticated acknowledgement path.
            epsilon_id=epsilon.get_attribute('data-notification-id')
            def protocol_url(event_id):
                uri='web+devstack://open/mail/'+event_id[5:]+'?notice='+event_id
                return BASE+info['protocol_handlers'][0]['url'].replace('%s',urllib.parse.quote(uri,safe=''))
            panel.get_by_role('button',name='Zamknij historię').click()
            self.page.goto(protocol_url(epsilon_id))
            expect(self.page.get_by_role('heading',name='Notification fixture epsilon')).to_be_visible()
            expect(self.page).to_have_url(BASE+'/#/mail/'+epsilon_id[5:])
            self.page.get_by_role('button',name='Powiadomienia',exact=True).click()
            expect(panel.get_by_text('0 nowych',exact=True)).to_be_visible()
            send('Notification fixture eta')
            self.wait_total(7)
            eta=panel.locator('[data-notification-id]').filter(has_text='Notification fixture eta')
            expect(eta).to_have_count(1,timeout=20000)
            eta_id=eta.get_attribute('data-notification-id')
            protocol_cold=self.browser.new_context()
            try:
                launch=protocol_cold.new_page()
                launch.goto(protocol_url(eta_id))
                expect(launch.get_by_role('heading',name='Logowanie',exact=True)).to_be_visible()
                expect(launch).to_have_url(BASE+'/#/mail/'+eta_id[5:]+'?notice='+eta_id)
                expect(eta.locator('[aria-label="Nieprzeczytane"]')).to_have_count(1)
                launch.get_by_label('Hasło administratora',exact=True).fill(os.environ['DEVSTACK_E2E_PASSWORD'])
                launch.get_by_role('button',name='Zaloguj się',exact=True).click()
                expect(launch.get_by_role('heading',name='Notification fixture eta')).to_be_visible()
                expect(launch).to_have_url(BASE+'/#/mail/'+eta_id[5:])
                expect(panel.get_by_text('0 nowych',exact=True)).to_be_visible(timeout=10000)
            finally:
                protocol_cold.close()
        finally:
            # Drain the only page route before reload can cancel a poll
            # between fetch and fulfill. The context network guard stays active.
            if external_delivery is not None:self.page.unroute_all(behavior='wait')
            if not second.is_closed():second.close()
        panel.get_by_role('button',name='Wyczyść wszystko',exact=True).click()
        expect(panel.get_by_text('Brak powiadomień',exact=True)).to_be_visible()
        self.page.reload()
        expect(self.page.locator('main')).to_be_visible()
        self.page.get_by_role('button',name='Powiadomienia',exact=True).click()
        expect(panel.get_by_text('Brak powiadomień',exact=True)).to_be_visible()
        self.assertEqual(mailpit()['total'],7)
        anonymous=self.browser.new_context()
        try:
            self.assertEqual(anonymous.request.post(BASE+'/api/notifications/poll',data={'client':'a'*32}).status,403)
        finally:anonymous.close()

    def test_09_notification_presence_lifecycle(self):
        # Inspect only the isolated fixture's client IDs, never push secrets.
        def present(client, *, polling=False):
            script = """import sqlite3, sys, time
try:
    db = sqlite3.connect('file:/var/lib/devstack-web/notifications.sqlite3?mode=ro',
                         uri=True, timeout=float(sys.argv[2]))
    print(db.execute('SELECT COUNT(*) FROM clients WHERE id=? AND expires>?',
                     (sys.argv[1], int(time.time()))).fetchone()[0])
except sqlite3.OperationalError as error:
    if getattr(error, 'sqlite_errorcode', 0) & 255 != sqlite3.SQLITE_BUSY:
        raise
    print('busy')
"""
            value = subprocess.check_output(['sudo', '-u', 'devstackweb', 'python3', '-c', script,
                                             client, '0.2' if polling else '5'], text=True, timeout=7).strip()
            if polling and value == 'busy':
                return None
            self.assertIn(value, ('0', '1'), 'Notification lease read failed')
            return value == '1'

        def wait_presence(client, expected):
            # A busy collector is never evidence that a lease disappeared.
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if present(client, polling=True) is expected:
                    return
                self.page.wait_for_timeout(100)
            self.fail('Unexpected or unreadable lease state for ' + client)

        def poll_response(response):
            return response.url==BASE+'/api/notifications/poll' and response.status==200

        with self.page.expect_response(poll_response) as first:
            self.goto('dashboard')
        original=first.value.request.post_data_json['client']
        self.assertTrue(present(original))
        # Beacon has no custom header. The body-token exception is restricted
        # to this exact same-origin JSON endpoint and still uses the session
        # token. Bad requests cannot remove the live document.
        leave_url=BASE+'/api/notifications/leave'
        for headers,body in [
            ({'Origin':BASE},{'client':original,'csrf':'invalid'}),
            ({'Origin':'https://evil.invalid'},{'client':original,'csrf':self.csrf}),
            ({},{'client':original,'csrf':self.csrf}),
            ({'Origin':BASE,'Content-Type':'text/plain'},{'client':original,'csrf':self.csrf}),
            ({'Origin':BASE},{'client':original,'csrf':self.csrf,'extra':True}),
            ({'Origin':BASE,'X-CSRF-Token':'invalid'},{'client':original,'csrf':self.csrf}),
        ]:
            self.assertEqual(self.context.request.post(leave_url,headers=headers,data=body).status,403)
        self.assertEqual(self.context.request.post(BASE+'/api/notifications/manage',
            headers={'Origin':BASE},data={'action':'read-all','csrf':self.csrf}).status,403)
        self.assertTrue(present(original))
        probe='c'*32
        self.assertEqual(self.post('/api/notifications/poll',{'client':probe}).status,200)
        self.assertTrue(present(probe))
        self.assertEqual(self.context.request.post(leave_url,headers={'Origin':BASE},
            data={'client':probe,'csrf':self.csrf}).status,200)
        self.assertFalse(present(probe))
        second=self.context.new_page()
        try:
            with second.expect_response(poll_response) as other:
                second.goto(BASE+'/#/dashboard')
            client=other.value.request.post_data_json['client']
            self.assertNotEqual(original,client)
            self.assertTrue(present(client))
            second.wait_for_function('navigator.serviceWorker.controller !== null')
            requests=[]
            second.on('request',lambda req: requests.append(req.url) if req.url==BASE+'/api/notifications/poll' else None)
            # Drive the actual pagehide handler deterministically, leaving the
            # test document available to exercise a BFCache-style restoration.
            with self.context.expect_event('response',lambda r:r.url==leave_url and r.status==200) as leave:
                second.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))")
            self.assertEqual(leave.value.request.post_data_json['client'],client)
            self.assertIsNotNone(leave.value.request.service_worker)
            wait_presence(client,False)
            self.assertTrue(present(original))
            # Replay an older request at the authenticated API boundary.
            stale=self.post('/api/notifications/poll',{'client':client})
            self.assertEqual(stale.status,200)
            self.assertEqual(stale.json()['result']['toast'],[])
            self.assertEqual(self.context.request.get(BASE+'/api/state',headers={'X-DevStack-Client':client}).status,200)
            self.assertFalse(present(client))
            before=len(requests)
            second.evaluate("window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('hashchange')); document.dispatchEvent(new Event('visibilitychange'))")
            second.wait_for_timeout(5500) # Cross the real 5s heartbeat interval.
            self.assertEqual(len(requests),before,'Closed document started another poll')
            with second.expect_response(poll_response) as restored:
                second.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
            resumed=restored.value.request.post_data_json['client']
            self.assertNotEqual(resumed,client)
            self.assertTrue(present(resumed))
            self.assertFalse(present(client))
            # A genuine reload also releases the previous lifetime. Verify
            # that pagehide records the retired ID for the new document;
            # this covers the teardown-request loss seen in the previous CI.
            with second.expect_response(poll_response) as reloaded:
                second.reload()
            fresh=reloaded.value.request.post_data_json['client']
            self.assertNotIn(fresh,[original,client,resumed])
            self.assertIn(resumed,reloaded.value.request.post_data_json.get('retired',[]))
            wait_presence(resumed,False)
            self.assertTrue(present(fresh))
            self.assertTrue(present(original))
            # Exercise the uncontrolled-document fallback and deliberately
            # lose its beacon. The next authenticated poll must recover it.
            second.evaluate("""() => {
                Object.defineProperty(navigator.serviceWorker,'controller',{get:()=>null});
                const request=window.fetch;
                window.fetch=(url,options)=>url==='/api/notifications/leave'
                    ? Promise.reject(new TypeError('Fixture drops leave fetch')) : request(url,options);
                Object.defineProperty(navigator,'sendBeacon',{value:()=>true});
            }""")
            with second.expect_response(poll_response) as recovered:
                second.reload()
            latest=recovered.value.request.post_data_json['client']
            self.assertNotIn(latest,[original,client,resumed,fresh])
            self.assertIn(fresh,recovered.value.request.post_data_json.get('retired',[]))
            wait_presence(fresh,False)
            self.assertTrue(present(latest))
            self.assertTrue(present(original))
            # Real navigation away with no DevStack successor: no recovery
            # poll is available. The worker must deliver this leave.
            second.wait_for_function('navigator.serviceWorker.controller !== null')
            second.goto('about:blank')
            wait_presence(latest,False)
            self.assertTrue(present(original))
            self.assertEqual(self.post('/api/notifications/poll',{'client':latest}).status,200)
            self.assertFalse(present(latest))

            with second.expect_response(poll_response) as reopened:
                second.goto(BASE+'/#/dashboard')
            closing=reopened.value.request.post_data_json['client']
            self.assertNotIn(closing,[original,client,resumed,fresh,latest])
            self.assertTrue(present(closing))
            second.wait_for_function('navigator.serviceWorker.controller !== null')
            with second.expect_event('close'):
                second.close(run_before_unload=True)
            wait_presence(closing,False)
            self.assertTrue(present(original))
        finally:
            if not second.is_closed():second.close()

    def test_05_login_screen_and_form(self):
        anonymous=self.browser.new_context(viewport={'width':853,'height':950})
        self.addCleanup(anonymous.close)
        login=anonymous.new_page()
        for theme in ['light','dark']:
            self.assertEqual(self.post('/api/preferences',{'theme':theme}).status,200)
            login.goto(BASE)
            expect(login.get_by_role('heading',name='Logowanie',exact=True)).to_be_visible()
            login.screenshot(path=str(OUT / ('853-'+theme+'-login.png')),full_page=True)
        login.get_by_label('Hasło administratora',exact=True).fill(os.environ['DEVSTACK_E2E_PASSWORD'])
        login.get_by_role('button',name='Zaloguj się',exact=True).click()
        expect(login.get_by_role('heading',name='Przegląd',exact=True)).to_be_visible()
        login.get_by_role('button',name='Otwórz menu').click()
        login.get_by_role('button',name='Wyloguj',exact=True).click()
        expect(login.get_by_role('heading',name='Logowanie',exact=True)).to_be_visible()
        expect(login.get_by_label('Hasło administratora',exact=True)).to_have_value('')
        expect(login.locator('body')).not_to_have_css('overflow','hidden')
        login.get_by_label('Hasło administratora',exact=True).fill(os.environ['DEVSTACK_E2E_PASSWORD'])
        login.get_by_role('button',name='Zaloguj się',exact=True).click()
        expect(login.get_by_role('heading',name='Przegląd',exact=True)).to_be_visible()
        self.assertTrue(login.locator('aside').evaluate('e=>e.inert'))

    def test_06_mailpit_offline_and_recovery(self):
        send('Retained through Mailpit stop')
        self.wait_total(1)

        def wait_state(state):
            for _ in range(100):
                value=self.context.request.get(BASE+'/api/state').json()['result']
                if value['mailpit']==state and not value.get('service_action_pending'):return
                time.sleep(.2)
            self.fail('Mailpit did not reach '+state)

        wait_state('active')
        self.assertEqual(self.post('/api/services/control',{'service':'mailpit','action':'stop','confirmed':True}).status,200)
        try:
            wait_state('inactive')
            self.goto('mail')
            expect(self.page.get_by_text('Mailpit jest zatrzymany',exact=True)).to_be_visible()
            for theme in ['light','dark']:
                self.theme(theme)
                self.shot('853-'+theme+'-mail-offline')
                self.page.get_by_role('button',name='Konfiguracja poczty',exact=True).click()
                expect(self.page.locator('dialog:modal').get_by_text('sudo systemctl start devstack-mailpit.service',exact=True)).to_be_visible()
                self.page.get_by_role('button',name='Zamknij konfigurację',exact=True).click()
        finally:
            self.assertEqual(self.post('/api/services/control',{'service':'mailpit','action':'start','confirmed':True}).status,200)
            wait_state('active')
        self.page.get_by_role('button',name='Odśwież dane usług i projektów',exact=True).click()
        expect(self.message_button('Retained through Mailpit stop')).to_be_visible()


    def test_10_visible_toast_marks_exact_history_read(self):
        self.goto('dashboard')
        self.wait_notification_cycle()
        self.assertEqual(self.post('/api/notifications/manage',{'action':'clear'}).status,200)
        bell=self.page.get_by_role('button',name='Powiadomienia',exact=True)
        bell.click()
        panel=self.page.get_by_role('region',name='Historia powiadomień')
        expect(panel.get_by_text('Brak powiadomień',exact=True)).to_be_visible()
        toasts=self.page.locator('[data-slot="toast"]')
        dot='[aria-label="Nieprzeczytane"]'

        def history_for_mail(subject):
            matches = [row['ID'] for row in mailpit()['messages'] if row['Subject'] == subject]
            self.assertEqual(len(matches), 1)
            self.assertRegex(matches[0], r'^[A-Za-z0-9]{22}$')
            return panel.locator(f'[data-notification-id="mail-{matches[0]}"]').filter(has_text=subject)

        send('Toast expiry fixture')
        self.wait_total(1)
        expiry=history_for_mail('Toast expiry fixture')
        expiry_toast=toasts.filter(has_text='Toast expiry fixture')
        expect(expiry_toast).to_be_visible(timeout=20000)
        expect(expiry.locator(dot)).to_have_count(1)
        expect(expiry_toast).to_have_count(0,timeout=22000)
        expect(expiry.locator(dot)).to_have_count(0,timeout=10000)
        expect(expiry).to_have_count(1)
        expect(panel.get_by_text('0 nowych',exact=True)).to_be_visible()
        # A real close button must use the same exact-event path.
        send('Toast close fixture')
        self.wait_total(2)
        manual=history_for_mail('Toast close fixture')
        manual_toast=toasts.filter(has_text='Toast close fixture')
        expect(manual_toast).to_be_visible(timeout=20000)
        expect(manual.locator(dot)).to_have_count(1)
        panel.get_by_role('button',name='Zamknij historię').click()
        manual_toast.get_by_role('button',name='Zamknij powiadomienie').click()
        bell.click()
        expect(manual.locator(dot)).to_have_count(0,timeout=10000)
        expect(manual).to_have_count(1)
        # A hidden document cannot acknowledge a toast merely because
        # its closure callback runs. Override visibility only in this test,
        # and use the actual close button; the unit test also covers expiry.
        self.page.evaluate("Object.defineProperty(document,'visibilityState',{configurable:true,get:()=> 'hidden'})")
        send('Toast hidden fixture')
        self.wait_total(3)
        hidden=history_for_mail('Toast hidden fixture')
        hidden_toast=toasts.filter(has_text='Toast hidden fixture')
        expect(hidden_toast).to_be_visible(timeout=20000)
        expect(hidden.locator(dot)).to_have_count(1)
        panel.get_by_role('button',name='Zamknij historię').click()
        hidden_toast.get_by_role('button',name='Zamknij powiadomienie').click()
        expect(hidden_toast).to_have_count(0,timeout=5000)
        self.page.evaluate("delete document.visibilityState")
        bell.click()
        expect(hidden.locator(dot)).to_have_count(1)
        # Reproduce the reported case: the operation starts as a local
        # loading toast but the API allocates a separate persistent op-ID.
        panel.get_by_role('button',name='Zamknij historię').click()
        self.goto('mail')
        expect(self.message_button('Toast hidden fixture')).to_be_visible()
        self.page.get_by_role('button',name='Opróżnij',exact=True).click()
        self.page.get_by_role('button',name='Potwierdź',exact=True).click()
        expect(self.page.get_by_text('Skrzynka jest pusta.',exact=True)).to_be_visible()
        direct_toast=toasts.filter(has_text='Opróżniono skrzynkę.')
        expect(direct_toast).to_be_visible()
        bell.click()
        direct=panel.locator('[data-notification-id]').filter(has_text='Opróżniono skrzynkę')
        expect(direct.locator(dot)).to_have_count(1,timeout=5000)
        expect(direct_toast).to_have_count(0,timeout=15000)
        expect(direct.locator(dot)).to_have_count(0,timeout=10000)
        expect(hidden.locator(dot)).to_have_count(1)
        expect(panel.get_by_text('1 nowych',exact=True)).to_be_visible()
        self.page.reload()
        expect(self.page.locator('main')).to_be_visible()
        bell.click()
        expect(direct).to_have_count(1)
        expect(direct.locator(dot)).to_have_count(0)
        expect(hidden.locator(dot)).to_have_count(1)


    def test_11_actual_service_completion_notification(self):
        # Exercise the real installed daemon, delayed systemd unit,
        # receipt collector and browser history, not a mocked status.
        self.goto('dashboard')
        self.wait_notification_cycle()
        self.assertEqual(self.post('/api/notifications/manage',{'action':'clear'}).status,200)
        def pid():
            return subprocess.check_output(['systemctl','show','--property=MainPID','--value','devstack-mailpit.service'],text=True).strip()
        before=pid()
        self.assertNotEqual(before,'0')
        response=self.post('/api/services/control',{'service':'mailpit','action':'restart','confirmed':True})
        self.assertEqual(response.status,200,response.text())
        accepted=response.json()['result']
        self.assertTrue(accepted['accepted'])
        event_id='service-'+accepted['receipt']
        self.assertNotEqual(accepted['notification_id'],event_id)
        for _ in range(150):
            state=self.context.request.get(BASE+'/api/state').json()['result']
            if state['mailpit']=='active' and not state['service_action_pending'] and pid()!=before:break
            self.page.wait_for_timeout(200)
        else:self.fail('Mailpit did not actually restart')
        bell=self.page.get_by_role('button',name='Powiadomienia',exact=True)
        bell.click()
        panel=self.page.get_by_role('region',name='Historia powiadomień')
        ack=panel.locator('[data-notification-id="'+accepted['notification_id']+'"]')
        outcome=panel.locator('[data-notification-id="'+event_id+'"]')
        expect(ack.get_by_text('Polecenie usługi przyjęte',exact=True)).to_be_visible()
        expect(outcome.get_by_text('Usługa uruchomiona ponownie',exact=True)).to_be_visible(timeout=20000)
        expect(outcome.get_by_text('Mailpit — restart',exact=True)).to_be_visible()
        expect(outcome).to_have_count(1)
        # Repeated collection and deletion must not recreate the receipt.
        outcome.get_by_role('button',name='Usuń powiadomienie: Usługa uruchomiona ponownie').click()
        expect(outcome).to_have_count(0)
        self.wait_notification_cycle()
        self.page.reload()
        expect(self.page.locator('main')).to_be_visible()
        bell.click()
        expect(outcome).to_have_count(0)
        expect(ack).to_have_count(1)


    def test_11b_service_autostart_in_panel_only(self):
        self.goto('dashboard')
        def read_service():
            rows=self.context.request.get(BASE+'/api/state').json()['result']['managed_services']
            return next(row for row in rows if row['id']=='mailpit')
        original=read_service()['autostart']
        self.assertIsInstance(original,bool)
        def pid():
            return subprocess.check_output(['systemctl','show','--property=MainPID','--value','devstack-mailpit.service'],text=True).strip()
        before=pid()
        self.assertNotEqual(before,'0')
        row=self.page.locator('main button[data-service-id="mailpit"]')
        dialog=self.page.locator('dialog:modal')
        try:
            row.click()
            switch=dialog.get_by_role('switch',name='Autostart')
            expect(switch).to_have_attribute('aria-checked',str(original).lower())
            switch.click()
            expect(switch).to_have_attribute('aria-checked',str(not original).lower(),timeout=15000)
            self.assertIs(read_service()['autostart'],not original)
            self.assertEqual(pid(),before)
            close=dialog.get_by_role('button',name='Zamknij',exact=True)
            expect(close).to_be_enabled(timeout=15000)
            close.click()
            expect(row.get_by_text('Autostart',exact=True)).to_have_count(0 if original else 1)
            self.page.reload()
            expect(row).to_be_visible()
            expect(row.get_by_text('Autostart',exact=True)).to_have_count(0 if original else 1)
            self.page.locator('main button[data-service-id="nginx"]').click()
            expect(dialog.get_by_role('switch',name='Autostart')).to_be_disabled()
            self.assertEqual(self.post('/api/services/autostart',{'service':'nginx','enabled':False}).status,422)
        finally:
            restored=self.post('/api/services/autostart',{'service':'mailpit','enabled':original})
            self.assertEqual(restored.status,200,restored.text())
            self.assertEqual(pid(),before)


    def test_11c_native_dialog_move_during_toast_exit(self):
        # Reproduce the real race: moving the live host while Base UI is
        # waiting for a closing toast's CSS transitions to finish must not
        # strand an invisible ending item in the store. Test BOTH directions.
        self.goto('dashboard')
        self.wait_notification_cycle()
        self.assertEqual(self.post('/api/notifications/manage',{'action':'clear'}).status,200)
        self.dismiss_visible_toasts()
        all_toasts=self.page.locator('[data-slot="toast"]')
        expect(all_toasts).to_have_count(0)
        for opening, subject, count in (
                (True,'Portal move while opening',1),
                (False,'Portal move while closing',2)):
            send(subject)
            self.wait_total(count)
            notice=all_toasts.filter(has_text=subject)
            expect(notice).to_be_visible(timeout=20000)
            notice.hover()
            # The two actual UI button activations must happen within the
            # same running exit animation, not after its normal completion.
            # Use animation frames to synchronize the race deterministically;
            # no CSS, toast state or application responses are overridden.
            result=self.page.evaluate("""async ({opening,subject})=>{
                const host=document.querySelector('[data-slot="toast-host"]');
                const toast=[...host.querySelectorAll('[data-slot="toast"]')].find(e=>e.textContent.includes(subject));
                const target=opening
                    ? document.querySelector('main button[data-service-id="mariadb"]')
                    : document.querySelector('dialog:modal button[aria-label="Zamknij"]');
                const close=toast?.querySelector('[data-slot="toast-close"]');
                if(!target||!close)throw new Error('Missing real toast or service control');
                const frame=()=>new Promise(requestAnimationFrame);
                close.click();
                for(let i=0;i<60;i++){
                    await frame();
                    if(toast.hasAttribute('data-ending-style')&&toast.getAnimations().some(a=>a.playState==='running'))break;
                }
                // Allow Base UI's own animation-completion observer to attach.
                await frame();
                const animations=toast.getAnimations().filter(a=>a.playState==='running');
                if(!toast.hasAttribute('data-ending-style')||!animations.length)throw new Error('No running exit animation to exercise');
                const finished=Promise.allSettled(animations.map(a=>a.finished));
                target.click();
                // The browser or React may synchronously resolve styles during
                // dialog focus restoration, before MutationObserver delivery.
                // Exercise that ordering explicitly; a late move must fail.
                toast.getBoundingClientRect();
                toast.getAnimations();
                await frame();
                const parent=opening?document.querySelector('dialog:modal'):document.body;
                const moved=!!parent&&host.parentElement===parent&&toast.isConnected&&host.contains(toast);
                const outcomes=await finished;
                return {moved,animations:animations.length,cancelled:outcomes.filter(a=>a.status==='rejected').length};
            }""",{'opening':opening,'subject':subject})
            self.assertGreater(result['animations'],0,result)
            self.assertTrue(result['moved'],result)
            self.assertEqual(result['cancelled'],0,{'opening':opening,**result})
            # Count the actual DOM item, INCLUDING data-ending-style. Merely
            # hiding or filtering out the stuck toast is not a successful exit.
            expect(notice).to_have_count(0,timeout=5000)
            expect(self.page.locator('dialog:modal')).to_have_count(1 if opening else 0)
        expect(self.page.locator('body > [data-slot="toast-host"]')).to_have_count(1)
        expect(all_toasts).to_have_count(0)


    def test_12_native_toast_stack_and_no_animation_overflow(self):
        # Real mail notices, a native modal, and the real toast manager.
        self.goto('dashboard')
        self.page.set_viewport_size({'width':600,'height':850})
        self.wait_notification_cycle()
        self.assertEqual(self.post('/api/notifications/manage',{'action':'clear'}).status,200)
        self.dismiss_visible_toasts()
        self.page.locator('main button').filter(has_text='MariaDB').click()
        dialog=self.page.locator('dialog:modal')
        host=dialog.locator('[data-slot="toast-host"]')
        expect(host).to_have_count(1)
        self.page.mouse.move(1,1)
        send('Stack fixture first')
        self.wait_total(1)
        cards=host.locator('[data-slot="toast"]:not([data-ending-style])')
        first=cards.filter(has_text='Stack fixture first')
        expect(first).to_be_visible(timeout=20000)
        # Hold the first toast using actual hover while the next collection
        # runs, then leave the viewport to see the native collapsed stack.
        first.hover()
        expect(first).to_have_attribute('data-expanded','')
        send('Stack fixture second with a different and longer subject for height measurement')
        self.wait_total(2)
        second=cards.filter(has_text='Stack fixture second')
        expect(second).to_be_visible(timeout=20000)
        # A new frontmost toast moves the hovered card during its animation.
        # Re-enter the settled frontmost card, then leave the actual viewport
        # for a known non-toast element within the native modal. Do not rely
        # on backdrop hit testing or an old pointer position after insertion.
        second.hover()
        expect(second).to_have_attribute('data-expanded','')
        self.assertFalse(host.evaluate('e=>e.contains(document.activeElement)'), 'Hover must not move keyboard focus into the toast stack')
        dialog.get_by_role('heading',name='MariaDB',exact=True).hover()
        expect(first).not_to_have_attribute('data-expanded','')
        expect(second).not_to_have_attribute('data-expanded','')
        expect(first.locator('[data-slot="toast-content"]')).to_have_css('opacity','0')
        expect(second.locator('[data-slot="toast-content"]')).to_have_css('opacity','1')
        expect(cards).to_have_count(2)
        self.page.wait_for_timeout(550)
        collapsed=host.evaluate("""e=>{
            const cards=[...e.querySelectorAll('[data-slot="toast"]:not([data-ending-style])')];
            const [front,back]=cards.map(c=>c.getBoundingClientRect());
            const viewport=e.querySelector('[data-slot="toast-viewport"]').getBoundingClientRect();
            return {overlap:back.bottom-front.top,frontWidth:front.width,backWidth:back.width,
              rightGap:innerWidth-front.right,aligned:Math.abs(front.right-viewport.right)<1,
              clipping:getComputedStyle(e).overflowX};
        }""")
        self.assertGreater(collapsed['overlap'],0,collapsed)
        self.assertLess(collapsed['backWidth'],collapsed['frontWidth'],collapsed)
        self.assertTrue(collapsed['aligned'],collapsed)
        self.assertLess(collapsed['rightGap'],40,collapsed)
        self.assertEqual(collapsed['clipping'],'clip')
        self.shot('600-toast-collapsed-modal')
        second.hover()
        expect(first).to_have_attribute('data-expanded','')
        expect(first.locator('[data-slot="toast-content"]')).to_have_css('opacity','1')
        self.page.wait_for_timeout(550)
        self.assertTrue(host.evaluate("""e=>{
            const [front,back]=[...e.querySelectorAll('[data-slot="toast"]:not([data-ending-style])')].map(c=>c.getBoundingClientRect());
            return back.bottom<front.top && Math.abs(back.width-front.width)<1;
        }"""))
        self.shot('600-toast-expanded-modal')
        # Sample every rendered frame of the real dismiss animation, not
        # just the final screenshot. Neither the document nor the modal
        # may acquire extra horizontal scrollable width.
        self.page.evaluate("""()=>{
            const elements=[document.documentElement,document.body,document.querySelector('dialog:modal')];
            const baseline=elements.map(e=>e.scrollWidth);
            window.__toastOverflow=new Promise(resolve=>{
                const end=performance.now()+1500;let max=0;
                function sample(){
                    elements.forEach((e,i)=>{max=Math.max(max,e.scrollWidth-baseline[i])});
                    if(performance.now()<end)requestAnimationFrame(sample);else resolve(max);
                }
                requestAnimationFrame(sample);
            });
        }""")
        second.get_by_role('button',name='Zamknij powiadomienie',exact=True).click()
        expect(second).to_have_count(0)
        expect(host.locator('[data-slot="toast"]').filter(has_text='Stack fixture second')).to_have_count(0)
        self.assertEqual(self.page.evaluate('window.__toastOverflow'),0)
        expect(first).to_be_visible()
        # Closing the modal moves the same live portal back to the document.
        dialog.get_by_role('button',name='Zamknij',exact=True).click()
        expect(self.page.locator('body > [data-slot="toast-host"]')).to_have_count(1)
        expect(self.page.locator('[data-slot="toast"]').filter(has_text='Stack fixture first')).to_be_visible()
        self.dismiss_visible_toasts()


BROWSER_GROUPS = {
    'isolated-mariadb': ('test_00_laravel_isolated_mariadb_from_normal_project_form',),
    # Installer toast navigation reuses the project created by test_01.
    'projects': (
        'test_01_real_project_and_all_views',
        'test_04_navigation_forms_widgets_and_service_confirmation',
        'test_07_global_toasts_and_job_presentation',
    ),
    'mail': (
        'test_02_mail_rendering_download_search_pagination_and_deletion',
        'test_06_mailpit_offline_and_recovery',
    ),
    'pwa': ('test_08_pwa_and_notification_history', 'test_08a_pwa_deployed_versions_and_widget_refresh'),
    'notifications': (
        'test_09_notification_presence_lifecycle',
        'test_10_visible_toast_marks_exact_history_read',
        'test_11_actual_service_completion_notification',
        'test_11b_service_autostart_in_panel_only',
        'test_11c_native_dialog_move_during_toast_exit',
        'test_12_native_toast_stack_and_no_animation_overflow',
    ),
    'platform': (
        'test_01b_wsl_ca_button_installs_only_public_ca',
        'test_04a_access_settings_moves_paperclip_recovery',
        'test_04b_live_external_service_status',
        'test_04c_live_unexpected_service_failure',
        'test_04d_ai_panel_separates_connection_execution_and_local_admission',
        'test_04e_monitor_excludes_project_configuration',
        'test_05_login_screen_and_form',
        'test_05b_password_change_invalidates_two_browser_contexts',
        # Rate limiting is deliberately shared by all sessions in this runner.
        'test_03_session_csrf_origin_validation_and_rate_limit',
    ),
}


def select_tests(group):
    tests = unittest.defaultTestLoader.loadTestsFromTestCase(BrowserAcceptance)
    assigned = [name for names in BROWSER_GROUPS.values() for name in names]
    by_name = {test._testMethodName: test for test in tests}
    if set(assigned) != set(by_name) or len(assigned) != len(by_name):
        raise RuntimeError('Each browser regression must belong to exactly one CI group.')
    if group is None:
        # Preserve the original serial order for local acceptance.
        return sorted(tests, key=lambda test: test._testMethodName == 'test_03_session_csrf_origin_validation_and_rate_limit')
    return [by_name[name] for name in BROWSER_GROUPS[group]]


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--group', choices=BROWSER_GROUPS)
    args = parser.parse_args()
    if args.group == 'isolated-mariadb' and not (
            os.environ.get('DEVSTACK_E2E_ISOLATED_MARIADB') == '1'
            and os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'):
        parser.error('isolated-mariadb requires the disposable hosted database fixture; refusing to skip')
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(select_tests(args.group)))
    (OUT / 'report.json').write_text(json.dumps({'tests':result.testsRun,'failures':[(str(t),msg) for t,msg in result.failures],'errors':[(str(t),msg) for t,msg in result.errors],'success':result.wasSuccessful()},ensure_ascii=False,indent=2))
    raise SystemExit(not result.wasSuccessful())
