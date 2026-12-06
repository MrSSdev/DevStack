#!/usr/bin/env python3
"""Offline prerequisites for the one-agent owner-operated Codex pilot."""

import hashlib
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import tomllib
from urllib.parse import urlsplit


ACCOUNT = 'devstack-pc01-codex'
HOME = Path('/state/home')
POLICY_FILE = Path('/etc/devstack/paperclip-codex-wsl.toml')
CODEX = Path('/opt/devstack-pc01-codex/codex')
CODEX_SHA256 = '880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971'
DESTINATIONS = {'auth.openai.com', 'chatgpt.com'}
CONFIG = {
    'model_provider': 'openai',
    'forced_login_method': 'chatgpt',
    'cli_auth_credentials_store': 'file',
    'sqlite_home': '/state/tmp',
    'log_dir': '/state/tmp',
    'web_search': 'disabled',
    'analytics': {'enabled': False},
    'history': {'persistence': 'none'},
    'features': {'hooks': False, 'apps': False, 'plugins': False, 'shell_snapshot': False},
}


class PreflightError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise PreflightError(message)


def root_control(path, *, check_parents=True):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            'A required control file is not protected')
    if check_parents:
        for parent in path.parents:
            info = parent.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                    'A required control directory is not protected')


def policy_fields(policy):
    require(set(policy) <= {'proxy', 'expected_user_id', 'expected_email', 'workspace', 'private_store_bytes'},
            'The pilot manifest contains unexpected settings')
    proxy = policy.get('proxy', '')
    port = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})', proxy)
    require(port is not None and int(port[1]) <= 65535, 'Set one private numeric loopback CONNECT address')
    identities = [policy[key] for key in ('expected_user_id', 'expected_email') if key in policy]
    require(identities and all(isinstance(value, str) and 0 < len(value) <= 320
                              and value == value.strip() and value.isprintable() for value in identities),
            'Pin the expected ChatGPT account in the protected manifest')
    limit = policy.get('private_store_bytes')
    require(type(limit) is int and limit > 0, 'Set the maximum private store size')
    if 'workspace' in policy:
        workspace = policy['workspace']
        require(set(workspace) == {'id', 'backend_origin', 'routing_override'}
                and bool(re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', workspace['id']))
                and workspace['routing_override'] in ('NO_CONSTRAINT', 'us', 'us_cr'),
                'Pin the expected workspace and residency setting together')
        url = urlsplit(workspace['backend_origin'])
        require(url.scheme == 'https' and url.hostname and url.port in (None, 443)
                and url.netloc == url.hostname and not (url.path or url.query or url.fragment)
                and url.hostname in DESTINATIONS - {'auth.openai.com'},
                'The selected workspace origin is outside the initial pilot destination policy')
    return proxy, limit


def verify_context():
    entry = pwd.getpwnam(ACCOUNT)
    require(entry.pw_uid > 0 and (os.getuid(), os.geteuid(), os.getgid(), os.getegid())
            == (entry.pw_uid, entry.pw_uid, entry.pw_gid, entry.pw_gid)
            and set(os.getgroups()) <= {entry.pw_gid}, 'Run only under the dedicated App Server identity')
    root_control(POLICY_FILE)
    policy_info = POLICY_FILE.stat()
    require(stat.S_IMODE(policy_info.st_mode) == 0o640 and policy_info.st_gid == entry.pw_gid,
            'The manifest must be private to root and the pilot group')
    with POLICY_FILE.open('rb') as source:
        proxy, limit = policy_fields(tomllib.load(source))
    allowed = {'HOME', 'CODEX_HOME', 'PATH', 'LANG', 'LC_ALL', 'TERM', 'TMPDIR', 'HTTPS_PROXY'}
    require(set(os.environ) <= allowed and os.environ.get('HTTPS_PROXY') == proxy
            and os.environ.get('PATH') == '/usr/bin:/bin'
            and os.environ.get('HOME') == os.environ.get('CODEX_HOME') == str(HOME)
            and os.environ.get('TMPDIR') == '/state/tmp', 'Use the fixed clean owner or App Server environment')
    links = {row.split(':', 1)[0].strip()
             for row in Path('/proc/net/dev').read_text().splitlines()[2:]}
    require(links == {'lo'}, 'Keep App Server in a loopback-only network context')

    info = HOME.lstat()
    mount_flags = os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
    filesystem = os.statvfs(HOME)
    require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
            and (info.st_uid, info.st_gid) == (entry.pw_uid, entry.pw_gid)
            and os.path.ismount(HOME) and HOME.stat().st_dev != Path('/state/tmp').stat().st_dev
            and filesystem.f_flag & mount_flags == mount_flags and not filesystem.f_flag & os.ST_RDONLY
            and 0 < filesystem.f_blocks * filesystem.f_frsize <= limit,
            'Use a separate bounded private store with ephemeral scratch')
    mounts = [row.split() for row in Path('/proc/self/mountinfo').read_text().splitlines()]
    types = [row[row.index('-') + 1] for row in mounts if row[4] == str(HOME)]
    require(types == ['ext4'], 'Use the bounded Linux ext4 pilot store')
    config = HOME / 'config.toml'
    root_control(config, check_parents=False)
    require(os.statvfs(config).f_flag & os.ST_RDONLY, 'Bind the root-managed config read-only')
    with config.open('rb') as source:
        require(tomllib.load(source) == CONFIG, 'Use the fixed subscription-only configuration')
    root_control(CODEX)
    with CODEX.open('rb') as source:
        require(hashlib.file_digest(source, 'sha256').hexdigest() == CODEX_SHA256, 'Use the pinned stock Codex binary')


if __name__ == '__main__':
    try:
        require(len(sys.argv) == 1, 'This offline preflight takes no arguments')
        verify_context()
    except PreflightError as error:
        sys.exit(f'Preflight blocked. {error}')
    except (KeyError, OSError, TypeError, AttributeError, ValueError):
        sys.exit('Preflight blocked. Check the protected files, dedicated identity and manifest syntax.')
    print('Offline preflight passed. Transport and account still require owner acceptance.')
