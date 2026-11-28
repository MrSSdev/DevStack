#!/usr/bin/env python3
"""Guarded post-merge proof on the existing Ubuntu 26.04 WSL2 installation."""
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'daemon'), str(ROOT / 'tests')]

from project_executor_sessions import INSTALLED, Journal, TERMINAL, UNIT_PREFIX, identifier
from project_executor_workstation import check_account_hooks, snapshot, unit_names
from project_lifecycle import ENV
from project_pilot import registry_lock

AGENT = 'workstation-proof'


def cli(*args):
    outcome = subprocess.run(['/usr/bin/python3', '-I', '-S', str(INSTALLED), *args],
                             capture_output=True, text=True, env=ENV, timeout=75)
    if not outcome.stdout:
        raise RuntimeError(outcome.stderr.rstrip() or 'No receipt from installed controller')
    return json.loads(outcome.stdout)


def inventory():
    with registry_lock():
        journal = Journal()
        return journal.records


def wait_ready(ids):
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        states = [cli('status', sid)['state'] for sid in ids]
        if all(state == 'running' for state in states):
            return
        if any(state in TERMINAL | {'recovery_required'} for state in states):
            break
        time.sleep(0.1)
    raise RuntimeError('The three proofs were not confirmed running together')


def main():
    if (os.geteuid() != 0 or not sys.flags.isolated or sys.flags.optimize
            or sys.argv[1:2] != ['--local'] or len(sys.argv) != 7
            or Path('/proc/1/comm').read_text().strip() != 'systemd'
            or not os.path.samestat(os.stat('/proc/self/ns/mnt'), os.stat('/proc/1/ns/mnt'))):
        raise SystemExit('Use sudo python3 -I with --local A_ID A_GEN_1 A_GEN_2 B_ID B_GEN')
    a, a1, a2, b, b1 = map(identifier, sys.argv[2:])
    if a == b or len({a1, a2, b1}) != 3:
        raise ValueError('Use two distinct registrations and three fresh generations')
    support = runpy.run_path(str(ROOT / 'tests/project-executor-systemd-smoke.py'))
    support['check_local'](Path('/proc/sys/kernel/osrelease').read_text().lower())
    check_account_hooks()
    initial = inventory()
    requests = {(a, a1), (a, a2), (b, b1)}
    generations = {a1, a2, b1}
    if (any(e['state'] not in TERMINAL or e['request']['generation'] in generations
            for e in initial.values()) or unit_names(UNIT_PREFIX + '*.service')):
        raise ValueError('Use fresh generations on an idle installed controller')
    before = snapshot()
    print('PASS: existing projects, services, sockets and accounts observed', flush=True)
    signal.signal(signal.SIGTERM, support['interrupt'])
    try:
        ids = []
        for project, generation in ((a, a1), (a, a2), (b, b1)):
            receipt = cli('start', '--disposable', project, generation, AGENT)
            if receipt['state'] not in ('starting', 'running'):
                raise RuntimeError('Start did not return a pending or running proof')
            ids.append(receipt['session_id'])
        wait_ready(ids)
        if cli('stop', ids[0])['reason'] != 'stopped':
            raise RuntimeError('The selected proof did not stop')
        wait_ready(ids[1:])
        print('PASS: three running fixed proofs and independent stop', flush=True)
    finally:
        def own_records():
            return {sid: entry for sid, entry in inventory().items() if sid not in initial
                    and entry['request']['agent_id'] == AGENT
                    and (entry['request']['project_id'], entry['request']['generation']) in requests}

        for sid in own_records():
            if cli('stop', sid)['state'] not in TERMINAL:
                raise RuntimeError('Cleanup requires administrator review: ' + sid)
        after = snapshot()
        accounts, groups = after['OS accounts']
        records = own_records()
        with registry_lock():
            journal = Journal()
            from project_executor_sessions import lookup

            for sid, entry in records.items():
                if entry['identity'] is None:
                    continue
                session = lookup(journal, sid)
                if session.identity() != entry['identity']:
                    raise RuntimeError('Retired proof identity mismatch')
                name = 'dsrt-s-' + sid[:24]
                if name in before['OS accounts'][0] or name in before['OS accounts'][1]:
                    raise RuntimeError('Retired proof identity was already present')
                accounts.pop(name)
                groups.pop(name)
        changes = [key for key in before if before[key] != after[key]]
        if changes or unit_names(UNIT_PREFIX + '*.service'):
            raise RuntimeError('Unexpected workstation change: ' + ', '.join(changes))
        print('PASS: session units and mounts cleaned up, verified account tombstones retained, '
              'existing DevStack unchanged', flush=True)


if __name__ == '__main__':
    main()
