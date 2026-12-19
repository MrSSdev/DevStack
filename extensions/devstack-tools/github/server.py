"""Privileged entrypoint. Only the local panel may administer registrations."""
import asyncio
import json
import os
from pathlib import Path
import pwd
import secrets
import socket
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_connection
from github_projects import Scope
import github_relay
import github_store as store

LIMIT = 16


def admin():
    # The only callers are the fixed control-plane operations in devstackd.
    try:
        request = json.loads(sys.stdin.buffer.read(65537))
        store.require(store.enabled() or request['action'] == 'retire')
        result = github_connection.dispatch(request)
        print(json.dumps(result))
    except Exception:
        print('{"state":"error"}')


async def serve():
    owner = pwd.getpwnam(store.read(store.CONFIG, required=True)['dev_user'])
    store.require(owner.pw_uid != 0)
    store.directory(store.RUNTIME)
    store.directory(store.ROOT, create=True)
    store.directory(store.ROOT / 'clients', create=True)
    with store.lock():
        store.save(store.RUNTIME / 'epoch', {'generation': secrets.token_hex(16)})
    path = store.RUNTIME / 'relay.sock'
    path.unlink(missing_ok=True)
    slots = asyncio.Semaphore(LIMIT)

    async def accept(reader, writer):
        try:
            peer = writer.get_extra_info('socket')
            _, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            store.require(uid == owner.pw_uid and not slots.locked())
            async with slots:
                async with asyncio.timeout(5):
                    line = await reader.readuntil(b'\n')
                    store.require(len(line) <= 512)
                    data = json.loads(line)
                    store.require(data.keys() == {'project', 'secret', 'host'} and
                                  data['host'] in ('api.github.com','github.com','uploads.github.com'))
                    scope = await asyncio.to_thread(Scope, data['project'], data['secret'])
                await github_relay.forward(reader, writer, data['host'], scope)
        except Exception:
            # Never log client input, request paths, exceptions or authentication.
            pass
        finally:
            writer.close()

    server = await asyncio.start_unix_server(accept, path=path, limit=16384)
    os.chown(path, 0, owner.pw_gid)
    path.chmod(0o660)
    async with server:
        await server.serve_forever()


if __name__ == '__main__':
    if os.geteuid() != 0:
        sys.exit('Requires the DevStack system service.')
    os.umask(0o077)
    if sys.argv[1:] == ['serve']:
        asyncio.run(serve())
    elif sys.argv[1:] == ['retire-all']:
        from github_projects import retire_all
        with store.lock():
            retire_all()
    elif sys.argv[1:] == ['admin']:
        admin()
    else:
        sys.exit(2)
