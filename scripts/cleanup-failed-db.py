#!/usr/bin/python3 -ISB
"""Reconcile a confirmed failed, never-registered MariaDB scaffold."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys


INSTALLED = Path('/opt/devstack/scripts/cleanup-failed-db.py')
ENV = {'TZ': 'UTC', 'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}


def stopped(job_id):
    unit = 'devstack-engine-' + job_id + '-scaffold.service'
    status = subprocess.run(['/usr/bin/systemctl', 'show', '--property=Id,LoadState,ActiveState', '--', unit],
                            capture_output=True, timeout=3, text=True, env=ENV)
    return set(status.stdout.splitlines()) == {'Id=' + unit, 'LoadState=not-found', 'ActiveState=inactive'}


def folder_proof(removal, cfg, slug, key, held):
    # The ready file was atomically published before launching the installer.
    # Moving that same inode to the held slot updates ctime, preserving mtime.
    # Refuse pre-existing destinations and directories created after failure.
    start, end = subprocess.check_output(['/usr/bin/stat', '-c', '%y|%z', '--', str(held)],
                                         text=True, timeout=3, env=ENV).strip().split('|')
    folder = removal.identity(Path(cfg['projects_dir']) / slug)
    removal.ensure(start < folder[3] < end,
                   'Nie potwierdzono utworzenia katalogu podczas instalacji. Pozostaw pliki.')
    removal.files(cfg, slug, key, folder, remove=False)
    return folder


def reconcile(core, read, cfg, slug, *, delete_files=None, confirm=None):
    """Caller owns the update guard and registry lock. Preview performs no SQL writes."""
    removal = core.removal
    require = removal.ensure
    require(delete_files is None or delete_files == slug)
    held = core._held_database_path(slug)
    require(not os.path.lexists(core.ENGINE_DB_FILE) and not core.managed_services.action_pending())
    claim = read(held, confidential=True)
    key, job = claim['project_id'], claim['id']
    require(re.fullmatch('[a-f0-9]{32}', key) and re.fullmatch('[a-f0-9]{32}', job)
            and claim['phase'] == 'ready' and claim['transport'] == 'isolated-unix'
            and claim['slug'] == slug and core.engine_database_record(claim, confidential=True) == claim)
    last = read(core.ENGINE_JOB_FILE, confidential=True)
    require(last['state'] in ('succeeded', 'failed') and stopped(job))
    if job == last.get('id') or key == last.get('project_id'):
        require(last['state'] == 'failed' and last['id'] == job and last['project_id'] == key
                and last['slug'] == slug and last['installer_uid'] == claim['installer_uid'])
    require(not any(os.path.lexists(p) for p in (
        core.site_path(slug), core.site_link_path(slug), core.pool_path(slug), core.legacy_fpm_socket(slug),
        core.isolated_site_path(key), core.CERT_DIR / (slug + '.pem'), core.CERT_DIR / (slug + '-key.pem'),
        held.parent / ('pilot-' + key), held.parent / ('db-owner-' + key + '.json'))))
    state = read(core.STATE_FILE)
    creds = read(core.SECRET_FILE, confidential=True, missing_ok=True)
    require(slug not in state)
    secret = dict(name=claim['name'], user=claim['user'], password=claim['password'],
                  reservation_id=job, project_id=key)
    require(slug not in creds or creds[slug] == secret)
    siblings = [read(p, confidential=True) for p in held.parent.glob('engine-db-reservation-*.json') if p != held]
    for row in [*state.values(), *(c for s, c in creds.items() if s != slug), *siblings]:
        require(key not in (row.get('project_id'), row.get('isolation_id'))
                and job not in (row.get('reservation_id'), row.get('isolated_database_owner'), row.get('id'))
                and claim['name'] not in (row.get('db_name'), row.get('name'))
                and claim['user'] not in (row.get('db_user'), row.get('user')))

    # The initial proof requires the original socket. Once journaled, a new
    # service incarnation must still own the exact datadir. erase_sql checks
    # all remaining schema and account stamps before resuming the saved phase.
    expected = None if 'cleanup' in claim else claim['socket_witness']
    with core._isolated_mariadb_pin(expected=expected) as (fd, _):
        datadir = removal.identity(Path(removal.sql(fd, 'SELECT @@datadir;')))
        source = dict(claim)
        if 'cleanup' in source:
            journal = source.pop('cleanup')
            require(journal['reservation'] == removal.digest(source) and journal['datadir'] == datadir)
        else:
            folder = folder_proof(removal, cfg, slug, key, held) if delete_files else None
            project = dict(db_name=claim['name'], db_user=claim['user'],
                           isolated_database_owner=job, project_id=key)
            proof = removal.database_proof(fd, held.parent, project, secret)
            journal = dict(reservation=removal.digest(source), datadir=datadir,
                           folder=folder, sql=proof, staged=slug in creds)
        sql = journal['sql']
        require(bool(journal['folder']) == bool(delete_files) and sql['credential'] == removal.digest(secret)
                and len(sql['accounts']) == 1 and sql['accounts'][0][:2] == [claim['user'], 'localhost']
                and (journal['staged'] == (slug in creds) or
                     journal['staged'] and slug not in creds and sql['phase'] == 'removed'))
        # A retry may advance phases but cannot expand the approved resources.
        revision = removal.digest({**journal, 'sql': {k: v for k, v in sql.items() if k != 'phase'}})
        if confirm is None:
            return revision
        require(confirm == revision, 'Zakres lub tożsamość zasobów zmieniły się.')
        previous = removal.digest(claim)

        def checkpoint():
            nonlocal previous
            require(removal.digest(read(held, confidential=True)) == previous)
            updated = {**source, 'cleanup': journal}
            core.write_json_atomic(held, updated)
            previous = removal.digest(updated)

        checkpoint()
        removal.erase_sql(fd, claim['name'], sql, checkpoint)
        if delete_files:
            removal.files(cfg, slug, key, journal['folder'], remove=True)
        if slug in creds:
            require(read(core.SECRET_FILE, confidential=True) == creds)
            del creds[slug]
            core.write_json_atomic(core.SECRET_FILE, creds)
        require(removal.digest(read(held, confidential=True)) == previous)
        held.unlink()
        core.sync_parent(held)


def main():
    if (os.geteuid() or not sys.flags.isolated or not sys.flags.no_site or Path(__file__) != INSTALLED
            or INSTALLED.resolve(strict=True) != INSTALLED):
        raise SystemExit('Użyj sudo /usr/bin/python3 -ISB /opt/devstack/scripts/cleanup-failed-db.py')
    for path in (INSTALLED, *INSTALLED.parents):
        if path.stat().st_uid or path.stat().st_mode & 0o022:
            raise SystemExit('Nie potwierdzono instalacji DevStack.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('slug')
    parser.add_argument('--delete-files', metavar='SLUG')
    parser.add_argument('--confirm', metavar='HASH')
    args = parser.parse_args()
    os.umask(0o077)
    sys.pycache_prefix = '/dev/null'
    sys.path.insert(0, '/opt/devstack/daemon')
    import devstackd as core
    from project_executor_sessions import update_read_lock
    from project_isolation_preflight import read_control_json
    from project_pilot import registry_lock

    with update_read_lock(), registry_lock():
        cfg = core.config()
        core.removal.ensure(cfg['dev_user'] == os.environ.get('SUDO_USER'))
        revision = reconcile(core, read_control_json, cfg, core.check_slug(args.slug),
                             confirm=args.confirm, delete_files=args.delete_files)
    if revision:
        print('Trwałe usunięcie bazy i konta SQL po nieudanej instalacji', args.slug)
        print('Usuniesz też katalog projektu.' if args.delete_files else 'Pliki projektu pozostaną na dysku.')
        print('Aby potwierdzić, powtórz polecenie z opcją --confirm', revision)
    else:
        print('Rozliczono rezerwację MariaDB projektu', args.slug)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        # Do not expose private reservation or SQL details in operator logs.
        sys.exit('Nie potwierdzono zasobów lub zakończenia operacji. Sprawdź stan i ponów z tym samym zakresem.')
