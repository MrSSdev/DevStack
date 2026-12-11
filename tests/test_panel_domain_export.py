"""Contract tests for the versioned Windows Hosts domain export."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    'devstack_list_domains', Path(__file__).resolve().parents[1] / 'scripts/list-domains.py')
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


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
        with patch.object(exporter, 'read_control_json') as reader:
            self.assertEqual(exporter.export_domains(self.state), ['devstack.test', 'ordinary.test'])
            reader.assert_not_called()

    def test_new_clients_preserve_legacy_when_no_inventory_exists(self):
        with patch.object(exporter, 'read_control_json', side_effect=FileNotFoundError) as reader:
            self.assertEqual(exporter.export_domains(self.state, panels_v2=True),
                             ['devstack.test', 'ordinary.test'])
            reader.assert_called_once_with(self.state / 'panel-domains.json')

    def test_new_clients_get_the_exact_confirmed_panel_names(self):
        for panels in ['devstack.local'], ['devstack.local', 'paperclip.local']:
            with patch.object(exporter, 'read_control_json', return_value={'domains': panels}):
                self.assertEqual(exporter.export_domains(self.state, panels_v2=True),
                                 [*panels, 'ordinary.test'])

    def test_invalid_or_unverified_inventory_aborts_the_new_export(self):
        for inventory in ({}, {'domains': ['paperclip.local']},
                          {'domains': ['devstack.local', 'evil.local']},
                          {'domains': ['devstack.local', 'devstack.local']},
                          {'domains': ['devstack.local'], 'extra': True}):
            with self.subTest(inventory=inventory):
                with patch.object(exporter, 'read_control_json', return_value=inventory):
                    with self.assertRaises(ValueError):
                        exporter.export_domains(self.state, panels_v2=True)
        with patch.object(exporter, 'read_control_json', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                exporter.export_domains(self.state, panels_v2=True)


if __name__ == '__main__':
    unittest.main()
