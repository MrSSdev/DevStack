#!/usr/bin/python3 -ISB
"""Provision installed DevStack Native on an empty enrolled private instance.

Run after the host enables its verified bridges, before opening admission.
"""
import argparse
from contextlib import closing
import hashlib
import http.client
import json
import os
import re
from pathlib import Path
import secrets
import socket
import stat
import sys
import time


if __name__ == '__main__':
    here = Path(__file__)
    if (here != Path('/opt/devstack-paperclip-setup/provision_native.py') or os.geteuid()
            or not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode):
        sys.exit('Expected sealed Tools installation')
    for path in (*here.parents, here, here.with_name('bootstrap_owner.py')):
        info = path.lstat()
        if (info.st_uid or info.st_mode & 0o022 or not (
                stat.S_ISDIR(info.st_mode) if path in here.parents else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
            sys.exit('Unprotected installation')
    sys.pycache_prefix = '/dev/null'
    sys.path.append(str(here.parent))

import bootstrap_owner as installation
from bootstrap_owner import Stop, require


PACKAGE = Path('/opt/devstack/paperclip-native')
NAME = '@paperclipai/plugin-devstack-native'
VERSION = '0.1.0-alpha.1'
KEY = 'devstack.native-environment'
DRIVER = {'pluginKey': KEY, 'driverKey': 'devstack-native'}
ENV = {'name': 'DevStack Native', 'driver': 'plugin', 'status': 'active', 'envVars': {},
       'config': {**DRIVER, 'driverConfig': {}, 'runnerLifecycleMode': 'per_turn'}}
PINS = {
    'package.json': '6e85e90a5675d3032d89d0b1c41b33f7ba78c275e7c39b407b39bfd3b2818d4a',
    'dist/manifest.js': '360a9ecdc529069053e7c96d503f28417c37f10d783e5a4058fdec7061d9381d',
    'dist/worker.js': '7d717fa7dec22d5b5c5eca1b736e9eb3b89bec6afe9e41f28d893f64b7a2b253',
    'dist/ui/index.js': 'c16b2166cc0d5e6faca27f95074641435ddecf5b1a70599e1ccf24e4dff114d6',
}
RECEIPT = Path('/var/lib/devstack/paperclip-setup.json')
SOCKET = Path('/run/devstack-paperclip-native.sock')
CONFIRM = 'REGISTER-NATIVE-ON-EMPTY-INSTANCE'
INSTALL = {'packageName': str(PACKAGE), 'isLocalPath': True}
pp = None  # Loaded from protected Core only in the installed entrypoint.


def files():
    import paperclip_native_owner as owner
    settings = owner.enrolled_settings()
    require('second_runner_user' in settings and settings['core_user'] == 'paperclip-sdk-check'
            and settings['core_unit'] == 'paperclip-sdk-check-core.service', 'Dual Native owners not configured')
    build = pp.private(installation.TOOLS / 'PAPERCLIP-BUILD.json')
    manifest = Path(installation.CORE) / 'SERVER-BUNDLE-SHA256SUMS'
    installation.protected(manifest)
    with manifest.open('rb') as stream:
        bundle = hashlib.file_digest(stream, 'sha256').hexdigest()
    require(build['upstream'] == installation.COMMIT and build['sdk'] == installation.CORE
            and build['node'] == installation.NODE and build['manifests'][manifest.name] == bundle
            and build['worker_sha256'] == PINS['dist/worker.js']
            and settings['digest'] == 'sha256:' + build['runner_sha256'], 'Runtime receipt mismatch')
    for item, digest in {**PINS, 'paperclip-runnerd': settings['digest'].removeprefix('sha256:')}.items():
        path = PACKAGE / item
        installation.protected(path)
        with path.open('rb') as stream:
            require(hashlib.file_digest(stream, 'sha256').hexdigest() == digest, 'Native artifact mismatch')
    pp.protected_parents(SOCKET)
    s = SOCKET.lstat()
    require(stat.S_ISSOCK(s.st_mode) and s.st_uid == 0 and not s.st_mode & 7, 'Native socket unavailable')
    return pp.digest([settings, build]), bundle


def channels():
    deadline = time.monotonic() + 40
    while pp.admin.idle_channel_observed() != 2:
        require(time.monotonic() < deadline, 'Both authenticated native channel heartbeats not confirmed')
        time.sleep(1)


def empty_policy(eid, pin):
    return {'native_environment_id': pp.pc.uuid(eid), 'company_id': None,
            'api_port': installation.PORT, 'api_cert_sha256': pin, 'late_write_issue_ids': [],
            'projects': {}, 'project_revisions': {}, 'project_companies': {}}


def snapshot(pin):
    pp.protected_parents(pp.pc.CONFIG)
    if not os.path.lexists(pp.pc.CONFIG):
        return None, None
    policy = pp.pc.load_policy()
    raw = pp.pc.protected_bytes(pp.pc.CONFIG, 4096)
    require('native_environment_id' in policy and policy == pp.pc.load_policy()
            and pp.pc.json_object(raw) == empty_policy(policy['native_environment_id'], pin),
            'Existing policy is not the empty Native policy for this deployment')
    return policy, hashlib.sha256(raw).hexdigest()


def no_grants():
    path = pp.caps.state_directory()
    pp.protected_parents(path.parent)
    if not os.path.lexists(path.parent):
        return
    pp.protected_parents(path)
    if os.path.lexists(path):
        pp.sessions.private_directory(path)
        for record in path.iterdir():
            require(re.fullmatch(r'[0-9a-f]{32}\.json', record.name), 'Outstanding authorization evidence')
            current, intent = pp.caps.records(record.stem)
            require(current['profile'] == 'none' and intent is None, 'Existing project authorization')


class Setup:
    def __init__(self, mode):
        self.mode = mode
        self.files = files()
        self.machine = installation.FirstOwner(*installation.tls())
        self.board = pp.Board()
        self.get = self.board.request
        require(self.board.route.commit == installation.COMMIT and self.board.route.backend_port == 17310
                and self.board.route.server_bundle == self.files[1],
                'Unexpected Paperclip route')
        installation.healthy(self.get('health'), public=True)
        self.auth = self.board.authorize()
        self.user = self.auth['owner']
        installation.healthy(self.get('health'))
        self.fence = pp.admission.read()
        self.policy, self.old = snapshot(self.machine.pin)
        self.state = {'owner': pp.digest([self.user, self.board.route.witness, self.machine.pin, self.files]),
                      'old': self.old, 'target': None, 'plugin': None, 'company': None, 'environment': None,
                      'deleting': False, 'complete': False}
        try:
            saved = pp.private(RECEIPT)
        except FileNotFoundError:
            pass
        else:
            require(set(saved) == set(self.state) and saved['owner'] == self.state['owner']
                    and self.old in ([saved['target']] if saved['complete'] else [saved['old'], saved['target']])
                    and (self.old is not None or saved['old'] is None), 'Unexpected receipt or policy change')
            self.state = saved

    def save(self):
        require(self.mode == 'prepare', 'Read-only mode')
        pp.protected_parents(RECEIPT)
        pp.sessions.replace_private(RECEIPT, pp.sessions.encoded(self.state))

    def local(self):
        installation.idle(pp, self.fence)
        no_grants()
        require(self.auth == pp.private(pp.BOARD)
                and pp.private(pp.admin.RECOVERY_ENROLLMENT) == {'owner_user_id': self.user}
                and not os.path.lexists(pp.PENDING) and installation.tls()[1] == self.machine.pin
                and snapshot(self.machine.pin) == (self.policy, self.old), 'Changed policy or enrollment')

    def check_scope(self):
        self.local()
        me = self.get('cli-auth/me')
        created = self.state['company']
        ids = [created['id']] if created else []
        require(me['userId'] == self.user and me['isInstanceAdmin'] is True and me['source'] == 'board_key'
                and me['companyIds'] == ids, 'Owner or organization membership changed')
        installation.sole_owner(self.get, self.user, ids)
        self.local()

    def write(self, method, path, body=None):
        # Board.request does not expose PATCH/DELETE. Keep the same loopback
        # TLS peer, route witness, unique JSON keys and bounded responses.
        # Installation and worker activation can exceed its 3 s timeout.
        require(self.mode == 'prepare' and not self.state['complete'], 'Not in setup mode')
        self.check_scope()
        company = self.state['company']
        root = 'companies/' + pp.pc.uuid(company['id']) if company else None
        valid = ([('POST', root + '/environments', ENV), ('DELETE', root, None)] if root else
                 [('POST', 'plugins/install', INSTALL)])
        if not root and method == 'POST' and path == 'companies' and isinstance(body, dict):
            require(set(body) == {'name'} and re.fullmatch(r'DevStack Native setup [0-9a-f]{24}', body['name']))
            valid.append(('POST', 'companies', body))
        if method == 'DELETE':
            require(self.state['deleting'] is True and self.state['environment'] == self.default()
                    and self.state['environment'] and self.state['plugin'] == self.plugin())
            self.native(self.state['environment'])
            require(self.empty_company() == root)
        if root and self.state['environment']:
            valid.append(('PATCH', 'instance/settings', {'defaultEnvironmentId': self.state['environment']}))
        require((method, path, body) in valid, 'Mutation outside setup scope')
        self.local()
        return self.send(method, path, body)

    def send(self, method, path, body):
        host, port = pp.panels.PAPERCLIP_NAME, pp.panels.HTTPS_PORT
        headers = {'Origin': 'https://paperclip.local', 'Accept': 'application/json',
                   'Authorization': 'Bearer ' + self.board.token}
        if body is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body).encode()
        deadline = time.monotonic() + 45
        with closing(http.client.HTTPSConnection(host, port, context=self.board.context, timeout=45)) as conn:
            with socket.create_connection(('127.0.0.1', port), timeout=3) as sock:
                sock.settimeout(pp.pc.admission_time_left(deadline))
                conn.sock = self.board.context.wrap_socket(sock, server_hostname=host)
            conn.sock.deadline = deadline
            conn.request(method, '/api/' + path, body, headers)
            with conn.getresponse() as res:
                require(res.headers.get_all('X-DevStack-Paperclip-Route') == [self.board.route.witness],
                        'Unexpected route witness')
                require(res.status in (200, 201) and res.headers.get_content_type() == 'application/json',
                        'Paperclip mutation rejected (HTTP %d)' % res.status)
                raw = res.read(pp.pc.MAX_API_BODY + 1)
                require(len(raw) <= pp.pc.MAX_API_BODY, 'Response too large')
                return json.loads(raw, object_pairs_hook=pp.unique)

    def plugin(self):
        rows = [r for r in self.get('plugins') if r['pluginKey'] == KEY or r['packageName'] == NAME
                or r.get('packagePath') == str(PACKAGE)]
        if not rows:
            return None
        require(len(rows) == 1, 'Multiple Native registrations')
        row = rows[0]
        pid = pp.pc.uuid(row['id'])
        manifest = row['manifestJson']
        require(row['packagePath'] == str(PACKAGE) and row['packageName'] == NAME
                and row['pluginKey'] == manifest['id'] == KEY and row['version'] == manifest['version'] == VERSION
                and row['status'] == 'ready' and not row.get('lastError')
                and manifest['entrypoints'] == {'worker': './dist/worker.js', 'ui': './dist/ui'}
                and set(manifest['capabilities']) == {'environment.drivers.register', 'ui.action.register'}
                and manifest['environmentDrivers'] == [{'driverKey': DRIVER['driverKey'], 'kind': 'environment_driver',
                    'displayName': ENV['name'], 'supportsTasks': True, 'freshWorkspaceVersion': 1, 'taskStartAuthorizationVersion': 1,
                    'taskReadinessVersion': 1, 'configSchema': {'type': 'object', 'properties': {},
                                                           'additionalProperties': False}}],
                'Unexpected plugin source, manifest or state')
        health = self.get('plugins/' + pid + '/health')
        require(health['pluginId'] == pid and health['healthy'] is True and health['status'] == 'ready'
                and all(check['passed'] is True for check in health['checks']), 'Plugin health check failed')
        return pid

    def empty_company(self):
        self.check_scope()
        row = self.state['company']
        require(set(row) == {'id', 'name', 'createdAt', 'updatedAt'}
                and re.fullmatch(r'DevStack Native setup [0-9a-f]{24}', row['name']))
        company = pp.pc.uuid(row['id'])
        root = 'companies/' + company
        current = self.get(root)
        require(all(current[k] == v for k, v in row.items()) and current['issueCounter'] == 0
                and current['status'] == 'active' and current['defaultResponsibleUserId'] == self.user
                and (self.policy is None or not pp.pc.company_enrolled(self.policy, company)), 'Temporary organization changed')
        members = self.get(root + '/members')['members']
        require(len(members) == 1 and members[0]['companyId'] == company
                and members[0]['principalType'] == 'user' and members[0]['principalId'] == self.user
                and members[0]['membershipRole'] == 'owner' and members[0]['status'] == 'active',
                'Unexpected membership in temporary organization')
        for tail in ('projects?includeArchived=true', 'issues?limit=1&view=index&inboxArchive=include',
                     'agents', 'execution-workspaces?summary=true', 'routines', 'goals', 'decisions',
                     'approvals', 'ai-connection-pools', 'live-runs'):
            require(self.get(root + '/' + tail) == [], 'Temporary organization has content')
        ai, tools = self.get(root + '/ai-connections'), self.get(root + '/tools/connections')
        require(not ai['connections'] and not ai['pools'] and not tools['connections']
                and not tools['hiddenCount'], 'Temporary organization has connections')
        return root

    def default(self):
        return self.get('instance/settings')['defaultEnvironmentId']

    def native(self, eid):
        path = 'environments/' + pp.pc.uuid(eid)
        row = self.get(path)
        require(row['id'] == eid and all(row[k] == v for k, v in ENV.items())
                and row['pluginDriver'] == DRIVER and not row.get('metadata') and self.get(path + '/leases') == [],
                'Unexpected Native environment, configuration or leases')


    def confirmed(self):
        self.check_scope()
        require(self.state['company'] is None, 'Temporary organization still present')
        pid, eid = self.plugin(), self.default()
        require(pid and eid and self.state['plugin'] in (None, pid) and self.state['environment'] in (None, eid),
                'Missing plugin or changed instance default')
        self.native(eid)
        require(files() == self.files, 'Native installation changed')
        require(self.machine.verify(self.auth) == self.get('cli-auth/me')['keyId'],
                'Machine and browser routes differ')
        channels()
        self.check_scope()
        return pid, eid

    def verify(self):
        _, eid = self.confirmed()
        require(self.policy and self.policy['native_environment_id'] == eid, 'Policy not aligned')
        view = pp.catalogue({})
        require(view['state'] == 'ready' and view['companies'] == [], 'DevStack catalogue mismatch')
        self.check_scope()
        return {'organizations': 0, 'owner': True, 'plugin_ready': True, 'native_default': True,
                'leases': 0, 'channels': 2, 'policy_aligned': True}

    def inspect(self):
        # Inspect is allowed after the installer has opened the gate.
        me = self.get('cli-auth/me')
        require(me['userId'] == self.user and me['isInstanceAdmin'] is True and me['source'] == 'board_key',
                'Unexpected Board enrollment')
        return {'protected_package': True, 'owner': True, 'gate': self.fence['mode'],
                'organizations': len(self.get('companies')), 'plugin_ready': bool(self.plugin()),
                'channels': pp.admin.idle_channel_observed(), 'settled': pp.admin.owner_settled()}

    def publish(self):
        pid, eid = self.confirmed()
        data = pp.sessions.encoded(empty_policy(eid, self.machine.pin))
        aligned = self.policy and self.policy['native_environment_id'] == eid
        target = self.old if aligned else hashlib.sha256(data).hexdigest()
        require(self.state['target'] in (None, target), 'Policy target changed')
        self.state.update(plugin=pid, environment=eid, target=target)
        self.save()
        # API operations never hold the registry lock. Bind exactly this policy
        # snapshot and validate the on-disk readback before releasing the lock.
        with pp.admission.operation_lock(time.monotonic() + 3):
            self.local()
            require(pp.admin.idle_channel_observed() == 2, 'Native channel changed')
            if not aligned:
                pp.sessions.replace_private(pp.pc.CONFIG, data)
                self.policy, self.old = snapshot(self.machine.pin)
            require(self.old == target and self.policy['native_environment_id'] == eid,
                    'Policy publication not confirmed')
        result = self.verify()
        self.state['complete'] = True
        self.save()
        return result

    def configure(self):
        root = self.empty_company()
        listed = self.get(root + '/environments')
        eid = self.state['environment']
        local = [r['id'] for r in listed if r['driver'] == 'local']
        require(len(local) <= 1 and all(r['driver'] == 'local' or r['id'] == eid for r in listed)
                and self.default() in [None, eid, *local], 'Unexpected environment or default')
        if not eid:
            created = self.write('POST', root + '/environments', ENV)
            eid = self.state['environment'] = pp.pc.uuid(created['id'])
            self.save()
        self.native(eid)
        require(self.plugin() == self.state['plugin'], 'Plugin changed')
        if self.default() != eid:
            require(self.default() in [None, *local], 'Default changed')
            reply = self.write('PATCH', 'instance/settings', {'defaultEnvironmentId': eid})
            require(reply['defaultEnvironmentId'] == eid, 'Default change unconfirmed')
        require(self.default() == eid, 'Default readback failed')
        channels()
        self.state['deleting'] = True
        self.save()
        require(self.write('DELETE', root) == {'ok': True}, 'Organization deletion unconfirmed')
        self.state.update(company=None, deleting=False)
        self.save()

    def prepare(self):
        self.local()
        if self.state['complete']:
            return self.verify()
        if self.state['deleting'] and self.get('companies') == []:
            # Lost DELETE response. Require the exact new default and owner
            # before forgetting the receipt, never delete another company.
            self.state.update(company=None, deleting=False)
            self.confirmed()
            self.save()
        self.check_scope()
        pid = self.plugin()
        if self.state['company']:
            self.machine.verify(self.auth, (self.state['company']['id'],))
        else:
            self.machine.verify(self.auth)
            default = self.default()
            if default and self.get('environments/' + pp.pc.uuid(default))['driver'] != 'local':
                return self.publish()
            require(not self.state['environment'] and not self.state['target'], 'Default lost after setup')
        if not pid:
            require(not self.state['plugin'] and not self.state['company'], 'Registered plugin disappeared')
            reply = self.write('POST', 'plugins/install', INSTALL)
            pid = pp.pc.uuid(reply['id'])
            require(self.plugin() == pid, 'Plugin registration not confirmed')
        require(self.state['plugin'] in (None, pid), 'Plugin ID changed')
        self.state['plugin'] = pid
        self.save()
        channels()
        if self.state['company'] is None:
            name = 'DevStack Native setup ' + secrets.token_hex(12)
            row = self.write('POST', 'companies', {'name': name})
            require(pp.pc.uuid(row['id']) and row['name'] == name, 'Missing creation receipt')
            self.state['company'] = {k: row[k] for k in ('id', 'name', 'createdAt', 'updatedAt')}
            self.save()
        self.configure()
        return self.publish()


def main():
    global pp
    pp = installation.installed()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', default='inspect', choices=('inspect', 'prepare', 'verify'))
    parser.add_argument('--confirm')
    args = parser.parse_args()
    require(args.confirm == (CONFIRM if args.mode == 'prepare' else None), 'Invalid confirmation')
    if args.mode == 'prepare':
        with installation.exclusive(pp):
            return Setup(args.mode).prepare()
    setup = Setup(args.mode)
    if args.mode == 'verify':
        return setup.verify()
    return setup.inspect()


if __name__ == '__main__':
    try:
        print(json.dumps(main()))
    except Stop as exc:
        sys.exit('STOP: ' + str(exc))
    except Exception:
        sys.exit('STOP: provisioning unconfirmed. Keep admission closed.')
