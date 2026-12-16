"""Offline cold-boot ordering check for the optional native Paperclip socket."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / 'scripts'
SOCKET = 'devstack-paperclip-native.socket'
SYSTEMD_ANALYZE = shutil.which('systemd-analyze')
BOOT_EDGES = frozenset(('DefaultDependencies=no', 'Requires=sysinit.target', 'After=sysinit.target',
                        'Before=shutdown.target', 'Conflicts=shutdown.target'))


@unittest.skipUnless(SYSTEMD_ANALYZE, 'systemd-analyze is required for offline unit verification')
class NativeBootOrdering(unittest.TestCase):
    def test_socket_waits_for_core_without_blocking_early_socket_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('devstackd.service', SOCKET):
                shutil.copyfile(SOURCE / name, root / name)
            shutil.copyfile(SOURCE / 'devstack-paperclip-native-instance.service',
                            root / 'devstack-paperclip-native@.service')
            # Model the standard early boot edges, without loading the host's
            # units, generators, or any of the operator's active services.
            for target in ('local-fs', 'sockets', 'sysinit', 'shutdown'):
                (root / f'{target}.target').write_text('[Unit]\nDefaultDependencies=no\n')
            (root / 'basic.target').write_text(
                '[Unit]\nDefaultDependencies=no\nRequires=sysinit.target\n'
                'Wants=sockets.target\nAfter=sysinit.target sockets.target\n')
            (root / 'multi-user.target').write_text(
                '[Unit]\nDefaultDependencies=no\nRequires=basic.target\nAfter=basic.target\n')
            (root / 'system.slice').write_text('[Slice]\n')
            for service in ('nginx', 'php8.5-fpm'):
                (root / f'{service}.service').write_text(
                    '[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=/bin/true\n')
            wants = root / 'multi-user.target.wants'
            wants.mkdir()
            for name in ('devstackd.service', SOCKET):
                (wants / name).symlink_to(f'../{name}')
            # On installations with the optional native socket enabled, it
            # must come back on a warm Core restart as well as a cold boot.
            core_wants = root / 'devstackd.service.wants'
            core_wants.mkdir()
            (core_wants / SOCKET).symlink_to(f'../{SOCKET}')

            def verify():
                return subprocess.run(
                    [SYSTEMD_ANALYZE, 'verify', '--man=no', '--generators=no',
                     root / 'multi-user.target', root / SOCKET],
                    env={**os.environ, 'LC_ALL': 'C', 'SYSTEMD_UNIT_PATH': str(root)},
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)

            unit_path = root / SOCKET
            text = unit_path.read_text()
            self.assertTrue(BOOT_EDGES.issubset(text.splitlines()))
            self.assertIn('BindsTo=devstackd.service', text.splitlines())
            self.assertIn('After=devstackd.service', text.splitlines())
            fixed = verify()
            self.assertEqual(fixed.returncode, 0, fixed.stdout)
            self.assertNotIn('ordering cycle', fixed.stdout.lower(), fixed.stdout)

            # A native executor starts *after* its already active accepted
            # owner. There is intentionally no owner -> executor or early
            # sockets target edge. Verify this exact direction alongside the
            # existing cold boot topology. The runtime verifies both names
            # and invocation; these fixture IDs never go to actual systemd.
            owner = 'devstack-paperclip-native@0-123-456.service'
            execution = 'devstack-executor-fixture.service'
            owner_path, execution_path = root / owner, root / execution
            old_owner = (root / 'devstack-paperclip-native@.service').read_text()
            owner_path.write_text(old_owner)
            execution_path.write_text(
                '[Unit]\nBindsTo=' + owner + '\nAfter=' + owner +
                '\n[Service]\nType=exec\nExecStart=/bin/true\n'
                'KillMode=control-group\nRuntimeMaxSec=infinity\n')
            def verify_exec():
                return subprocess.run(
                    [SYSTEMD_ANALYZE, 'verify', '--man=no', '--generators=no',
                     root / 'multi-user.target', root / SOCKET, execution_path],
                    env={**os.environ, 'LC_ALL': 'C', 'SYSTEMD_UNIT_PATH': str(root)},
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)

            live = verify_exec()
            self.assertEqual(live.returncode, 0, live.stdout)
            self.assertNotIn('ordering cycle', live.stdout.lower(), live.stdout)
            owner_path.write_text(old_owner.replace('[Service]', f'After={execution}\n\n[Service]'))
            self.assertIn('ordering cycle', verify_exec().stdout.lower())
            execution_path.unlink()
            owner_path.unlink()


            # Negative control: restore only the original implicit edges.
            # systemd can return success after dropping an optional job, so
            # check diagnostics rather than relying on the exit status alone.
            unit_path.write_text('\n'.join(line for line in text.splitlines() if line not in BOOT_EDGES) + '\n')
            original = verify().stdout
            self.assertIn('ordering cycle', original.lower(), original)
            self.assertIn(f'{SOCKET}/start', original, original)
            self.assertIn('sockets.target/start', original, original)
