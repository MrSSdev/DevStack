import io
from pathlib import Path
import socket
import struct
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import project_workspace as workspace
from project_executor import sandbox_argv


class WorkspaceTests(unittest.TestCase):
    def test_developer_argv_refuses_the_host_network(self):
        with patch('project_executor.os.stat'), patch('project_executor.os.path.samestat', return_value=True):
            with self.assertRaisesRegex(ValueError, 'own network namespace'):
                sandbox_argv(3, None, None, None, {'profile': 'developer', 'argv': ['/bin/sh']})

    def test_stream_relays_binary_output_and_exit_code(self):
        client, worker = socket.socketpair()
        def respond():
            with worker, worker.makefile('rb') as stream:
                length = int.from_bytes(workspace.receive(stream, 4), 'big')
                request = workspace.receive(stream, length)
                worker.sendall(struct.pack('!I', length) + request + struct.pack('!Ii', 0, 17))

        thread = threading.Thread(target=respond)
        thread.start()
        payload = b'with a NUL\0and newline\n'
        with client, patch.object(workspace.os, 'read', return_value=b''), \
                patch.object(workspace.sys, 'stdout') as out:
            out.buffer = io.BytesIO()
            self.assertEqual(workspace.stream_terminal(client, payload), 17)
            self.assertEqual(out.buffer.getvalue(), payload)
        thread.join(1)
        self.assertFalse(thread.is_alive())
