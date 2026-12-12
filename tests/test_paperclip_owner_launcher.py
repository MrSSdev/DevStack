"""Model-free lifecycle tests. No systemd/Core/DB invocation occurs."""
from contextlib import contextmanager, redirect_stdout
import io
import json
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'daemon'))
import paperclip_maintenance as maintenance

SOURCE = Path(__file__).resolve().parents[1] / 'integrations/paperclip/recover-owner'
spec = spec_from_loader('fixed_recovery', SourceFileLoader('fixed_recovery', str(SOURCE)))
launcher = module_from_spec(spec)
spec.loader.exec_module(launcher)
REAL_HEALTH_WAIT = launcher.require_healthy_before_reopen
REAL_HEALTH_PROBE = launcher.healthy
INITIAL = {'mode': 'open', 'revision': '0' * 32, 'targets': []}
DB_WITNESS = 'a' * 32
launcher.bind_units({key: f'fixture-{key}.service' for key in ('core', 'db', 'bridge', 'tls')})


class RestoreHealthDeadline(unittest.TestCase):
    def test_last_attempt_is_bounded_and_late_success_is_refused(self):
        deadline = launcher.RESTORE_HEALTH_SECONDS
        with (patch.object(launcher.time, 'monotonic', side_effect=[0, deadline - .5, deadline]),
              patch.object(launcher, 'healthy') as healthy):
            with self.assertRaises(launcher.Refused):
                launcher.require_healthy_before_reopen(2 * deadline)
        healthy.assert_called_once_with(seconds=.5)

    def test_failed_attempt_cannot_sleep_past_the_deadline(self):
        deadline = launcher.RESTORE_HEALTH_SECONDS
        with (patch.object(launcher.time, 'monotonic', side_effect=[0, deadline - 1, deadline - .125, deadline]),
              patch.object(launcher.time, 'sleep') as sleep,
              patch.object(launcher, 'healthy', side_effect=launcher.Refused) as healthy):
            with self.assertRaises(launcher.Refused):
                launcher.require_healthy_before_reopen(2 * deadline)
        healthy.assert_called_once_with(seconds=1)
        sleep.assert_called_once_with(.125)


class HealthProbe(unittest.TestCase):
    def test_exact_ready_json_over_verified_https(self):
        response = b'{\n "status": "ok"\n}\n\n200'
        with patch.object(launcher, 'run', return_value=response) as run:
            self.assertEqual(launcher.healthy(seconds=.75), {'status': 'ok'})
        argv, = run.call_args.args
        self.assertIn('--cacert', argv)
        self.assertIn('paperclip.local:443:127.0.0.1', argv)
        self.assertIn('4096', argv)
        self.assertNotIn('--insecure', argv)
        self.assertNotIn('--location', argv)
        self.assertEqual(run.call_args.kwargs, {'seconds': .75})

    def test_malformed_or_foreign_health_never_qualifies(self):
        for reply in (
            b'{"status":"starting"}\n200', b'{"status":"ok"}\n302', b'{"healthy":true}\n200',
            b'["ok"]\n200', b'<html>ok</html>\n200', b'\xff\n200', b'200',
            b'{"status":"ok"}' + b' ' * launcher.HEALTH_BODY_BYTES + b'\n200',
        ):
            with patch.object(launcher, 'run', return_value=reply), self.assertRaises(launcher.Refused):
                launcher.healthy()


