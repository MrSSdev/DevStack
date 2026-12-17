"""Responsive owner flows. The browser only sees synthetic Board and Core responses."""
import argparse
import json
import importlib.util
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import expect, sync_playwright

spec = importlib.util.spec_from_file_location('contract', Path(__file__).with_name('paperclip-panel-contract-browser.py'))
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
PANEL = '/api/paperclip/admin/panel'
ORG, SECOND, DRAFT = contract.RUNS
ACCOUNT = '50000000-0000-4000-8000-000000000001'
first = dict(id=ORG, name='Studio Północ', prefix='STU', status='active', agents=2, projects=1, revision='a'*64,
             owned=True, approval=False, description=None)
second = dict(first, id=SECOND, name='Laboratorium' * 12, prefix='LAB', agents=0, projects=0, revision='b'*64)
account = dict(id=ACCOUNT, slug="openai", name='Konto zespołu', method='subscription', provider='openai', scope='shared',
               status='connected', manage=True, available=True, revision='c'*64)
draft = dict(id=DRAFT, name='Tester', role='qa', draft=True, owner=True, model='model-alpha', provider='codex',
             environment='DevStack Native', adapter='paperclip_runner', status='paused', lifecycle='paused', revision='d'*64,
             failed=False, codex=True, budget=0, manager=None, title=None, method='subscription')
ceo = dict(draft, id=SECOND, name='Anna', role='ceo', draft=False, status='error', lifecycle='ready', connection=ACCOUNT)
login = dict(slug='openai', key='ai-subscription', method='subscription', provider='openai', name='OpenAI',
             scopes=['organization', 'user'], direct=False)
api = dict(login, key='ai-api_key', method='api_key', direct=True)
anthropic = dict(login, slug='anthropic', provider='anthropic', name='Anthropic (Claude)', draftAdapters=['claude_local'])
anthropic_key = dict(anthropic, key='ai-api_key', method='api_key', direct=True)


