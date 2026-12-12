# Backups and recovery

Use a project-only package for source and project data, a database dump for database-only recovery, or a full WSL export for the entire environment. Store backups securely, preferably on a separate encrypted drive.

## 1. Database backup

In Ubuntu, replace `my-project` with the project's slug:

```bash
cd ~/projects/devstack-source
sudo bash scripts/backup-project-db.sh my-project
```

The script creates a compressed SQL dump and SHA-256 checksum under `~/devstack-backups`. Pause schema-changing operations during the backup.

Verify a trusted dump by restoring it into a temporary database:

```bash
sudo bash scripts/verify-project-db-backup.sh \
  ~/devstack-backups/my-project-YYYYMMDDTHHMMSSZ-XXXXXXXX.sql.gz
```

Use the actual filename reported by the backup command. An optional second argument names a table to check for restored rows. Run verification only on trusted dumps: SQL executes with local database administrator privileges.

## 2. Project-only backup and restore (Laravel + SQLite)

The Git bundle carries approved source and history. The SQLite snapshot carries database rows. Package selected untracked files and non-secret application settings separately. Paperclip state and its recovery are tracked separately in [#196](https://github.com/MrSSdev/DevStack/issues/196). [Core rollback](UPGRADING.md) restores application code and is a separate operation from project recovery.

Pause project writers so the approved commit, selected files and database represent the same recovery point. Work as the project owner. Use a new private directory on a Linux filesystem and an approved named Git ref. A Git bundle includes reachable history, so review that history for credentials before bundling it.

```bash
umask 077
package=$(mktemp -d "$HOME/project-backup.XXXXXXXX")
ref=refs/heads/backup-approved
git rev-parse --verify "$ref^{commit}" > "$package/commit"
git bundle create "$package/source.bundle" "$ref"
python3 - "$package/database.sqlite" <<'PYTHON'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

source = Path("database/database.sqlite").resolve().as_uri() + "?mode=ro"
with closing(sqlite3.connect(source, uri=True)) as original:
    with closing(sqlite3.connect(sys.argv[1])) as snapshot:
        original.backup(snapshot)
        if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite snapshot failed integrity_check")
PYTHON
install -m 0600 restore-note.txt "$package/restore-note.txt"
install -m 0600 config/restore_probe.php "$package/restore_probe.php"
(cd "$package" && sha256sum commit source.bundle database.sqlite restore-note.txt restore_probe.php > SHA256SUMS)
```

Replace the example paths with one reviewed untracked file and the specific non-secret configuration required by the app. SQLite's backup API includes committed data from WAL. Keep the directory at mode `0700` and files at `0600`. Keep the expected commit and checksums from a trusted source. Exclude `.env`, keys, tokens, service configuration, the DevStack registry, identities, ACLs and grant records.

Restore under a new unused test slug and domain. Provision Laravel dependencies from the approved lockfile and provision destination-specific configuration through the normal project setup. If existing data requires Laravel's original `APP_KEY` for decryption, restore that exact key through the existing protected secret store. Keep the key out of the package and agent access. Generate a fresh key only when the restored data does not require the original. Keep traffic and jobs off while restoring.

1. Run `sha256sum --strict -c SHA256SUMS` inside the package and verify the bundle with `git bundle verify` in the destination repository. Fetch the named ref from the bundle and compare `git rev-parse FETCH_HEAD` with the approved commit before checking it out. If a scaffold already exists, restore only the explicitly reviewed tracked paths and verify the resulting revision and files.
2. As the destination project owner, restore the snapshot to the destination SQLite database using the same backup API with the snapshot as the read-only source. Check SQLite integrity and expected rows. Restore the selected file and reviewed configuration to their explicit destination paths, and compare the bytes. Set the restored SQLite file and selected untracked file to mode `0600`. Check their mode and the restored files' UID/GID against the destination project owner and group. Confirm Git-tracked executables retain their executable bit, and check SQLite sidecars if the application creates them.
3. Use DevStack's normal project registration and isolated HTTPS activation for the new slug. Verify HTTPS with the trusted DevStack CA and confirm the application reads the restored data under its new isolated runtime identity. Verify the destination has a fresh project identity and no inherited Paperclip mapping, grant or executor permit before authorizing any work.

## 3. Full WSL backup

Save work and stop project jobs and database writes. In Ubuntu:

```bash
sudo systemctl stop nginx php8.5-fpm devstackd redis-server mariadb
sync
exit
```

In Windows PowerShell under the account that owns Ubuntu:

```powershell
wsl --terminate Ubuntu-26.04
if ($LASTEXITCODE -ne 0) { throw 'WSL termination failed.' }
$backupDir = Join-Path $env:USERPROFILE 'DevStackBackups'
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null
$archive = Join-Path $backupDir ("Ubuntu-26.04-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.tar')
wsl --export Ubuntu-26.04 $archive
if ($LASTEXITCODE -ne 0) { throw 'WSL export failed.' }
if (!(Test-Path -LiteralPath $archive) -or (Get-Item -LiteralPath $archive).Length -eq 0) {
    throw 'Backup is missing or empty.'
}
Get-FileHash -Algorithm SHA256 -LiteralPath $archive
```

Copy the archive and its checksum to secure independent storage. The on-demand hosts task can remain installed. Resume normal work by starting Ubuntu explicitly.

## 4. Verify or restore a WSL archive

Prefer an isolated test machine. Import the archive under a new distribution name and into a new directory. Keep the original distribution and backup intact. If using the same Windows host, stop the original distribution before starting the restored instance to avoid port conflicts.

```powershell
# Set $archive to the actual verified backup path.
$restoreDir = Join-Path $env:USERPROFILE 'DevStackRestoreCheck'
if (Test-Path -LiteralPath $restoreDir) { throw 'Restore directory already exists.' }
wsl --import DevStackRestoreCheck $restoreDir $archive --version 2
if ($LASTEXITCODE -ne 0) { throw 'Test import failed.' }
wsl -d DevStackRestoreCheck -u root -- /bin/sh -c 'test -f /etc/devstack/server.json && test -f /var/lib/devstack/projects.json'
if ($LASTEXITCODE -ne 0) { throw 'Restored state check failed.' }
wsl --terminate DevStackRestoreCheck
```

Verify files, project data and service startup before using a restored environment.

For a database-only restore, verify the dump, take a fresh backup of the target database and restore to the reviewed target schema. Preserve the managed database accounts and project configuration.

Full exports contain credentials, project files and CA private keys. Keep them confidential.

[WSL command reference](https://learn.microsoft.com/en-us/windows/wsl/basic-commands) · [Updating](UPGRADING.md) · [Security](../SECURITY.md)
