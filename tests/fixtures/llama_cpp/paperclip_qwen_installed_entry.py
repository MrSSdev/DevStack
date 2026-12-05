"""Run the installed Qwen cases using the pinned PC-01 bootstrap."""
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from paperclip_qwen_installed import InstalledQwen, PRIMARY, Result, SIBLING, installed_fixture, run_installed
from paperclip_qwen_scratch_probe import run_scratch_probes

QWEN_AGENT = 'paperclip-qwen-pilot'
POLICY = '/etc/devstack/paperclip-qwen-pilot.json'
RECEIPT = re.compile(
    r'DevStack synthetic Qwen \| (passed|denied|stopped|revoked|timed-out|probe-failed) \| run ([0-9a-f-]{36})'
    r'(?: \| session ([0-9a-f]{32}) \| generation ([0-9a-f]{32}) \| (?:read-only|developer) \| qwen)?'
    r'(?: \| (project_read|project_write|project_create))?'
)


def parse_result(body):
    match = RECEIPT.fullmatch(body)
    assert match is not None, 'Unexpected Qwen task receipt'
    outcome, run, session, generation, operation = match.groups()
    return Result(run, outcome, session, generation, operation)


def verify_ui(node, password):
    script = r'''
const assert = require('node:assert/strict');
const { chromium } = require(process.env.QWEN_PLAYWRIGHT + '/node_modules/playwright');
const origin = 'https://devstack.test';
(async () => {
  const browser = await chromium.launch({ executablePath: '/opt/google/chrome/chrome', chromiumSandbox: true });
  try {
    for (const width of [1366, 360]) {
      const mobile = width === 360;
      const context = await browser.newContext({ viewport: { width, height: 900 }, isMobile: mobile,
        hasTouch: mobile, ignoreHTTPSErrors: true });
      try {
        await context.route('**/*', route => new URL(route.request().url()).origin === origin
          ? route.continue() : route.abort());
        const page = await context.newPage();
        const retired = [];
        page.on('request', request => {
          const pathname = new URL(request.url()).pathname;
          if (/^\/api\/ai\/(chat|cancel|response)(\/|$)/.test(pathname)) retired.push(pathname);
        });
        await page.goto(origin);
        await page.locator('input[type=password]').fill(process.env.QWEN_PANEL_PASSWORD);
        await page.getByRole('button', { name: 'Zaloguj się' }).click();
        if (mobile) await page.getByRole('button', { name: 'Otwórz menu' }).click();
        await page.getByRole('navigation', { name: 'Rozszerzenia' }).getByRole('button', { name: 'AI', exact: true }).click();
        await page.getByRole('heading', { name: 'Panel AI' }).waitFor();
        await page.getByLabel('Agent', { exact: true }).waitFor();
        assert.equal(await page.getByRole('heading', { name: 'Zadanie dla modelu' }).count(), 0);
        assert.equal(await page.getByLabel('Model', { exact: true }).count(), 0);
        assert.equal(await page.getByRole('textbox', { name: 'Polecenie' }).count(), 0);
        assert.equal(await page.getByRole('button', { name: /Wyślij do modelu|Anuluj odpowiedź/ }).count(), 0);
        assert.deepEqual(retired, []);
        console.log('PASS installed AI panel has no direct chat at viewport ' + width);
      } finally {
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
'''
    subprocess.run([node, '--eval', script], check=True, timeout=130,
                   env={**os.environ, 'QWEN_PANEL_PASSWORD': password})


