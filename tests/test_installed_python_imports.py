"""Entrypoint uses current source when a valid older cache is present."""
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest

RUNNER = Path(__file__).resolve().parents[1] / 'framework-installers/runner.py'


class InstalledPythonImports(unittest.TestCase):
    def test_isolated_runner_neither_reads_old_cache_nor_writes_new_cache(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            shutil.copyfile(RUNNER, folder / 'runner.py')
            common = folder / 'common.py'
            common.write_text("print('previous source')\nclass AdapterError(Exception): pass\n")
            cache = Path(py_compile.compile(str(common), doraise=True,
                                            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH))
            preserved = cache.read_bytes()
            common.write_text("print('current source')\nclass AdapterError(Exception): pass\n")
            (folder / 'registry.py').write_text('ADAPTERS = {}\n')
            result = subprocess.run([sys.executable, '-I', str(folder / 'runner.py')],
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(result.stdout.splitlines()[0], 'current source')
            self.assertEqual(list(cache.parent.iterdir()), [cache])
            self.assertEqual(cache.read_bytes(), preserved)


if __name__ == '__main__':
    unittest.main()
