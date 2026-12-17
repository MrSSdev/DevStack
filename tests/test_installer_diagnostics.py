"""Failure evidence for the installed Laravel acceptance tests."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch


class InstallerDiagnosticsTests(TestCase):
    def setUp(self):
        support = runpy.run_path(str(Path(__file__).with_name('project-activation-smoke.py')))
        self.wait = support['wait_installer']
        self.registry = {}
        self.job = dict(id='a' * 32, slug='fixture', action='create', engine='laravel',
                        state='failed', log='laravel-test.log', message='original failure')
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.log = home / '.cache/devstack/engines' / self.job['log']
        self.log.parent.mkdir(parents=True)
        self.log.write_bytes(b'private output: npm error code ETIMEDOUT')
        self.log.chmod(0o600)
        self.enterContext(patch.dict(self.wait.__globals__, registry=lambda: self.registry,
                                     run=lambda *args: CompletedProcess(args, 0, json.dumps(self.job))))

    def failure(self):
        with redirect_stderr(StringIO()) as output, redirect_stdout(StringIO()) as stdout:
            with self.assertRaisesRegex(AssertionError, '^original failure$'):
                self.wait('fixture', expected_job_id='a' * 32)
        self.assertEqual(stdout.getvalue(), '')
        return output.getvalue()

    def test_only_phase_and_category_are_reported(self):
        self.assertEqual(self.failure(),
                         'Laravel installer diagnostic: phase=before-project-publish category=npm-network-error\n')
        self.registry['fixture'] = {'engine_status': 'failed'}
        self.log.write_bytes(b'private output: Composer curl error 28 while downloading')
        self.assertEqual(self.failure(),
                         'Laravel installer diagnostic: phase=after-project-publish category=composer-network-error\n')

    def test_unrelated_failure_never_opens_a_log(self):
        with patch('os.open') as opened:
            for key, value in dict(id='b' * 32, slug='other', action='update', engine='other').items():
                with self.subTest(key=key), patch.dict(self.job, {key: value}):
                    self.assertEqual(self.failure(), '')
            opened.assert_not_called()

    def test_untrusted_or_missing_log_preserves_failure(self):
        self.log.chmod(0o644)
        self.assertIn('category=log-unavailable', self.failure())
        original = self.log.rename(self.log.with_suffix('.private'))
        original.chmod(0o600)
        self.assertIn('category=log-unavailable', self.failure())
        self.log.symlink_to(original)
        self.assertIn('category=log-unavailable', self.failure())

    def test_ready_project_does_not_consult_a_previous_job(self):
        self.registry['fixture'] = dict(engine_status='ready', project_id='registered')
        with patch.dict(self.wait.__globals__, run=self.fail):
            self.assertEqual(self.wait('fixture', expected_job_id='a' * 32), 'registered')