def check(browser, origin, width, theme, output=None):
    model_requests = []
    mobile = width < 1024
    with browser.new_context(viewport={'width': width, 'height': 720 if mobile else 980}, is_mobile=mobile,
                             has_touch=True, color_scheme=theme, service_workers='block') as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        shell = contract.app_responses()
        shell['/api/state']['preferences']['theme'] = theme
        shell[contract.STATE] = dict(integration=dict(state='unknown', channels=2, channel='recent'),
            admission=dict(mode='open', revision='a'*32, action='disable'), projects=[], active=dict(state='confirmed', runs=[]))
        orgs = [first, second]
        agents = [ceo, draft]
        accounts = [account, dict(account, id=SECOND, revision='1'*64, name='Klucz Claude', method='api_key',
                         available=False, provider='anthropic', slug='anthropic', draftAdapters=['claude_local'])]
        calls, errors, setup, held = [], [], [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        outage, hold, connected = False, True, False

        def respond(route):
            nonlocal connected
            req = route.request
            path = urlparse(req.url).path
            body = req.post_data_json if req.method == 'POST' else {}
            if path in (PANEL, contract.AGENT_SETUP, contract.ORGANIZATIONS) and body:
                assert req.header_value('x-csrf-token') == 'panel-fixture'
            if path == PANEL:
                if body['action'] == 'overview':
                    result = dict(state='overview', authorization='authorized', groups=['companies','agents','connections'],
                                  version='89c6e38'+'0'*33, companies=orgs)
                elif body['action'] == 'models':
                    assert body['company'] == ORG and body['adapter'] == 'claude_local'
                    model_requests.append(body)
                    result = dict(state='models', company=ORG, adapter='claude_local',
                                  models=['claude-test'] if len(model_requests) > 1 else [])
                elif body['action'] == 'scope':
                    result = dict(state='scope', company=body['company'], providers=[login, api, anthropic, anthropic_key], issues=[],
                                  agents=agents if body['company'] == ORG else [], roles=['ceo','general','qa','engineer'],
                                  connections=accounts if body['company'] == ORG else [], adapters=['paperclip_runner','process','http','claude_local'],
                                  draftAdapters=['claude_local'], runnerDrafts=['claude_local'],
                                  models=['model-alpha','model-beta'], efforts=[], runs=[], native=True)
                    if width == 768 and body['company'] == ORG:
                        result['runs'] = [dict(id=ORG, agent=SECOND, status='failed', workspaceError=True)]
                    if hold:
                        held.append((route, result))
                        return
                    if outage:
                        result = dict(state='offline')
                else:
                    calls.append(body)
                    if body['action'] == 'company-create':
                        orgs.append(dict(second, name=body['name'], id=ACCOUNT, prefix='TST'))
                        result = dict(state='confirmed', company=ACCOUNT)
                    elif body['action'] == 'agent-draft':
                        agents.append(dict(draft, id=body['agent'], name=body['name'], adapter=body['adapter'],
                                          model=body['model'], provider=None, environment=None, method='subscription',
                                          connection=DRAFT, codex=False))
                        result = dict(state='saved')
                    elif body['action'] == 'agent-create':
                        agents.append(dict(draft, id=body['agent'], name=body['name'], role=body['role'], model=body['model']))
                        route.abort()
                        return
                    else:
                        result = dict(state='confirmed')
            elif path == contract.STATE and urlparse(req.url).query == 'view=history':
                result = dict(sessions=[dict(project_id=contract.PROJECT, session_id=contract.SESSION,
                                  run_id=ORG, profile='read-only', outcome='stopped', recorded_at=1797422400000)])
            elif path == contract.ORGANIZATIONS:
                if body:
                    calls.append(body)
                    connected = body['action'] == 'attach'
                    result = {'state': 'confirmed'}
                else:
                    result = dict(state='ready', revision='c'*64, companies=[
                        dict(id=c['id'], name=c['name'], prefix=c['prefix'], revision='e'*64, active=True, mapped=False,
                             source='manual' if c == first or connected else 'none') for c in orgs])
            elif path == contract.AGENT_SETUP:
                setup.append(body)
                if body['action'] == 'preview':
                    item = next(a for a in agents if a['id'] == body['agent'])
                    result = dict(state='preview', name=item['name'], role=item['role'], model=item['model'], approval=False,
                                  bound=True, choices=[dict(label=account['name'], mode='shared', target='a'*64, revision='b'*64)])
                elif body['action'] == 'finish':
                    route.abort()
                    return
                else:
                    result = dict(state='ready')
            else:
                assert not path.startswith('/api/paperclip/') or path == contract.STATE, path
                result = shell.get(path, {})
            route.fulfill(json={'ok': True, 'result': result})

        def capture(name):
            page.wait_for_timeout(120)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width, name)
            assert page.locator('[role="dialog"], [role="alertdialog"]').evaluate_all(
                'ds => ds.every(d => d.scrollWidth <= d.clientWidth + 1)'), (width, name)
            assert page.evaluate('document.documentElement.classList.contains("dark")') == (theme == 'dark')
            if output:
                page.screenshot(path=str(output / f'{width}-{theme}-{name}.png'), full_page=name in ('panel', 'organizacje', 'agenci', 'polaczenia', 'historia', 'ustawienia'))

        page.route('**/api/**', respond)
        page.goto(origin.rstrip('/') + '/#/extensions/local-ai')
        dialog = page.get_by_role('dialog')
        def button(name):
            return page.get_by_role('button', name=name, exact=True)
        def menu(name, action):
            button('Operacje · ' + name).tap()
            page.get_by_role('menuitem', name=action, exact=True).tap()
        def switch(label):
            item = contract.tab(page, label)
            item.tap()
            expect(item).to_have_attribute('aria-pressed', 'true')
        expect(contract.tab(page, 'Przegląd')).to_have_attribute('aria-pressed', 'true')
        capture('panel')
        if output:
            nav = page.get_by_role('navigation', name='Sekcje rozszerzenia')
            positions = nav.get_by_role('button').evaluate_all('''buttons => buttons.map(button => {
              const {x,y,width,height} = button.getBoundingClientRect()
              return [x,y,width,height].map(Math.round)
            })''')
            (output / f'{width}-{theme}-tabs.json').write_text(json.dumps(positions))
        switch('Agenci')
        expect(page.get_by_text('Pobieranie połączeń i agentów…')).to_be_visible()
        capture('ładowanie')
        hold = False
        for pending, result in held:
            pending.fulfill(json={'ok': True, 'result': result})
        expect(page.get_by_text('Błąd wykonania', exact=width != 768)).to_be_visible()
        if width == 768:
            expect(page.get_by_text('Błąd weryfikacji workspace (#276)', exact=False)).to_be_visible()
        expect(page.get_by_text('Gotowy', exact=True)).to_be_visible()
        capture('agenci')
        button('Dodaj agenta').tap()
        if mobile:
            page.set_viewport_size({'width':width, 'height':360})
        dialog.get_by_label('Nazwa agenta').fill('Jan')
        if mobile:
            capture('klawiatura')
            page.set_viewport_size({'width':width, 'height':720})
        if width == 320:
            outage = True
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            expect(dialog).to_contain_text('Brak połączenia z Paperclip.')
            outage = False
            button('Odśwież dane').tap()
            expect(dialog).not_to_contain_text('Brak połączenia z Paperclip.')
            expect(dialog.get_by_label('Nazwa agenta')).to_have_value('Jan')
        dialog.get_by_role('combobox', name='Rola').select_option('engineer')
        button('Dalej').tap()
        capture('modele')
        dialog.get_by_role('button', name='Dodaj połączenie').tap()
        authorize = page.get_by_role('link', name='Autoryzuj w Paperclip')
        expect(authorize).to_have_attribute('href', 'https://paperclip.local/STU/apps/connect?source=openai&method=ai-subscription&identity=organization&new=1')
        expect(authorize).to_have_attribute('rel', 'noopener noreferrer')
        button('Zamknij').tap()
        dialog.get_by_label('Subskrypcja OpenAI').select_option(account['revision'])
        search = dialog.get_by_role('combobox', name='Model', exact=True)
        search.fill('beta')
        expect(page.get_by_role('option', name='model-beta')).to_be_visible()
        capture('wyszukiwanie')
        search.press('ArrowDown')
        search.press('Enter')
        expect(search).to_have_value('model-beta')
        button('Dalej').tap()
        expect(dialog).to_contain_text('Organizacja podłączona')
        button('Dalej').tap()
        dialog.get_by_label('Instrukcje agenta').fill('Pytaj przed zmianą zakresu.')
        button('Dalej').tap()
        expect(dialog).to_contain_text('Jan')
        expect(dialog).to_contain_text('model-beta')
        capture('podsumowanie')
        expect(button('Utwórz agenta')).to_be_in_viewport(ratio=0.99)
        assert not calls
        button('Utwórz agenta').tap()
        expect(dialog.get_by_label('Instrukcje z formularza')).to_have_value('Pytaj przed zmianą zakresu.')
        expect(button('Dokończ konfigurację')).to_be_visible()
        if width == 360:
            button('Dokończ konfigurację').tap()
            expect(dialog).to_contain_text('Instrukcje z przerwanego formularza')
            button('Potwierdź zatrudnienie').tap()
            expect(dialog).to_contain_text('Paperclip potwierdził gotowość agenta')
            assert setup[1]['agent'] == calls[0]['agent'] and setup[1]['instructions'] == calls[0]['instructions']
            page.keyboard.press('Escape')
        else:
            button('Wróć do listy').tap()
        expect(dialog).to_have_count(0)
        expect(page.get_by_text('Jan', exact=True)).to_be_visible()
        assert len(calls) == 1 and calls[0]['connection'] == account['revision'] and calls[0]['company'] == ORG
        assert calls[0]['action'] == 'agent-create' and calls[0]['model'] == 'model-beta'
        if width == 1024:
            page.reload()
            switch('Agenci')
            expect(page.get_by_text('Jan', exact=True)).to_be_visible()
            assert len(calls) == 1
        button('Operacje · Anna').press('Enter')
        expect(page.get_by_role('menuitem', name='Model i połączenie')).to_be_visible()
        expect(page.get_by_role('menuitem', name='Ponów kwalifikację')).to_have_count(0)
        capture('menu')
        page.keyboard.press('Escape')
        expect(button('Operacje · Anna')).to_be_focused()
        if width == 390:
            menu('Anna', 'Model i połączenie')
            expect(dialog.get_by_role('combobox', name='Model', exact=True)).to_have_value('model-alpha')
            capture('edycja')
            button('Anuluj').tap()
            button('Dodaj agenta').tap()
            dialog.get_by_label('Profil agenta').select_option('qwen')
            for _ in range(4):
                button('Dalej').tap()
            expect(dialog).to_contain_text('Local · Process')
            capture('qwen')
            button('Anuluj').tap()
            button('Porzuć').tap()
        menu('Tester', 'Dokończ konfigurację')
        expect(dialog).to_contain_text('Przypisana subskrypcja')
        if width == 320:
            button('Potwierdź zatrudnienie').tap()
            expect(dialog).to_contain_text('Paperclip potwierdził gotowość agenta')
            assert [b['action'] for b in setup] == ['preview','finish','status']
            assert setup[1]['agent'] == setup[2]['agent'] == DRAFT and setup[1]['revision'] == 'b'*64
        page.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
        switch('Połączenia AI')
        capture('polaczenia')
        button('Dodaj połączenie').tap()
        dialog.get_by_role('combobox', name='Metoda').select_option('ai-api_key')
        expect(dialog.locator('input[type=password]')).to_have_count(1)
        capture('klucz')
        button('Anuluj').tap()
        expect(dialog).to_have_count(0)
        context_select = page.get_by_role('combobox', name='Aktywna organizacja')
        context_select.select_option(SECOND)
        expect(page.get_by_text('Brak połączeń AI', exact=False)).to_be_visible()
        capture('pusto')
        assert len(calls) == 1
        for label, shot in [('Historia', 'historia'), ('Ustawienia', 'ustawienia'), ('Organizacje', 'organizacje')]:
            switch(label)
            expect(context_select).to_have_value(SECOND)
            if label == 'Historia':
                expect(page.get_by_text('Zakończono lokalne wykonanie · Tylko odczyt', exact=True)).to_be_visible()
                page.get_by_label('Tylko aktywna organizacja').check()
                expect(page.get_by_text('Brak wyników.', exact=True)).to_be_visible()
                page.get_by_label('Tylko aktywna organizacja').uncheck()
            capture(shot)
        button('Dodaj organizację').tap()
        dialog.get_by_label('Nazwa', exact=True).fill('Test')
        page.keyboard.press('Escape')
        expect(page.get_by_role('alertdialog')).to_be_visible()
        page.get_by_role('alertdialog').get_by_role('button', name='Anuluj').tap()
        button('Utwórz organizację').tap()
        button('Podłącz do Native').tap()
        button('Potwierdź podłączenie').tap()
        expect(page.get_by_role('alertdialog')).to_have_count(0)
        assert [b['action'] for b in calls] == ['agent-create','company-create','attach']
        assert calls[-1] == dict(action='attach', company=ACCOUNT, company_revision='e'*64, revision='c'*64)
        if width in (320, 390):
            switch('Agenci')
            context_select.select_option(ORG)
            for toast in page.locator('[data-slot=toast] button').all():
                if toast.is_visible():
                    toast.tap()
            button('Dodaj agenta').tap()
            dialog.get_by_label('Nazwa agenta').fill('Ewa')
            button('Dalej').tap()
            dialog.get_by_label('Subskrypcja OpenAI').select_option(account['revision'])
            search.fill('beta')
            page.get_by_role('option', name='model-beta').tap()
            dialog.get_by_role('combobox', name='Adapter', exact=True).select_option('claude_local')
            expect(dialog.get_by_text('Runner wymaga wybrania modelu.', exact=False)).to_be_visible()
            expect(button('Dalej')).to_be_disabled()
            button('Odśwież katalog modeli').tap()
            expect(search).to_be_visible()
            assert len(model_requests) == 2
            expect(search).to_have_value('')
            expect(dialog.get_by_role('combobox', name='Połączenie AI', exact=True)).to_have_value('')
            expect(dialog.get_by_label('Subskrypcja OpenAI')).to_have_count(0)
            search.fill('claude')
            page.get_by_role('option', name='claude-test').tap()
            auth = dialog.get_by_role('combobox', name='Metoda autoryzacji')
            connection = dialog.get_by_role('combobox', name='Połączenie AI', exact=True)
            expect(auth).to_have_value('subscription')
            auth.select_option('api_key')
            connection.select_option('1'*64)
            capture('claude')
            auth.select_option('subscription')
            expect(connection).to_have_value('')
            dialog.get_by_role('button', name='Dodaj połączenie').tap()
            expect(authorize).to_have_attribute('href', 'https://paperclip.local/STU/apps/connect?source=anthropic&method=ai-subscription&identity=organization&new=1')
            capture('anthropic')
            accounts.append(dict(account, id=DRAFT, revision='2'*64, name='Zespół Claude', available=False,
                                 provider='anthropic', slug='anthropic', draftAdapters=['claude_local']))
            page.evaluate("window.dispatchEvent(new Event('focus'))")
            button('Zamknij').tap()
            expect(search).to_have_value('claude-test')
            connection.select_option('2'*64)
            capture('subskrypcja')

            button('Dalej').tap()
            expect(page.get_by_role('dialog', name='Dodaj agenta', exact=True)).to_contain_text('nie ma potwierdzonej obsługi w DevStack Native')
            button('Dalej').tap()
            button('Dalej').tap()
            capture('szkic')
            button('Zapisz szkic').tap()
            expect(page.get_by_text('Ewa', exact=True)).to_be_visible()
            assert calls[-1]['action'] == 'agent-draft' and calls[-1]['adapter'] == 'claude_local'
            assert calls[-1]['connection'] == '2'*64 and calls[-1]['model'] == 'claude-test'
            button('Operacje · Ewa').tap()
            expect(page.get_by_role('menuitem', name='Dokończ konfigurację')).to_have_count(0)
            expect(page.get_by_role('menuitem', name='Wznów')).to_have_count(0)
            expect(page.get_by_role('menuitem', name='Otwórz szkic w Paperclip')).to_have_attribute(
                'href', 'https://paperclip.local/STU/agents/' + calls[-1]['agent'])
            page.keyboard.press('Escape')
            context_select.select_option(SECOND)
            expect(page.get_by_text('Brak agentów.', exact=False)).to_be_visible()
        agents.extend(dict(ceo, id=f'50000000-0000-4000-8000-{i:012}', name='DługaNazwa'*12+str(i)) for i in range(120))
        switch('Agenci')
        context_select.select_option(ORG)
        button('Następna').tap()
        capture('lista')
        outage = True
        button('Odśwież Agenci').tap()
        expect(page.get_by_text('Brak połączenia z Paperclip.', exact=True)).to_be_visible()
        assert not errors, errors
        print('PASS', width, theme, flush=True)


