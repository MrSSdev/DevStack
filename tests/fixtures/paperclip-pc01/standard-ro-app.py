"""Deterministic App Server peer for a turn against the real stock Exec Server."""
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

sys.path.insert(0, str(Path(sys.argv[1]) / 'daemon'))
from paperclip_native_exec import checkout_command
from project_executor import socket_filter

WORKSPACE = Path(sys.argv[2])
THREAD = 'fixture-thread'
TURN = 'fixture-turn'


def send(stream, message):
    stream.write(json.dumps(message) + '\n')
    stream.flush()


def run_checkout():
    with ExitStack() as cleanup:
        view = os.open(WORKSPACE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        cleanup.callback(os.close, view)
        seccomp = socket_filter()
        cleanup.callback(os.close, seccomp)
        argv = checkout_command(view, seccomp, readonly=True)
        # Fixture-only synthetic environment declaration inside Bubblewrap.
        # Parent-only sentinels still exercise the existing --clearenv boundary.
        command_start = argv.index('--')
        argv[command_start:command_start] = ['--setenv', 'DEVSTACK_TEST_EXECUTOR_ONLY', 'fixture-executor']
        with subprocess.Popen(argv, pass_fds=(view, seccomp), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env={'PATH': '/usr/bin:/bin', 'DEVSTACK_TEST_UNRELATED': 'fixture-environment',
                                   'OPENAI_API_KEY': 'fixture-openai', 'CODEX_API_KEY': 'fixture-codex'}, text=True) as peer:
            try:
                result = run_processes(peer)
                peer.stdin.close()
                assert peer.wait(timeout=5) == 0, 'stock Exec Server did not exit cleanly'
                peer.stdout.read()  # Drain to EOF after the namespace leader has exited.
                assert not Path(f'/proc/{peer.pid}').exists(), 'executor process was not reaped'
                return result
            finally:
                if peer.poll() is None:
                    peer.kill()
                    peer.wait(timeout=5)


def run_processes(peer):
    request_id = 0

    def call(method, params):
        nonlocal request_id
        request_id += 1
        send(peer.stdin, {'id': request_id, 'method': method, 'params': params})
        for line in peer.stdout:
            message = json.loads(line)
            if message.get('id') == request_id:
                assert 'error' not in message, f'stock Exec Server rejected {method}'
                return message['result']
        raise AssertionError(f'no stock Exec Server response for {method}')

    assert call('initialize', {'clientName': 'standard-ro-fixture'})['sessionId']
    send(peer.stdin, {'method': 'initialized'})

    def run(process_id, argv, *, env_policy=None):
        params = {'processId': process_id, 'argv': argv, 'cwd': 'file:///workspace',
                  'env': {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'},
                  'tty': False, 'pipeStdin': False}
        if env_policy is not None:
            params.update(env={}, envPolicy=env_policy)
        started = call('process/start', params)
        assert started['processId'] == process_id
        seq = 0
        output = bytearray()
        for _ in range(12):
            result = call('process/read', {'processId': process_id, 'afterSeq': seq, 'maxBytes': 4096, 'waitMs': 500})
            seq = result['nextSeq'] - 1
            for chunk in result['chunks']:
                output.extend(base64.b64decode(chunk['chunk'], validate=True))
            # The exit status can arrive before the last stdout or stderr chunk.
            if result['closed']:
                assert result['exited'] and type(result['exitCode']) is int
                return result['exitCode'], bytes(output)
        raise AssertionError('stock Exec Server did not confirm process exit')

    read_status, observed = run('read-marker', ['/usr/bin/cat', '/workspace/marker.txt'])
    denied_status, denied = run('denied-write', ['/usr/bin/touch', '/workspace/never-created.txt'])
    assert read_status == 0 and observed, 'no marker bytes from the executor'
    assert denied_status != 0 and b'Read-only file system' in denied, 'checkout write was not denied by its RO mount'
    assert not (WORKSPACE / 'never-created.txt').exists()

    executor_policy = {'inherit': 'all', 'ignoreDefaultExcludes': True, 'exclude': [],
                       'set': {}, 'includeOnly': []}
    baseline_status, baseline_output = run('php-env-baseline',
                                           ['/usr/bin/printenv', 'DEVSTACK_TEST_EXECUTOR_ONLY'],
                                           env_policy=executor_policy)
    assert baseline_status == 0 and baseline_output == b'fixture-executor\n', 'missing in-executor fixture sentinel'

    # Real stdio Exec Server filters its own sandbox environment. Use the
    # native policy request, never a per-command export or environment override.
    php = (
        'if (getenv("PATH") !== "/usr/bin:/bin" || PHP_BINARY === "" '
        '|| getenv("PHP_INI_SCAN_DIR") !== "/etc/php/devstack-cli" '
        '|| !str_contains(php_ini_scanned_files() ?: "", "/etc/php/devstack-cli/") '
        '|| !function_exists("iconv") || getenv("DEVSTACK_TEST_EXECUTOR_ONLY") !== false '
        '|| getenv("DEVSTACK_TEST_UNRELATED") !== false '
        '|| getenv("OPENAI_API_KEY") !== false || getenv("CODEX_API_KEY") !== false) { exit(17); } '
        'echo "php-runtime-ok\n";'
    )
    php_status, php_output = run('php-runtime', ['/bin/sh', '-c', 'exec php -r "$1"', 'php-runtime', php],
                                 env_policy=dict(executor_policy, includeOnly=['PATH', 'PHP_INI_SCAN_DIR']))
    assert php_status == 0 and php_output == b'php-runtime-ok\n', 'isolated unprefixed PHP runtime not preserved'
    return observed.decode()


def main():
    signal.alarm(25)
    for line in sys.stdin:
        message = json.loads(line)
        method = message['method']
        if method == 'initialize':
            result = {'userAgent': 'isolated-codex-fixture'}
        elif method == 'initialized':
            continue
        elif method == 'thread/start':
            assert message['params']['permissions'] == 'paperclip-runner-workspace-read-only'
            assert 'sandbox' not in message['params']
            result = {'thread': {'id': THREAD}, 'model': 'test-model'}
        elif method == 'turn/start':
            params = message['params']
            assert params['threadId'] == THREAD and 'collaborationMode' not in params
            assert params['sandboxPolicy'] == {'type': 'externalSandbox', 'networkAccess': 'restricted'}
            send(sys.stdout, {'id': message['id'], 'result': {'turn': {'id': TURN}}})
            send(sys.stdout, {'method': 'turn/started', 'params': {'threadId': THREAD, 'turn': {'id': TURN}}})
            observed = run_checkout()
            send(sys.stdout, {'method': 'item/completed', 'params': {'threadId': THREAD, 'turnId': TURN,
                 'item': {'id': 'fixture-result', 'type': 'agentMessage', 'text': observed}}})
            send(sys.stdout, {'method': 'turn/completed', 'params': {'threadId': THREAD,
                 'turn': {'id': TURN, 'status': 'completed'}}})
            return  # Natural exit after the actual Exec Server has drained and been reaped.
        else:
            raise AssertionError('unexpected App Server method')
        send(sys.stdout, {'id': message['id'], 'result': result})
    raise AssertionError('App Server stream ended before the Standard turn')


if __name__ == '__main__':
    main()
