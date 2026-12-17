# Updating DevStack

Update the web application and Windows widgets separately. Save work and prepare [backups](BACKUP-RESTORE.md) before deployment.

## DevStack application

For an existing Paperclip installation keep the server, PostgreSQL state,
owner and organization settings in place. After updating Core, use
`bash extensions/devstack-tools/update.sh` for the matching Tools release.
The [optional server installer](../extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation)
is for the first installation. Ordinary Tools upgrades, rollback and
uninstall leave the server and its credentials intact.

In Ubuntu as your ordinary developer account:

```bash
cd ~/projects/devstack-source
git status --short
git pull --ff-only
bash scripts/update.sh
```

Use a clean tracked working tree on `main`. The updater checks and builds the source, deploys the application, keeps a protected previous-code backup and verifies the services. Project data, databases and certificates are preserved.

Verify the result:

```bash
for unit in nginx php8.5-fpm devstackd devstack-notifications.timer; do
    systemctl is-active "$unit"
done
sudo nginx -t
sudo php-fpm8.5 -t
```

For the hostname cutover, [update the existing Windows Hosts Event Sync task](INSTALL-WINDOWS-WSL.md#5-update-windows-hosts-integration) to the matching release before opening the panel. Open https://devstack.local in a normal Windows browser tab and sign in. If the new address does not open, use the [host synchronization and trust checks](TROUBLESHOOTING.md), not a manually added alias. If you use Widgets, [update the Windows MSIX](../windows/widgets/README.md#updating) from the matching reviewed Windows bundle. If you use the PWA, [install the app from the new address](NOTIFICATIONS.md#install); the update does not move your old PWA pin.

### Upgrade to a reviewed Core commit

Use `bash scripts/update.sh --expected-sha FULL_SHA` for a reviewed, full
40-character commit SHA. On `main`, the updater fetches the configured
upstream and requires its tip to equal that SHA before fast-forwarding. On
the existing supported test branches, it checks the selected commit locally.
A mismatch stops before the build, notification update or Linux deployment.
The build must record the expected clean Git revision, and the Linux staging
step checks that revision and the payload hashes before changing live Linux
files or restarting services. `--windows-local-notifications` can accompany
the SHA option when opting in. With no SHA supplied, the normal update command
uses its usual fast-forward and deployment behavior.

Before pausing the notification timer or changing the Windows launcher, the
updater checks the installed source as the ordinary operator. If the inventory
is unreadable or the check refuses an entry, review the installed release before
retrying. The deployment step repeats the source check under its own locks.

If you use the [optional Paperclip recovery launcher](../integrations/paperclip/owner-recovery.md),
verify its SHA-256 and mode before and after the update. Core preserves mode
`0755` for an identical, protected copy of a recognized launcher. The updater
in `36e44f2` and earlier releases does not recognize the launcher from #246.
Use an updater that includes its digest. If the launcher already lost its
executable mode, follow the reviewed installation procedure for that file.
After switching Paperclip packages, check that `working_directory` and
`module` in the protected recovery configuration match the active service
and the verified module digest. Sign in to DevStack with a password and check
**Ustawienia → Dostęp → Konto Paperclip** without resetting the account.

For an existing installation whose source checkout predates the flag, first
verify and advance the source checkout while the installed Core remains in
service. Use the full SHA independently confirmed by the owner for the tip of
upstream `main` and the standard GitHub `origin` URL. Run this as the ordinary
Ubuntu developer:

```bash
(
    set -e
    expected='PASTE_REVIEWED_FULL_SHA'
    [[ "$expected" =~ ^[0-9a-f]{40}$ ]]
    cd ~/projects/devstack-source
    test "$(git branch --show-current)" = main
    test -z "$(git status --porcelain)"
    case "$(git remote get-url origin)" in
        https://github.com/MrSSdev/DevStack.git|https://github.com/MrSSdev/DevStack|git@github.com:MrSSdev/DevStack.git|ssh://git@github.com/MrSSdev/DevStack.git) ;;
        *) echo 'Review the origin URL before upgrading.' >&2; exit 1 ;;
    esac
    test "$(git rev-parse --symbolic-full-name '@{upstream}')" = refs/remotes/origin/main
    fetched="$(
        set -e
        git_dir="$(git rev-parse --absolute-git-dir)"
        pin_dir="$(mktemp -d "$git_dir/devstack-pin.XXXXXXXXXX")"
        pin_ref="refs/worktree/devstack-pin/${pin_dir##*/}"
        pin_owned=0
        pin_sha=''
        cleanup_pin() {
            local status=$? ref_sha
            if [[ "$pin_owned" -eq 1 ]] && ref_sha="$(git rev-parse --verify -q "$pin_ref")"; then
                git update-ref --no-deref -d "$pin_ref" "${pin_sha:-$ref_sha}" || status=1
            fi
            rmdir -- "$pin_dir" || status=1
            exit "$status"
        }
        trap cleanup_pin EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        git update-ref --no-deref "$pin_ref" "$(git rev-parse --verify HEAD)" ''
        pin_owned=1
        git fetch --no-tags --no-write-fetch-head --refmap= origin "+refs/heads/main:$pin_ref" >&2
        pin_sha="$(git rev-parse --verify "$pin_ref^{commit}")"
        printf '%s\n' "$pin_sha"
    )"
    test "$fetched" = "$expected"
    git merge --ff-only "$expected"
    test "$(git rev-parse --verify HEAD)" = "$expected"
    bash scripts/update.sh --expected-sha "$expected"
)
```

Use this sequence once the reviewed commit containing the flag is available at
the approved upstream tip. The fetch uses a private temporary ref so another
fetch in the same checkout cannot replace the revision being verified.
Fetching and fast-forwarding only change source.
The last command runs the updater from that reviewed commit against the old
installation. If the upstream advances before that command fetches again, the
updater stops and the installed Core stays in service. After a failed Linux
deployment and automatic rollback, confirm the intended upstream SHA before
retrying the pinned command. Keep the protected backup and verify the full
deployed SHA in the dashboard footer after success.

### Core version and deployed revision

`frontend/package.json` defines the Core semver. Update it and the matching `frontend/package-lock.json` entries together when intentionally cutting a release. Use a patch for compatible fixes, a minor for release-worthy features or a documented pre-1.0 compatibility change, and a major for a new stable compatibility contract. Ordinary deployments keep the semver and acquire the build's commit automatically.

The Ubuntu build records the clean Git SHA and hashes the application files and generated assets. A modified checkout is labeled as modified. An exported tree with no verifiable Git checkout builds with an unknown revision. The first-install package retains the verified commit in its Git bundle, including for offline checkout. The installer and updater validate the payload and publish the version alongside it in `/opt/devstack/core-release.json`. The live HTTPS check compares the served record with the staged release. Checking out or pulling source without deploying keeps the active version. A failed upgrade restores the previous record with the working application. Older installations without a record report an unknown version when queried by the current panel.

In the footer, open the Core version to see the full SHA. After a successful deployment compare it with `git rev-parse HEAD` from the exact checkout used for the build. The Tools extension reports its own installed version in **Tools**.

### Optional project database and cache services

The application state remains in the existing protected JSON files and SQLite journals; there is no format migration and no change to existing project databases, certificates or preferences. MariaDB and Redis are optional project services. An ordinary update neither starts, stops, enables, disables nor installs them.

The updater recognizes the previously shipped DevStack helper units and saves a protected copy at `/var/backups/devstack/update-*/devstackd.service.before`. The current unit starts Python with `-B -X pycache_prefix=/dev/null` and omits the former MariaDB dependency. An unfamiliar unit definition or an effective override that changes the helper command or reintroduces an optional service dependency stops the update. The compatible unit stays active after an aborted swap or a code rollback. This lets the previous daemon start from source and keeps optional database services stopped if they were stopped before the update.

Operations requiring MariaDB (create/delete of managed MariaDB projects, database connection checks, dump and restore verification) explicitly require an installed, running MariaDB. Start it yourself if needed; a stopped or missing service is not an error for the dashboard, SQLite projects, hosts synchronization or notification history.

The optional-database and cache change alone does not require reinstalling the Windows MSIX. The hostname cutover uses the matching Windows bundle described above. Existing installed v1/v2 bridge contracts and state files are preserved when MariaDB/Redis are installed but stopped. If deploying on a core-only machine or removing the server packages entirely, use a matching updated service-integration bundle: the v1 reader now accepts explicit missing-unit responses while v2 omits unavailable services. Do not treat a missing bus response as a stopped service.

If local Windows notifications are already enabled, the same update also
refreshes their Windows launcher using the existing opt-in marker. Run
from the signed-in Windows user's ordinary Ubuntu session with WSL Interop
available. No extra flag is needed for subsequent updates; an installation
without the opt-in marker remains unchanged unless explicitly requested with
`--windows-local-notifications`. See [local notifications](LOCAL-WINDOWS-NOTIFICATIONS.md)
for setup and rollback. Local WinRT is the intended system delivery path;
no browser Web Push subscription or Internet delivery is required.
The Windows notification and Linux code deployments
are separate stages; an error is reported rather than silently skipping an
enabled component.

## Optional local mail

A normal DevStack update neither installs nor replaces Mailpit. If you want the
local mailbox, use [the separate one-time installer](LOCAL-MAIL.md). Captured
messages, project mail settings and the required web/helper services are independent of
this optional service. Its first-install script refuses to overwrite an
existing installation; a future Mailpit version upgrade requires a reviewed
upgrade procedure.

## Windows widgets

Download and extract the complete matching `DevStack-Windows-Widgets-x64` bundle from [GitHub Actions](https://github.com/MrSSdev/DevStack/actions/workflows/widgets.yml).

Run in Windows PowerShell as Administrator under the WSL-owning account:

```powershell
$dir = "$env:USERPROFILE\Downloads\DevStack-Windows-Widgets-x64"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$dir\Install-Widgets.ps1"
if ($LASTEXITCODE -ne 0) { throw 'Widget update failed.' }
Get-AppxPackage -Name 'MrSSdev.DevStack.Widgets' | Select-Object Name, Version, Status
```

The installer verifies the matching signature and package and updates in place. Follow its prompt: open **Win + W** once, wait until the cards begin loading or show content, close the panel, then press Enter. It performs the final process reset automatically. Reopen Win+W and verify both cards. The additional reset is deliberately tied to first initialization, not a guessed delay.

If a release also requires a service integration update, use `Install-Widgets.ps1 -UpdateServiceIntegration` while Ubuntu is already running. This invokes the bridge installer with `-SkipFrontend` before the final reset; existing WSL telemetry is unchanged. For deferred or noninteractive setup, use `-DeferFirstOpenReset`, then run `Complete-WidgetUpdate.ps1` once in the interactive Windows session. Keep existing Linux integration settings otherwise.

The footer reads the MSIX registered for the signed-in, standard Windows account backing WSL Interop. The Linux helper runs a fixed, timed `Get-AppxPackage` probe under the configured developer account while DevStack is running. It refreshes roughly every two minutes. The browser only reads a cached result. A successful empty query is shown as **niezainstalowane**. Failure, blocked Interop or an elevated Windows token shows **odczyt niedostępny**. A snapshot older than three minutes shows **odczyt nieaktualny**. This read works with an existing Widgets installation and is independent of the notification opt-in.

For installation and setup, see the [widget guide](../windows/widgets/README.md).

### Windows and WSL acceptance for #61

After review and green CI on `main`, use the existing Ubuntu 26.04 WSL2 install on ASUS and the ordinary signed-in Windows account. Run the normal Core update, then compare the footer and full SHA with the deployed build and PowerShell output.

```powershell
Get-AppxPackage -Name 'MrSSdev.DevStack.Widgets' | Select-Object Name, Publisher, Version, Status
```

Open the panel in Edge and in the installed PWA at tablet and narrow widths. Expand the SHA and confirm that the footer wraps and still shows `PHP 8.5 · localhost`. If an independent Widgets update is planned, compare the version again after the next probe with the same Core still deployed. Use a disposable Windows account/runner for absent package, read failure and expiry cases. The Linux upgrade and rollback fixtures run on disposable runners. The separate local [#59 acceptance](https://github.com/MrSSdev/DevStack/issues/59) passed and the issue is closed.

## Windows hosts integration

To update the installed synchronization task, follow the [Windows hosts update](INSTALL-WINDOWS-WSL.md#5-update-windows-hosts-integration).

## Recovery

Previous application code is stored under `/var/backups/devstack/update-*/installed`. The widget frontend setup keeps its previous index under `/var/backups/devstack/widget-frontend-*`. Review the updater result and affected files before restoring a backup.

See [troubleshooting](TROUBLESHOOTING.md) and [backups and recovery](BACKUP-RESTORE.md).

## Framework installer access after upgrade

An upgrade does not alter the panel's authentication mode. A passwordless
panel keeps framework operations disabled until a local administrator opts in
using the command in [Security](../SECURITY.md). Existing authenticated
installations do not need this step. The policy is stored under /etc/devstack,
not in the versioned source or the browser, so subsequent updates retain it.

### Native provider for Beta 1

Use this procedure only on an enrolled two-channel installation using
the pinned local Native package. New installations include the updated
driver. Keep a verified backup of Core, project files and databases,
Paperclip data and the protected provider directory. Record mapped
projects and their exact profiles and services. Drain work and close
Paperclip admission before updating. Confirm no active sessions. Release
idle permits through the session controller for the update, preserving
the recorded access settings. Do not remove mappings or re-enroll agents.

Update Core at the verified SHA above. Wait for the updater to finish.
Keep DevStack admission closed and allow the separate Paperclip idle
maintenance window to end. TLS, Paperclip, its database, devstackd and the
Native socket must be running. For an existing pre-beta provider,
verify the Beta 1 Native artifact against the release checksums, extract
it into an empty directory and run the following there. The Python helper
must match the reviewed release. Stage only those three files.

```bash
sudo install -d -o root -g root -m 0700 /opt/devstack-paperclip-upgrade
sudo install -o root -g root -m 0600 upgrade_provider.py worker.js manifest.js /opt/devstack-paperclip-upgrade/
cd /opt
sudo /usr/bin/python3 -ISB /opt/devstack-paperclip-upgrade/upgrade_provider.py check
sudo /usr/bin/python3 -ISB /opt/devstack-paperclip-upgrade/upgrade_provider.py install
sudo /usr/bin/python3 -ISB /opt/devstack-paperclip-upgrade/upgrade_provider.py check
```

Install only when the first check reports the previous provider without
a fresh workspace version. Expect version 1 and two idle channels after
installation. The helper verifies the existing local registration, saves
the previous pair under `/var/backups/devstack/paperclip-provider-before-beta1`
and requests one local plugin upgrade. Paperclip's stored manifest and
worker health are required. The server bundle, identities, Runner and
connection settings stay in place. Reopen admission and verify the
original access settings and restored grants before starting a task.

If activation is unconfirmed keep admission closed. Check for an operation
still in progress. Once idle, restore the pinned pair **before** rolling
back Core. Never uninstall the provider, erase Paperclip data or repeat
an uncertain write. The restore action also handles an activation error.

```bash
sudo /usr/bin/python3 -ISB /opt/devstack-paperclip-upgrade/upgrade_provider.py restore
sudo /usr/bin/python3 -ISB /opt/devstack-paperclip-upgrade/upgrade_provider.py check
```

Expect the previous provider without a fresh workspace version and both
channels. Preserve fresh attempts and their receipts. Use the reviewed
[Core recovery process](BACKUP-RESTORE.md) for the corresponding previous
release. Check the original project and account state before reopening.
