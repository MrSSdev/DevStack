#!/usr/bin/env python3
"""Build and publish the version record for the exact Core payload copied to /opt."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
BUILD_RECORD = 'backend/core-build.json'
RELEASE_RECORD = 'core-release.json'
ASSET_TYPES = {'.js', '.css', '.svg', '.woff2', '.woff', '.png', '.jpg', '.webp', '.map', '.ico'}
SEMVER = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
                    r'(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?')
SHA = re.compile(r'[a-f0-9]{40}')
DIGEST = re.compile(r'[a-f0-9]{64}')

# First installation and update publish the same file inventory.
BACKEND = ('security.php', 'mail-preview.php', 'notifications.php', 'paperclip-admin.php', 'versions.php', 'public/index.php')
DAEMON = ('devstackd.py', 'project_removal.py', 'llama_cpp_protocol.py', 'llama_cpp_transport.py', 'local_ai.py', 'llama_launchers.py', 'ai_project_tools.py',
          'github_access.py', 'github_connection.py', 'github_installation.py',
          'github_projects.py', 'github_transport.py', 'github_relay.py', 'github_channel.py',
          'wsl_ca.py', 'project_frameworks.py', 'project_local_git.py', 'extension_manifest.py',
          'extension_instructions.py', 'extension_instruction_worker.py', 'project_isolation_preflight.py',
          'project_pilot.py', 'project_executor.py', 'project_registered_executor.py',
          'project_executor_sessions.py', 'paperclip_pc01.py', 'paperclip_admin.py', 'paperclip_projects.py', 'paperclip_agent_setup.py', 'paperclip_panel.py', 'paperclip_qwen.py', 'paperclip_project_cap.py', 'paperclip_maintenance.py', 'paperclip_codex_fixture.py', 'paperclip_native_exec.py', 'paperclip_native_owner.py', 'paperclip_native_lifetime.py', 'paperclip_native_postdrain.py', 'paperclip_fresh_workspace.py', 'project_workspace.py', 'project_browser.py',
          'programmer_browser.cjs', 'programmer_browser_client.cjs', 'project_runtime_identity.py', 'project_idmap.py',
          'project_mounts.py', 'project_access.py', 'project_data_views.py', 'project_runtime.py',
          'project_http.py', 'project_lifecycle.py', 'managed_services.py', 'service-catalog.json',
          'windows_widgets_version.py', 'panel_domains.py', 'panel_routing.py')
SCRIPTS = ('project_db.py', 'cleanup-failed-db.py', 'notifications-worker.php', 'devstack-notifications.service', 'devstack-notifications.timer',
           'devstackd.service', 'devstack-paperclip.socket', 'devstack-paperclip-instance.service',
           'devstack-paperclip-native.socket', 'devstack-paperclip-native-instance.service', 'devstack-paperclip-native-nginx.conf',
           'paperclip-qwen-socket.conf', 'paperclip-qwen-service.conf',
           'apply-update.sh', 'devstack-baseline.py', 'list-domains.py',
           'watch-domains.py', 'set-password.php', 'configure-auth.php', 'auth-store.php', 'core-release.py',
           'read-windows-widgets.ps1', 'qwen-launcher.ps1', 'devstack-browser-local-nginx.conf', 'install-browser-local.sh')
INSTALLERS = ('README.md', 'catalog.json', 'common.py', 'registry.py', 'runner.py',
              'laravel/README.md', 'laravel/__init__.py', 'laravel/adapter.py')
STATIC = ('index.html', 'sw.js', 'manifest.webmanifest', 'pwa/icon-192.png',
            'pwa/icon-512.png', 'pwa/devstack.svg')


def files(assets):
    mapping = {name: 'backend/' + name for name in BACKEND}
    for directory, names in (('daemon', DAEMON), ('scripts', SCRIPTS), ('framework-installers', INSTALLERS)):
        for name in names:
            relative = directory + '/' + name
            mapping[relative] = relative
    for name in (*STATIC, *assets):
        mapping['public/' + name] = 'backend/public/' + name
    return mapping


def regular_bytes(root, relative):
    path = root / relative
    if not path.is_file() or path.is_symlink():
        raise ValueError(f'Missing or unsafe file: {relative}')
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError(f'Unsafe directory for {relative}')
    return path.read_bytes()


def encode(data):
    return (json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git_source(root):
    def git(*args):
        return subprocess.check_output(['git', '-c', 'core.fsmonitor=false', '-C', str(root), *args], stderr=subprocess.DEVNULL).strip()

    try:
        if Path(os.fsdecode(git('rev-parse', '--show-toplevel'))).resolve() != root:
            return 'unknown', None
        head = git('rev-parse', 'HEAD').decode('ascii')
        if not SHA.fullmatch(head):
            return 'unknown', None
        if (git('status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none')
                or any(entry and entry[:1] != b'H' for entry in git('ls-files', '-v', '-z').split(b'\0'))
                or git('ls-files', '--others', '--ignored', '--exclude-standard', '-z', '--',
                       'frontend', ':(exclude)frontend/node_modules')
                or any(name.startswith('VITE_') for name in os.environ)):
            return 'modified', None
        return 'git', head
    except (OSError, UnicodeError, subprocess.CalledProcessError):
        return 'unknown', None


def inventory(root):
    folder = root / 'assets'
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError('Missing or unsafe frontend assets directory')
    assets = []
    for path in folder.iterdir():
        if (not path.is_file() or path.is_symlink() or path.suffix not in ASSET_TYPES
                or not re.fullmatch(r'[A-Za-z0-9_.-]+', path.name)):
            raise ValueError(f'Unexpected frontend asset: {path.name}')
        assets.append('assets/' + path.name)
    if not assets:
        raise ValueError('Frontend build did not produce any assets')
    return sorted(assets)


def write(path, data):
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def build(root):
    frontend = root / 'frontend'
    public = root / 'backend/public'
    record = root / BUILD_RECORD
    record.unlink(missing_ok=True)
    source, revision = git_source(root)
    package = json.loads(regular_bytes(frontend, 'package.json'))
    lock = json.loads(regular_bytes(frontend, 'package-lock.json'))
    version = package['version']
    if (len(version) > 80 or not SEMVER.fullmatch(version)
            or lock['version'] != version or lock['packages']['']['version'] != version):
        raise ValueError('Frontend package.json and package-lock.json disagree on Core semver')
    inputs = {name: digest(regular_bytes(root, relative)) for name, relative in files(()).items()
              if name not in {'public/' + item for item in STATIC}}
    with tempfile.TemporaryDirectory(prefix='devstack-vite-') as out:
        built = Path(out)
        subprocess.run(['vite', 'build', '--outDir', out, '--emptyOutDir'], cwd=frontend, check=True)
        assets = inventory(built)
        for name, relative in files(()).items():
            if name in inputs and digest(regular_bytes(root, relative)) != inputs[name]:
                raise ValueError(f'Core source changed during the build: {relative}')
        after = git_source(root)
        if after != (source, revision):
            source, revision = 'modified', None
        if (public / 'assets').exists():
            shutil.rmtree(public / 'assets')
        for name in (*STATIC, *assets):
            content = regular_bytes(built, name)
            write(public / name, content)
            inputs['public/' + name] = digest(content)
    release = {'schema': 1, 'version': version, 'source': source, 'revision': revision,
               'indexSha256': inputs['public/index.html']}
    write(record, encode({'release': release, 'files': inputs}))


def valid_release(release):
    if not isinstance(release, dict) or set(release) != {'schema', 'version', 'source', 'revision', 'indexSha256'}:
        return False
    version, source, revision = (release[k] for k in ('version', 'source', 'revision'))
    index = release['indexSha256']
    return (isinstance(index, str) and DIGEST.fullmatch(index) is not None
            and type(release['schema']) is int and release['schema'] == 1 and isinstance(version, str)
            and len(version) <= 80 and SEMVER.fullmatch(version) is not None
            and (source == 'git' and isinstance(revision, str) and SHA.fullmatch(revision) is not None
                 or source in ('modified', 'unknown') and revision is None))


def require_revision(release, expected_sha):
    if (not SHA.fullmatch(expected_sha) or not valid_release(release)
            or release['source'] != 'git' or release['revision'] != expected_sha):
        raise ValueError(f'Core build does not record the expected clean Git SHA {expected_sha}')


def verify_revision(root, expected_sha):
    record = json.loads(regular_bytes(root, BUILD_RECORD))
    require_revision(record['release'], expected_sha)
    if git_source(root) != ('git', expected_sha):
        raise ValueError(f'Core checkout no longer matches the expected clean Git SHA {expected_sha}')


def stage(root, target, expected_sha=None):
    record = json.loads(regular_bytes(root, BUILD_RECORD))
    release, expected = record['release'], record['files']
    mapping = files(inventory(root / 'backend/public'))
    if (not valid_release(release) or not isinstance(expected, dict) or set(expected) != set(mapping)
            or any(not isinstance(value, str) or not DIGEST.fullmatch(value) for value in expected.values())
            or release['indexSha256'] != expected['public/index.html']):
        raise ValueError('Invalid Core build record; rebuild before installing')
    if expected_sha is not None:
        require_revision(release, expected_sha)
    content = {}
    for destination, source in mapping.items():
        data = regular_bytes(root, source)
        if digest(data) != expected[destination]:
            raise ValueError(f'{source} differs from the build record; rebuild before installing')
        content[destination] = data
    for directory in {target / name for name in ('public', 'public/pwa', 'public/assets', 'daemon',
                                                 'framework-installers', 'framework-installers/laravel', 'scripts')}:
        if directory.is_symlink():
            raise ValueError(f'Unsafe deployment directory: {directory}')
    assets = target / 'public/assets'
    if assets.exists():
        shutil.rmtree(assets)
    for name, data in content.items():
        write(target / name, data)
    write(target / RELEASE_RECORD, encode(release))


def check_dashboard(target):
    record = regular_bytes(target, RELEASE_RECORD)
    if not valid_release(json.loads(record)):
        raise ValueError('Invalid installed Core record')
    response = subprocess.check_output(['curl', '-fsSi', '--noproxy', '*', '--max-time', '8',
                                        '--cacert', '/var/lib/devstack/ca/rootCA.pem',
                                        '--resolve', 'devstack.local:443:127.0.0.1', 'https://devstack.local/'])
    headers, _, body = response.partition(b'\r\n\r\n')
    if (b'x-devstack-core: ' + digest(record).encode() not in headers.lower().splitlines()
            or b'<div id="root"></div>' not in body):
        raise ValueError('Dashboard is not serving the deployed Core record')


if __name__ == '__main__':
    try:
        match sys.argv[1:]:
            case ['build']:
                build(SOURCE)
            case ['stage', target]:
                stage(SOURCE, Path(target))
            case ['stage', target, expected_sha]:
                stage(SOURCE, Path(target), expected_sha)
            case ['verify-revision', expected_sha]:
                verify_revision(SOURCE, expected_sha)
            case ['check-dashboard', target]:
                check_dashboard(Path(target))
            case _:
                raise ValueError('Expected build, stage DIR [FULL_SHA], verify-revision FULL_SHA or check-dashboard DIR')
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        sys.exit(f'DevStack Core: {exc}')
