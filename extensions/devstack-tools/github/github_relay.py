"""One GitHub request per authenticated project socket.

The Tools service owns the listener, project scope and final close.
The client supplies neither an upstream destination nor upstream credentials.
"""
import asyncio
import base64
from contextlib import closing
import http.client
import json
import re
import threading
from urllib.parse import parse_qs, urlsplit

from github_transport import classify


_GIT = 'github.com'
_API = 'api.github.com'
_UPLOADS = 'uploads.github.com'
_MAX_DATA = 32 * 1024 * 1024
_LOG_HOSTS = {'pipelines.actions.githubusercontent.com', 'results-receiver.actions.githubusercontent.com'}
_LOG_PATH = re.compile(r'/repos/[^/]+/[^/]+/actions/(?:jobs/[0-9]+|runs/[0-9]+(?:/attempts/[0-9]+)?)/logs')
_AWAITING = 'DEVSTACK AWAITING APPROVAL'


def _require(ok):
    if not ok:
        raise ValueError('Invalid GitHub exchange')


async def _chunked(reader, limit):
    data = bytearray()
    for _ in range(8192):
        size = await reader.readuntil(b'\r\n')
        _require(re.fullmatch(rb'[A-Fa-f0-9]{1,8}\r\n', size))
        count = int(size, 16)
        _require(len(data) + count <= limit)
        data.extend(await reader.readexactly(count))
        _require(await reader.readexactly(2) == b'\r\n')
        if not count:
            return bytes(data)
    raise ValueError('Too many chunks')


async def _request(reader, writer, host, header):
    _require(host in (_GIT, _API, _UPLOADS))
    if header is None:
        header = await reader.readuntil(b'\r\n\r\n')
    _require(len(header) <= 16384 and header.endswith(b'\r\n\r\n'))
    first, *lines = header[:-4].decode('ascii').split('\r\n')
    method, target, version = first.split(' ')
    _require(version == 'HTTP/1.1' and len(lines) <= 64)
    fields = {}
    for line in lines:
        key, separator, value = line.partition(':')
        key = key.lower()
        _require(separator and re.fullmatch('[a-z0-9-]+', key) and key not in fields
                 and re.fullmatch(r'[\t -~]*', value))
        fields[key] = value.strip()
    _require(fields.get('host') in (host, host + ':443')
             and not fields.keys() & {'trailer', 'upgrade'}
             and fields.get('connection', 'close').lower() in ('keep-alive', 'close'))
    chunks = 'transfer-encoding' in fields
    if chunks:
        _require(((host in (_GIT, _UPLOADS) and method == 'POST')
                  or (host == _API and method in ('POST', 'PATCH', 'PUT', 'DELETE')))
                 and fields['transfer-encoding'].lower() == 'chunked' and 'content-length' not in fields)
    raw = fields.get('content-length', '0')
    _require(re.fullmatch(r'0|[1-9][0-9]{0,8}', raw))
    limit = 1024 * 1024 if host == _API else _MAX_DATA
    _require(int(raw) <= limit and (method not in ('GET', 'HEAD') or raw == '0'))
    headers = {'User-Agent': 'DevStack-GitHub', 'Connection': 'close', 'Accept-Encoding': 'identity'}
    if host == _GIT:
        if 'git-protocol' in fields:
            _require(fields['git-protocol'] in ('version=1', 'version=2'))
            headers['Git-Protocol'] = fields['git-protocol']
        if method == 'POST':
            service = target.rsplit('/', 1)[-1]
            _require(service in ('git-upload-pack', 'git-receive-pack'))
            headers['Content-Type'] = f'application/x-{service}-request'
    else:
        headers.update({'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2026-03-10'})
        if host == _UPLOADS:
            headers['Content-Type'] = 'application/octet-stream'
        elif raw != '0' or chunks:
            headers['Content-Type'] = 'application/json'
    if fields.get('content-encoding', 'identity').lower() != 'identity':
        _require(host == _GIT and method == 'POST' and target.endswith('/git-upload-pack')
                 and fields['content-encoding'].lower() == 'gzip')
        headers['Content-Encoding'] = 'gzip'
    if 'expect' in fields:
        _require(fields['expect'].lower() == '100-continue' and (chunks or raw != '0'))
        writer.write(b'HTTP/1.1 100 Continue\r\n\r\n')
        await writer.drain()
    body = await _chunked(reader, limit) if chunks else await reader.readexactly(int(raw))
    _require(host != _API or not chunks or body)
    return method, target, headers, body


def _download(location):
    _require(re.fullmatch(r'https://[!-~]{1,8192}', location) and '#' not in location and '\\' not in location)
    url = urlsplit(location)
    _require(url.path.startswith('/') and not url.path.startswith('//') and url.query)
    if url.netloc not in _LOG_HOSTS:
        # A GitHub job log may be served directly by Actions result storage.
        # Only the protected API response can supply this one-hop, read-only URL.
        _require(re.fullmatch(r'productionresultssa[0-9]{1,3}\.blob\.core\.windows\.net', url.netloc))
        signed = parse_qs(url.query, strict_parsing=True, max_num_fields=32)
        _require(signed.get('sp') == ['r'] and signed.get('spr') == ['https'] and signed.get('sr') == ['b']
                 and len(signed.get('sig', [])) == len(signed.get('se', [])) == 1)
    return url.netloc, url.path + '?' + url.query


