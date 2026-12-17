"""Select main checks from the complete local Git diff. Unknown changes run everything."""
import json
import os
from pathlib import Path
import re
import subprocess


PR_ONLY = {'fresh', 'native', 'pc01'}
ALL = PR_ONLY | {'ci', 'tools', 'browser', 'laravel', 'mailpit', 'services', 'core',
                 'backport', 'programmer', 'isolation', 'runtime', 'reader', 'widgets',
                 'source', 'layout', 'notifications'}


def suites_for(path):
    # These three documents are also Windows installation payloads.
    if path == 'docs/FIRST-INSTALLATION-PACKAGE.md':
        return {'widgets'}
    if path == 'docs/WINDOWS-COMPONENT-LAYOUT.md':
        return {'widgets', 'notifications'}
    if path == 'docs/LOCAL-WINDOWS-NOTIFICATIONS.md':
        return {'notifications'}
    if path == 'README.md' or (path.startswith('docs/') and path.endswith('.md')):
        return set()

    if path.startswith('extensions/devstack-tools/'):
        part = path.removeprefix('extensions/devstack-tools/')
        tools = {'tools', 'browser-tools'}
        if part.startswith(('mail/', 'tests/mailpit', 'tests/test_mail')) or part == 'bin/devstack-mail':
            return tools | {'mailpit', 'programmer'}
        if part.startswith('paperclip/'):
            return tools | {'fresh'}
        if part in {'install.sh', 'publish.sh', 'update.sh', 'uninstall.sh', 'rollback.sh', 'package.json'}:
            return tools | {'fresh', 'programmer'}
        if (part.startswith(('skills/', 'bin/playwright')) or
                part in {'manifest.json', 'project-cards.json', 'smoke.cjs', 'tests/installed-smoke.sh', 'README.md'}):
            return tools
    if path.startswith(('frontend/src/', 'frontend/tests/')) and path != 'frontend/src/lib/api.ts':
        return {'ci', 'browser', 'programmer'}
    if path.startswith('framework-installers/laravel/') or path == 'tests/test_laravel_adapter.py':
        return {'ci', 'laravel', 'services', 'programmer', 'backport'}
    if path.startswith('windows/widgets/'):
        widgets = {'ci', 'widgets', 'source'}
        if path.startswith('windows/widgets/services/') or path == 'windows/widgets/scripts/Test-DevStackReaderSystemd.py':
            return widgets | {'services', 'reader'}
        if path.startswith('windows/widgets/scripts/'):
            return widgets | {'layout'}
        return widgets
    if path.startswith('windows/') and 'notification' in path:
        return {'ci', 'notifications', 'layout', 'widgets'}
    if path.startswith(('windows/test-', 'windows/hosts-')):
        return {'ci', 'layout', 'widgets'}

    if path in {'tests/project-activation-smoke.py', 'tests/test_installer_diagnostics.py'}:
        return {'ci', 'core', 'pc01', 'native', 'programmer', 'backport'}
    if path == 'tests/programmer-installed-ci.sh':
        # Both Paperclip fixtures rely on its chrome-only installation.
        return {'ci', 'programmer', 'native', 'pc01'}
    if path == 'tests/fixtures/paperclip-pc01/installed-smoke.py':
        return {'ci', 'pc01'}
    if path.startswith(('tests/programmer-', 'tests/ai-installed')):
        return {'ci', 'programmer'}
    if path.startswith(('tests/fixtures/paperclip-pc01/native-php-login', 'tests/test_paperclip_native_')):
        return {'ci', 'native', 'pc01'}
    if path in {'tests/browser-smoke.py', 'tests/extensions-browser-smoke.py'}:
        return {'ci', 'browser'}
    if path.startswith('tests/final-cloud-'):
        return {'ci', 'core'}
    return ALL


def select(paths):
    suites = set()
    if not paths:
        return ALL.copy()
    for path in paths:
        if not path.isprintable() or '..' in path.split('/'):
            return ALL.copy()
        suites.update(suites_for(path))
    if 'browser' in suites:
        suites.discard('browser-tools')
    return suites


def git(*args):
    return subprocess.check_output(['git', *args], stderr=subprocess.DEVNULL)


def changed_paths(name, ref, sha, event):
    if name == 'pull_request':
        pr = event['pull_request']
        before, topic = pr['base']['sha'], pr['head']['sha']
        if (ref != f"refs/pull/{event['number']}/merge" or pr['base']['ref'] != 'main'
                or not re.fullmatch('[0-9a-f]{40}', topic)
                or git('show', '-s', '--format=%P', sha).decode().split() != [before, topic]):
            return []
    elif name == 'push':
        before = event['before']
        if (ref != 'refs/heads/main' or event['ref'] != ref or event['after'] != sha
                or event['deleted'] is not False or not re.fullmatch('[0-9a-f]{40}', before)):
            return []
        git('merge-base', '--is-ancestor', before, sha)
    else:
        return []
    # A rename may remove a file from a different suite. Include both paths.
    data = git('diff', '--name-only', '-z', '--no-renames', '--ignore-submodules=none', before, sha, '--')
    return data.decode().removesuffix('\0').split('\0') if data else []


def plan(env):
    name = env['GITHUB_EVENT_NAME']
    sha, ref = env['GITHUB_SHA'], env['GITHUB_REF']
    if name == 'workflow_dispatch':
        if (ref != 'refs/heads/main' or not re.fullmatch('[0-9a-f]{40}', sha)
                or sha != env.get('EXPECTED_SHA') or git('rev-parse', 'HEAD').decode().strip() != sha):
            raise SystemExit('Release must run on the requested revision of main')
        return ALL - PR_ONLY
    paths = []
    try:
        event = json.loads(Path(env['GITHUB_EVENT_PATH']).read_bytes())
        if re.fullmatch('[0-9a-f]{40}', sha) and git('rev-parse', 'HEAD').decode().strip() == sha:
            paths = changed_paths(name, ref, sha, event)
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError):
        pass
    suites = select(paths)
    return suites if name == 'pull_request' else suites - PR_ONLY


if __name__ == '__main__':
    selected = sorted(plan(os.environ))
    print('Selected checks:', ', '.join(selected) or 'documentation only')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        print('suites=' + json.dumps(selected, separators=(',', ':')), file=output)
