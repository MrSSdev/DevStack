"""Seed terminal history on the disposable installed runner and measure real CLI operations."""
from collections import Counter
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import sqlite3
import subprocess
import sys
import time

assert (os.geteuid() == 0 and sys.flags.isolated and sys.flags.no_site
        and os.getenv('GITHUB_ACTIONS') == 'true' and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted'
        and Path('/proc/1/comm').read_text().strip() == 'systemd'
        and 'microsoft' not in Path('/proc/sys/kernel/osrelease').read_text().lower())
sys.dont_write_bytecode = True
sys.pycache_prefix = '/dev/null'
sys.path.append('/opt/devstack/daemon')
import project_executor_sessions as ctl

ctl.check_installation()
project = ctl.identifier(sys.argv[1])
active = None


def audit(event, args):
    if active is not None and event == 'subprocess.Popen' and args[1][0:2] == ['/usr/bin/getent', 'shadow']:
        active['shadow_queries'] += 1


sys.addaudithook(audit)


def measure(*args):
    global active
    counts = Counter()

    def profile(frame, event, arg):
        if event == 'call' and frame.f_code.co_filename == str(ctl.INSTALLED):
            if frame.f_code.co_name in ('process_credentials', 'archived', 'identity'):
                counts[frame.f_code.co_name] += 1
        elif event == 'c_call':
            name = getattr(arg, '__name__', '')
            if name in ('getpwall', 'getgrall'):
                counts[name] += 1
            elif name == 'execute' and isinstance(getattr(arg, '__self__', None), sqlite3.Connection):
                counts['sql'] += 1

    output = io.StringIO()
    sys.argv = [str(ctl.INSTALLED), *args]
    started = time.monotonic()
    try:
        active = counts
        sys.setprofile(profile)
        with redirect_stdout(output):
            runpy.run_path(str(ctl.INSTALLED), run_name='__main__')
    finally:
        sys.setprofile(None)
        active = None
    duration = time.monotonic() - started
    return json.loads(output.getvalue()) if output.getvalue() else None, counts, duration


def sample():
    with ctl.registry_lock():
        ctl.Journal().make_room()
    lease, grant_counts, grant_time = measure('grant', 'read-only', project, secrets.token_hex(16), 'aged')
    assert lease['state'] == 'authorized'
    for action in ('stop', 'retire'):
        subprocess.run(['/usr/bin/python3', '-I', '-S', str(ctl.INSTALLED), action, lease['session_id']],
                       check=True, capture_output=True)
    with ctl.registry_lock():
        _, idle_counts, idle_time = measure('check-update-locked')
    return (grant_counts, idle_counts), (grant_time, idle_time)


before, before_time = sample()
n = 8192
with ctl.registry_lock():
    journal = ctl.Journal()
    first = journal.next_id
    digest = journal.archive
    retained = journal.base / 'retained'
    ctl.private_directory(retained)
    with journal.database() as db:
        for number in range(first, first + n):
            sid, gen = secrets.token_hex(16), secrets.token_hex(16)
            request = {'schema': 1, 'session_id': sid, 'project_id': project, 'generation': gen,
                       'agent_id': 'aged', 'profile': 'read-only'}
            entry = {'request': request, 'nonce': secrets.token_hex(16), 'identity': [number, number],
                     'state': 'finished', 'reason': 'revoked', 'binding': None, 'invocation': None}
            ctl.validate_record(sid, entry)
            digest = journal.append(db, sid, entry, digest)
            directory = retained / ('session-' + sid)
            directory.mkdir(mode=0o700)
            file = directory / 'identity-s.json'
            file.write_text(json.dumps({'schema': 1, 'slot': 's', 'state': 'ready', 'project_id': sid,
                                        'account': ctl.account_name('s', sid), 'allocation': 'numeric',
                                        'uid': number, 'gid': number}))
            file.chmod(0o644)
    journal.next_id += n
    journal.commit(journal.hot, digest)
    loaded = ctl.Journal()
    assert loaded.record_for(sid) == loaded.generation(gen) == entry

after, after_time = sample()
for i, operation in enumerate(('grant', 'check-update-locked')):
    print(f'AGED {operation}: baseline={before_time[i]:.3f}s history+{n}={after_time[i]:.3f}s '
          f'calls_before={dict(before[i])} calls_after={dict(after[i])}', flush=True)
    assert before[i] == after[i], (before[i], after[i])
    assert after[i]['process_credentials'] == 1 and after[i]['sql'] < 32
    assert after[i]['getpwall'] <= 8 and after[i]['getgrall'] <= 8
print('PASS: indexed lookup and generation replay, unchanged host and SQL operation counts after 8192 retirements')
