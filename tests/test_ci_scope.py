import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from ci_scope import ALL, PR_ONLY, select


class ScopePolicyTests(unittest.TestCase):
    def test_docs_except_windows_payloads(self):
        self.assertEqual(select(['README.md', 'docs/PAPERCLIP-ADMIN.md']), set())
        self.assertEqual(select(['docs/FIRST-INSTALLATION-PACKAGE.md']), {'widgets'})
        self.assertEqual(select(['docs/WINDOWS-COMPONENT-LAYOUT.md']), {'widgets', 'notifications'})
        self.assertEqual(select(['docs/LOCAL-WINDOWS-NOTIFICATIONS.md']), {'notifications'})

    def test_tools_and_panel_combine_without_two_browser_runs(self):
        tools = 'extensions/devstack-tools/'
        self.assertEqual(select([tools + 'manifest.json']), {'tools', 'browser-tools'})
        self.assertEqual(select([tools + 'mail/mailpit.py']), {'tools', 'browser-tools', 'mailpit', 'programmer'})
        for part in ('install.sh', 'update.sh', 'paperclip/deploy.py'):
            self.assertIn('fresh', select([tools + part]))
        panel = 'frontend/src/components/local-ai-view.tsx'
        self.assertEqual(select([panel]), {'ci', 'browser', 'programmer'})
        self.assertEqual(select([panel, tools + 'manifest.json']), {'ci', 'browser', 'programmer', 'tools'})

    def test_cross_suite_dependencies(self):
        self.assertEqual(select(['tests/programmer-installed-ci.sh']), {'ci', 'programmer', 'native', 'pc01'})
        self.assertEqual(select(['tests/fixtures/paperclip-pc01/installed-smoke.py']), {'ci', 'pc01'})
        for path in ('tests/test_installer_diagnostics.py', 'tests/project-activation-smoke.py'):
            self.assertEqual(select([path]), {'ci', 'pc01', 'native', 'programmer', 'backport', 'core'})
        self.assertIn('laravel', select(['framework-installers/laravel/adapter.py']))
        self.assertIn('reader', select(['windows/widgets/services/reader.py']))

    def test_uncertainty_or_shared_code_requires_all(self):
        self.assertEqual(select([]), ALL)
        for path in ('future/component', 'scripts/install.sh', 'daemon/devstackd.py', 'backend/security.php',
                     'tests/ci_scope.py', '.github/workflows/checks.yml', 'frontend/src/lib/api.ts'):
            self.assertEqual(select(['extensions/devstack-tools/manifest.json', path]), ALL)


class GitScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git('init', '-q', '--object-format=sha1')
        self.git('config', 'user.name', 'DevStack CI')
        self.git('config', 'user.email', 'test@example.invalid')
        self.put('extensions/devstack-tools/project-cards.json')
        self.base = self.commit()
        self.put('docs/notes.md')
        self.topic = self.commit(self.base)
        self.merge = self.commit(self.base, self.topic)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def put(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('fixture')

    def commit(self, *parents):
        self.git('add', '-A')
        tree = self.git('write-tree')
        result = self.git('commit-tree', tree, '-m', 'fixture', *(arg for p in parents for arg in ('-p', p)))
        self.git('update-ref', 'HEAD', result)
        return result

    def scope(self, name, event, ref='refs/heads/main', expected='', failure=False):
        payload, output = self.root / 'event.json', self.root / 'result'
        payload.write_text(json.dumps(event))
        output.write_text('')
        env = dict(os.environ, GITHUB_EVENT_NAME=name, GITHUB_EVENT_PATH=str(payload),
                   GITHUB_SHA=self.git('rev-parse', 'HEAD'), EXPECTED_SHA=expected,
                   GITHUB_REF=ref, GITHUB_OUTPUT=str(output))
        result = subprocess.run([sys.executable, '-ISB', str(Path(__file__).with_name('ci_scope.py').resolve())],
                                cwd=self.root, env=env, capture_output=True, text=True)
        if failure:
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_text(), '')
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('notes.md', result.stdout + result.stderr)
        key, value = output.read_text().split('=', 1)
        self.assertEqual(key, 'suites')
        self.assertEqual(len(output.read_text().splitlines()), 1)
        return set(json.loads(value))

    def test_pr_verifies_both_merge_parents(self):
        pr = dict(base=dict(ref='main', sha=self.base), head=dict(sha=self.topic))
        event = dict(number=14, pull_request=pr)
        self.assertEqual(self.scope('pull_request', event, 'refs/pull/14/merge'), set())
        for side in ('base', 'head'):
            with self.subTest(side=side):
                bad = dict(pr, **{side: dict(pr[side], sha=self.merge)})
                self.assertEqual(self.scope('pull_request', dict(event, pull_request=bad), 'refs/pull/14/merge'), ALL)

    def test_push_includes_deleted_side_of_rename_beyond_300_docs(self):
        for i in range(301):
            self.put(f'docs/{i}.md')
        (self.root / 'extensions/devstack-tools/project-cards.json').rename(self.root / 'docs/moved.md')
        sha = self.commit(self.merge)
        event = dict(ref='refs/heads/main', deleted=False, before=self.base, after=sha)
        self.assertEqual(self.scope('push', event), {'tools', 'browser-tools'})

    def test_push_missing_or_divergent_base_uses_full_integrated_checks(self):
        current = self.commit()
        for before in ('0' * 40, self.merge):
            event = dict(ref='refs/heads/main', deleted=False, before=before, after=current)
            self.assertEqual(self.scope('push', event), ALL - PR_ONLY)

    def test_manual_release_requires_exact_main(self):
        self.assertEqual(self.scope('workflow_dispatch', {}, expected=self.merge), ALL - PR_ONLY)
        self.scope('workflow_dispatch', {}, expected=self.base, failure=True)
        self.scope('workflow_dispatch', {}, ref='refs/heads/other', expected=self.merge, failure=True)
