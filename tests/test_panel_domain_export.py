"""Contract tests for the versioned Windows Hosts domain export."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'devstack_list_domains', Path(__file__).resolve().parents[1] / 'scripts/list-domains.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)

import panel_domains


RELEASE = b'fixture current Core'
RELEASE_WITNESS = panel_domains.ReleaseWitness(RELEASE, (1, 2, 3))
DIGEST = panel_domains.release_digest(RELEASE)
IDENTITY = list(RELEASE_WITNESS.identity)


class PanelDomainExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        (self.state / 'projects.json').write_text(json.dumps({
            'ordinary': {'domain': 'ordinary.test'},
            'pending': {'domain': 'pending.test', 'isolation_publish_pending': True},
            'duplicate_panel': {'domain': 'devstack.test'},
            'unexpected': {'domain': 'outside.local'},
        }))

    def test_legacy_clients_never_read_the_new_inventory(self):
        with patch.object(exporter, 'read_inventory') as reader:
            self.assertEqual(exporter.export_domains(self.state), ['devstack.test', 'ordinary.test'])
            reader.assert_not_called()

    def test_new_clients_preserve_legacy_when_no_inventory_exists(self):
        with patch.object(panel_domains, 'read_control_json', side_effect=FileNotFoundError) as reader:
            self.assertEqual(exporter.export_domains(self.state, panels_v2=True),
                             ['devstack.test', 'ordinary.test'])
            reader.assert_called_once_with(self.state / 'panel-domains.json')

    def test_new_clients_get_the_exact_confirmed_panel_names(self):
        for panels in ['devstack.local'], ['devstack.local', 'paperclip.local']:
            with (patch.object(panel_domains, 'read_control_json',
                               return_value=panel_domains.inventory_record(panels, RELEASE_WITNESS)),
                  patch.object(panel_domains, 'protected_release', return_value=RELEASE_WITNESS)):
                self.assertEqual(exporter.export_domains(self.state, panels_v2=True),
                                 [*panels, 'devstack.test', 'ordinary.test'])

    def test_existing_update_flock_defers_v2_without_reading_or_replacing_names(self):
        import project_executor_sessions as sessions

        lock = self.state / 'executor-update.lock'
        with lock.open('w') as exclusive:
            fcntl.flock(exclusive.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Only replace filesystem ownership checks for this non-root
            # temporary path; both sides contend on the real Linux flock.
            with (patch.object(sessions, 'MAINTENANCE_LOCK', lock),
                  patch.object(sessions, 'protected_parents'),
                  patch.object(sessions, 'private_file', side_effect=lambda p, _: os.open(p, os.O_RDONLY)),
                  patch.object(exporter, 'read_inventory', return_value=['devstack.local']) as reader):
                self.assertIsNone(exporter.hosts_export(self.state, panels_v2=True))
                self.assertEqual(exporter.hosts_export(self.state, panels_v2=False),
                                 ['devstack.test', 'ordinary.test'])
                reader.assert_not_called()
                fcntl.flock(exclusive.fileno(), fcntl.LOCK_UN)
                self.assertEqual(exporter.hosts_export(self.state, panels_v2=True),
                                 ['devstack.local', 'devstack.test', 'ordinary.test'])
                reader.assert_called_once()

    def test_inventory_from_a_replaced_core_is_not_replayed(self):
        with (patch.object(panel_domains, 'read_control_json',
                           return_value=panel_domains.inventory_record(['devstack.local', 'paperclip.local'],
                                                                      RELEASE_WITNESS)),
              patch.object(panel_domains, 'protected_release', return_value=panel_domains.ReleaseWitness(b'different installed Core', (1, 5, 6)))):
            self.assertEqual(exporter.export_domains(self.state, panels_v2=True),
                             ['devstack.test', 'ordinary.test'])

    def test_invalid_or_unverified_inventory_aborts_the_new_export(self):
        valid = {'domains': ['devstack.local'], 'coreReleaseSha256': DIGEST, 'coreReleaseIdentity': IDENTITY}
        for inventory in ({}, {**valid, 'domains': ['paperclip.local']},
                          {**valid, 'domains': ['devstack.local', 'evil.local']},
                          {**valid, 'domains': ['devstack.local', 'devstack.local']},
                          {**valid, 'coreReleaseSha256': 'unknown'},
                          {**valid, 'coreReleaseIdentity': [1, False, 4]}, {**valid, 'extra': True}):
            with self.subTest(inventory=inventory):
                with patch.object(panel_domains, 'read_control_json', return_value=inventory):
                    with self.assertRaises(ValueError):
                        exporter.export_domains(self.state, panels_v2=True)
        with patch.object(panel_domains, 'read_control_json', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                exporter.export_domains(self.state, panels_v2=True)


if __name__ == '__main__':
    unittest.main()