def main(work, node):
    bootstrap = runpy.run_path(str(Path(os.environ['QWEN_BOOTSTRAP_DIR']) / 'installed-smoke.py'))
    support = bootstrap['SUPPORT']
    admin = bootstrap['admin']
    panel_class = runpy.run_path(str(Path.cwd() / 'tests/ai-installed.py'))['Panel']
    password = secrets.token_urlsafe(24)
    created = {}
    local = {}
    active_proxy = False
    panel_configured = False
    try:
        for slug, marker in ((PRIMARY, 'project-a'), (SIBLING, 'project-b')):
            checkout = support['PROJECTS'] / slug
            assert slug not in support['registry']() and not os.path.lexists(checkout)
            local[slug] = bootstrap['provision_project'](slug, marker)
            created[slug] = checkout.lstat()
            assert support['pilot']('activate', slug)['project_id'] == local[slug]
        bootstrap['verify_service_boundary']()

        admin('install', '-m', '0644', '/var/lib/devstack/ca/rootCA.pem',
              str(Path(os.environ['RUNNER_TEMP']) / 'programmer-public-ca.pem'))
        if not any(line.split()[:2] == ['127.0.0.1', 'devstack.test']
                   for line in Path('/etc/hosts').read_text().splitlines()):
            admin('tee', '-a', '/etc/hosts', input='127.0.0.1 devstack.test\n')
        admin('php', '/opt/devstack/scripts/configure-auth.php', '--password',
              input=password + '\n' + password + '\n')
        panel_configured = True
        panel = panel_class()
        panel.login(password)
        verify_ui(node, password)

        api_port = bootstrap['claim_port']()
        origin = bootstrap['launch_paperclip'](work, node, api_port)
        board = bootstrap['Paperclip'](origin)
        board.wait_ready()
        board.login()
        company = board.company()
        projects = {slug: board.project(company, slug) for slug in local}
        agent = board.request(f'companies/{company}/agents', {
            'name': 'Installed synthetic Qwen', 'role': 'ceo', 'adapterType': 'process', 'runner': 'legacy',
            'adapterConfig': {'command': '/usr/bin/python3',
                              'args': ['-I', '-S', '/opt/devstack/daemon/paperclip_pc01.py', 'qwen'],
                              'cwd': bootstrap['STATE'], 'timeoutSec': 65, 'graceSec': 3},
            'runtimeConfig': {'heartbeat': {'enabled': False}},
        }, status=201)['id']
        tls_port = bootstrap['claim_port']()
        active_proxy = True
        cert_pin = bootstrap['proxy'](api_port, tls_port)
        with installed_fixture() as fixture:
            bootstrap['write_config'](POLICY, json.dumps({
                'api_port': tls_port, 'api_cert_sha256': cert_pin, 'company_id': company,
                'agent_id': agent, 'projects': {projects[slug]: project for slug, project in local.items()},
                'fixture_port': fixture.server_address[1],
            }))
            admin('systemctl', 'start', bootstrap['SOCKET'])
            run_installed(support=support, board=board, panel=panel, company=company, agent=agent,
                          projects=projects, local=local, fixture=fixture,
                          contract=InstalledQwen(QWEN_AGENT, parse_result), installed_sha=os.environ['QWEN_STACK'])
        run_scratch_probes()
    finally:
        for project in local.values():
            support['session_command']('grant', 'none', project, QWEN_AGENT)
        admin('systemctl', 'stop', bootstrap['SOCKET'])
        admin('systemctl', 'stop', 'devstack-paperclip@*.service')
        if active_proxy:
            admin('rm', '-f', bootstrap['PROXY'])
            admin('systemctl', 'reload', 'nginx')
            admin('rm', '-f', bootstrap['TLS_DIR'] / 'proxy.pem', bootstrap['TLS_DIR'] / 'proxy-key.pem')
            admin('rmdir', bootstrap['TLS_DIR'])
        if panel_configured:
            admin('php', '/opt/devstack/scripts/configure-auth.php', '--no-password', '--i-understand-local-risk')
        for slug, identity in reversed(list(created.items())):
            checkout = support['PROJECTS'] / slug
            if os.path.lexists(checkout):
                live = checkout.lstat()
                assert stat.S_ISDIR(live.st_mode) and os.path.samestat(live, identity)
            if slug in support['registry']():
                support['delete'](slug)
            if os.path.lexists(checkout):
                live = checkout.lstat()
                assert stat.S_ISDIR(live.st_mode) and os.path.samestat(live, identity)
                assert shutil.rmtree.avoids_symlink_attacks
                shutil.rmtree(checkout)
            assert not os.path.lexists(checkout) and slug not in support['registry']()
            print(json.dumps({'suite': 'installed-paperclip-qwen', 'case': 'harness-project-disposal',
                              'project': slug, 'disposable_checkout_removed': True}), flush=True)
        admin('rm', '-f', POLICY)


if __name__ == '__main__':
    main(Path(sys.argv[1]), sys.argv[2])
