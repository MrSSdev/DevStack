"""Exercise installed controller paths on the owned Ubuntu fixture."""
from contextlib import ExitStack
import json
from pathlib import Path
import os
import shutil
import sys
import tempfile
import time
from unittest.mock import patch
import uuid

sys.path.append('/opt/devstack/daemon')
import local_ai
import project_executor_sessions as sessions
import project_runtime_identity as identities


def wait_for(check):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.05)
    raise AssertionError('Installed fixture did not reach the expected state')


def cancel_faults(sid, sibling_id):
    with sessions.registry_lock():
        journal = sessions.Journal()
        subject = sessions.lookup(journal, sid)
        sibling = sessions.lookup(journal, sibling_id)
        assert subject.entry['state'] == 'authorized' and subject.request()['agent_id'] == local_ai.AGENT
        assert sibling.entry['state'] == 'running' and sibling.request()['agent_id'] == 'unaffected'
        paths = [sessions.permit_path(s.request()['project_id'], s.request()['agent_id']) for s in (subject, sibling)]
        before = [p.read_bytes() for p in paths]
    adapter = local_ai.LocalAI(sessions.installed_core().config)
    wait_for(lambda: adapter.availability()['state'] == 'ready')
    project = subject.request()['project_id']
    data = {'project': project, 'session': sid}
    accepted = adapter.chat({**data, 'model': 'fixture-text-model', 'prompt': 'Stream the benign fixture response.'})
    wait_for(lambda: adapter.response(data)['text'] == 'Hello')
    cancel = {**data, 'response': accepted['response_id']}
    for fault in ('registry_lock', 'read_control_json'):
        with ExitStack() as injection:
            error = OSError('temporary fixture lookup failure')
            injection.enter_context(patch.object(sessions, fault, side_effect=error))
            if fault == 'read_control_json':
                injection.enter_context(patch.object(local_ai, fault, side_effect=error))
            injection.enter_context(patch.object(sessions, 'drain_boot_receipts',
                                                 side_effect=AssertionError('cancel tried to withdraw grants')))
            try:
                adapter.cancel(cancel)
            except OSError:
                pass
            else:
                raise AssertionError('Cancellation accepted an unavailable lookup')
        assert adapter.response(data)['state'] == 'streaming'
        assert [p.read_bytes() for p in paths] == before
    assert adapter.cancel(cancel)['state'] == 'cancelled'
    with sessions.registry_lock():
        journal = sessions.Journal()
        assert sessions.lookup(journal, sid).entry['state'] == 'authorized'
        assert sessions.lookup(journal, sibling_id).entry['state'] == 'running'
        assert [p.read_bytes() for p in paths] == before
    print('PASS E2.4a installed cancellation lookup faults preserved original grant, live sibling and exact response')


def boot_recovery(sid):
    with sessions.registry_lock(), tempfile.TemporaryDirectory(dir=sessions.SESSION_STATE.parent) as temp:
        original = sessions.lookup(sessions.Journal(), sid)
        assert original.entry['state'] == 'recovery_required' and original.request()['agent_id'] == local_ai.AGENT
        assert original.observe()[0] == 'absent' and original.unit not in sessions.resource_units()
        permit = sessions.permit_path(original.request()['project_id'], local_ai.AGENT)
        granted = sessions.read_permit(permit.with_suffix('.withdrawn'))
        assert granted['state'] == 'authorized' and granted['binding'] == original.entry['binding']
        # Only the copied journal and an empty fixture permit directory vary.
        # Unit, cgroup, mount, credential and kernel boot observations are real.
        copied_base = Path(temp) / 'sessions'
        with patch.object(sessions, 'PERMITS', Path(temp) / 'permits'), patch.object(identities, 'SESSION_STATE', copied_base):
            journal = sessions.Journal(copied_base)
            journal.save(sid, original.entry)
            copy = sessions.lookup(journal, sid)
            copy.record.mkdir(mode=0o700)
            shutil.copy2(original.record / 'identity-s.json', copy.record)
            assert original.entry['binding']['boot'] == sessions.current_boot_id()
            assert sessions.stop(journal, copy)['state'] == 'recovery_required'
            # Start the periodic observer from the authentic issued record,
            # before the first stop, with no receipt in the fixture directory.
            journal.save(sid, granted)
            with patch.object(sessions, 'Journal', return_value=journal):
                try:
                    sessions.reconcile()
                except sessions.SessionError as exc:
                    assert str(exc) == 'Executor cleanup requires administrator recovery: ' + sid
                else:
                    raise AssertionError('Periodic reconciliation accepted missing current-boot evidence')
            assert journal.record_for(sid) == {**granted, 'state': 'recovery_required', 'reason': 'cleanup-unconfirmed'}
            prior = {**original.entry['binding'], 'boot': str(uuid.uuid4())}
            assert prior['boot'] != sessions.current_boot_id()
            journal.save(sid, {**original.entry, 'binding': prior})
            assert sessions.stop(journal, sessions.lookup(journal, sid))['state'] == 'finished'
        assert sessions.lookup(sessions.Journal(), sid).entry == original.entry
    print('PASS E2.4a installed periodic reconciliation retained the initially authorized grant in recovery without a current-boot receipt')
    print('PASS E2.4a installed missing receipt blocked on current boot, prior-boot fixture completed after verified runtime absence')


def adapter_fixture():
    # Keep response state in one private, test-only process. Calls use the
    # installed adapter and controller, with no daemon RPC for these methods.
    adapter = local_ai.LocalAI(sessions.installed_core().config)
    wait_for(lambda: adapter.availability()['state'] == 'ready')
    methods = {'chat': adapter.chat, 'response': adapter.response, 'cancel': adapter.cancel}
    for line in sys.stdin:
        request = json.loads(line)
        try:
            reply = {'result': methods[request['method']](request['data'])}
        except sessions.ERRORS as exc:
            reply = {'error': str(exc)}
        print(json.dumps(reply), flush=True)


if __name__ == '__main__':
    if os.environ.get('DEVSTACK_E2E_ISOLATED') != '1' or os.geteuid() != 0:
        raise SystemExit('Run only in the installed disposable AI fixture')
    mode, *ids = sys.argv[1:]
    if mode == 'cancel' and len(ids) == 2:
        cancel_faults(*ids)
    elif mode == 'boot' and len(ids) == 1:
        boot_recovery(*ids)
    elif mode == 'adapter' and not ids:
        adapter_fixture()
    else:
        raise SystemExit('Unexpected fixture arguments')