def check_two_hires(browser, origin, output=None):
    """Run the React wizard against the Python command handlers and a synthetic Board."""
    source = Path(__file__).resolve().parents[2] / 'tests/test_paperclip_panel.py'
    definition = importlib.util.spec_from_file_location('fixture', source)
    fixture = importlib.util.module_from_spec(definition)
    definition.loader.exec_module(fixture)
    scenario = fixture.Panel()
    scenario.setUp()
    try:
        with browser.new_context(viewport={'width': 1024, 'height': 820}, has_touch=True, service_workers='block') as context:
            page = context.new_page()
            page.set_default_timeout(7000)
            shell = contract.app_responses()
            shell[contract.STATE] = dict(integration=dict(state='unknown', channels=2, channel='recent'),
                admission=dict(mode='open', revision='a'*32, action='disable'), projects=[], active=dict(state='confirmed', runs=[]))
            company = scenario.board.companies()[fixture.ORG]
            shell[contract.ORGANIZATIONS] = dict(state='ready', revision='f'*64, companies=[
                dict(company, source='manual', active=True, mapped=False)])
            errors = []
            page.on('pageerror', lambda e: errors.append(str(e)))

            def respond(route):
                request = route.request
                path = urlparse(request.url).path
                if path == PANEL:
                    assert request.header_value('x-csrf-token') == 'panel-fixture'
                    result = fixture.panel.panel(request.post_data_json)
                else:
                    assert not path.startswith('/api/paperclip/') or path in (contract.STATE, contract.ORGANIZATIONS)
                    result = shell.get(path, {})
                route.fulfill(json={'ok': True, 'result': result})

            page.route('**/api/**', respond)
            page.goto(origin.rstrip('/') + '/#/extensions/local-ai')
            contract.tab(page, 'Agenci').tap()
            dialog = page.get_by_role('dialog', name='Dodaj agenta', exact=True)
            for name, role in [('Joanna', 'ceo'), ('Adam', 'qa')]:
                page.get_by_role('button', name='Dodaj agenta', exact=True).tap()
                dialog.get_by_label('Nazwa agenta').fill(name)
                dialog.get_by_label('Rola').select_option(role)
                if role == 'qa':
                    dialog.get_by_label('Przełożony').select_option(label='Joanna · ceo')
                dialog.get_by_role('button', name='Dalej').tap()
                dialog.get_by_label('Subskrypcja OpenAI').select_option(label='Team · Organizacja')
                dialog.get_by_role('combobox', name='Model', exact=True).fill('alpha')
                page.get_by_role('option', name='alpha', exact=True).tap()
                for _ in range(3):
                    dialog.get_by_role('button', name='Dalej').tap()
                expect(dialog).to_contain_text('Team · Organizacja')
                dialog.get_by_role('button', name='Utwórz agenta').tap()
                expect(dialog).to_have_count(0)
                expect(page.get_by_text(name, exact=True)).to_be_visible()
                expect(page.get_by_text('Gotowy', exact=True)).to_have_count(1 if role == 'ceo' else 2)
                if role == 'ceo':
                    page.reload()
                    contract.tab(page, 'Agenci').tap()
                    expect(page.get_by_text('Joanna', exact=True)).to_be_visible()
            page.reload()
            contract.tab(page, 'Agenci').tap()
            expect(page.get_by_text('Gotowy', exact=True)).to_have_count(2)
            contract.tab(page, 'Połączenia AI').tap()
            expect(page.get_by_text('Przypisani agenci · 2')).to_be_visible()
            contract.tab(page, 'Agenci').tap()
            assert scenario.board.posts == [(fixture.ROOT + '/agents', 'POST'), (fixture.ROOT + '/agent-hires', 'POST')] * 2
            leader, report = scenario.board.rows.values()
            assert report['reportsTo'] == leader['id'] and report['id'] != leader['id']
            assert report['runtimeConfig']['aiConnection'] == leader['runtimeConfig']['aiConnection']
            assert not scenario.policy['projects'] and not errors, errors
            if output:
                page.wait_for_timeout(240)
                page.screenshot(path=str(output / '1024-light-zespol.png'), full_page=True)
            print('PASS two hires through React and the Python panel using one simulated subscription')
    finally:
        scenario.doCleanups()


