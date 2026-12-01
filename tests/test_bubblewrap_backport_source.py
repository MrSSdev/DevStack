"""Exercise source mirror selection with fixed, offline APT results."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bubblewrap_backport_source import MIRRORS, fetch, unavailable


VERSION = '0.13.1-1'
URI = MIRRORS[0] + '/dists/tenacious/InRelease'
NETWORK = f'E: Failed to fetch {URI}  Could not wait for server fd - select (11: Resource temporarily unavailable)'
SUMMARY = 'E: Some index files failed to download. They have been ignored, or old ones used instead.'


class SourceMirrorTests(unittest.TestCase):
    def test_only_availability_errors_allow_another_mirror(self):
        release = f"The repository '{MIRRORS[0]} tenacious Release' does not have a Release file."
        missing = f"Err:2 {MIRRORS[0]} tenacious Release\n  404 Not Found\nE: {release}"
        for message in (missing, NETWORK + '\n' + SUMMARY, f'E: Failed to fetch {URI}  503 Service Unavailable',
                        f"E: Can not find version '{VERSION}' of package 'bubblewrap'"):
            with self.subTest(message=message):
                self.assertTrue(unavailable(message, MIRRORS[0], VERSION))
        for message in (f'E: Failed to fetch {URI}  Hash Sum mismatch',
                        f'E: Failed to fetch {URI}  Certificate verification failed',
                        'W: GPG error: invalid signature', 'E: The repository is not signed.',
                        'E: ' + release, f'Err:1 {URI}\n  Hash Sum mismatch',
                        'E: Release file is expired', 'E: Could not open lock file', SUMMARY, ''):
            with self.subTest(message=message):
                self.assertFalse(unavailable(message, MIRRORS[0], VERSION))
                if message not in (SUMMARY, ''):
                    self.assertFalse(unavailable(NETWORK + '\n' + message, MIRRORS[0], VERSION))

    def test_partial_download_restarts_with_empty_indexes_and_payload(self):
        attempts = []

        def apt(argv, *, cwd, **kwargs):
            mirror = MIRRORS[len(attempts)] if argv[-1] == 'update' else attempts[-1]
            if argv[-1] == 'update':
                listing = (cwd.parent / 'source.list').read_text()
                self.assertIn(f'[signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] {mirror} tenacious main', listing)
                self.assertIn('--error-on=any', argv)
                for name in ('lists', 'cache'):
                    directory = cwd.parent / name
                    self.assertFalse(list(directory.iterdir()))
                    (directory / 'fixture').touch()
                self.assertFalse(list(cwd.iterdir()))
                attempts.append(mirror)
            else:
                self.assertEqual(argv[-4:], ['source', '--download-only', '--only-source', 'bubblewrap=' + VERSION])
                if mirror == MIRRORS[0]:
                    (cwd / 'incomplete').touch()
                    return subprocess.CompletedProcess(argv, 100, f'E: Failed to fetch {mirror}/pool/file  404 Not Found')
                (cwd / 'complete').touch()
            return subprocess.CompletedProcess(argv, 0, '')

        with tempfile.TemporaryDirectory() as temp, patch('subprocess.run', side_effect=apt), redirect_stdout(StringIO()):
            work = Path(temp)
            fetch(work, VERSION)
            self.assertEqual(attempts, list(MIRRORS))
            self.assertEqual([file.name for file in (work / 'source').iterdir()], ['complete'])

    def test_both_unavailable_or_failed_authentication_stops_the_fetch(self):
        secondary = NETWORK.replace(MIRRORS[0], MIRRORS[1])
        for errors in ((NETWORK, secondary), ('W: GPG error: invalid signature',)):
            results = [subprocess.CompletedProcess(['apt-get'], 100, error) for error in errors]
            with self.subTest(errors=errors), tempfile.TemporaryDirectory() as temp, \
                 patch('subprocess.run', side_effect=results) as apt, redirect_stdout(StringIO()):
                with self.assertRaises(subprocess.CalledProcessError):
                    fetch(Path(temp), VERSION)
                self.assertEqual(apt.call_count, len(errors))
                self.assertFalse((Path(temp) / 'source').exists())
