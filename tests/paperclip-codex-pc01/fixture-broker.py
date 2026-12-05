"""Disposable marker worker. A process-local lease is supplied as stdin."""
import json
import os
from pathlib import Path
import re
import select
import signal
import sys


ledger, checkout, key, action = sys.argv[1:]
assert re.fullmatch(r'[a-f0-9]{64}', key)
assert action in ('write', 'hold', 'lose-receipt')
ledger = Path(ledger)
entry = ledger / key


def sync_directory():
    fd = os.open(ledger, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receipt(state, **information):
    print(json.dumps({'key': key, 'state': state, **information}), flush=True)


try:
    fd = os.open(entry, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
except FileExistsError:
    saved = entry.read_bytes()
    receipt('replayed' if saved else 'outcome-unknown', terminal=json.loads(saved) if saved else None)
    sys.exit(0)
os.close(fd)
sync_directory()

ready, child_ready = os.pipe()
worker = os.fork()
if worker == 0:
    os.close(ready)
    os.close(0)
    os.chdir(checkout)
    if action == 'hold':
        os.write(child_ready, b'+')
        signal.pause()
        os._exit(1)
    fd = os.open('fixture.txt', os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    try:
        os.write(fd, b'after\n')
        os.fsync(fd)
    finally:
        os.close(fd)
    os.close(child_ready)
    os._exit(0)

os.close(child_ready)
if action == 'hold':
    try:
        assert select.select([ready], [], [], 3)[0] and os.read(ready, 1) == b'+'
        receipt('running', worker=worker)
        if select.select([0], [], [], 12)[0]:
            assert os.read(0, 1) == b''
        os.kill(worker, signal.SIGTERM)
        _, status = os.waitpid(worker, 0)
        assert os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGTERM
        terminal = 'cancelled-drained'
    except Exception:
        os.kill(worker, signal.SIGKILL)
        os.waitpid(worker, 0)
        raise
else:
    _, status = os.waitpid(worker, 0)
    assert status == 0
    if action == 'lose-receipt':
        os._exit(70)
    terminal = 'written-drained'
os.close(ready)
record = {'terminal': terminal, 'worker': worker}
temporary = ledger / f'{key}.new'
with temporary.open('xb') as output:
    output.write(json.dumps(record).encode())
    output.flush()
    os.fsync(output.fileno())
os.replace(temporary, entry)
sync_directory()
receipt(terminal, worker=worker)
