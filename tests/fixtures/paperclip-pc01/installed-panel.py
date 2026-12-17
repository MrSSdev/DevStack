"""Chromium against the installed loopback panel, using unmodified network traffic."""
import json
import os
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright

ORIGIN = 'https://devstack.local'
STATE = '/api/paperclip/admin/state'
STOP = '/api/paperclip/admin/stop'
ACCESS = '/api/paperclip/admin/access'
MAINTENANCE = '/api/paperclip/admin/maintenance'
MAPPING = '/api/paperclip/admin/mapping'
PROFILE_LABELS = {'none': 'Brak dostępu', 'read-only': 'Tylko odczyt', 'developer': 'Odczyt i zapis'}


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
        self.maintenance_posts = []
        self.page.on('pageerror', lambda error: self.errors.append(type(error).__name__))
        self.page.on('request', self.observe_request)
        response = self.page.goto(ORIGIN + '/#/extensions/local-ai')
        assert response.status == 200 and response.security_details()['protocol'].startswith('TLS')
        self.page.get_by_label('Hasło administratora', exact=True).fill(password)
        self.page.get_by_role('button', name='Zaloguj się', exact=True).press('Enter')
        self.integration = self.page.get_by_role('region', name='Integracja Paperclip', exact=True)
        self.access = self.page.get_by_role('region', name='Dostęp do projektu', exact=True)
        self.sessions = self.page.get_by_role('region', name='Aktywne wykonania', exact=True)
        self.dialog = self.page.get_by_role('alertdialog', name='Zatrzymać tę sesję?', exact=True)
        self.stop = self.sessions.get_by_role('button', name='Zatrzymaj sesję', exact=True)
        expect(self.integration.get_by_text('Brak aktywnych sesji', exact=True)).to_be_visible()
        expect(self.integration.get_by_role('status', name='Połączenie wykonawcze Paperclip')).to_be_visible()
        expect(self.integration.get_by_role('status', name='Gotowość modeli')).to_have_count(0)
        self.csrf = self.context.request.get(ORIGIN + '/api/session').json()['csrf']
        self.events = []

    def observe_request(self, request):
        path = urlsplit(request.url).path
        if request.method == 'POST' and path == MAINTENANCE:
            self.maintenance_posts.append(request)
        elif request.method == 'POST' and path in (STOP, ACCESS, MAPPING):
            # header_value() asks the driver for raw headers and can yield to
            # the response waiter. Capture the request before any such wait.
            self.mutations.append(request)

    def verify_mutation(self, start, response, path, target):
        request = response.request
        sent = self.mutations[start:]
        try:
            body = request.post_data_json
        except (PlaywrightError, ValueError):
            body = None
        fields = {key: isinstance(body, dict) and key in body and body[key] == expected
                  for key, expected in target.items()}
        observed = {
            'path': path,
            'status': response.status,
            'post_count': len(sent),
            'response_is_observed_request': len(sent) == 1 and sent[0] is request,
            'post_path_verified': request.method == 'POST' and urlsplit(request.url).path == path,
            'body_fields_verified': fields,
            'body_keys_verified': isinstance(body, dict) and body.keys() == target.keys(),
            'origin_verified': request.header_value('origin') == ORIGIN,
            'csrf_verified': request.header_value('x-csrf-token') == self.csrf,
        }
        assert (observed['response_is_observed_request'] and observed['post_path_verified']
                and observed['body_keys_verified'] and all(fields.values())
                and observed['origin_verified'] and observed['csrf_verified']), observed

    def record(self, event):
        self.events.append(event)
        print('Chromium ' + json.dumps(event, sort_keys=True), flush=True)

    def active(self, target):
        details = self.sessions.locator('details').filter(has_text=target['run_id'])
        expect(details).to_have_count(1)
        if not details.evaluate('node => node.open'):
            details.locator('summary').press('Enter')
        expect(self.sessions.get_by_text(target['run_id'], exact=True)).to_be_visible()
        expect(self.integration.get_by_text('Wykonanie potwierdzone', exact=True)).to_be_visible()
        assert self.project_row(target['project_id'])['access']['profile'] == 'developer'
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
        self.stale_start = len(self.mutations)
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
        assert len(self.mutations) == self.stale_start, 'The stale dialog submitted a mutation'
        self.record({'case': 'stale-dialog', 'before': previous, 'successor': target,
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
        self.verify_mutation(start, response, STOP, target)
        expect(self.dialog).to_have_count(0)
        expect(self.sessions.get_by_role('heading', name='Aktywne wykonania', exact=True)).to_be_focused()
        expect(self.sessions.get_by_text(target['run_id'], exact=True)).to_have_count(0)
        self.check_history(target)
        assert len(self.mutations) == start + 1
        self.record({'case': 'keyboard-stop', 'width': width, 'target': target,
                     'origin_verified': True, 'csrf_verified': True, 'outcome': 'stopped'})

    def check_history(self, target):
        before = len(self.mutations), len(self.maintenance_posts)
        self.no_active_paperclip_sessions()
        nav = self.integration.get_by_role('navigation', name='Sekcje rozszerzenia')
        nav.get_by_role('button', name='Historia', exact=True).press('Enter')
        history = self.integration.get_by_role('region', name='Historia', exact=True)
        row = history.get_by_role('listitem').filter(has_text=target['run_id'])
        row.locator('details summary').press('Enter')
        expect(row.get_by_text(target['session_id'], exact=True)).to_be_visible()
        expect(row.get_by_text(target['run_id'], exact=True)).to_be_visible()
        expect(row).to_contain_text(self.project_row(target['project_id'])['name'])
        expect(row).to_contain_text('Zakończono lokalne wykonanie')
        expect(row).to_contain_text('Sprzątanie potwierdzone')
        expect(self.stop).to_have_count(0)
        nav.get_by_role('button', name='Przegląd', exact=True).press('Enter')
        self.no_active_paperclip_sessions()
        assert (len(self.mutations), len(self.maintenance_posts)) == before

    def access_denials(self, target):
        session = self.anonymous.request.get(ORIGIN + '/api/session').json()
        assert not session['authenticated']
        assert self.anonymous.request.post(ORIGIN + ACCESS, data=target,
                                           headers={'Origin': ORIGIN, 'X-CSRF-Token': session['csrf']}).status == 401
        assert self.context.request.post(ORIGIN + ACCESS, data=target, headers={'Origin': ORIGIN}).status == 403
        assert self.context.request.post(ORIGIN + ACCESS, data=target,
                                         headers={'Origin': 'https://invalid.test', 'X-CSRF-Token': self.csrf}).status == 403

    def project_row(self, project):
        state = self.context.request.get(ORIGIN + STATE).json()['result']
        return next(row for row in state['projects'] if row['project_id'] == project)

    def controller_request(self, path, target, headers):
        assert path in (MAPPING, ACCESS)
        try:
            return self.context.request.post(ORIGIN + path, data=target, timeout=29000,
                                             max_redirects=0, max_retries=0, headers=headers)
        except PlaywrightError:
            # Playwright transport errors may include the request headers.
            raise AssertionError('PC-01 controller transport failed: ' + path) from None

    def controller(self, path, target):
        # The disposable PC-01 pilot has no board catalogue. Exercise its
        # retained controller over the authenticated origin, outside the UI.
        # A page.evaluate promise has no Playwright action timeout. Bound the
        # request itself, never follow redirects and never replay a mutation.
        print('PC-01 controller begin', path, flush=True)
        response = self.controller_request(path, target, {'Origin': ORIGIN, 'X-CSRF-Token': self.csrf})
        print('PC-01 controller response', path, response.status, flush=True)
        assert response.url == ORIGIN + path and response.status == 200
        envelope = response.json()
        assert envelope['ok'] is True
        result = envelope['result']
        assert result['state'] == 'confirmed' and result['project_id'] == target['project_id']
        return result

    def change_cap(self, target, width):
        previous = self.project_row(target['project_id'])['cap']
        assert previous['revision'] == target['previous_revision']
        repeating = previous['profile'] == target['profile'] == 'none'
        result = self.controller(ACCESS, target)
        assert result['cap']['profile'] == target['profile']
        assert (result['cap']['revision'] == target['previous_revision']) == repeating
        assert result['drain'] in ('confirmed', 'not_required')
        if repeating:
            assert result['drain'] == 'confirmed'
        assert self.project_row(target['project_id'])['cap']['revision'] == result['cap']['revision']
        self.record({'case': 'controller-cap', 'width': width, 'target': target,
                     'cap': result['cap'], 'drain': result['drain'], 'csrf_verified': True, 'origin_verified': True})
        return result

    def service_state(self, project, service, consent, usage, width):
        state = self.project_row(project)[service]
        if consent is None:
            assert not state['set_consent']
            return
        assert state['supported'] is True
        assert state['consent'] == ('on' if consent else 'off')
        assert state['effective'] == {'Aktywne': 'active', 'Nieaktywne': 'inactive'}[usage]

    def browser_state(self, project, consent, usage, width):
        self.service_state(project, 'browser', consent, usage, width)

    def change_service_consent(self, target, service, width, *, live=False):
        if live:
            self.service_state(target['project_id'], service, True, 'Aktywne', width)
        else:
            previous = self.project_row(target['project_id'])['cap']
            assert previous['profile'] == 'developer' and previous['revision'] == target['previous_revision']
        enabled = service in target['services']
        result = self.controller(ACCESS, target)
        assert result['cap']['profile'] == 'developer' and result['cap']['services'] == target['services']
        assert result['cap']['revision'] != target['previous_revision']
        assert result['drain'] == ('not_required' if enabled else 'confirmed')
        if enabled:
            self.service_state(target['project_id'], service, True, 'Nieaktywne', width)
        self.record({'case': 'controller-' + service + '-consent', 'width': width, 'target': target,
                     'cap': result['cap'], 'drain': result['drain'], 'observed_live': live,
                     'csrf_verified': True, 'origin_verified': True})
        return result

    def change_admission(self, target, width, *, before_confirm=None):
        enable = target['action'] == 'enable'
        self.page.set_viewport_size({'width': width, 'height': 640})
        choice = self.integration.get_by_role('button', name='Zdejmij lokalną blokadę' if enable else
                                              'Zablokuj i zatrzymaj sesje', exact=True)
        choice.press('Enter')
        dialog = self.page.get_by_role('alertdialog', name='Zdjąć lokalną blokadę DevStack?' if enable else
                                       'Włączyć lokalną blokadę DevStack?', exact=True)
        expect(dialog.get_by_role('button', name='Anuluj', exact=True)).to_be_focused()
        if before_confirm:
            before_confirm()
        start = len(self.maintenance_posts)
        button = dialog.get_by_role('button', name='Potwierdź zdjęcie lokalnej blokady' if enable else
                                    'Potwierdź zatrzymanie', exact=True)
        with self.page.expect_response(lambda response: urlsplit(response.url).path == MAINTENANCE
                                       and response.request.method == 'POST') as received:
            button.press('Enter')
        response = received.value
        assert response.status == 200, ('Paperclip admission transition', response.status, response.json())
        result = response.json()['result']
        request = response.request
        sent = self.maintenance_posts[start:]
        origin_ok = request.header_value('origin') == ORIGIN
        csrf_ok = request.header_value('x-csrf-token') == self.csrf
        assert len(sent) == 1 and request.post_data_json == target and origin_ok and csrf_ok, {
            'post_count': len(sent), 'expected_request': target, 'observed_request': request.post_data_json,
            'origin_verified': origin_ok, 'csrf_verified': csrf_ok,
        }
        assert result['state'] == 'confirmed' and result['mode'] == ('open' if enable else 'off')
        assert result['revision'] != target['previous_revision']
        label = 'Brak lokalnej blokady' if enable else 'Wstrzymane, zatrzymanie potwierdzone'
        expect(self.sessions.get_by_text(label, exact=True)).to_be_visible()
        assert self.page.evaluate('document.documentElement.scrollWidth') <= width
        self.record({'case': 'keyboard-paperclip-maintenance', 'width': width, 'target': target,
                     'receipt': result, 'csrf_verified': True, 'origin_verified': True})
        return result

    def native_mapping_flow(self, project, remote, other, other_remote, state, permit):
        """Real HTTPS and installed controller; no model, task, or browser request mocks."""
        assert state()['projects'] == [] and permit() is None
        self.change_admission({'action': 'disable', 'previous_revision': state()['admission']['revision']}, 320)

        def mutate_mapping(remote_id, local=project):
            print('PC-01 read mapping revision', flush=True)
            mapping = state()['mapping']
            company = next(row for row in mapping['projects'] if row['project_id'] == local).get('paperclip_company_id')
            target = {'project_id': local, 'paperclip_project_id': remote_id, 'previous_revision': mapping['revision']}
            if remote_id is not None and company is not None:
                target['paperclip_company_id'] = company
            if local == project and remote_id == remote:
                # Verify both boundaries before the first valid write.
                for headers in ({'Origin': ORIGIN}, {'Origin': 'https://invalid.test', 'X-CSRF-Token': self.csrf}):
                    denied = self.controller_request(MAPPING, target, headers)
                    assert denied.status == 403
                assert state()['mapping']['revision'] == mapping['revision']
            result = self.controller(MAPPING, target)
            assert result.get('paperclip_company_id') == target.get('paperclip_company_id')
            assert result['paperclip_project_id'] == remote_id

        mutate_mapping(remote)
        cap = next(row['cap'] for row in state()['projects'] if row['project_id'] == project)
        assert cap['profile'] == 'none' and permit() is None
        opened = self.change_admission({'action': 'enable', 'previous_revision': state()['admission']['revision']}, 360)
        cap = self.change_cap({'project_id': project, 'profile': 'developer', 'previous_revision': cap['revision']}, 360)['cap']
        assert permit() is None, 'A saved cap alone cannot issue a permit'
        target = {'project_id': project, 'profile': 'developer', 'previous_revision': cap['revision'],
                  'activation_revision': opened['revision']}
        receipt = self.controller(ACCESS, target)
        assert receipt['grant'] == 'authorized' and receipt['cap'] == cap
        granted = permit()
        assert granted is not None
        assert granted['state'] == 'authorized' and granted['request']['profile'] == 'developer'
        assert granted['request']['project_id'] == project and granted['request']['agent_id'] == 'paperclip-pc01'
        self.no_active_paperclip_sessions()
        self.change_admission({'action': 'disable', 'previous_revision': opened['revision']}, 320)
        assert permit() == granted, 'An idle grant survives maintenance Stop until its separate revocation'
        mapping = state()['mapping']
        assert next(row for row in mapping['projects'] if row['project_id'] == project)['needs_revoke']
        # GET always includes the service list. The profile-only POST receipt
        # deliberately carries just the selected profile and its revision.
        saved = {**cap, 'services': []}
        assert {row['project_id']: row['cap'] for row in state()['projects']} == {project: saved}
        mutate_mapping(other_remote, other)
        caps = {row['project_id']: row['cap'] for row in state()['projects']}
        assert caps[project] == saved
        assert caps[other]['profile'] == 'none' and caps[other]['services'] == []
        assert permit() == granted
        mutate_mapping(None, other)
        assert {row['project_id']: row['cap'] for row in state()['projects']} == {project: saved}
        assert permit() == granted
        self.no_active_paperclip_sessions()
        revoked = self.change_cap({'project_id': project, 'profile': 'none', 'previous_revision': cap['revision']}, 320)
        assert revoked['drain'] == 'confirmed' and permit() is None
        mutate_mapping(None)
        assert state()['projects'] == [] and permit() is None
        self.change_admission({'action': 'enable', 'previous_revision': state()['admission']['revision']}, 360)
        self.no_active_paperclip_sessions()
        assert not self.errors
        self.record({'case': 'native-browser-map-cap-activate-stop-revoke-unmap', 'backend': 'installed',
                     'started_task': False, 'boot_local_grant_activated_and_revoked': True,
                     'csrf_verified': True, 'origin_verified': True})

    def no_active_paperclip_sessions(self):
        expect(self.sessions.get_by_text('Brak aktywnych sesji.', exact=True)).to_be_visible()

    def mapping_unknown(self):
        expect(self.access).to_have_count(0)
        expect(self.integration.get_by_text('Niepotwierdzone', exact=True)).to_be_visible()
        expect(self.integration.get_by_text('Wykonanie potwierdzone', exact=True)).to_have_count(0)
        expect(self.access.get_by_role('status').filter(has_text='Potwierdzony profil')).to_have_count(0)
        self.record({'case': 'replacement-policy', 'verification': 'unknown'})

    def finish(self, destination):
        assert not self.errors, self.errors
        assert sum(event['case'] == 'stale-dialog' for event in self.events) == 1
        assert [event['width'] for event in self.events if event['case'] == 'keyboard-stop'] == [320, 360]
        assert [(event['target']['profile'], event['width']) for event in self.events
                if event['case'] == 'controller-cap'] == [
                    ('read-only', 320), ('developer', 360), ('read-only', 320), ('none', 360), ('none', 360)]
        assert self.events[-1] == {'case': 'replacement-policy', 'verification': 'unknown'}
        mail = os.environ.get('PC01_WORKLOAD_MAIL') == '1'
        maintenance_cycles = 3 if mail and os.environ.get('PC01_WORKLOAD_BROWSER') == '1' else 2
        assert [(event['target']['action'], event['width']) for event in self.events
                if event['case'] == 'keyboard-paperclip-maintenance'] == [('disable', 320), ('enable', 360)] * maintenance_cycles
        browser_changes = [(['browser'], 320), ([], 360)]
        if mail:
            browser_changes.extend([
                (['browser', 'private_mail'], 320), (['private_mail'], 360), (['browser', 'private_mail'], 320),
            ])
        assert [(event['target']['services'], event['width']) for event in self.events
                if event['case'] == 'controller-browser-consent'] == browser_changes
        assert [(event['target']['services'], event['width'], event['observed_live']) for event in self.events
                if event['case'] == 'controller-private_mail-consent'] == (
                    [(['private_mail'], 320, False), (['browser'], 360, True)] if mail else [])
        Path(destination).write_text(json.dumps(self.events, indent=2) + '\n')
        print('PASS installed Chromium project limits, exact Stop at 320 and 360, and stale successor', flush=True)