def check_tools_header(browser, origin, output):
    source = Path(__file__).resolve().parents[2] / 'extensions/devstack-tools/manifest.json'
    manifest = json.loads(source.read_text())
    for width, theme in [(320, 'dark'), (390, 'light')]:
        with browser.new_page(viewport=dict(width=width, height=720), is_mobile=True, has_touch=True,
                              color_scheme=theme, service_workers='block') as page:
            shell = contract.app_responses()
            shell['/api/state']['preferences']['theme'] = theme
            shell['/api/extensions'].append(dict(id=manifest['id'], menu=manifest['menu'], title=manifest['view']['title']))
            shell['/api/extensions/devstack-tools'] = dict(manifest, state='active', tools=[], instructions=[],
                automations=[], operations=[], terminal=[], automatic=True, worker_error=False, lifecycle={}, build='fixture')
            page.route('**/api/**', lambda route: route.fulfill(json={'ok': True, 'result':
                       shell.get(urlparse(route.request.url).path, {})}))
            page.goto(origin.rstrip('/') + '/#/extensions/devstack-tools')
            expect(contract.tab(page, 'Przegląd')).to_have_attribute('aria-pressed', 'true')
            expect(contract.tab(page, 'Projekty')).to_be_visible()
            if output:
                page.wait_for_timeout(240)
                page.screenshot(path=str(output / f'tools-{width}-{theme}.png'), full_page=True)
            contract.tab(page, 'Instrukcje').tap()
            expect(contract.tab(page, 'Instrukcje')).to_have_attribute('aria-pressed', 'true')
            print('PASS Tools header', width, theme, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--origin', required=True)
    parser.add_argument('--chromium', required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw, pw.chromium.launch(executable_path=args.chromium) as browser:
        check_tools_header(browser, args.origin, args.output)
        check_two_hires(browser, args.origin, args.output)
        for w in (320, 360, 390, 768, 1024, 1440):
            for theme in ('light', 'dark'):
                check(browser, args.origin, w, theme, args.output)
