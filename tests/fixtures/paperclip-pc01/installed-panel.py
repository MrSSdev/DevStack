"""Chromium against the installed loopback panel, using unmodified network traffic."""
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = 'https://devstack.test'
STATE = '/api/paperclip/admin/state'
STOP = '/api/paperclip/admin/stop'
ACCESS = '/api/paperclip/admin/access'


class InstalledPanel:
    def __init__(self, stack, password):
        pw = stack.enter_context(sync_playwright())
        executable = shutil.which('google-chrome')
        assert executable, 'Hosted Chromium executable missing'
        browser = pw.chromium.launch(executable_path=executable, chromium_sandbox=True)
        stack.callback(browser.close)
        self.context = browser.new_context(viewport={'width': 320, 'height': 640}, is_mobile=True,
                                           has_touch=True, service_workers='block')
        self.anonymous = browser.new_context(service_workers='block')
        assert self.anonymous.request.get(ORIGIN + STATE).status == 401
        self.page = self.context.new_page()
        self.page.set_default_timeout(6500)
        self.errors = []
        self.mutations = []
        self.page.on('pageerror', lambda error: self.errors.append(type(error).__name__))
        self.page.on('request', self.observe_request)
        response = self.page.goto(ORIGIN + '/#/extensions/local-ai')
        assert response.status == 200 and response.security_details()['protocol'].startswith('TLS')
        self.page.get_by_label('Hasło administratora', exact=True).fill(password)
        self.page.get_by_role('button', name='Zaloguj się', exact=True).press('Enter')
        self.integration = self.page.get_by_role('region', name='Integracja Paperclip', exact=True)
        self.access = self.page.get_by_role('region', name='Dostęp do projektu', exact=True)
        self.sessions = self.page.get_by_role('region', name='Sesje agentów', exact=True)
        self.dialog = self.page.get_by_role('alertdialog', name='Zatrzymać tę sesję?', exact=True)
        self.stop = self.sessions.get_by_role('button', name='Zatrzymaj sesję', exact=True)
        expect(self.integration.get_by_text('Zablokowana', exact=True)).to_be_visible()
        self.csrf = self.context.request.get(ORIGIN + '/api/session').json()['csrf']
        self.events = []

    def observe_request(self, request):
        path = urlsplit(request.url).path
        if request.method == 'POST' and path in (STOP, ACCESS):
            self.mutations.append((path, request.post_data_json,
                                   request.header_value('origin') == ORIGIN,
                                   request.header_value('x-csrf-token') == self.csrf))

    def active(self, target):
        expect(self.sessions.get_by_text(target['run_id'], exact=True)).to_be_visible()
        expect(self.integration.get_by_text('Stan nieznany', exact=True)).to_be_visible()
        expect(self.integration.get_by_text('Zweryfikowana', exact=True)).to_have_count(0)
        expect(self.access.get_by_role('button', name='Zleć zmianę profilu').and_(self.page.locator(':enabled'))).to_have_count(0)
        expect(self.page.get_by_role('button', name='Wyślij do modelu')).to_have_count(0)
        expect(self.page.get_by_label('Model', exact=True)).to_have_count(0)

    def open_stop(self, target, width):
        self.page.set_viewport_size({'width': width, 'height': 640})
        self.active(target)
        assert self.page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        self.stop.focus()
        self.page.keyboard.press('Enter')
        expect(self.dialog.get_by_text(target['session_id'], exact=True)).to_be_visible()
        expect(self.dialog.get_by_text(target['run_id'], exact=True)).to_be_visible()
        expect(self.dialog.get_by_role('button', name='Anuluj', exact=True)).to_be_focused()
        assert self.dialog.evaluate('dialog => dialog.scrollWidth <= dialog.clientWidth')

    def stale_dialog(self, target):
        self.open_stop(target, 320)
        self.page.keyboard.press('Escape')
        expect(self.dialog).to_have_count(0)
        expect(self.stop).to_be_focused()
        session = self.anonymous.request.get(ORIGIN + '/api/session').json()
        assert not session['authenticated']
        denied = self.anonymous.request.post(ORIGIN + STOP, data=target,
                                              headers={'Origin': ORIGIN, 'X-CSRF-Token': session['csrf']})
        assert denied.status == 401
        csrf_denied = self.context.request.post(ORIGIN + STOP, data=target, headers={'Origin': ORIGIN})
        assert csrf_denied.status == 403
        self.open_stop(target, 320)

    def successor(self, previous, target):
        assert previous['session_id'] == target['session_id'] and previous['run_id'] != target['run_id']
        expect(self.dialog).to_have_count(0)
        self.active(target)
        expect(self.sessions.get_by_text(previous['run_id'], exact=True)).to_have_count(0)
        assert not self.mutations, 'The stale dialog submitted a mutation'
        self.events.append({'case': 'stale-dialog', 'before': previous, 'successor': target,
                            'browser_mutations': 0, 'unauthenticated': 401, 'csrf_missing': 403})

    def confirm(self, target, width):
        self.open_stop(target, width)
        start = len(self.mutations)
        confirm = self.dialog.get_by_role('button', name='Potwierdź zatrzymanie', exact=True)
        with self.page.expect_response(lambda response: urlsplit(response.url).path == STOP
                                       and response.request.method == 'POST') as received:
            confirm.focus()
            self.page.keyboard.press('Enter')
        response = received.value
        assert response.status == 200, ('keyboard Stop', width, response.status)
        reply = response.json()
        assert reply['ok'] is True
        keys = (*target, 'settlement', 'outcome')
        assert {key: reply['result'][key] for key in keys} == {**target, 'settlement': 'confirmed', 'outcome': 'stopped'}
        assert self.mutations[start:] == [(STOP, target, True, True)]
        expect(self.dialog).to_have_count(0)
        expect(self.sessions.get_by_role('heading', name='Sesje agentów', exact=True)).to_be_focused()
        expect(self.sessions.get_by_text(target['run_id'], exact=True)).to_have_count(0)
        self.events.append({'case': 'keyboard-stop', 'width': width, 'target': target,
                            'origin_verified': True, 'csrf_verified': True, 'outcome': 'stopped'})

    def finish(self, destination):
        import json

        assert not self.errors, self.errors
        assert [event['case'] for event in self.events] == ['stale-dialog', 'keyboard-stop', 'keyboard-stop']
        assert [event['width'] for event in self.events[1:]] == [320, 360]
        Path(destination).write_text(json.dumps(self.events, indent=2) + '\n')
        print('PASS installed Chromium exact Stop at 320 and 360 and stale successor', flush=True)
