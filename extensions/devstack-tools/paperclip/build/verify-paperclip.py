"""Create or compare the complete staged SDK inventory. Never run SDK code."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

SDK = 'paperclip-sdk-core-2026.1207.0-d9afd1d'
NODE = 'paperclip-node-7fde7b8afa19'
UPSTREAM = '89c6e38ad182962d6deb99f58580b822131316f2'
TREE = 'd9afd1d3e0d9dbc95c83df4d2c1376ceeba59c6b'
PG = 'node_modules/.pnpm/@embedded-postgres+linux-x64@18.1.0-beta.16/node_modules/@embedded-postgres/linux-x64/native'
CODEX = 'node_modules/.pnpm/@openai+codex@0.170.0-linux-x64/node_modules/@openai/codex/vendor/x86_64-unknown-linux-musl/bin/codex'
TSX = 'node_modules/.pnpm/tsx@4.23.15/node_modules/tsx'
RUNNER = 'packages/paperclip-runner/dist/bin/paperclip-runnerd'
PROVIDER = 'packages/plugins/sandbox-providers/devstack-native'
NATIVE = {'dist/manifest.js', 'dist/ui/index.js', 'dist/worker.js', 'package.json',
          'paperclip-runnerd', 'recover-owner'}
INVENTORIES = ('RUNTIME-SHA256SUMS', 'SERVER-BUNDLE-SHA256SUMS', 'RUNTIME-SYMLINKS.tsv')
RECEIPT = 'PAPERCLIP-BUILD.json'
NODE_SHA = '7fde7b8afa198da66257f42ee2001d874c7355631e6d1579a5fb5ef1f246df4c'
CODEX_SHA = '880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971'
PINS = {
    'pnpm-lock.yaml': 'd44e2238d0db22352b3fc884c409a47cd769b83ecec2ac5288ac1bc9ddea5eb3',
    'packages/paperclip-runner/runner/Cargo.lock': 'bec215166a14be6186ef60bcee63bda15596de6512323d2cb5f303d9202a4dad',
    'server/dist-runtime/index.mjs': 'a2cbbd1d5b692f5075918d9ce0f482bd1c1b641b797c6fe3da377694a3e02e61',
    'server/dist/index.js': '3b0db5ed1f32e78352fa172e2a7f016ccac7795af9ba7b206a30c07120948bbc',
    'server/dist/devstack-recover-owner.js': 'a35ee79ae0954c33c355b00448366774e9c3135f5050a99d412d6569870ae745',
    'native-package/recover-owner': 'e0c47b43cfca99ff2b4ad5134fa4e758148faac6a8c4d73197cd07dc49a1803c',
    'native-package/package.json': '6e85e90a5675d3032d89d0b1c41b33f7ba78c275e7c39b407b39bfd3b2818d4a',
    'native-package/dist/manifest.js': '8650cf10fe567fa064e3afbfd40722abe24d4a2c8a6223bbdec7facb58c32a4d',
    'native-package/dist/worker.js': '168e86668e50d03ffc4c6848967190a1afc2c6927c931f168143bdfee9cdac6c',
    'native-package/dist/ui/index.js': 'c16b2166cc0d5e6faca27f95074641435ddecf5b1a70599e1ccf24e4dff114d6',
    TSX + '/dist/loader.mjs': '17e2a92c5f1f70065b01c65d5ee9ac260839d4fc0ea78fdbb4db7b1155ccd32f',
    PG + '/bin/initdb': '7cba14094c5f505f492fd243c5eda04f0dc3be05f12b7bd278f150f1e03b721f',
    PG + '/bin/postgres': 'c85fa9c977d9e641c2d22d93675a9b7097764b7df2c4c9ea021f5780522b2af2',
    PG + '/bin/pg_ctl': '24a1f166819e0924319ff3faf752ad2a1ac594e223e2f3b1a2038dc84a2969de',
    PG + '/pg-symlinks.json': '6df282b1c8c110b362de2f5f514716703ccd067bf16787a8282f0e06ac3e37d2',
    CODEX: CODEX_SHA,
}


def require(value, reason):
    if not value:
        raise ValueError(reason)


def digest(path):
    with path.open('rb') as handle:
        # A fresh 256 KiB buffer per tiny dependency is expensive in a
        # complete inventory of more than 100,000 files.
        hasher = hashlib.sha256()
        for data in iter(lambda: handle.read(131072), b''):
            hasher.update(data)
        return hasher.hexdigest()


def safe_name(name):
    require(not any(c in name for c in '\n\r\t\\'), 'invalid manifest field')


def protected(path, uid):
    info = path.lstat()
    require(info.st_uid == uid, 'unexpected owner')
    if not stat.S_ISLNK(info.st_mode):
        require(not info.st_mode & 0o7022, 'unsafe mode')
        if stat.S_ISREG(info.st_mode):
            require(info.st_nlink == 1, 'unexpected hard link')
    return info


def inventory(root, uid):
    """Do not trust inventory filenames from the input or traverse links."""
    files, links = {}, {}
    permissions = hashlib.sha256()

    def visit(path):
        info = protected(path, uid)
        name = path.relative_to(root).as_posix()
        safe_name(name)
        if name in INVENTORIES:
            require(stat.S_ISREG(info.st_mode), 'inventory is not a regular file')
            return
        permissions.update(f'{info.st_mode:o}  {name}\n'.encode())
        if stat.S_ISDIR(info.st_mode):
            require(info.st_mode & 0o005 == 0o005, 'SDK directory inaccessible to service')
            for entry in sorted(path.iterdir()):
                visit(entry)
        elif stat.S_ISREG(info.st_mode):
            require(info.st_mode & 0o004, 'SDK file inaccessible to service')
            files[name] = digest(path)
        elif stat.S_ISLNK(info.st_mode):
            target = os.readlink(path)
            safe_name(target)
            require(not os.path.isabs(target), 'absolute SDK link')
            # Validate the relative link lexically before resolving multihop links.
            require(Path(os.path.normpath(path.parent / target)).is_relative_to(root),
                    'link outside the SDK')
            links[name] = target
        else:
            raise ValueError('special file in SDK')

    visit(root)
    for name in links:
        require((root / name).resolve(strict=True).is_relative_to(root), 'invalid SDK link')
    return files, links, permissions.hexdigest()


def verify_components(sdk, files, links):
    for name, expected in PINS.items():
        require(files.get(name) == expected, 'wrong pinned component ' + name)
    require((sdk / 'server/node_modules/tsx').resolve(strict=True) == sdk / TSX, 'incorrect recovery loader')
    require(json.loads((sdk / 'server/dist/build-info.json').read_bytes())['commit'] == UPSTREAM,
            'wrong upstream stamp')
    for name in ['server/dist-runtime/server.mjs', 'server/ui-dist/index.html',
                 'packages/db/src/migrations/meta/_journal.json', 'skills/paperclip/SKILL.md',
                 PG + '/share/postgresql/postgres.bki', RUNNER]:
        require(name in files and (sdk / name).stat().st_size, 'missing component ' + name)
    refs = re.findall(r'(?:src|href)="/(assets/[^"]+)"', (sdk / 'server/ui-dist/index.html').read_text())
    require(any(name.endswith('.js') for name in refs) and any(name.endswith('.css') for name in refs)
            and all('server/ui-dist/' + ref in files for ref in refs), 'missing UI assets')
    for item in json.loads((sdk / PG / 'pg-symlinks.json').read_bytes()):
        target = PG + '/' + item['target'].removeprefix('native/')
        source = PG + '/' + item['source'].removeprefix('native/')
        require(target in links and source in files and (sdk / target).resolve(strict=True) == sdk / source,
                'incomplete PostgreSQL libraries')
    require(files[RUNNER] == files.get('server/dist/vendor/paperclip-runner/bin/paperclip-runnerd')
            == files.get('native-package/paperclip-runnerd'), 'Runner copies differ')
    for name in NATIVE - {'recover-owner', 'paperclip-runnerd'}:
        require(files['native-package/' + name] == files.get(PROVIDER + '/' + name), 'provider copies differ')
    for name in [RUNNER, 'native-package/paperclip-runnerd', 'native-package/recover-owner',
                 PG + '/bin/initdb', PG + '/bin/postgres', PG + '/bin/pg_ctl']:
        require((sdk / name).stat().st_mode & 0o111 == 0o111, 'not executable ' + name)


def record(path, data, seal):
    if seal:
        with path.open('xb') as handle:
            handle.write(data)
    else:
        require(path.stat().st_size == len(data) and path.read_bytes() == data, 'inventory mismatch ' + path.name)


def inventories(files, links):
    return {
        'RUNTIME-SHA256SUMS': ''.join(f'{files[p]}  {p}\n' for p in sorted(files)).encode(),
        'SERVER-BUNDLE-SHA256SUMS': ''.join(f'{files[p]}  {p}\n' for p in sorted(files)
                                            if p.startswith('server/dist-runtime/')).encode(),
        'RUNTIME-SYMLINKS.tsv': ''.join(f'{p}\t{links[p]}\n' for p in sorted(links)).encode(),
    }


def main(stage, seal):
    uid = os.geteuid()
    require(not seal or uid != 0, 'must seal without privileges')
    require(stage.resolve(strict=True) == stage, 'use a canonical stage root')
    sdk = stage / 'opt' / SDK
    directories = {
        '.': {'opt'} if seal else {'opt', RECEIPT},
        'opt': {SDK, NODE, 'devstack', 'devstack-pc01-codex'},
        'opt/' + NODE: {'bin'},
        'opt/' + NODE + '/bin': {'node'},
        'opt/devstack-pc01-codex': {'codex'},
        'opt/devstack': {'paperclip-native'},
        'opt/devstack/paperclip-native': {'dist', 'paperclip-runnerd', 'package.json', 'recover-owner'},
        'opt/devstack/paperclip-native/dist': {'ui', 'manifest.js', 'worker.js'},
        'opt/devstack/paperclip-native/dist/ui': {'index.js'},
    }
    for name, entries in directories.items():
        folder = stage / name
        mode = protected(folder, uid).st_mode
        require(stat.S_ISDIR(mode) and (name == '.' or mode & 0o005 == 0o005)
                and {p.name for p in folder.iterdir()} == entries, 'invalid stage directory ' + name)
    require(stat.S_ISDIR(protected(sdk, uid).st_mode), 'missing SDK root')
    files, links, modes = inventory(sdk, uid)
    verify_components(sdk, files, links)
    outside = {'opt/' + NODE + '/bin/node': NODE_SHA, 'opt/devstack-pc01-codex/codex': CODEX_SHA}
    for name in NATIVE:
        outside['opt/devstack/paperclip-native/' + name] = files['native-package/' + name]
    for name, expected in outside.items():
        info = protected(stage / name, uid)
        require(stat.S_ISREG(info.st_mode) and info.st_mode & 0o004
                and digest(stage / name) == expected, 'wrong binary ' + name)
        if name.endswith(('/node', '/codex', '/paperclip-runnerd', '/recover-owner')):
            require(info.st_mode & 0o111 == 0o111, 'not executable ' + name)
    reports = inventories(files, links)
    for name, data in reports.items():
        record(sdk / name, data, seal)
    report = {
        'upstream': UPSTREAM, 'tree': TREE, 'sdk': '/opt/' + SDK,
        'postgres': '/opt/' + SDK + '/' + PG, 'node': '/opt/' + NODE + '/bin/node',
        'node_sha256': NODE_SHA, 'codex_sha256': CODEX_SHA,
        'entrypoint_sha256': files['server/dist-runtime/index.mjs'],
        'recovery_sha256': files['server/dist/devstack-recover-owner.js'],
        'worker_sha256': files['native-package/dist/worker.js'], 'runner_sha256': files[RUNNER],
        'ui_sha256': files['server/ui-dist/index.html'],
        'manifests': {k: hashlib.sha256(v).hexdigest() for k, v in reports.items()},
        'files': len(files), 'links': len(links), 'modes_sha256': modes,
    }
    if not seal:
        require(stat.S_ISREG(protected(stage / RECEIPT, uid).st_mode), 'invalid receipt')
    record(stage / RECEIPT, (json.dumps(report, sort_keys=True, indent=2) + '\n').encode(), seal)
    print('Verified bundle receipt SHA-256:', digest(stage / RECEIPT))


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] not in ('seal', 'verify'):
        sys.exit('Usage: verify-paperclip.py seal|verify /absolute/staging/root')
    main(Path(sys.argv[2]), sys.argv[1] == 'seal')
