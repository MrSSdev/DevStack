"""Exercise the pinned PC-01 socket parser without starting the installed service."""
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import sys
import time
from unittest.mock import patch


sys.path.insert(0, str(Path(sys.argv[1]).resolve() / 'daemon'))
import paperclip_pc01 as pc01
import ai_project_tools as tools


company, agent, issue, project = (f'40000000-0000-4000-8000-{n:012d}' for n in range(1, 5))
run = pc01.uuid(sys.argv[2])
policy = {'company_id': company, 'agent_id': agent}


def segment(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')


def request(adapter):
    now = int(time.time())
    claims = dict(company_id=company, sub=agent, run_id=run, instance_id='synthetic',
                  adapter_type=adapter, iat=now, exp=now + 60)
    # The literal final segment is invalid authentication. There is no issuer or signing key.
    token = '.'.join((segment({'alg': 'HS256', 'typ': 'JWT'}), segment(claims), 'a' * 43))
    return dict(company_id=company, agent_id=agent, run_id=run, token=token)


def reject_socket(message, reason):
    client, connection = socket.socketpair()
    with client, connection, patch.object(pc01, 'load_policy', return_value=policy), \
            patch.object(pc01.PaperclipAPI, 'call') as api, patch.object(pc01, 'run_probe') as dispatch:
        client.sendall(json.dumps(message).encode() + b'\n')
        try:
            pc01.serve(connection, os.getuid())
        except pc01.Refused as error:
            assert str(error) == reason, str(error)
        else:
            raise AssertionError('PC-01 unexpectedly admitted the request')
        api.assert_not_called()
        dispatch.assert_not_called()


def verify_live_binding():
    health = dict(status='ok', commit=pc01.PAPERCLIP_SHA, deploymentMode='authenticated', deploymentExposure='private')
    process = dict(id=agent, companyId=company, adapterType='process',
                   adapterConfig=dict(command=pc01.COMMAND, args=pc01.ARGS))
    heartbeat = dict(id=run, agentId=agent, companyId=company, status='running', scopeKind='issue',
                     runtimeMode='legacy', startedAt=datetime.now(timezone.utc).isoformat(),
                     issueId=issue, contextSnapshot=dict(issueId=issue, projectId=project))
    current = dict(id=issue, companyId=company, projectId=project, assigneeAgentId=agent, executionRunId=run)
    api = pc01.PaperclipAPI(policy, request('process'))
    for rows, expected in (
        ([health, process, heartbeat, current], None),
        ([health, {**process, 'adapterType': 'paperclip_runner'}], 'Unexpected Process configuration'),
        ([health, process, {**heartbeat, 'runtimeMode': 'native'}], 'No active task-bound Process run'),
    ):
        with patch.object(api, 'call', side_effect=rows):
            try:
                actual = api.active_context()
            except pc01.Refused as error:
                assert str(error) == expected, str(error)
            else:
                assert expected is None and actual == (issue, project)
    print('PC-01 live-binding gates independently require Process adapter and legacy run', flush=True)


if len(sys.argv) == 3:
    verify_live_binding()
else:
    name, arguments = json.load(sys.stdin)
    reject_socket(request('paperclip_runner'), 'Invalid or stale Process token')
    reject_socket({**request('process'), 'tool': name, 'arguments': arguments}, 'Invalid Paperclip request')
    try:
        tools.validate(name, arguments, 'developer')
    except ValueError as error:
        assert str(error) == 'Expected a relative project filename'
        print('pc01-outside-path-denied', flush=True)
    else:
        print('pc01-no-native-tool-admission', flush=True)
