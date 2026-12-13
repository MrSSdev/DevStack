"""Verify a late, authorized receipt over the real local PHP/Python exchange."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'daemon'))
import devstackd
import paperclip_admin as panel


REQUEST = {'devstack_password': 'fixture-admin-password',
           'email': 'fixture-owner@example.invalid', 'new_password': 'fixture-new-password'}
PHP = '''
require $argv[1];
$stream = stream_socket_client('unix://' . $argv[2], timeout: 3.0);
try {
    $request = json_decode(stream_get_contents(STDIN), true, 16, JSON_THROW_ON_ERROR);
    $receipt = devstack_rpc_exchange($stream, 'paperclip_admin_recover_owner', $request);
    echo json_encode($receipt, JSON_THROW_ON_ERROR);
} finally {
    fclose($stream);
}
'''


def main():
    with tempfile.TemporaryDirectory(prefix='pc-owner-rpc-') as scratch:
        root = Path(scratch)
        helper = root / 'recover-owner'
        enrollment = root / 'enrollment.json'
        enrollment.write_text('{"owner_user_id":"fixture-owner"}')
        helper.write_text(f'''#!{sys.executable}
import json, os, sys, time
from pathlib import Path
with os.fdopen(int(os.environ['DEVSTACK_OWNER_RECOVERY_ENROLLMENT_FD'])) as enrollment:
    assert json.load(enrollment) == {{'owner_user_id': 'fixture-owner'}}
assert json.load(sys.stdin) == {{"email": {REQUEST['email']!r}, "new_password": {REQUEST['new_password']!r}}}
with Path(__file__).with_name('worker-runs').open('ab') as runs:
    runs.write(b'1')
time.sleep(31)
print('{{"state":"confirmed"}}')
''')
        helper.chmod(0o700)

        @contextmanager
        def fixture_enrollment():
            with enrollment.open('rb') as stream:
                yield stream.fileno()

        def fresh_proof(password):
            return 'confirmed' if password == REQUEST['devstack_password'].encode() else 'fresh-auth-required'

        endpoint = str(root / 'control.sock')
        slot = threading.BoundedSemaphore(1)
        started = time.monotonic()
        with (socket.socket(socket.AF_UNIX) as server,
              patch.object(panel, 'require_admin_mode') as admin,
              patch.object(panel, 'enrolled_recovery', fixture_enrollment),
              patch.object(panel, 'verify_recovery_password', side_effect=fresh_proof) as proof,
              patch.object(panel, 'RECOVERY_LAUNCHER', helper)):
            server.bind(endpoint)
            server.listen(1)
            server.settimeout(4)
            with subprocess.Popen([sys.argv[1], '-r', PHP, '--', str(ROOT / 'backend/security.php'), endpoint],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as client:
                try:
                    client.stdin.write(json.dumps(REQUEST).encode())
                    client.stdin.close()
                    client.stdin = None
                    accepted, _ = server.accept()
                    devstackd.serve_client(accepted, os.getuid(), slot)
                    reply, _ = client.communicate(timeout=53)
                finally:
                    if client.poll() is None:
                        client.kill()
            assert client.returncode == 0 and json.loads(reply) == {'state': 'confirmed'}
            assert slot.acquire(timeout=1)
            assert admin.call_count == 2
            proof.assert_called_once_with(REQUEST['devstack_password'].encode())
        assert time.monotonic() - started > 30
        assert (root / 'worker-runs').read_bytes() == b'1'
        print('Authorized PHP/Python RPC confirmed after 30s with exactly one synthetic worker: PASS')


if __name__ == '__main__':
    main()