class SystemdProperties(unittest.TestCase):
    APP = '/opt/fixture-core'
    FILES = ['/etc/fixture-core.env', '/etc/fixture-secret.env']
    CONFIG = {'service_user': 'fixture-core', 'tls_user': 'fixture-tls',
              'working_directory': APP, 'environment_files': FILES}
    ROWS = [path + ' (ignore_errors=no)' for path in FILES]

    def reply(self, unit, rows=None):
        needs_core = unit in (launcher.TLS, launcher.BRIDGE)
        values = {
            'Id': unit, 'LoadState': 'loaded', 'ActiveState': 'active', 'SubState': 'running',
            'MainPID': '1', 'ControlPID': '0', 'ControlGroup': '/system.slice/' + unit,
            'InvocationID': DB_WITNESS,
            'User': 'fixture-tls' if unit == launcher.TLS else 'fixture-core',
            'WorkingDirectory': self.APP if unit == launcher.CORE else '',
            'Requires': launcher.DB if unit == launcher.CORE else '', 'Wants': '',
            'BindsTo': launcher.CORE if needs_core else '', 'PartOf': '', 'PropagatesStopTo': '',
            'StopWhenUnneeded': 'no', 'KillMode': 'control-group', 'Triggers': '', 'TriggeredBy': '',
            'FragmentPath': '/etc/systemd/system/' + unit, 'DropInPaths': '',
        }
        if rows is None:
            rows = self.ROWS if unit == launcher.CORE else []
        return ('\n'.join([f'{k}={v}' for k, v in values.items()]
                          + [f'EnvironmentFiles={row}' for row in rows]) + '\n').encode()

    def capture(self, core_rows):
        def show(action, *args, **kwargs):
            self.assertEqual(action, 'show')
            unit = args[-1]
            return self.reply(unit, core_rows if unit == launcher.CORE else [])

        with (patch.object(launcher, 'systemctl', side_effect=show),
              patch.object(launcher, 'require_safe_file')):
            return launcher.capture(self.CONFIG)

    def test_systemd_259_split_rows_and_legacy_joined_are_equivalent(self):
        split = self.capture(self.ROWS)
        self.assertEqual(split, self.capture([' '.join(self.ROWS)]))
        for unit in (launcher.DB, launcher.BRIDGE, launcher.TLS):
            self.assertEqual(split[unit]['EnvironmentFiles'], '')

    def test_core_requires_the_entire_exact_ordered_environment_list(self):
        cases = ([], [''], self.ROWS[:1], self.ROWS[::-1], self.ROWS + self.ROWS[:1],
                 self.ROWS + ['/etc/extra.env (ignore_errors=yes)'],
                 [self.ROWS[0] + ' stray ' + self.ROWS[1]], self.ROWS + [''],
                 [''] + self.ROWS, ['', ''])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(launcher.Refused):
                self.capture(rows)

    def test_other_property_checks_remain_strict(self):
        original = self.reply(launcher.DB)
        for bad in (original + b'User=fixture-core\n', original.replace(b'TriggeredBy=\n', b''),
                    original + b'Unknown=\n', original.replace(b'Id=fixture-db', b'Id=other-db')):
            with (self.subTest(bad=bad), patch.object(launcher, 'systemctl', return_value=bad),
                  self.assertRaises(launcher.Refused)):
                launcher.properties(launcher.DB)
        with patch.object(launcher, 'systemctl', return_value=self.reply(launcher.DB, [''])):
            self.assertEqual(launcher.properties(launcher.DB)['EnvironmentFiles'], '')


class NativeJobCommand(unittest.TestCase):
    def test_strips_loader_overrides_before_running_node(self):
        config = {
            'service_user': 'fixture-core', 'working_directory': '/opt/fixture-core',
            'node': '/opt/fixture-node/bin/node', 'module': '/opt/fixture-core/server/dist/worker.js',
            'environment_files': ['/etc/fixture-core.env', '/etc/fixture-secret.env'],
            'pg_socket': '/run/fixture-db', 'pg_port': '17432', 'socket_id': '1:2',
        }
        loader = Path('/opt/fixture-core/node_modules/pinned/loader.mjs')
        payload = b'{"email":"fixture@example.invalid"}\n'
        with (patch.object(launcher, 'recovery_loader', return_value=loader),
              patch.object(launcher, 'run', return_value=launcher.READY) as run):
            self.assertEqual(launcher.native_job(config, payload, preflight=True), launcher.READY)
        args, = run.call_args.args
        cleared, = [arg.split('=', 2)[2].split() for arg in args
                    if arg.startswith('--property=UnsetEnvironment=')]
        self.assertEqual(set(cleared), {'NODE_OPTIONS', 'NODE_PATH', 'DEBUG', 'NODE_DEBUG', 'PGOPTIONS',
                                        'TSX_TSCONFIG_PATH', 'ESBUILD_BINARY_PATH'})
        self.assertEqual(args[-5:], [config['node'], '--import', str(loader), config['module'], '--check-idle'])
        self.assertEqual(run.call_args.kwargs['request'], payload)


