"""Run optional Tools provisioning without exposing password input to any build."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
INPUTS = ('deploy.py', 'bootstrap_owner.py', 'provision_native.py', 'build/verify-paperclip.py',
          'system/core.service', 'system/db.service', 'system/tls.service', 'system/bridge.service')
RENDERER = ('browser-domain.nginx.in', 'render-browser-domain.py')

# Snapshot trusted release inputs before running any builds. Recheck the
# private copy in /run immediately before execution. No Python import from
# the developer's checkout or arbitrary path from the compiled application.
SUPERVISOR = """
import hashlib,json,os,sys,stat,tempfile,subprocess
from pathlib import Path
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix='devstack-paperclip-',dir='/run') as temp:
    for dest, (source,expected) in json.loads(sys.argv[1]).items():
        if not dest or any(p in ('','..','.') for p in dest.split('/')):
            sys.exit('Unsafe installer input path')
        target=Path(temp)/dest
        target.parent.mkdir(exist_ok=True)
        with os.fdopen(os.open(source,os.O_NOFOLLOW|os.O_RDONLY|os.O_NONBLOCK),'rb') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                sys.exit('Unsafe installer input')
            content=f.read(1048577)
        if len(content)>1048576 or hashlib.sha256(content).hexdigest()!=expected:
            sys.exit('Installer changed during build')
        with target.open('xb') as out:
            out.write(content)
    sys.exit(subprocess.call(['/usr/bin/python3','-ISB',temp+'/deploy.py',*sys.argv[2:]],cwd='/'))
"""


def installer():
    files = {path: HERE / path for path in INPUTS}
    files.update({path: ROOT / 'integrations/paperclip' / path for path in RENDERER})
    snapshot = {n: (str(p), hashlib.sha256(p.read_bytes()).hexdigest()) for n, p in files.items()}
    return ['sudo', '--', '/usr/bin/python3', '-ISB', '-c', SUPERVISOR, json.dumps(snapshot)]


def run(*args, **kw):
    return subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL, check=True, **kw)


def main():
    if os.getuid() == 0 or set(sys.argv[1:]) - {'--force', '--with-deps'}:
        raise SystemExit('Use the Tools installer as the configured developer.')
    os.umask(0o077)
    deploy = installer()
    status = run(*deploy, 'preflight', stdout=subprocess.PIPE).stdout
    if status != b'fresh\n':
        if b'Paperclip already provisioned' not in status:
            raise SystemExit('Unknown preflight result.')
        # A Tools uninstall preserves Paperclip. Restore a missing Tools
        # release through the ordinary installer, without touching its owner.
        run('/bin/bash', HERE.parent / 'install.sh', *sys.argv[1:])
        print('Tools · Existing Paperclip enrollment preserved.')
        return
    run('/bin/bash', HERE.parent / 'install.sh', *sys.argv[1:])
    if '--with-deps' in sys.argv:
        run('/bin/bash', HERE / 'dependencies.sh')
    with tempfile.TemporaryDirectory(prefix='.devstack-pc-', dir=Path.home()) as tmp:
        bundle = Path(tmp) / 'runtime'
        run('/bin/bash', HERE / 'build/build-paperclip.sh', ROOT, bundle)
        receipt = hashlib.sha256((bundle / 'PAPERCLIP-BUILD.json').read_bytes()).hexdigest()
        # This is the only process to inherit the password pipe or prompt.
        subprocess.run([*deploy, 'install', bundle, receipt], cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
