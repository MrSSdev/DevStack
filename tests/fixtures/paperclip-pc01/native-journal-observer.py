"""Read-only, bounded journal witness for the disposable installed PC-01 CI."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys


NAMES = ('journal.json', 'retired.sqlite3', 'retired.prepared')
TRUSTED_SOURCES = frozenset({
    'project_executor_sessions.py', 'project_isolation_preflight.py',
    'project_runtime_identity.py', 'project_pilot.py',
})
REASONS = {
    'Executor journal requires administrator recovery': 'journal-unconfirmed',
    'Executor journal missing while boot-local permissions remain': 'journal-missing-with-permits',
    'Untracked executor resources require administrator recovery': 'orphan-evidence',
    'Unsupported session journal': 'unsupported-journal',
    'Duplicate session generation': 'duplicate-generation',
    'Duplicate outstanding agent grant': 'duplicate-grant',
    'Duplicate reserved session identity': 'duplicate-identity',
    'Legacy journal conflicts with committed retirement catalog': 'legacy-catalog-conflict',
    'Invalid protected session file': 'protected-file-invalid',
    'Invalid protected session directory': 'protected-directory-invalid',
    'Invalid protected control file': 'control-file-invalid',
    'Control directory is not root-protected': 'control-directory-unprotected',
    'Control file or directory is not root-protected': 'control-path-unprotected',
    'Retirement catalog is on a different mount': 'catalog-mount-mismatch',
    'Retirement index requires recovery': 'prepared-index-needs-recovery',
    'Corrupt retirement checkpoint': 'checkpoint-digest-invalid',
    'Retirement checkpoint mismatch': 'checkpoint-mismatch',
    'Retired session replay in working journal': 'retired-session-in-journal',
    'Agent allocation watermark regressed': 'agent-watermark-regressed',
    'Invalid session credentials': 'invalid-identity',
    'Invalid bound service selection': 'invalid-service-selection',
    'Incomplete launch evidence': 'incomplete-launch-evidence',
}
KINDS = (
    (PermissionError, 'permission'), (FileNotFoundError, 'missing'),
    (BlockingIOError, 'busy'), (sqlite3.Error, 'sqlite'),
    (OSError, 'filesystem'), (ValueError, 'invalid-value'),
    (KeyError, 'missing-field'), (RuntimeError, 'runtime'),
)


def shape(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {'present': False}
    except OSError:
        return {'present': None}
    return {'present': True, 'regular': stat.S_ISREG(info.st_mode),
            'root_owned': (info.st_uid, info.st_gid) == (0, 0),
            'single_link': info.st_nlink == 1, 'private_mode': stat.S_IMODE(info.st_mode) == 0o600}


def small_number(value):
    return value if type(value) is int and 0 <= value <= 65535 else None


def cause_entry(error):
    traceback = error.__traceback__
    while traceback is not None and traceback.tb_next is not None:
        traceback = traceback.tb_next
    path = Path(traceback.tb_frame.f_code.co_filename).name if traceback is not None else None
    trusted_path = path if path in TRUSTED_SOURCES else None
    argument = error.args[0] if error.args and type(error.args[0]) is str and len(error.args[0]) < 160 else None
    return {'kind': next((name for cls, name in KINDS if isinstance(error, cls)), 'unknown'),
            'reason': REASONS.get(argument, 'unclassified'),
            'source': trusted_path, 'line': traceback.tb_lineno if trusted_path else None,
            'errno': small_number(getattr(error, 'errno', None)),
            'sqlite_code': small_number(getattr(error, 'sqlite_errorcode', None))}


def observe(sessions, guard):
    detail = {'observation': 'unavailable', 'causes': [], 'paths': {}}
    try:
        with guard(blocking=False):
            detail['paths'] = {name: shape(sessions.SESSION_STATE / name) for name in NAMES}
            try:
                # The read-only constructor will not publish a prepared index,
                # park a session directory, or repair a catalog mismatch.
                sessions.Journal(recover=False)
            except Exception as error:
                detail['observation'] = 'refused'
                for _ in range(3):
                    detail['causes'].append(cause_entry(error))
                    error = error.__context__
                    if error is None:
                        break
            else:
                detail['observation'] = 'accepted'
    except BlockingIOError:
        detail['observation'] = 'busy'
    except (OSError, RuntimeError, ValueError):
        pass
    return detail


@contextmanager
def observe_lock(sessions, project_pilot, *, blocking=False):
    lock = project_pilot.REGISTRY.parent / 'project-operations.lock'
    sessions.protected_parents(lock)
    fd = sessions.private_file(lock, 0)  # Existing lock only; no O_CREAT.
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def main():
    if os.geteuid() != 0 or not sys.flags.isolated or not sys.flags.no_site:
        raise SystemExit(2)
    sys.dont_write_bytecode = True
    sys.pycache_prefix = '/dev/null'
    sys.path.append('/opt/devstack/daemon')
    import project_executor_sessions as sessions
    import project_pilot

    print(json.dumps(observe(sessions, lambda **kwargs: observe_lock(sessions, project_pilot, **kwargs)),
                     sort_keys=True))


if __name__ == '__main__':
    main()
