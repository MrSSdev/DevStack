"""Offline checks for project authorization and approval fences."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'github'))
import github_projects as projects
import github_store as store
import github_connection as conn


class Authorization(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = root = Path(work.name).resolve()
        data = root / 'service'
        self.enterContext(patch.multiple(store, ROOT=data, RUNTIME=root/'runtime',
            CONFIG=root/'config', REGISTRY=root/'registry', AUTH=root/'auth'))
        self.enterContext(patch.multiple(conn, ROOT=data, ACCOUNT=root/'account'))
        self.client = self.enterContext(patch.object(conn, 'Installation')).return_value
        self.client.identity = [120, 213]
        self.client.discover.return_value = {'owner/code': 14, 'owner/docs': 15}
        store.AUTH.write_text('required')
        store.save(store.CONFIG, dict(projects_dir=str(root)))
        store.save(conn.ACCOUNT, dict(owner='owner', mode='installation'))
        self.registry = {}
        for slug in ['alpha', 'beta']:
            (root / slug).mkdir()
            self.registry[slug] = dict(path=str(root / slug), project_id=slug[0]*32)
        store.save(store.REGISTRY, self.registry)
        store.save(store.RUNTIME/'epoch', dict(generation='new'))
        app = dict(id=555, slug='test-app')
        conn.save(conn.REGISTRATION, dict(revision='a'*32, app=app))
        conn.save(conn.CONNECTION, dict(revision='a'*32, owner='owner', registration=app,
                  boundary=conn.digest(conn.account()), repositories={}))
        self.catalogue = conn.refresh()
        self.now = self.enterContext(patch.object(projects, 'clock', return_value=2000))

    def apply(self, slug='alpha', access='ask', repo=14):
        ctx = projects.project(slug)
        return projects.project_api('save', dict(slug=slug, revision=ctx.revision,
            repositories=[dict(id=repo, access=access)] if access else []))

    def scope(self, slug='alpha'):
        key = self.registry[slug]['project_id']
        return projects.Scope(key, store.read(projects.credential(key))['secret'])

    def request(self):
        user = self.scope()
        with self.assertRaisesRegex(PermissionError, 'AWAITING'):
            user.authorize(14, True)
        entry = projects.view(projects.project('alpha'))['pending']
        return dict(slug='alpha', id=entry['id'], revision=entry['revision'], allow=True)

    def test_scoped_rights_and_spoofing(self):
        self.apply(access='write')
        self.apply('beta','read')
        one, two = self.scope(), self.scope('beta')
        self.assertTrue(one.authorize(14, True))
        self.assertTrue(two.authorize(14, False))
        self.assertFalse(two.authorize(14, True))
        with self.assertRaises(PermissionError):
            two.authorize(15, False)
        with self.assertRaises(ValueError):
            projects.Scope(one.key, store.read(projects.credential(two.key))['secret'])
        with self.assertRaises(ValueError):
            projects.Scope('../alpha', '0'*64)

    def test_assign_on_creation(self):
        choice = dict(revision=self.catalogue['catalogue_revision'],
                      repositories=[dict(id=14,access='read'), dict(id=15,access='write')])
        projects.project_api('validate',choice)
        data = dict(slug='alpha',key='a'*32,choice=choice)
        projects.project_api('assign',data)
        self.assertFalse(self.scope().authorize(14,True))
        self.assertTrue(self.scope().authorize(15,True))
        with self.assertRaises(ValueError):
            projects.project_api('assign',data)
        choice['repositories'].append(choice['repositories'][0])
        with self.assertRaises(ValueError):
            projects.project_api('validate',choice)

    def test_ttl_stale_and_replayed_decisions(self):
        self.apply()
        reply = self.request()
        self.assertEqual(projects.notifications()[0]['id'], reply['id'])
        projects.project_api('approval',reply)
        old = self.scope()
        self.assertTrue(old.authorize(14, True))
        self.assertTrue(self.scope().authorize(14, True))
        self.assertEqual(projects.notifications(), [])
        with self.assertRaises(ValueError):
            projects.project_api('approval',reply)
        self.now.return_value += projects.TTL
        new = self.request()
        self.assertNotEqual(reply['id'],new['id'])
        projects.project_api('approval',new)
        with self.assertRaises(PermissionError):
            old.authorize(14, True)
        self.assertTrue(self.scope().authorize(14,True))

    def test_deny_then_restart(self):
        self.apply()
        old = self.scope()
        projects.project_api('approval',dict(self.request(),allow=False))
        with self.assertRaises(PermissionError) as denied:
            old.authorize(14,True)
        self.assertNotIn('AWAITING', str(denied.exception))
        store.save(store.RUNTIME/'epoch',dict(generation='restarted'))
        with self.assertRaises(PermissionError):
            old.authorize(14,False)
        self.request()

    def test_catalogue_changed_then_restored(self):
        self.apply()
        reply = self.request()
        self.client.discover.return_value = {'owner/renamed':14}
        conn.refresh()
        with self.assertRaises(ValueError):
            self.apply(access='write')
        self.client.discover.return_value = {'owner/code':14, 'owner/docs':15}
        conn.refresh()
        with self.assertRaises(ValueError):
            projects.project_api('approval',reply)
        self.assertNotEqual(reply['id'],self.request()['id'])

    def test_permission_rotation_and_immediate_withdrawal(self):
        self.apply(access='write')
        old = self.scope()
        self.apply(access='read')
        with self.assertRaises(PermissionError):
            old.authorize(14,True)
        fresh = self.scope()
        self.apply(access=None)
        with self.assertRaises(PermissionError):
            fresh.authorize(14,False)
        self.assertFalse(projects.credential(old.key).exists())

    def test_replaced_project_and_lost_registration(self):
        self.apply(access='write')
        old = self.scope()
        (self.root/'alpha').rename(self.root/'former')
        (self.root/'alpha').mkdir()
        with self.assertRaises(PermissionError):
            old.authorize(14, True)
        self.apply(access=None)
        self.apply(access='write')
        active = self.scope()
        conn.forget(conn.REGISTRATION)
        with self.assertRaises(PermissionError):
            active.authorize(14, True)
        with self.assertRaises(ValueError):
            self.scope()

    def test_disconnect_reuse_same_registration_without_grants(self):
        self.apply()
        old = self.scope()
        self.request()
        app = conn.read(conn.REGISTRATION)
        conn.disconnect(dict(revision=self.catalogue['revision']))
        with self.assertRaises(PermissionError):
            old.authorize(14,False)
        self.assertEqual(projects.notifications(), [])
        self.assertEqual(conn.begin({})['state'], 'ready')
        self.assertEqual(conn.read(conn.REGISTRATION),app)
        self.assertEqual(projects.project('alpha').policy['repositories'],[])
        self.assertTrue((self.root/'alpha').is_dir())
