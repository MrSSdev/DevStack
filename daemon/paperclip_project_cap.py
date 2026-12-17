"""Protected Paperclip ceilings. Callers hold the controller registry lock."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from itertools import combinations
import os
from pathlib import Path
import secrets
import subprocess
from types import SimpleNamespace

import project_executor_sessions as sessions
from project_pilot import registered


PROFILES = {'none': 0, 'read-only': 1, 'developer': 2}
SERVICES = ('browser', 'private_mail')
NATIVE_ORDER = ('dependencies', *SERVICES, 'mariadb')
NATIVE_SELECTIONS = tuple(list(items) for count in range(len(NATIVE_ORDER) + 1)
                          for items in combinations(NATIVE_ORDER, count))
SERVICE_SELECTIONS = NATIVE_SELECTIONS
INITIAL_REVISION = '0' * 32
INITIAL = {'profile': 'none', 'revision': INITIAL_REVISION, 'binding': None, 'services': []}


class StaleRevision(ValueError):
    pass


def browser_runtime_available(policy):
    if not policy or not (policy.get('browser_issue_ids') or native_workspace_policy(policy)):
        return False
    from project_browser import available
    from project_workspace import tools_release

    try:
        with tools_release() as (release, _):
            return available(release)
    except sessions.ERRORS:
        return False


def fixed_browser_checkout(spec, account):
    from ai_project_tools import FIXTURE_HOMEPAGE
    from paperclip_pc01 import CHECKOUTS
    from project_access import PATH_FLAGS, descriptor_path
    from project_isolation_preflight import directory_chain
    from project_mounts import mount_id
    from project_registered_executor import check_source_node, checkout_descriptor

    if spec['slug'] not in CHECKOUTS:
        return False
    owner = (account.pw_uid, account.pw_gid)
    path = Path(account.pw_dir) / 'projects' / spec['slug']
    expected = FIXTURE_HOMEPAGE.encode('utf-8')
    try:
        with checkout_descriptor(SimpleNamespace(path=path, developer=owner)) as checkout:
            mount = mount_id(checkout)
            with directory_chain(checkout, ('public',), mount) as public:
                fd = os.open('paperclip-browser.html', PATH_FLAGS, dir_fd=public)
                try:
                    info = check_source_node(fd, owner, mount, directory=False, marker=False)
                    if info.st_size != len(expected):
                        return False
                    with open(descriptor_path(fd), 'rb') as stream:
                        return stream.read(len(expected) + 1) == expected
                finally:
                    os.close(fd)
    except sessions.ERRORS:
        return False


@contextmanager
def browser_enrollment(project, binding):
    from paperclip_pc01 import load_policy
    from project_browser import available
    from project_workspace import tools_release

    policy = load_policy()
    if binding is None or not policy.get('browser_issue_ids') or project_binding(project, policy) != binding:
        raise ValueError('Fixed Paperclip browser workload is unavailable')
    spec, _, account = registered(None, project_id=project)
    with tools_release() as (release, _):
        if not available(release) or not fixed_browser_checkout(spec, account) or load_policy() != policy:
            raise ValueError('Fixed Paperclip browser enrollment is unavailable')
        # Keep Tools publication pinned through the cap commit. The workload
        # independently checks the fixed fixture at execution.
        yield


def mail_enrolled(policy, spec):
    from paperclip_pc01 import CHECKOUTS
    from project_workspace import private_mail_files

    return (bool(policy and policy.get('mail_issue_ids')) and spec['isolated']
            and spec['slug'] in CHECKOUTS and spec['settings']['local_mail'] is True
            and bool(private_mail_files()))


def native_workspace_policy(policy):
    # Fixed PC-01 permissions must never be upgraded to a general browser or inbox.
    return (policy.get('late_write_issue_ids') == [] and 'codex_subscription' not in policy
            and not any(policy.get(field) for field in ('browser_issue_ids', 'mail_issue_ids',
                                                        'codex_issue_id', 'complete_read_only_issue_id')))


def native_services(cap):
    from paperclip_pc01 import load_policy

    selection = cap.get('services', [])
    if set(selection).intersection(SERVICES) and not native_workspace_policy(load_policy()):
        return []
    return list(selection) if selection in NATIVE_SELECTIONS else []


def require_companions(release, services):
    from project_browser import available
    from project_workspace import private_mail_files

    if 'browser' in services and not available(release):
        raise ValueError('Project browser is unavailable')
    if 'private_mail' in services and not private_mail_files():
        raise ValueError('Private Mailpit is unavailable')


@contextmanager
def _tool_publication():
    from extension_manifest import REGISTRY, discover_one
    from project_workspace import tools_release

    with tools_release() as (release, lock):
        if release is None or lock is None:
            raise ValueError('Developer requires installed DevStack Tools')
        # Verify the same protected publication the workspace helper holds.
        base, marker = REGISTRY['devstack-tools']
        info = discover_one('devstack-tools', base, marker)
        if (info['state'] != 'active' or base / info['publication'] != release
                or not all(item['installed'] for item in info['tools'])):
            raise ValueError('DevStack Tools publication is unavailable')
        yield release, lock, info


@contextmanager
def dependency_tools():
    with _tool_publication() as (release, lock, _):
        yield release, lock


def _instruction_release(release, info):
    return (release, info['version'], info['build'],
            tuple((item['id'], sha256(item['text'].encode()).digest()) for item in info['instructions']))


def native_tool_skills(binding):
    # Only managed session sections apply. Keep publication identity local
    # to the owner, never pass host paths or manifest text to the provider.
    services = binding['services']
    if not set(services).intersection(SERVICES):
        return [], None
    from extension_instructions import desired_instructions

    with _tool_publication() as (release, _, info):
        require_companions(release, services)
        facts = ['web'] if binding['routing'][0] else []
        if 'private_mail' in services:
            # This session has its own Mailpit, independent of host mail.
            facts.extend(('local_mail', 'mailpit_installed'))
        selected = desired_instructions(info, facts)
        skills = [skill for service, skill in (('browser', 'devstack-playwright'), ('private_mail', 'devstack-mail'))
                  if service in services and skill in selected]
        return skills, _instruction_release(release, info)


@contextmanager
def prepared_tools(expected):
    if expected is None:
        yield
        return
    # Share the existing publication flock with the mount helper. An update
    # between prepare and start must not silently change the instructions.
    with _tool_publication() as (release, _, info):
        if _instruction_release(release, info) != expected:
            raise ValueError('Prepared DevStack Tools publication changed')
        yield


@contextmanager
def require_dependencies(project, binding, services):
    from paperclip_pc01 import load_policy

    policy = load_policy()
    if (not binding or 'codex_subscription' in policy or project_binding(project, policy) != binding
            or set(services).intersection(SERVICES) and not native_workspace_policy(policy)):
        raise ValueError('Developer services require native project enrollment')
    with dependency_tools() as (release, lock):
        require_companions(release, services)
        yield release, lock


def require_database(project, binding):
    from paperclip_pc01 import load_policy

    policy = load_policy()
    spec, _, _ = registered(None, project_id=project)
    if (binding is None or 'codex_subscription' in policy or project_binding(project, policy) != binding
            or spec.get('isolated_database') is not True):
        raise ValueError('MariaDB requires a mapped isolated Laravel project')
    core = sessions.installed_core()
    core._registered_isolated_database(spec['slug'], project_id=project)
    with core._isolated_mariadb_pin() as (_, witness):
        core._require_project_fpm_database(spec['slug'], project, witness)


def require_service_increases(readiness, project, before, binding, services):
    added = set(services) - set(before['services'] if before['binding'] == binding else ())
    if 'mariadb' in added:
        require_database(project, binding)
    if not added:
        return
    from paperclip_pc01 import load_policy
    if native_workspace_policy(load_policy()):
        if added - {'mariadb'}:
            readiness.enter_context(require_dependencies(project, binding, services))
        return
    if set(services).intersection(SERVICES) and set(services).difference(SERVICES):
        raise ValueError('Fixed Paperclip services cannot be mixed with native services')
    if 'dependencies' in added:
        readiness.enter_context(require_dependencies(project, binding, services))
    if 'browser' in added:
        readiness.enter_context(browser_enrollment(project, binding))
    if 'private_mail' in added:
        policy = load_policy()
        spec, _, _ = registered(None, project_id=project)
        if (binding is None or project_binding(project, policy) != binding or not mail_enrolled(policy, spec)
                or load_policy() != policy):
            raise ValueError('Fixed Paperclip inbox enrollment is unavailable')


def state_directory():
    return sessions.SESSION_STATE / 'paperclip-project-caps'


def state_path(project, suffix):
    return state_directory() / (sessions.identifier(project) + suffix)


def read_record(path):
    from paperclip_pc01 import json_object

    try:
        sessions.private_directory(path.parent)
        fd = sessions.private_file(path, 1024)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'rb') as stream:
        return json_object(stream.read(1025))


def checkout_stamp(registration, binding=None):
    """Stable identity across boots, including inode reuse. Never hash project contents."""
    from project_access import fingerprint
    from project_registered_executor import checkout_descriptor

    with checkout_descriptor(registration) as fd:
        source = list(fingerprint(os.fstat(fd))[:5])
        if binding is not None and (binding['source'] != [source]
                or binding['path'] != str(registration.path)
                or binding['developer'] != list(registration.developer)
                or binding['pilot'] != list(registration.pilot)
                or binding['routing'] != list(registration.routing)
                or binding.get('database_owner') != registration.database_owner):
            raise ValueError('Paperclip checkout changed during enrollment')
        # st_dev can be reassigned at WSL startup. Use the filesystem identity
        # and birth time through the pinned descriptor, not mtime or child count.
        fs = os.fstatvfs(fd).f_fsid
        born = subprocess.run(['/usr/bin/stat', '-L', '-c', '%w', f'/proc/self/fd/{fd}'],
                              pass_fds=(fd,), env={'LC_ALL': 'C', 'TZ': 'UTC'}, check=True,
                              capture_output=True, text=True, timeout=3).stdout.strip()
        if not fs or not born or born == '-':
            raise ValueError('Stable Paperclip checkout identity unavailable')
        return sha256(sessions.encoded([fs, born, source[1:], str(registration.path),
                                       registration.developer, registration.pilot, registration.routing,
                                       registration.database_owner])).hexdigest()


def restart_record(project):
    from paperclip_pc01 import SCOPE, uuid

    record = read_record(state_path(project, '.restart'))
    if record is None:
        return None
    fields = {'phase', 'session', 'checkout', 'digest'}
    if record.get('phase') == 'settling':
        uuid(record.get('run_id'))
        fields.add('run_id')
    if (set(record) != fields
            or record['phase'] not in ('active', 'settling', 'settled')
            or not all(isinstance(record[k], str) and SCOPE.fullmatch(record[k])
                       for k in ('checkout', 'digest'))):
        raise ValueError('Invalid Paperclip activation receipt')
    sessions.identifier(record['session'])
    return record


def activation_receipt(phase, entry, cap, checkout):
    # The receipt is only a comparison against the protected cap and journal.
    # It cannot substitute for either one or be presented as a boot permit.
    return {'phase': phase, 'session': entry['request']['session_id'], 'checkout': checkout,
            'digest': sha256(sessions.encoded([phase, entry, cap, checkout])).hexdigest()}


def checkpoint_cap(project, binding):
    """Compare protected decisions during Stop, even before policy is mounted."""
    from paperclip_pc01 import load_policy

    current, intent = records(project)
    try:
        policy = load_policy()
    except sessions.ERRORS:
        # This snapshot cannot authorize a launch. Discovery and issuance both
        # require a fresh live mapping, including the saved pair revision.
        return snapshot(project, current, intent, binding)
    return snapshot(project, current, intent, project_binding(project, policy))


def settling_receipt(terminal, cap, checkout, run_id):
    return {'phase': 'settling', 'session': terminal['request']['session_id'], 'checkout': checkout,
            'run_id': run_id, 'digest': sha256(sessions.encoded(['settling', terminal, cap, checkout, run_id])).hexdigest()}


def confirm_restart(project, receipt):
    """Resolve an interrupted run after the normal drain and settlement under registry_lock."""
    from paperclip_pc01 import read_settlement

    sid, run_id = receipt['session'], receipt['run_id']
    journal = sessions.Journal(sessions.SESSION_STATE, recover=False)
    old = journal.record_for(sid)
    if (not old or old['state'] != 'failed' or old['reason'] != 'controller-restarted'
            or old['request']['project_id'] != project
            or sessions.paperclip_run(sessions.DurableSession(journal.base, sid, old)) is not None):
        return None
    cap = read(project)
    if (cap['draining'] or receipt != settling_receipt(old, cap, receipt['checkout'], run_id)
            or read_settlement(run_id, sid) != {**sessions.result(old), 'run_id': run_id,
                                               'settlement': 'confirmed', 'outcome': 'stopped'}):
        return None
    settled = activation_receipt('settled', old, cap, receipt['checkout'])
    with sessions.permit_lock(blocking=False):
        if restart_record(project) != receipt:
            return None
        save_activation(project, settled)
    return settled


def save_activation(project, receipt):
    sessions.private_directory(state_directory())
    sessions.replace_private(state_path(project, '.restart'), sessions.encoded(receipt))


def forget_activation(project, *, session=None):
    try:
        sessions.private_directory(state_directory())
        if session is not None:
            receipt = restart_record(project)
            if not receipt or receipt['session'] != session:
                return
        state_path(project, '.restart').unlink()
    except FileNotFoundError:
        return
    sessions.sync_directory(state_directory())


def verify_restart(project, receipt, cap, journal):
    """Recheck the exact completed generation under the normal activation lock."""
    from paperclip_admin import owner_settled
    from paperclip_pc01 import AGENT

    if not receipt or receipt != restart_record(project) or receipt['phase'] != 'settled' or cap['draining']:
        raise StaleRevision('Paperclip restart evidence changed')
    old = journal.record_for(receipt['session'])
    # Only a checkpointed idle listener timeout can produce a settled
    # readiness-lost receipt. The digest includes the exact terminal reason.
    if (not old or old['state'] != 'failed' or old['reason'] not in ('controller-restarted', 'readiness-lost')
            or old['request']['agent_id'] != AGENT or old['request']['project_id'] != project
            or old['request']['profile'] != cap['profile'] or old.get('paperclip_binding') != cap['binding']
            or receipt != activation_receipt('settled', old, cap, receipt['checkout'])):
        raise StaleRevision('Paperclip restart does not match the saved decision')
    sessions.require_tracked_resources(journal, project_id=project)
    if (not owner_settled() or any(
            row['request']['project_id'] == project and (row['state'] not in sessions.TERMINAL
                or sessions.paperclip_run(sessions.DurableSession(journal.base, sid, row)) is not None)
            for sid, row in journal.records.items())):
        raise ValueError('Paperclip restart requires confirmed session cleanup')
    for path in sessions.boot_receipts():
        permit = sessions.read_permit(path)
        if permit and permit['request']['project_id'] == project:
            raise ValueError('Paperclip restart found outstanding permission evidence')


def valid_cap(cap):
    from paperclip_pc01 import SCOPE

    if (not isinstance(cap, dict) or set(cap) - {'services'} != {'profile', 'revision', 'binding'}
            or not isinstance(cap['profile'], str) or cap['profile'] not in PROFILES):
        raise ValueError('Invalid protected Paperclip project cap')
    binding = cap['binding']
    if not (binding is None and cap['profile'] == 'none' or isinstance(binding, str) and SCOPE.fullmatch(binding)):
        raise ValueError('Invalid Paperclip project binding')
    sessions.identifier(cap['revision'])
    cap = {**cap, 'services': validated_services(cap['profile'], cap.get('services', []))}
    if cap['revision'] == INITIAL_REVISION and cap != INITIAL:
        raise ValueError('Invalid initial Paperclip project cap')
    return cap


def validated_services(profile, services):
    if services not in SERVICE_SELECTIONS or (
            services and profile != 'developer'):
        raise ValueError('Paperclip services require a Developer cap and an approved selection')
    return services


def needs_service_selection(intent, binding):
    if intent is None:
        return False
    before, after = intent['before'], intent['after']
    return (before['binding'] == after['binding'] == binding and before['profile'] == after['profile']
            and before.get('services', []) != after.get('services', []))


def records(project):
    current = read_record(state_path(project, '.json'))
    current = INITIAL.copy() if current is None else valid_cap(current)
    intent = read_record(state_path(project, '.pending'))
    if intent is not None:
        if not isinstance(intent, dict) or set(intent) != {'before', 'after', 'expected_revision'}:
            raise ValueError('Invalid pending Paperclip project cap')
        sessions.identifier(intent['expected_revision'])
        before, after = valid_cap(intent['before']), valid_cap(intent['after'])
        if current not in (before, after) or after['revision'] in (before['revision'], INITIAL_REVISION):
            raise ValueError('Paperclip project cap requires administrator recovery')
        intent = {**intent, 'before': before, 'after': after}
    return current, intent


def project_binding(project, policy):
    if project is None:
        # Only an enrolled native organization can use the empty Chat sandbox.
        # No project UUID, tool selection or project permit participates.
        if ('native_environment_id' not in policy or not native_workspace_policy(policy)
                or (policy['company_id'] is None and not policy.get('native_companies')
                    and not policy.get('project_companies'))):
            return None
        return sha256(sessions.encoded(['paperclip-chat', policy['company_id'], policy['native_environment_id'],
                                        policy['api_cert_sha256'], policy['api_port'], policy['config_stamp']])).hexdigest()
    sessions.identifier(project)
    remote = [key for key, value in policy['projects'].items() if value == project]
    if len(remote) != 1:
        return None
    # A mapping edit preserves the revision of each unchanged pair.
    revision = policy['project_revisions'][remote[0]] if 'project_revisions' in policy else policy['config_stamp']
    from paperclip_pc01 import project_company
    identity = [policy['api_cert_sha256'], policy['api_port'], project_company(policy, remote[0])]
    if 'native_environment_id' in policy:
        identity.extend(['native_environment_id', policy['native_environment_id']])
    else:
        identity.append(policy['agent_id'])
    return sha256(sessions.encoded(['paperclip-pc01', remote[0], project, revision, *identity])).hexdigest()


def live_binding(project, *, require_policy=False):
    from paperclip_pc01 import load_policy

    try:
        policy = load_policy()
    except FileNotFoundError:
        if require_policy:
            raise
        return None
    return project_binding(project, policy)


def snapshot(project, current, intent, binding):
    if binding == current['binding']:
        profile, revision = current['profile'], current['revision']
    else:
        profile = 'none'
        revision = sha256(sessions.encoded([project, current['revision'], binding])).hexdigest()[:32]
    view = {'profile': profile, 'revision': revision, 'binding': binding, 'draining': intent is not None}
    if binding == current['binding'] and current['services']:
        view['services'] = current['services']
    return view


def read(project, *, require_policy=False):
    if project is None:
        binding = live_binding(None)
        if binding is None:
            raise ValueError('Native conversation enrollment unavailable')
        return {'profile': 'read-only', 'binding': binding, 'revision': binding[:32], 'draining': False}
    current, intent = records(project)
    binding = live_binding(project, require_policy=require_policy)
    return snapshot(project, current, intent, binding)


def service_allowed(cap, profile, service):
    required = service if isinstance(service, tuple) else (service,)
    return service is None or (profile == 'developer' and bool(required) and
                               all(item in cap.get('services', []) for item in required))


def allows(cap, profile, *, revision=None, binding, service=None):
    return (binding is not None and binding == cap['binding'] and not cap['draining']
            and profile in ('read-only', 'developer')
            and (revision is None or cap['revision'] == revision)
            and PROFILES[profile] <= PROFILES[cap['profile']]
            and service_allowed(cap, profile, service))


def allows_running(project, profile, binding, *, service=None, require_policy=False):
    if project is None:
        return service is None and allows(read(None), profile, binding=binding)
    current, intent = records(project)
    live = live_binding(project, require_policy=require_policy)
    if binding is None or binding != live or binding != current['binding']:
        return False
    maximum = PROFILES[current['profile']]
    if not service_allowed(current, profile, service):
        return False
    if intent is not None:
        if binding != intent['after']['binding'] or not service_allowed(intent['after'], profile, service):
            return False
        maximum = min(PROFILES[intent['before']['profile']], PROFILES[intent['after']['profile']])
    return PROFILES[profile] <= maximum


def require_project(project, binding, *, allow_previous):
    spec, _, _ = registered(None, project_id=project)
    if not spec['isolated']:
        raise ValueError('Paperclip project requires a registered isolated checkout')
    if binding is None and not allow_previous:
        raise ValueError('Project is outside the managed Paperclip mapping')


def prepare(project, intent):
    directory = state_directory()
    base = directory.parent
    if not os.path.lexists(base):
        from paperclip_maintenance import read as admission

        # First use under the controller registry lock. Publishing a cap
        # must not create the state root ahead of its authoritative journal.
        sessions.private_directory(base.parent)
        journal = sessions.Journal(base, recover=False)
        fence = admission()
        if fence['mode'] == 'draining' or fence['targets'] != []:
            raise sessions.SessionError('Paperclip admission evidence requires administrator recovery')
        sessions.require_tracked_resources(journal)
        journal.commit(journal.hot, journal.archive)
    else:
        from paperclip_admin import hot_records

        # No backfill or recovery in cap preparation. The hot reader checks
        # the file without publishing a prepared index or parking evidence.
        sessions.private_directory(base)
        try:
            os.close(sessions.private_file(base / 'journal.json', sessions.MAX_JOURNAL))
        except FileNotFoundError:
            raise sessions.SessionError('Executor journal requires administrator recovery') from None
        hot_records()
    directory.mkdir(mode=0o700, exist_ok=True)
    sessions.private_directory(directory)
    sessions.sync_directory(directory.parent)
    path = state_path(project, '.pending')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    # Keep even an invalid or partial fence on failure. It must never be
    # interpreted as an absent transaction or guessed at on a later retry.
    with os.fdopen(fd, 'wb') as stream:
        sessions.sync_directory(directory)
        stream.write(sessions.encoded(intent))
        stream.flush()
        os.fsync(stream.fileno())


def drain(project, profile, binding, *, removed_services=()):
    from paperclip_pc01 import MANAGED_GRANT_AGENTS

    def affected_grant(record):
        if record.get('paperclip_binding') != binding or PROFILES[record['request']['profile']] > PROFILES[profile]:
            return True
        services = (record.get('binding') or {}).get('services') or []
        return any(service in removed_services for service in services)

    journal = sessions.Journal()
    with sessions.permit_lock():
        affected = set()
        for entry in journal.records.values():
            req = entry['request']
            if (req['project_id'] == project and req['agent_id'] in MANAGED_GRANT_AGENTS
                    and req['profile'] in ('read-only', 'developer') and entry['state'] not in sessions.TERMINAL
                    and affected_grant(entry)):
                affected.add(req['agent_id'])
        for agent in sorted(MANAGED_GRANT_AGENTS):
            permit = sessions.read_permit(sessions.permit_path(project, agent))
            if permit is not None and affected_grant(permit):
                affected.add(agent)
        for agent in sorted(affected):
            sessions.revoke_agent(journal, project, agent)
            if sessions.read_permit(sessions.permit_path(project, agent)) is not None:
                raise sessions.SessionError('Paperclip project grant withdrawal is unconfirmed')
        sessions.require_tracked_resources(journal, project_id=project)


def set_cap(project, expected_revision, profile, *, services=None):
    sessions.identifier(expected_revision)
    if not isinstance(profile, str) or profile not in PROFILES:
        raise ValueError('Invalid Paperclip project cap profile')
    current, intent = records(project)
    binding = live_binding(project)
    view = snapshot(project, current, intent, binding)
    # A profile-only request may preserve existing explicit consent for the
    # same Developer binding. Legacy and replaced bindings start empty.
    if services is None:
        if profile != 'none' and needs_service_selection(intent, binding):
            raise StaleRevision('Paperclip project cap requires explicit service recovery')
        services = view.get('services', []) if profile == 'developer' else []
    services = validated_services(profile, services)
    # Revocation only consumes existing protected evidence. A failed runtime
    # preflight must not prevent withdrawing an issued permit.
    if profile != 'none' or current == INITIAL and intent is None:
        require_project(project, binding, allow_previous=False)
    with ExitStack() as readiness:
        return apply_cap(project, expected_revision, profile, services, current, intent, binding, view, readiness)


def apply_cap(project, expected_revision, profile, services, current, intent, binding, view, readiness):
    if intent is not None and (profile == intent['after']['profile'] and binding == intent['after']['binding']
                               and services == intent['after']['services']
                               and expected_revision in (intent['expected_revision'], view['revision'])):
        require_service_increases(readiness, project, intent['before'], binding, services)
        # A previous attempt may have returned after writing the whole intent
        # but before its file or directory fsync. Make it durable before drain.
        fd = sessions.private_file(state_path(project, '.pending'), 1024)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        sessions.sync_directory(state_directory())
    else:
        if expected_revision != view['revision']:
            raise StaleRevision('Paperclip project cap revision changed')
        if intent is not None and profile != 'none':
            raise StaleRevision('Paperclip project cap requires the pending change to finish')
        if intent is None and (current['profile'], current['binding'], current['services']) == (profile, binding, services):
            if profile == 'none':
                # The committed cap already fences release. Grants enrolled
                # since the last revoke still need confirmed withdrawal.
                drain(project, profile, binding)
                forget_activation(project)
                return confirmed(project, current, 'confirmed')
            return confirmed(project, current, 'not_required')
        require_service_increases(readiness, project, current, binding, services)
        after = {'profile': profile, 'revision': secrets.token_hex(16), 'binding': binding, 'services': services}
        replacement = {'before': current, 'after': after, 'expected_revision': expected_revision}
        if intent is None:
            prepare(project, replacement)
        else:
            sessions.replace_private(state_path(project, '.pending'), sessions.encoded(replacement),
                                     scratch='.' + project + '.intent-tmp')
        intent = replacement
    after = intent['after']
    before = intent['before']
    removed_services = set(before['services']) - set(after['services'])
    needs_drain = (PROFILES[profile] < PROFILES[before['profile']]
                   or before['binding'] is not None and before['binding'] != after['binding']
                   or profile == 'none' or removed_services)
    if removed_services:
        drain(project, profile, after['binding'], removed_services=removed_services)
    elif needs_drain:
        drain(project, profile, after['binding'])
    # The durable intent already fences dispatch. No previous activation
    # authorizes this revision, even if a later edit restores the old fields.
    forget_activation(project)
    directory = state_directory()
    sessions.replace_private(state_path(project, '.json'), sessions.encoded(after),
                             scratch='.' + project + '.cap-tmp')
    state_path(project, '.pending').unlink()
    try:
        sessions.sync_directory(directory)
    except OSError:
        # The cap was committed and synced before removing the fence. If
        # that removal is lost on restart the matching intent fences replay.
        pass
    return confirmed(project, after, 'confirmed' if needs_drain else 'not_required')


def confirmed(project, cap, drain_status):
    return {'state': 'confirmed', 'project_id': project, 'cap': {'profile': cap['profile'], 'revision': cap['revision']},
            'drain': drain_status}
