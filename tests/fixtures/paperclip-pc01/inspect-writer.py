"""Observe the installed writer decision without dispatching or mutating a grant."""
import json
import os
import sys
from types import SimpleNamespace

assert os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
sys.path.append('/opt/devstack/daemon')
import project_executor_sessions as sessions

holder_id, request_id, incoming, expected_run = sys.argv[1:]
sessions.identifier(holder_id)
sessions.identifier(request_id)
assert holder_id != request_id and incoming in ('paperclip', 'checkout')

with sessions.registry_lock():
    base = sessions.SESSION_STATE
    with os.fdopen(sessions.private_file(base / 'journal.json', sessions.MAX_JOURNAL)) as stream:
        records = json.load(stream)['records']
    holder = sessions.DurableSession(base, holder_id, records[holder_id])
    request = sessions.DurableSession(base, request_id, records[request_id])
    for session in (holder, request):
        sessions.validate_record(session.session_id, session.entry)
    assert holder.entry['state'] == 'running'
    assert holder.request()['project_id'] == request.request()['project_id']
    assert holder.request()['profile'] in ('developer', sessions.CHECKOUT_RW)
    marker = sessions.paperclip_run(holder)
    if incoming == 'paperclip':
        assert request.entry['state'] == 'authorized' and request.request()['agent_id'] == 'paperclip-pc01'
        assert marker is None and expected_run == '-'
    else:
        assert marker is not None and marker['run_id'] == expected_run
    # Retired records are terminal and cannot be writers. A blocked direct
    # checkout no longer has its binding, so use the verified same project's root.
    binding = request.entry['binding'] or holder.entry['binding']
    assert sessions.writer_conflict(SimpleNamespace(base=base, records=records), request, binding, incoming == 'paperclip')
    print(json.dumps({'reason': 'writer-conflict', 'source': 'installed-predicate', 'holder': holder_id,
                      'holder_profile': holder.request()['profile'], 'request_session': request_id,
                      'request_profile': request.request()['profile'], 'holder_run': marker['run_id'] if marker else None}))