class DiagnosticSink(unittest.TestCase):
    def test_fixed_fields_and_nonblocking_sink_failure(self):
        journal = Mock()
        with patch.object(launcher.socket, 'socket') as create:
            create.return_value.__enter__.return_value = journal
            launcher.report_failure('core_cgroup', 'not_started')
            create.assert_called_once_with(launcher.socket.AF_UNIX,
                                           launcher.socket.SOCK_DGRAM | launcher.socket.SOCK_NONBLOCK)
            journal.sendto.assert_called_once_with(
                b'SYSLOG_IDENTIFIER=devstack-paperclip-owner-recovery\n'
                b'MESSAGE=Paperclip owner recovery failed\n'
                b'DEVSTACK_RECOVERY_STAGE=core_cgroup\nDEVSTACK_RECOVERY_WRITE=not_started\n',
                '/run/systemd/journal/socket',
            )
            journal.sendto.side_effect = BlockingIOError
            launcher.report_failure('core_cgroup', 'not_started')


class Bridge:
    def __init__(self):
        self.admission_state = INITIAL.copy()
        self.pending = False
        self.actions = []
        self.ready = True
        self.stale_cgroup = None
        self.crash = False
        self.unhealthy = False
        self.socket_replaced = False
        self.state = {name: 'active' for name in (*launcher.RESTARTABLE, launcher.DB)}
        self.lock_held = False
        self.refuse_after_quiescence = False

    @contextmanager
    def maintenance(self):
        yield

    @contextmanager
    def lock(self, deadline):
        assert not self.lock_held
        self.lock_held = True
        try: yield
        finally: self.lock_held = False

    def read(self):
        return self.admission_state.copy()

    def save(self, data):
        assert self.lock_held
        self.admission_state = data.copy()

    def properties(self, name, *, seconds=5):
        active = self.state.get(name, 'inactive')
        return {
            'ActiveState': active,
            'SubState': 'running' if active == 'active' else 'dead',
            'ControlGroup': '/system.slice/' + name if active == 'active' else '',
            'InvocationID': DB_WITNESS,
            'MainPID': '1' if active == 'active' else '0',
            'ControlPID': '0',
        }

    def system(self, action, *names, **kwargs):
        assert not self.lock_held, 'Never hold project lock during a systemd call'
        self.actions.extend((action, name) for name in names)
        assert launcher.DB not in names
        for name in names:
            self.state[name] = ('active' if action == 'start' else 'inactive')

    def group(self, group):
        return group != '/system.slice/' + (self.stale_cgroup or 'none')

    def native(self, config, payload, preflight):
        assert not self.lock_held
        self.actions.append(('db-preflight' if preflight else 'db-update', 'local'))
        assert payload == (b'{"email":"fixture@paperclip.example.invalid"}\n' if preflight else b'{"email":"fixture@paperclip.example.invalid","new_password":"synthetic only"}')
        if preflight:
            assert self.state[launcher.CORE] == 'active'
            return launcher.READY if self.ready else b''
        assert self.state[launcher.CORE] == 'inactive'
        assert self.state[launcher.BRIDGE] == self.state[launcher.TLS] == 'inactive'
        assert self.state[launcher.DB] == 'active' and self.admission_state['mode'] == 'off'
        return launcher.CONFIRMED if not self.refuse_after_quiescence else b''

    def endpoint(self, config, db):
        inode = '2' if self.socket_replaced and self.state[launcher.CORE] == 'inactive' else '1'
        return {'device': '7', 'inode': inode}

    def health(self, deadline=None):
        if self.unhealthy and any(action == 'start' for action, _ in self.actions):
            raise launcher.Refused('synthetic unavailable health')


