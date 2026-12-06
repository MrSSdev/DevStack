"""Disposable root-owned routed egress fixture with no host-side uplink."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import pwd
import re
import select
import socket
import ssl
import subprocess
import sys
import time


HELPER = '/opt/devstack-pc01-codex/routed-fixture.py'
TLS_DIR = Path(HELPER).with_name('tls-fixture')
GATEWAY = 'pc01-eg-gw'
UPSTREAM = 'pc01-eg-up'
APP4, GATE4, ORIGIN4 = '192.0.2.2', '192.0.2.1', '198.18.10.2'
APP6, GATE6, ORIGIN6 = 'fd00:71::2', 'fd00:71::1', '2001:db8:71::2'
HTTPS, WSS = 43143, 43144
DENIAL_PROBES = {
    'gateway4': ('input', APP4, GATE4, 21900),
    'gateway6': ('input', APP6, GATE6, 21901),
    'route4': ('forward', APP4, ORIGIN4, 21902),
    'route6': ('forward', APP6, ORIGIN6, 21903),
    'address4': ('input', APP4, ORIGIN4, 21904),
    'address6': ('input', APP6, ORIGIN6, 21905),
    'empty4': ('forward', APP4, ORIGIN4, 21906),
    'empty6': ('forward', APP6, ORIGIN6, 21907),
}
MARKER = 'PC-01 isolated routed WSS'
IP, NFT = '/usr/sbin/ip', '/usr/sbin/nft'
SAFE_ENV = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}


def checked(*argv, rules=None, timeout=4):
    result = subprocess.run(argv, input=rules, capture_output=True, text=True, timeout=timeout, env=SAFE_ENV)
    if result.returncode:
        # All arguments are fixed disposable topology, proc IDs, or socket tests.
        raise ValueError(f'{Path(argv[0]).name} fixture command failed: {result.stderr.strip()[:240]}')
    return result.stdout


def ip(namespace, *argv):
    return checked(IP, *(['-n', namespace] if namespace else []), *argv)


def nft(namespace, *argv, rules=None):
    prefix = [IP, 'netns', 'exec', namespace] if namespace else []
    return checked(*prefix, NFT, *argv, rules=rules)


def namespace_identity(name):
    path = Path('/run/netns') / name
    info = path.lstat()
    if info.st_uid or path.is_symlink():
        raise ValueError('Synthetic network namespace is not root controlled')
    return info


def verify_gateway():
    host = os.stat('/proc/1/ns/net')
    if os.path.samestat(namespace_identity(GATEWAY), host) or os.path.samestat(namespace_identity(UPSTREAM), host):
        raise ValueError('Refusing a host network namespace')
    for namespace, expected in ((GATEWAY, {'lo', 'pc01out', 'pc01deny'}), (UPSTREAM, {'lo', 'pc01wan'})):
        links = {row['ifname'] for row in json.loads(ip(namespace, '-j', 'link', 'show'))}
        if links != expected or any(ip(namespace, family, 'route', 'show', 'default').strip() for family in ('-4', '-6')):
            raise ValueError('Unexpected isolated fixture topology')
    state = json.loads(nft(GATEWAY, '-j', 'list', 'table', 'inet', 'pc01_guard'))['nftables']
    hooks = {(chain['name'], chain['type'], chain['hook'], chain['policy'])
             for row in state if (chain := row.get('chain')) and 'hook' in chain}
    active = [item['set'].get('elem', []) for item in state if item.get('set', {}).get('name') == 'active']
    if hooks != {('input', 'filter', 'input', 'drop'), ('forward', 'filter', 'forward', 'drop')} \
            or active != [['pc01gw']]:
        raise ValueError('Routed fixture policy is not active')


def denial_rules(hook):
    # Match only the bound probe in the existing terminal drop path. A counter
    # has no verdict and cannot change the gateway's decision for any packet.
    rules = []
    for label, (expected_hook, source, target, port) in DENIAL_PROBES.items():
        if expected_hook == hook:
            family = 'ip6' if ':' in target else 'ip'
            rules.append(f'{family} saddr {source} {family} daddr {target} '
                         f'tcp sport {port} tcp dport {WSS} counter name "{label}"')
    return '\n        '.join(rules)


def provision():
    if any(os.path.lexists(Path('/run/netns') / name) for name in (GATEWAY, UPSTREAM)):
        raise ValueError('Routed fixture namespace already exists')
    try:
        for namespace in (GATEWAY, UPSTREAM):
            ip(None, 'netns', 'add', namespace)
            ip(namespace, 'link', 'set', 'lo', 'up')
        ip(GATEWAY, 'link', 'add', 'pc01out', 'type', 'veth', 'peer', 'name', 'pc01wan', 'netns', UPSTREAM)
        ip(GATEWAY, 'link', 'add', 'pc01deny', 'type', 'dummy')
        ip(GATEWAY, 'link', 'set', 'pc01deny', 'up')
        for namespace, device, ipv4, ipv6 in ((GATEWAY, 'pc01out', '198.18.10.1', '2001:db8:71::1'),
                                              (UPSTREAM, 'pc01wan', ORIGIN4, ORIGIN6)):
            ip(namespace, 'address', 'add', ipv4 + '/24', 'dev', device)
            ip(namespace, '-6', 'address', 'add', ipv6 + '/64', 'dev', device, 'nodad')
            ip(namespace, 'link', 'set', device, 'up')
        ip(UPSTREAM, 'route', 'add', APP4 + '/32', 'via', '198.18.10.1')
        ip(UPSTREAM, '-6', 'route', 'add', APP6 + '/128', 'via', '2001:db8:71::1')
        for key in ('net.ipv4.ip_forward=1', 'net.ipv6.conf.all.forwarding=1'):
            checked(IP, 'netns', 'exec', GATEWAY, '/usr/sbin/sysctl', '-qw', key)
        try:
            verify_gateway()
        except ValueError:
            print('PASS routed attachment preflight rejects absent gateway policy', flush=True)
        else:
            raise AssertionError('Unconfigured gateway was accepted')
        counters = '\n    '.join(f'counter {label} {{ }}' for label in DENIAL_PROBES)
        nft(GATEWAY, '-f', '-', rules=f'''
table inet pc01_guard {{
    set active {{ type ifname; elements = {{ "pc01gw" }}; }}
    {counters}
    chain input_denied {{
        {denial_rules('input')}
        drop
    }}
    chain forward_denied {{
        {denial_rules('forward')}
        drop
    }}
    chain input {{
        type filter hook input priority filter; policy drop;
        icmpv6 type {{ nd-neighbor-solicit, nd-neighbor-advert }} accept
        iifname "pc01gw" jump input_denied
    }}
    chain forward {{
        type filter hook forward priority filter; policy drop;
        iifname @active oifname "pc01out" ip saddr {APP4} ip daddr {ORIGIN4} tcp dport {{ {HTTPS}, {WSS} }} accept
        iifname @active oifname "pc01out" ip6 saddr {APP6} ip6 daddr {ORIGIN6} tcp dport {{ {HTTPS}, {WSS} }} accept
        iifname "pc01out" oifname @active ct state established accept
        iifname "pc01gw" jump forward_denied
    }}
}}
''')
        verify_gateway()
    except BaseException:
        cleanup()
        raise


def attach(app_uid, deadline):
    verify_gateway()
    if {row['ifname'] for row in json.loads(ip(None, '-j', 'link', 'show'))} != {'lo'}:
        raise ValueError('App Server must start in its exact private namespace')
    if time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= deadline:
        raise ValueError('Synthetic routed lease expired before attachment')
    nft(None, '-f', '-', rules=f'''
table inet pc01_app {{
    chain output {{
        type filter hook output priority filter; policy accept;
        oifname "pc01app" meta skuid {app_uid} tcp dport {{ {HTTPS}, {WSS} }} accept
        oifname "pc01app" icmpv6 type {{ nd-neighbor-solicit, nd-neighbor-advert }} accept
        oifname "pc01app" drop
    }}
}}
''')
    ip(None, 'link', 'add', 'pc01app', 'type', 'veth', 'peer', 'name', 'pc01gw', 'netns', GATEWAY)
    for namespace, device, ipv4, ipv6 in ((None, 'pc01app', APP4, APP6), (GATEWAY, 'pc01gw', GATE4, GATE6)):
        ip(namespace, 'address', 'add', ipv4 + '/30', 'dev', device)
        ip(namespace, '-6', 'address', 'add', ipv6 + '/64', 'dev', device, 'nodad')
        ip(namespace, 'link', 'set', device, 'up')
    ip(None, 'route', 'add', 'default', 'via', GATE4)
    ip(None, '-6', 'route', 'add', 'default', 'via', GATE6)


def detach():
    if 'pc01app' in {row['ifname'] for row in json.loads(ip(None, '-j', 'link', 'show'))}:
        ip(None, 'link', 'del', 'pc01app')


def cleanup():
    for namespace in (UPSTREAM, GATEWAY):
        if (Path('/run/netns') / namespace).exists():
            ip(None, 'netns', 'del', namespace)


def serve_wss():
    from websockets.sync.server import serve
    from threading import Thread

    if not os.path.samestat(os.stat('/proc/self/ns/net'), namespace_identity(UPSTREAM)):
        raise ValueError('Synthetic WSS must use only its isolated upstream namespace')
    ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_context.load_cert_chain(TLS_DIR / 'origin.pem', TLS_DIR / 'origin-key.pem')

    def session(ws):
        if ws.recv(timeout=2) == MARKER:
            ws.send(MARKER)

    with serve(session, ORIGIN4, WSS, ssl=ssl_context, ping_interval=None) as ipv4, \
            serve(session, ORIGIN6, WSS, family=socket.AF_INET6, ssl=ssl_context, ping_interval=None) as ipv6:
        threads = [Thread(target=server.serve_forever, daemon=True) for server in (ipv4, ipv6)]
        for thread in threads:
            thread.start()
        print('ready', flush=True)
        sys.stdin.read(1)
        ipv4.shutdown()
        ipv6.shutdown()


def client(target):
    from websockets.sync.client import connect

    assert target in (ORIGIN4, ORIGIN6) and os.geteuid() != 0
    assert not any(name.lower().endswith('_proxy') for name in os.environ)
    address = f'[{target}]' if ':' in target else target
    context = ssl.create_default_context(cafile=str(TLS_DIR / 'ca.pem'))
    with connect(f'wss://{address}:{WSS}/', ssl=context, proxy=None, open_timeout=1,
                 close_timeout=0.2, ping_interval=None) as ws:
        ws.send(MARKER)
        assert ws.recv(timeout=0.5) == MARKER


def deny_probe(label):
    assert os.geteuid() != 0
    _, source, target, port = DENIAL_PROBES[label]
    family = socket.AF_INET6 if ':' in target else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.bind((source, port))
        probe.settimeout(0.3)
        try:
            probe.connect((target, WSS))
        except TimeoutError:
            return
    raise AssertionError(f'Expected a failed TCP connect for {label}')


def deny_count(label):
    data = json.loads(nft(GATEWAY, '-j', 'list', 'counter', 'inet', 'pc01_guard', label))
    counter, = [row['counter'] for row in data['nftables'] if 'counter' in row]
    return counter['packets']


def verify_live(unit, run, app_pid, executor_pid, transitions):
    match = re.fullmatch(r'devstack-executor-session-([a-f0-9]{32})\.service', unit)
    assert match and app_pid.isdecimal() and executor_pid.isdecimal()
    marker = Path('/var/lib/devstack/executor-sessions') / ('session-' + match[1]) / 'paperclip-pc01.json'
    state = json.loads(marker.read_text())
    assert (state['run_id'], state['mode']) == (run, 'codex-fixture')
    group = Path('/sys/fs/cgroup/system.slice') / unit / 'cgroup.procs'
    assert {app_pid, executor_pid} <= set(group.read_text().split())
    app, executor = Path('/proc', app_pid), Path('/proc', executor_pid)
    assert len({(app / 'ns/net').stat().st_ino, (executor / 'ns/net').stat().st_ino,
                os.stat('/proc/1/ns/net').st_ino, namespace_identity(UPSTREAM).st_ino,
                namespace_identity(GATEWAY).st_ino}) == 5
    assert {row.split(':')[0].strip() for row in (app / 'net/dev').read_text().splitlines()[2:]} == {'lo', 'pc01app'}
    assert {row.split(':')[0].strip() for row in (executor / 'net/dev').read_text().splitlines()[2:]} == {'lo'}
    assert not (app / 'root/etc/resolv.conf').exists() and not (app / 'root/run').exists()
    env = (app / 'environ').read_bytes().split(b'\0')
    assert not any(entry.split(b'=', 1)[0].lower().endswith(b'_proxy') for entry in env)
    assert not any(entry.split(b'=', 1)[0] in (b'OPENAI_API_KEY', b'CODEX_API_KEY', b'CODEX_ACCESS_TOKEN') for entry in env)
    account = pwd.getpwnam('devstack-pc01-codex')
    app_status = (app / 'status').read_text().splitlines()
    uid_line, = [line for line in app_status if line.startswith('Uid:')]
    assert int(uid_line.split()[1]) == account.pw_uid != 0
    netns = '--net=' + str(app / 'ns/net')
    deadline = time.monotonic() + 3
    while True:
        connections = checked('/usr/bin/nsenter', netns, '--', '/usr/bin/ss', '-H', '-tnp', 'state', 'established')
        if any(f'{ORIGIN4}:{HTTPS}' in row and f'pid={app_pid},' in row for row in connections.splitlines()):
            break
        assert time.monotonic() < deadline, 'Stock App Server never opened the routed HTTPS connection'
        time.sleep(0.02)

    def request(operation, argument):
        checked('/usr/bin/nsenter', netns, '--', '/usr/bin/setpriv',
                '--reuid', str(account.pw_uid), '--regid', str(account.pw_gid), '--clear-groups', '--no-new-privs',
                '/usr/bin/python3', '-I', HELPER, operation, argument)

    denials = {}

    def check_denial(label):
        hook, source, target, port = DENIAL_PROBES[label]
        before = deny_count(label)
        request('deny', label)
        packets = deny_count(label) - before
        assert packets > 0, f'Exact {label} TCP connect missed the {hook} drop path'
        denials[label] = {'hook': hook, 'family': 6 if ':' in target else 4,
                          'source': source, 'source_port': port, 'destination': target,
                          'destination_port': WSS, 'dropped_packets': packets, 'connect_timed_out': True}

    for target in (ORIGIN4, ORIGIN6):
        request('client', target)
    if transitions:
        # Reserve a separate source port for each witness, outside the automatic
        # range so normal App Server connections cannot increment these counters.
        low, high = map(int, checked('/usr/bin/nsenter', netns, '--', '/usr/sbin/sysctl',
                                     '-n', 'net.ipv4.ip_local_port_range').split())
        assert all(not low <= port <= high for _, _, _, port in DENIAL_PROBES.values())
        for label in ('gateway4', 'gateway6'):
            check_denial(label)
        for family, target, prefix in (('-4', ORIGIN4, '/32'), ('-6', ORIGIN6, '/128')):
            network = target + prefix
            ip(GATEWAY, family, 'route', 'replace', network, 'dev', 'pc01deny')
            try:
                check_denial('route' + family[1:])
            finally:
                ip(GATEWAY, family, 'route', 'del', network, 'dev', 'pc01deny')
            request('client', target)
            # A newly owned address takes the input hook, even though the
            # same numeric destination was previously on the synthetic WAN.
            ip(GATEWAY, family, 'address', 'add', network, 'dev', 'lo', *(['nodad'] if family == '-6' else []))
            try:
                check_denial('address' + family[1:])
            finally:
                ip(GATEWAY, family, 'address', 'del', network, 'dev', 'lo')
            request('client', target)
        nft(GATEWAY, 'flush', 'set', 'inet', 'pc01_guard', 'active')
        try:
            for label in ('empty4', 'empty6'):
                check_denial(label)
        finally:
            nft(GATEWAY, 'add', 'element', 'inet', 'pc01_guard', 'active', '{', '"pc01gw"', '}')
        for target in (ORIGIN4, ORIGIN6):
            request('client', target)
    print(json.dumps({'stock_routed_https': True, 'wss_ipv4_ipv6': True, 'executor_loopback_only': True,
                      'no_proxy_or_dns': True, 'denials': denials,
                      'route_transition_denied': transitions, 'gateway_denied': transitions,
                      'address_transition_denied': transitions, 'empty_policy_denied': transitions}), flush=True)


def root(*argv, **kwargs):
    result = subprocess.run(['sudo', *map(str, argv)], text=True, capture_output=True, timeout=12, **kwargs)
    if result.returncode:
        raise AssertionError(result.stderr.strip()[-1600:])
    return result


@contextmanager
def fixture():
    command = ['/usr/bin/python3', '-I', HELPER]
    provisioned = root(*command, 'provision')
    print(provisioned.stdout, end='', flush=True)
    try:
        # The WAN fixture server has only the synthetic endpoint addresses.
        with subprocess.Popen(['sudo', IP, 'netns', 'exec', UPSTREAM, *command, 'wss'], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as server:
            try:
                assert select.select([server.stdout], [], [], 5)[0] and server.stdout.readline() == 'ready\n'
                yield
            finally:
                server.stdin.close()
                assert server.wait(timeout=6) == 0
    finally:
        root(*command, 'cleanup')


@contextmanager
def observe(unit, run, app_pid, executor_pid, *, transitions):
    command = ['/usr/bin/python3', '-I', HELPER]
    before = root(*command, 'observe', unit, run, app_pid, executor_pid, str(int(transitions)))
    facts = json.loads(before.stdout)

    def confirm():
        root(*command, 'drained', app_pid, executor_pid)
        facts['route_removed'] = True

    yield facts, confirm


if __name__ == '__main__':
    operation = sys.argv[1]
    if operation == 'provision':
        provision()
    elif operation == 'cleanup':
        cleanup()
    elif operation == 'wss':
        serve_wss()
    elif operation == 'client':
        client(sys.argv[2])
    elif operation == 'deny':
        deny_probe(sys.argv[2])
    elif operation == 'observe':
        verify_live(*sys.argv[2:6], sys.argv[6] == '1')
    elif operation == 'drained':
        assert all(not Path('/proc', pid).exists() for pid in sys.argv[2:])
        verify_gateway()  # The fixture gateway exists, but the exact app peer has gone.
    else:
        raise ValueError('Unknown synthetic route fixture operation')
