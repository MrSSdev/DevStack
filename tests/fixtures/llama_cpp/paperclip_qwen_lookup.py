"""Component contract test against the exact shared controller source."""
from pathlib import Path
from subprocess import check_output
import sys
from types import SimpleNamespace
from unittest.mock import patch

SHARED_SHA = '5ae95f1dc1f7bcb905fa897dbf6872fc8dbfd709'
root = Path(__file__).resolve().parents[3]
shared = Path(sys.argv[1]).resolve()
assert check_output(['git', '-C', shared, 'rev-parse', 'HEAD'], text=True).strip() == SHARED_SHA
sys.path.insert(0, str(shared / 'daemon'))

import project_executor_sessions as sessions

sys.path.insert(0, str(root / 'daemon'))
from paperclip_qwen import QwenBinding, authorized_binding

assert Path(sessions.__file__).parent == shared / 'daemon'

args = {'run_id': 'run-a', 'project_id': 'project-a', 'agent_id': 'paperclip-qwen'}
request = {'project_id': args['project_id'], 'agent_id': args['agent_id'],
           'session_id': 'session-a', 'generation': 'generation-a', 'profile': 'developer'}
record = {'state': 'authorized', 'request': request, 'nonce': 'nonce', 'identity': [1001, 1001],
          'binding': {'path': '/synthetic/project-a', 'services': []}}
session = SimpleNamespace(request=lambda: record['request'], entry=record)
journal = object()
current = QwenBinding('run-a', 'project-a', 'paperclip-qwen', 'session-a', 'generation-a', 'developer', ())
stale = {**record, 'request': {**request, 'generation': 'retired'}}

# The source helper does the actual matching. Only the protected-file reads
# are substituted in this unprivileged component job.
with (
    patch.object(sessions, 'permit_path', return_value='fixture-permit') as permit_path,
    patch.object(sessions, 'read_permit', side_effect=[None, stale, record, record]),
    patch.object(sessions, 'lookup', return_value=session) as lookup,
):
    assert authorized_binding(journal, **args) is None and not lookup.called
    assert authorized_binding(journal, **args) is None
    assert authorized_binding(journal, **args) == current
    record['state'] = 'stopping'
    assert authorized_binding(journal, **args) is None
    permit_path.assert_called_with('project-a', 'paperclip-qwen')
    lookup.assert_called_with(journal, 'session-a')

print(f'PASS Qwen protected lookup component at {SHARED_SHA}')