class Model(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.witness = base / 'restore.json'
        self.bridge = Bridge()
        self.diagnostic = Mock()
        self.board = type('Board', (), {
            'operation_lock': self.bridge.lock,
            'inventory': lambda _, __, **kwargs: [1] if self.bridge.pending else [],
            'read': self.bridge.read, 'save': self.bridge.save,
        })()
        self.sessions = type('Sessions', (), {
            'update_read_lock': self.bridge.maintenance,
            'replace_private': staticmethod(lambda dst, data: dst.write_bytes(data)),
            'private_directory': staticmethod(lambda path: None),
            'private_file': staticmethod(lambda path, maxlen: __import__('os').open(path, 0)),
            'sync_directory': staticmethod(lambda path: None),
            'encoded': staticmethod(lambda data: json.dumps(data).encode()),
            'Journal': staticmethod(lambda **kwargs: object()),
        })()
        self.pilot = type('Pilot', (), {
            'load_policy': staticmethod(dict), 'json_object': staticmethod(json.loads),
        })()
        patches = patch.multiple(
            launcher,
            WITNESS=self.witness, RUNTIME=base, report_failure=self.diagnostic, read_runtime=lambda: {'test': 'fixture'},
            capture=lambda *_: {name: self.bridge.properties(name) for name in (*launcher.RESTARTABLE, launcher.DB)},
            native_job=self.bridge.native, database_endpoint=self.bridge.endpoint, quiesce=launcher.quiesce, properties=self.bridge.properties,
            systemctl=self.bridge.system, cgroup_empty=self.bridge.group, healthy=self.bridge.health,
            require_healthy_before_reopen=self.bridge.health,
            payload_from_pipe=lambda: b'{"email":"fixture@paperclip.example.invalid","new_password":"synthetic only"}',
        )
        patches.start()
        self.addCleanup(patches.stop)

    def perform(self):
        with redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding='utf-8')) as out:
            launcher.execute(self.board, self.sessions, self.pilot)
            return out.buffer.getvalue()

    def test_exact_unit_order_and_reopening_uses_fresh_revision(self):
        self.bridge.state[launcher.BRIDGE] = 'inactive'
        self.assertEqual(self.perform(), launcher.CONFIRMED)
        self.assertEqual(self.bridge.actions, [
            ('db-preflight', 'local'), ('db-preflight', 'local'), ('stop', launcher.TLS), ('stop', launcher.BRIDGE), ('stop', launcher.CORE),
            ('db-update', 'local'), ('start', launcher.CORE), ('start', launcher.TLS),
        ])
        self.assertEqual(self.bridge.admission_state['mode'], 'open')
        self.assertNotEqual(self.bridge.admission_state['revision'], INITIAL['revision'])
        self.assertFalse(self.witness.exists())

    def test_readonly_mismatch_or_existing_pending_work_never_stops_core(self):
        for failure in ('ready', 'pending'):
            self.bridge.pending = failure == 'pending'
            self.bridge.ready = failure != 'ready'
            with self.assertRaises(launcher.Refused):
                self.perform()
            self.assertTrue(all(action == 'db-preflight' for action, _ in self.bridge.actions))
            self.assertEqual(self.bridge.admission_state, INITIAL)
            self.assertFalse(self.witness.exists())

    def test_nonempty_cgroup_refuses_before_mutation_restores_previous_services(self):
        self.bridge.stale_cgroup = launcher.CORE
        with self.assertRaises(launcher.Refused):
            self.perform()
        self.assertNotIn(('db-update', 'local'), self.bridge.actions)
        self.diagnostic.assert_called_once_with('core_cgroup', 'not_started')
        self.assertEqual(self.bridge.state[launcher.CORE], 'active')
        self.assertEqual(self.bridge.admission_state['mode'], 'open')

    def test_stopped_core_with_nonzero_control_pid_refuses_and_restores(self):
        def properties(unit, **kwargs):
            item = self.bridge.properties(unit)
            if unit == launcher.CORE and item['ActiveState'] == 'inactive':
                item['ControlPID'] = '8'
            return item

        with patch.object(launcher, 'properties', side_effect=properties), self.assertRaises(launcher.Refused):
            self.perform()
        self.diagnostic.assert_called_once_with('core_inactive', 'not_started')
        self.assertNotIn(('db-update', 'local'), self.bridge.actions)
        self.assertEqual([unit for action, unit in self.bridge.actions if action == 'start'],
                         list(launcher.RESTARTABLE))
        self.assertFalse(self.witness.exists())

    def test_socat_stop_requires_fresh_same_invocation_and_zero_resources(self):
        relays = {launcher.TLS: ('21', '1' * 32), launcher.BRIDGE: ('22', '2' * 32)}
        cases = (
            (launcher.TLS, {}, True, None, None),
            (launcher.TLS, {'ExecMainStatus': '17'}, True, None, 'tls_inactive'),
            (launcher.BRIDGE, {'ExecMainStatus': '17'}, True, None, 'bridge_inactive'),
            (launcher.BRIDGE, {'InvocationID': relays[launcher.TLS][1]}, True, None, 'bridge_inactive'),
            (launcher.BRIDGE, {'ExecMainPID': relays[launcher.TLS][0]}, True, None, 'bridge_inactive'),
            (launcher.TLS, {'ExecMainExitTimestampMonotonic': '1000'}, True, None, 'tls_inactive'),
            (launcher.BRIDGE, {'ExecMainExitTimestampMonotonic': '1003'}, True, None, 'bridge_inactive'),
            (launcher.BRIDGE, {'ControlPID': '8'}, True, None, 'bridge_inactive'),
            (launcher.BRIDGE, {}, False, None, 'bridge_inactive'),
            (launcher.BRIDGE, {}, True, launcher.BRIDGE, 'bridge_cgroup'),
            (launcher.CORE, {}, True, None, 'core_inactive'),
        )
        end = {'Result': 'exit-code', 'ExecMainCode': '1', 'ExecMainStatus': '143',
               'ExecMainExitTimestampMonotonic': '1001', 'LoadState': 'loaded'}
        for target, result, socat, stale_cgroup, refusal in cases:
            with self.subTest(target=target, result=result, socat=socat, stale_cgroup=stale_cgroup):
                self.bridge.actions.clear()
                self.bridge.admission_state = INITIAL.copy()
                self.bridge.stale_cgroup = stale_cgroup
                self.diagnostic.reset_mock()

                def properties(unit, *, stop_result=False, seconds=5):
                    item = self.bridge.properties(unit)
                    if unit in relays:
                        pid, invocation = relays[unit]
                        item['InvocationID'] = invocation
                        if item['ActiveState'] == 'active':
                            item['MainPID'] = pid
                        else:
                            item.update(ActiveState='failed', SubState='failed')
                            if stop_result:
                                item.update(end | {'ExecMainPID': pid} | (result if unit == target else {}))
                    elif target == unit and item['ActiveState'] == 'inactive':
                        item.update(ActiveState='failed', SubState='failed')
                    return item

                with (patch.object(launcher, 'properties', side_effect=properties),
                      patch.object(launcher, 'capture', side_effect=lambda *_: {
                          unit: properties(unit) for unit in (*launcher.RESTARTABLE, launcher.DB)}),
                      patch.object(launcher, 'running_socat', side_effect=lambda unit, _: unit != target or socat),
                      patch.object(launcher.time, 'monotonic_ns', side_effect=[1_000_000, 1_002_000, 1_002_000])):
                    if refusal is None:
                        self.assertEqual(self.perform(), launcher.CONFIRMED)
                    else:
                        with self.assertRaises(launcher.Refused):
                            self.perform()
                        self.diagnostic.assert_called_once_with(refusal, 'not_started')
                self.assertEqual(('db-update', 'local') in self.bridge.actions, refusal is None)
                self.assertTrue(all(self.bridge.state[unit] == 'active' for unit in relays))
                self.assertFalse(self.witness.exists())

    def test_post_stop_admission_refusal_does_not_dispatch_write(self):
        require_fence = launcher.require_owned_fence

        def check(saved, board):
            if self.bridge.state[launcher.CORE] == 'inactive':
                raise launcher.Refused('synthetic post-stop refusal')
            require_fence(saved, board)

        with patch.object(launcher, 'require_owned_fence', side_effect=check), self.assertRaises(launcher.Refused):
            self.perform()
        self.diagnostic.assert_called_once_with('fence_after_stop', 'not_started')
        self.assertNotIn(('db-update', 'local'), self.bridge.actions)
        self.assertEqual(self.bridge.state[launcher.CORE], 'active')
        self.assertFalse(self.witness.exists())

    def test_database_listener_is_observed_only_in_verified_mainpid_namespace(self):
        fixture = Path(self.tmp.name)
        main = fixture / '291'
        other = fixture / '292'
        for process in (main, other):
            (process / 'net').mkdir(parents=True)
        sock = fixture / 'private-pg'
        header = "Num RefCount Protocol Flags Type St Inode Path\n"
        row = lambda inode: f"0000: 00000002 00000000 00010000 0001 01 {inode} {sock}\n"
        (main / 'net/unix').write_text(header + row('121'))
        (other / 'net/unix').write_text(header + row('122'))
        self.assertEqual(launcher.database_listener_inode(main, sock), '121')
        (main / 'net/unix').write_text(header)
        with self.assertRaises(launcher.Refused):
            launcher.database_listener_inode(main, sock)

    def test_substituted_socket_after_quiescence_refuses_before_mutation(self):
        self.bridge.socket_replaced = True
        with self.assertRaises(launcher.Refused):
            self.perform()
        self.assertNotIn(('db-update', 'local'), self.bridge.actions)
        self.diagnostic.assert_called_once_with('database_endpoint_before_write', 'not_started')
        self.assertEqual(self.bridge.state[launcher.CORE], 'active')

    def test_unknown_commit_restores_exact_subset_and_previously_off_stays_off(self):
        self.bridge.admission_state = {'mode': 'off', 'revision': '4' * 32, 'targets': []}
        self.bridge.state[launcher.BRIDGE] = 'inactive'
        self.bridge.refuse_after_quiescence = True
        with self.assertRaises(launcher.Refused):
            self.perform()
        self.diagnostic.assert_called_once_with('write_dispatch_or_receipt', 'unconfirmed')
        self.assertNotIn(('start', launcher.BRIDGE), self.bridge.actions)
        self.assertIn(('start', launcher.CORE), self.bridge.actions)
        self.assertEqual(self.bridge.admission_state['revision'], '4' * 32)
        self.assertFalse(self.witness.exists())

    def test_independent_restore_uses_saved_witness_after_abrupt_interruption(self):
        saved = launcher.fence_and_record(launcher.capture(), self.board, self.sessions, self.pilot)
        launcher.quiesce(saved, {unit: self.bridge.properties(unit) for unit in launcher.RESTARTABLE})
        self.assertTrue(self.witness.exists())
        self.bridge.state[launcher.NATIVE_JOB] = 'active'
        self.bridge.admission_state = {'mode': 'off', 'revision': '5' * 32, 'targets': []}
        # Simulate the ExecStopPost action, not the invoking web client.
        launcher.restore(self.board, self.sessions, self.pilot)
        self.assertIn(('stop', launcher.NATIVE_JOB), self.bridge.actions)
        self.assertLess(self.bridge.actions.index(('stop', launcher.NATIVE_JOB)), self.bridge.actions.index(('start', launcher.CORE)))
        self.assertFalse(self.witness.exists())
        self.assertEqual(self.bridge.admission_state['revision'], '5' * 32)

    def test_failed_health_never_confirms_or_reopens_and_keeps_witness_for_retry(self):
        self.bridge.unhealthy = True
        with self.assertRaises(launcher.Refused):
            self.perform()
        self.diagnostic.assert_called_once_with('restore', 'confirmed')
        self.assertTrue(self.witness.exists())
        self.assertEqual(self.bridge.admission_state['mode'], 'off')
        self.bridge.unhealthy = False
        launcher.restore(self.board, self.sessions, self.pilot)
        self.assertEqual(self.bridge.admission_state['mode'], 'open')
        self.assertFalse(self.witness.exists())

    def test_http_200_starting_times_out_closed_and_only_ok_can_restore(self):
        launcher.fence_and_record(launcher.capture(), self.board, self.sessions, self.pilot)
        now = 0
        status = 'starting'

        def advance(seconds):
            nonlocal now
            now += seconds

        def curl(args, *, seconds):
            self.assertEqual(self.bridge.admission_state['mode'], 'off')
            self.assertTrue(self.witness.exists())
            self.assertLessEqual(seconds, 3)
            return json.dumps({'status': status}).encode() + b'\n200'

        with (patch.object(launcher.time, 'monotonic', side_effect=lambda: now),
              patch.object(launcher.time, 'sleep', side_effect=advance),
              patch.object(launcher, 'healthy', REAL_HEALTH_PROBE),
              patch.object(launcher, 'require_healthy_before_reopen', REAL_HEALTH_WAIT),
              patch.object(launcher, 'run', side_effect=curl)):
            with self.assertRaises(launcher.Refused):
                launcher.restore(self.board, self.sessions, self.pilot)
            self.assertEqual(now, launcher.RESTORE_HEALTH_SECONDS)
            self.assertEqual(self.bridge.admission_state['mode'], 'off')
            self.assertTrue(self.witness.exists())
            status = 'ok'
            launcher.restore(self.board, self.sessions, self.pilot)
        self.assertEqual(self.bridge.admission_state['mode'], 'open')
        self.assertFalse(self.witness.exists())
        self.assertEqual(self.bridge.actions, [])

    def test_slow_starts_share_one_budget_and_restore_only_can_finish(self):
        launcher.fence_and_record(launcher.capture(), self.board, self.sessions, self.pilot)
        self.bridge.state.update(dict.fromkeys(launcher.RESTARTABLE, 'inactive'))
        now = 0

        def start(action, unit, *, seconds):
            nonlocal now
            self.assertEqual(action, 'start')
            self.assertGreaterEqual(seconds, 8.5)
            now += 8.5
            self.bridge.system(action, unit)

        def unhealthy(*, seconds):
            nonlocal now
            self.assertEqual(seconds, 2.5)
            now += seconds
            raise launcher.Refused

        with (patch.object(launcher.time, 'monotonic', side_effect=lambda: now),
              patch.object(launcher, 'systemctl', side_effect=start),
              patch.object(launcher, 'require_healthy_before_reopen', REAL_HEALTH_WAIT),
              patch.object(launcher, 'healthy', side_effect=unhealthy) as health):
            with self.assertRaises(launcher.Refused):
                launcher.restore(self.board, self.sessions, self.pilot)
        health.assert_called_once_with(seconds=2.5)
        self.assertEqual(now, 28)
        self.assertEqual(self.bridge.admission_state['mode'], 'off')
        self.assertTrue(self.witness.exists())
        launcher.restore(self.board, self.sessions, self.pilot)
        launcher.restore(self.board, self.sessions, self.pilot)
        self.assertFalse(self.witness.exists())
        self.assertEqual(self.bridge.actions, [('start', unit) for unit in launcher.RESTARTABLE])

    def test_expired_final_lock_cannot_reopen_admission(self):
        launcher.fence_and_record(launcher.capture(), self.board, self.sessions, self.pilot)
        now = 0

        @contextmanager
        def late_lock(deadline):
            nonlocal now
            self.assertEqual(deadline, 2)
            now = launcher.RESTORE_SECONDS
            yield

        with (patch.object(launcher.time, 'monotonic', side_effect=lambda: now),
              patch.object(self.board, 'operation_lock', late_lock)):
            with self.assertRaises(launcher.Refused):
                launcher.restore(self.board, self.sessions, self.pilot)
        self.assertEqual(self.bridge.admission_state['mode'], 'off')
        self.assertTrue(self.witness.exists())

    def test_inventory_uses_time_left_after_final_policy_read(self):
        launcher.fence_and_record(launcher.capture(), self.board, self.sessions, self.pilot)
        now = 0
        executor = maintenance.sessions

        def late_policy():
            nonlocal now
            now = launcher.RESTORE_SECONDS - .01
            return {}

        def busy_manager(argv, *, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        with (patch.object(launcher.time, 'monotonic', side_effect=lambda: now),
              patch.object(self.pilot, 'load_policy', late_policy),
              patch.object(self.board, 'inventory', maintenance.inventory),
              patch.object(self.sessions, 'Journal', return_value=SimpleNamespace(records={})) as journal,
              patch.object(executor, 'boot_receipts', return_value=[]),
              patch.object(executor, 'run', side_effect=busy_manager)):
            with self.assertRaises(subprocess.TimeoutExpired) as bounded:
                launcher.restore(self.board, self.sessions, self.pilot)
            self.assertAlmostEqual(bounded.exception.timeout, .01)
            self.assertIn('list-units', bounded.exception.cmd)
            journal.assert_called_once_with(recover=False, deadline=launcher.RESTORE_SECONDS)
            with self.assertRaises(subprocess.TimeoutExpired) as ordinary:
                maintenance.inventory(SimpleNamespace(records={}))
            self.assertEqual(ordinary.exception.timeout, 5)
        self.assertEqual(self.bridge.admission_state['mode'], 'off')
        self.assertTrue(self.witness.exists())


if __name__ == '__main__':
    unittest.main()