def _upstream(host, method, target, headers, body, check, *, logs=False):
    # HTTPSConnection verifies the fixed server name and chain. It neither
    # consumes HTTP proxy variables nor follows redirects.
    with closing(http.client.HTTPSConnection(host, timeout=30)) as client:
        client.connect()
        check()
        client.request(method, target, body=body or None, headers=headers)
        with client.getresponse() as reply:
            if reply.status == 302 and logs:
                locations = reply.headers.get_all('Location', [])
                _require(len(locations) == 1)
                return 302, _download(locations[0])
            if 400 <= reply.status <= 599:
                return reply.status, b''
            _require(200 <= reply.status < 300)
            lengths = reply.headers.get_all('Content-Length', [])
            transfers = reply.headers.get_all('Transfer-Encoding', [])
            _require(reply.headers.get_all('Content-Encoding', ['identity']) == ['identity']
                     and (not transfers or (len(transfers) == 1 and reply.chunked and not lengths))
                     and (not lengths or (len(lengths) == 1 and reply.length is not None)))
            _require(reply.length is None or reply.length <= _MAX_DATA)
            data = reply.read(_MAX_DATA + 1)
            _require(len(data) <= _MAX_DATA and not reply.length)
            return reply.status, data


def _exchange(session, host, request, cancelled):
    method, target, headers, body = request

    def current():
        try:
            return classify(host, method, target, body, session.repositories)
        except ValueError:
            raise PermissionError from None

    route = current()

    def check():
        if (cancelled.is_set() or session.authorize(route.repo_id, route.write) is not True
                or cancelled.is_set() or current() != route):
            raise PermissionError

    logs = host == _API and method == 'GET' and _LOG_PATH.fullmatch(target)
    check()
    with session.installation.token(route.repo_id, write=route.write) as token:
        basic = base64.b64encode(('x-access-token:' + token).encode('ascii'))
        auth = 'Basic ' + basic.decode() if host == _GIT else 'Bearer ' + token
        status, data = _upstream(host, method, target, dict(headers, Authorization=auth), body, check, logs=logs)
    # Only an authorized GitHub Actions log response can select this second,
    # anonymous GET. Neither the signed URL nor any upstream header is returned.
    private = [token.encode('ascii'), basic]
    if status == 302:
        destination, path = data
        _require(all(item not in path.encode('ascii') for item in private))
        private.append(path.split('?', 1)[1].encode('ascii'))
        status, data = _upstream(destination, 'GET', path, {'User-Agent': 'DevStack-GitHub'}, None, check)
    _require(all(item not in data for item in private))
    try:
        check()
    except PermissionError:
        # A completed write may already exist on GitHub. Never tell the
        # operator to retry after approval in this ambiguous state.
        if route.write:
            raise ValueError('Unconfirmed write') from None
        raise
    media = 'application/json'
    if host == _GIT:
        service = 'git-receive-pack' if route.write else 'git-upload-pack'
        media = f'application/x-{service}-' + ('advertisement' if method == 'GET' else 'result')
    elif logs:
        media = 'text/plain' if '/actions/jobs/' in target else 'application/zip'
    return status, media, data


def _failure(host, status=403, message='DevStack denied this GitHub operation.'):
    if host == _GIT:
        return status, 'text/plain', (message + '\n').encode()
    return status, 'application/json', json.dumps({'message': message}).encode()


def _perform(session, host, request, cancelled):
    # Keep exception details, credentials and upstream errors inside the worker,
    # including when the client task has already been cancelled.
    try:
        status, media, data = _exchange(session, host, request, cancelled)
        if status >= 400:
            return _failure(host, status, 'GitHub refused this operation.')
        return status, media, data
    except PermissionError as error:
        if error.args == (_AWAITING,):
            # Only the explicit pre-dispatch wait signal carries this guidance.
            hint = (_AWAITING + '. Zapis czeka na zgodę właściciela w DevStack Tools. '
                    'Poczekaj na decyzję dotyczącą tego projektu i repozytorium. '
                    'Po odmowie lub wygaśnięciu zakończ bez zapisu.')
            if host == _GIT:
                hint += (' Po uzyskaniu zgody sprawdź stan gałęzi przed ponownym wysłaniem. '
                         'Jeśli klient to obsługuje, użyj git push --dry-run.')
            else:
                hint += ' Wyślij żądanie zapisu tylko po potwierdzeniu zgody.'
            return _failure(host, 403, hint)
        return _failure(host)
    except Exception:
        return _failure(host, 502, 'DevStack could not confirm the GitHub operation.')


async def forward(reader, writer, host, session, *, header=None):
    """Optional header is the exact request head including its final CRLF pair."""
    try:
        async with asyncio.timeout(60):
            request = await _request(reader, writer, host, header)
    except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
        request = None
        status, media, data = _failure(host)
    else:
        cancelled = threading.Event()
        work = asyncio.create_task(asyncio.to_thread(_perform, session, host, request, cancelled))
        try:
            status, media, data = await asyncio.shield(work)
        except asyncio.CancelledError:
            cancelled.set()
            await work
            raise
    reason = http.client.responses.get(status, 'Error')
    writer.write((f'HTTP/1.1 {status} {reason}\r\nContent-Type: {media}\r\nContent-Length: {len(data)}\r\n'
                  'Connection: close\r\nCache-Control: no-store\r\n\r\n').encode('ascii'))
    if request is None or request[0] != 'HEAD':
        writer.write(data)
    await writer.drain()
