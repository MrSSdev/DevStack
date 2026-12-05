"""Qwen inference contract tests. Production dispatch stays with the controller."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import sys
from threading import Event
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'daemon'))
sys.path.insert(0, str(ROOT / 'tests/fixtures/llama_cpp'))

from llama_cpp_protocol import ProtocolError
from llama_cpp_transport import LocalTransport, TransportError
from paperclip_qwen import QwenBinding, propose
from server import MODEL, serve_fixture


BINDING = QwenBinding('run-a', 'project-a', 'session-a', 'generation-a', 'developer', ())


def proposal(fixture, binding, is_current):
    return propose(LocalTransport(*fixture.server_address, io_timeout=3, deadline=4),
                   binding=binding, model=MODEL, prompt='Read the disposable manifest.',
                   is_current=is_current)


class QwenProposal(unittest.TestCase):
    def test_no_admission_means_no_inference(self):
        for binding in (None, replace(BINDING, project_id='other-project'),
                        replace(BINDING, generation='retired')):
            with self.subTest(binding=binding), serve_fixture(scenario='project-read') as fixture:
                with self.assertRaisesRegex(TransportError, '^cancelled$'):
                    proposal(fixture, binding, lambda candidate: candidate == BINDING)
                self.assertFalse(fixture.stream_started.is_set())

    def test_one_validated_read_requires_no_optional_services(self):
        grant = replace(BINDING, profile='read-only')
        with serve_fixture(scenario='project-read') as fixture:
            self.assertEqual(proposal(fixture, grant, lambda binding: binding == grant),
                             [('project_read', {'path': 'composer.json'})])
            self.assertTrue(fixture.stream_started.is_set())

    def test_project_tools_outside_profile_or_service_grant_are_refused(self):
        for grant in (replace(BINDING, profile='read-only'), BINDING):
            with self.subTest(grant=grant), serve_fixture(scenario='project') as fixture:
                with self.assertRaises(ValueError):
                    proposal(fixture, grant, lambda binding: binding == grant)

    def test_incomplete_and_malformed_streams_produce_no_proposal(self):
        for scenario in ('aborted', 'malformed'):
            with self.subTest(scenario=scenario), serve_fixture(scenario=scenario) as fixture:
                with self.assertRaises((ProtocolError, TransportError)):
                    proposal(fixture, BINDING, lambda binding: binding == BINDING)

    def test_stop_or_revoke_during_tool_deltas_rejects_late_write_proposal(self):
        for current_grant in (None, replace(BINDING, generation='replacement')):
            lost = Event()

            def is_current(candidate):
                return candidate == (current_grant if lost.is_set() else BINDING)

            with self.subTest(current_grant=current_grant), \
                    serve_fixture(scenario='late-project') as fixture, ThreadPoolExecutor() as executor:
                turn = executor.submit(proposal, fixture, BINDING, is_current)
                try:
                    self.assertTrue(fixture.tool_deltas.wait(2))
                    lost.set()
                    with self.assertRaisesRegex(TransportError, '^cancelled$'):
                        turn.result(timeout=1)
                    self.assertFalse(fixture.late_finish.is_set())
                finally:
                    fixture.release_finish.set()
                self.assertTrue(fixture.late_finish.wait(1))
                self.assertTrue(fixture.disconnected.wait(1))


if __name__ == '__main__':
    unittest.main()
