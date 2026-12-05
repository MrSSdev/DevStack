import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'core_release', Path(__file__).resolve().parents[1] / 'scripts/core-release.py')
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)


class CoreReleaseTests(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = work / 'source'
        self.target = work / 'stage'
        (self.source / 'frontend').mkdir(parents=True)
        (self.source / 'frontend/package.json').write_text('{"version":"0.2.0"}')
        (self.source / 'frontend/package-lock.json').write_text(
            '{"version":"0.2.0","packages":{"":{"version":"0.2.0"}}}')
        (self.source / '.gitignore').write_text('backend/core-build.json\nbackend/public/*\n!backend/public/index.php\nnode_modules/\n*.local\n')
        for name, relative in core.files(()).items():
            if name in {'public/' + item for item in core.STATIC}:
                continue
            path = self.source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(relative)
        self.git('init', '-q')
        self.git('add', '.')
        self.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'Fixture')
        self.head = self.git('rev-parse', 'HEAD')
        run = subprocess.run

        def run_with_fixture_vite(args, **kwargs):
            if args[:2] == ['vite', 'build']:
                output = Path(args[args.index('--outDir') + 1])
                for name in (*core.STATIC, 'assets/app.js'):
                    core.write(output / name, b'<div id="root"></div>' if name == 'index.html' else b'fixture')
                return subprocess.CompletedProcess(args, 0)
            return run(args, **kwargs)

        self.enterContext(patch.object(core.subprocess, 'run', side_effect=run_with_fixture_vite))

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.source, text=True).strip()

    def release(self):
        return json.loads((self.target / core.RELEASE_RECORD).read_bytes())

    def test_exact_build_stages_full_sha_and_checkout_change_leaves_deployment_alone(self):
        core.build(self.source)
        core.stage(self.source, self.target)
        release = self.release()
        self.assertEqual((release['version'], release['source'], release['revision']), ('0.2.0', 'git', self.head))
        self.assertEqual(release['indexSha256'], core.digest((self.target / 'public/index.html').read_bytes()))
        (self.source / 'daemon/devstackd.py').write_text('Changed after build')
        with self.assertRaisesRegex(ValueError, 'differs from the build record'):
            core.stage(self.source, self.target)
        self.assertEqual(self.release(), release)

    def test_paperclip_template_in_baseline_safe_payload(self):
        core.build(self.source)
        core.stage(self.source, self.target)
        filename = 'scripts/devstack-paperclip-instance.service'
        self.assertEqual((self.target / filename).read_bytes(), (self.source / filename).read_bytes())
        for path in self.target.rglob('*'):
            self.assertRegex(path.relative_to(self.target).as_posix(), r'^[A-Za-z0-9_./-]+$')

    def test_modified_git_and_archive_have_no_clean_revision(self):
        (self.source / 'daemon/devstackd.py').write_text('Changed before build')
        for wanted in ('modified', 'unknown'):
            with self.subTest(wanted=wanted):
                core.build(self.source)
                core.stage(self.source, self.target)
                self.assertEqual((self.release()['source'], self.release()['revision']), (wanted, None))
                if wanted == 'modified':
                    shutil.rmtree(self.source / '.git')

    def test_pinned_stage_requires_matching_clean_build_and_leaves_stage_untouched(self):
        core.build(self.source)
        other = 'a' * 40
        with self.assertRaisesRegex(ValueError, 'expected clean Git SHA'):
            core.stage(self.source, self.target, other)
        self.assertFalse(self.target.exists())
        core.verify_revision(self.source, self.head)
        core.stage(self.source, self.target, self.head)
        self.assertEqual(self.release()['revision'], self.head)

        (self.source / 'frontend/.env.local').touch()
        with self.assertRaisesRegex(ValueError, 'checkout no longer matches'):
            core.verify_revision(self.source, self.head)
        core.build(self.source)
        with self.assertRaisesRegex(ValueError, 'expected clean Git SHA'):
            core.stage(self.source, self.target, self.head)
        self.assertEqual(self.release()['revision'], self.head)

    def test_git_assume_unchanged_does_not_hide_modification(self):
        self.git('update-index', '--assume-unchanged', 'daemon/devstackd.py')
        (self.source / 'daemon/devstackd.py').write_text('Hidden edit')
        self.assertEqual(core.git_source(self.source), ('modified', None))

    def test_ignored_frontend_input_invalidates_revision_but_dependencies_do_not(self):
        modules = self.source / 'frontend/node_modules'
        modules.mkdir()
        (modules / 'dependency.js').touch()
        self.assertEqual(core.git_source(self.source), ('git', self.head))
        (self.source / 'frontend/.env.local').touch()
        self.assertEqual(core.git_source(self.source), ('modified', None))

    def test_asset_change_and_invalid_record_are_refused(self):
        core.build(self.source)
        asset = self.source / 'backend/public/assets/app.js'
        asset.write_text('Changed asset')
        with self.assertRaisesRegex(ValueError, 'differs from the build record'):
            core.stage(self.source, self.target)
        self.assertFalse((self.target / core.RELEASE_RECORD).exists())
        (self.source / core.BUILD_RECORD).write_text('{"release":null,"files":{}}')
        with self.assertRaisesRegex(ValueError, 'Invalid Core build record'):
            core.stage(self.source, self.target)

    def test_https_health_requires_the_deployed_record(self):
        core.build(self.source)
        core.stage(self.source, self.target)
        record = (self.target / core.RELEASE_RECORD).read_bytes()
        response = b'HTTP/1.1 200 OK\r\nX-DevStack-Core: ' + core.digest(record).encode() + b'\r\n\r\n<div id="root"></div>'
        with patch.object(core.subprocess, 'check_output', return_value=response):
            core.check_dashboard(self.target)
        with patch.object(core.subprocess, 'check_output', return_value=response.replace(b'X-DevStack-Core', b'X-Other')):
            with self.assertRaisesRegex(ValueError, 'not serving the deployed Core record'):
                core.check_dashboard(self.target)
