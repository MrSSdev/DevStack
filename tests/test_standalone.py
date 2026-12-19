"""Contracts shared by the fresh install and Beta 1 upgrade."""
from contextlib import chdir
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    spec = importlib.util.spec_from_file_location('fixture', ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


settings = load('daemon/project_settings.py')
domains = load('scripts/list-domains.py')
transition = load('scripts/transition.py')
core = load('daemon/devstackd.py')


class Standalone(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.home))
        self.enterContext(patch.object(core, 'ENGINE_JOB_FILE', self.home / 'engine-job.json'))

    def test_domains_without_other_services(self):
        panels = ['devstack.local', 'paperclip.local']
        self.assertEqual(domains.export_domains(self.home), panels)
        Path('projects.json').write_text('{"one":{"domain":"one.test"},"bad":{"domain":"any.local"}}')
        self.assertEqual(domains.export_domains(self.home), panels + ['one.test'])

    def test_private_project_environment(self):
        params = dict(slug='shop', domain='shop.test', initial=True, enabled=True,
                      database=['db', 'user', 'value'])
        Path('.env').write_text('APP_KEY=original\nDB_SOCKET=/stale\nMAIL_MAILER=log\n')
        settings.environment(params)
        data = Path('.env').read_text()
        self.assertEqual(Path('.env').stat().st_mode & 0o777, 0o600)
        for line in ['APP_KEY=original', 'DB_SOCKET=null', 'DB_USERNAME=user', 'DB_HOST=127.0.0.1',
                     'MAIL_MAILER=smtp', 'REDIS_PREFIX=shop:', 'CACHE_PREFIX=shop:cache:']:
            self.assertIn(line, data.splitlines())
        settings.environment(dict(slug='shop', domain='shop.test', enabled=False))
        self.assertIn('MAIL_MAILER=log', Path('.env').read_text())

    def test_existing_credentials_and_multiline_content(self):
        for value in ('MAIL_PASSWORD=private', 'VALUE="a\nMAIL_HOST=example\nb"'):
            Path('.env').write_text(value)
            with self.assertRaises(ValueError):
                settings.environment(dict(slug='shop', domain='shop.test', enabled=True))
            self.assertEqual(Path('.env').read_text(), value)

    def test_ignore_private_environment(self):
        Path('.gitignore').write_text('keep')
        params = dict(slug='shop', domain='shop.test', initial=True, enabled=False)
        settings.environment(params)
        settings.environment(params)
        self.assertEqual(Path('.gitignore').read_text(), 'keep\n/.env\n')

    def test_stale_deletion_revision(self):
        tree = Path('demo').resolve()
        tree.mkdir()
        project = dict(path=str(tree), project_id='1'*32)
        before = core.removal.revision(project)
        self.assertNotEqual(before, core.removal.revision(dict(project, project_id='2'*32)))
        tree.rename('renamed')
        tree.mkdir()
        self.assertNotEqual(before, core.removal.revision(project))

    def test_instructions(self):
        for original in (None, b'', b'hello', b'hello\r\n', b'hello\n'):
            if original is not None:
                Path('AGENTS.md').write_bytes(original)
            settings.sync_docs(True, b'one')
            settings.sync_docs(True, b'two')
            self.assertEqual(Path('AGENTS.md').read_bytes().count(b'DEVSTACK-MAIL.md'), 1)
            self.assertTrue(Path(settings.GUIDE).read_bytes().endswith(b'two'))
            settings.sync_docs(False, b'two')
            self.assertFalse(Path(settings.GUIDE).exists())
            self.assertEqual(settings.read('AGENTS.md')[0], original)

    def test_user_docs_and_symlinks_preserved(self):
        Path(settings.GUIDE).write_text('mine')
        for enabled in (True, False):
            with self.assertRaises(ValueError):
                settings.sync_docs(enabled, b'template')
        self.assertEqual(Path(settings.GUIDE).read_text(), 'mine')
        Path('.env').symlink_to(settings.GUIDE)
        with self.assertRaises(OSError):
            settings.environment(dict(slug='demo', enabled=True, domain='demo.test'))
        self.assertEqual(Path(settings.GUIDE).read_text(), 'mine')

    def test_edited_reference_is_preserved(self):
        settings.sync_docs(True, b'one')
        edited = Path('AGENTS.md').read_bytes().replace(b'Local test', b'My test')
        Path('AGENTS.md').write_bytes(edited)
        with self.assertRaises(ValueError):
            settings.sync_docs(False, b'one')
        self.assertEqual(Path('AGENTS.md').read_bytes(), edited)

    def test_unsafe_legacy_transition_is_refused(self):
        transition.check_registry({'shop': {'database': True}})
        for key in ('isolation_id', 'isolated_database_owner', 'agent_grants', 'deletion'):
            with self.assertRaises(ValueError):
                transition.check_registry({'shop': {key: 'active'}})

    def test_ordinary_creation_and_import(self):
        for slug in ('fresh', 'existing'):
            if slug == 'existing':
                Path(slug).mkdir()
                Path(slug, 'sentinel').write_text('preserve')
            with patch.object(core, 'create_environment', return_value={'message': 'ok'}) as publish:
                request = dict(slug=slug, engine='none', database=False, local_mail=False)
                core.create(request)
                publish.assert_called_once_with(request)
        self.assertEqual(Path('existing/sentinel').read_text(), 'preserve')
        self.assertFalse(any('isolation' in op or 'agent' in op for op in core.OPS))
