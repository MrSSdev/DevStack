# DevStack

**Local PHP development environment for Windows 11 and Ubuntu on WSL2.**

Manage development projects, web servers, databases and local HTTPS from one web dashboard. DevStack uses Nginx, PHP-FPM 8.5 and mkcert, with optional MariaDB and Redis for application projects and optional Windows widgets for quick access and service management. Its own project registry, credentials, preferences and installer state are local JSON files; notification history and service receipts use SQLite. The dashboard, local state and Windows integration do not require a running MariaDB or Redis server.

## Features

- Project management with local `.test` domains, configurable document roots and individual PHP-FPM pools.
- Local HTTPS certificates and automatic synchronization of managed Windows hosts entries.
- MariaDB databases, per-project accounts and connection tests.
- Nginx configuration management with syntax validation.
- Dashboard service status and control, including persistent autostart for optional services. The visible service views read a lightweight authenticated systemd snapshot approximately every two seconds and immediately on returning focus, independently of the normal full project refresh; the extra status polling pauses when the page is hidden. The Autostart badge reflects the boot setting, independently of the running state. Click an optional service to enable or disable its systemd autostart without starting, stopping or restarting it. Nginx and PHP-FPM always start with DevStack and their autostart cannot be disabled from the dashboard.
- Optional local [Mailpit inbox](docs/LOCAL-MAIL.md) inside DevStack, with per-project test SMTP configuration.
- Optional [Paperclip project sharing](docs/PAPERCLIP-ADMIN.md#share-or-change-one-project) through DevStack Tools, with local session history, Stop and revocation in Core.
- [Qwen server controls](docs/LOCAL-AI.md) for a configured Windows llama.cpp installation.
- Two Windows 11 widgets: **Ubuntu** for WSL controls and resource readings, **DevStack** for service monitoring, restarts and project shortcuts.
- Application updates and database backup utilities.

## Requirements

Windows 11, WSL2 with Ubuntu 26.04 and systemd, an Ubuntu account with sudo access, and Windows administrator access for initial integration. Frontend builds require Node.js and npm. Use the Linux filesystem for project files.

## Quick start

For a first installation, run [**DevStack - First Installation Package**](https://github.com/MrSSdev/DevStack/actions/workflows/first-installation.yml) on `main`, download `DevStack-First-Installation-x64` and follow the included `START-HERE.md`. It contains a matching Git source bundle, Windows integration, signed optional widgets and optional local notification launcher. See [the complete guide](docs/FIRST-INSTALLATION-PACKAGE.md). The manual source-clone installation below is also supported.

In Windows PowerShell as Administrator, install Ubuntu if needed:

```powershell
wsl --install -d Ubuntu-26.04
```

Open Ubuntu, create your developer account, then run:

```bash
sudo apt update
sudo apt install -y git ca-certificates
mkdir -p ~/projects
git clone https://github.com/MrSSdev/DevStack.git ~/projects/devstack-source
cd ~/projects/devstack-source
bash scripts/bootstrap-ubuntu.sh
```

Follow the authentication prompt. Review privileged installation scripts before running them.

Complete the [Windows integration](docs/INSTALL-WINDOWS-WSL.md#3-windows-integration) to configure local certificate trust and domain synchronization. With Ubuntu running, open **https://devstack.local** on a fresh or successfully migrated installation. Your existing project `.test` addresses do not change.

For existing installations, follow the [update guide](docs/UPGRADING.md).

## Optional DevStack Tools

[DevStack Tools](extensions/devstack-tools/README.md) provides shared Playwright Test, Playwright CLI, and DevStack Mail. Install, update, roll back, or remove it from the Ubuntu terminal. The optional Tools view shows active versions, instruction previews, project links, and automations. DevStack can attach applicable instructions to registered projects and keep their content current from the active release. See the [extension contract](docs/EXTENSIONS.md) for publishing and ownership details.

## Windows widgets

Install the optional widget package using the [widget guide](windows/widgets/README.md). Open **Win + W** and add the two cards separately.

| Widget | Functions |
| --- | --- |
| Ubuntu | Start and stop Ubuntu; view CPU, RAM, disk usage and uptime. |
| DevStack | Check Nginx, PHP-FPM, MariaDB and Redis; view response times and memory; restart individual services; open project screens. |

Readings refresh while the panel is open. Start Ubuntu explicitly when you want to work.

## Daily use

Create a project in the dashboard. The folder identifier follows the project name as you type, and the local .test domain follows the identifier. Either field can be edited independently and restored to automatic generation. Choose the document root, HTTPS and optional database. Open the generated URL in your browser. Use the project settings to manage its server configuration. Operation feedback is shown in shared shadcn/Base UI toast notifications, visible across views and while scrolling. Installer progress cannot be dismissed and has no timeout; its existing toast becomes a six-second success notice only after the server confirms completion. Installer failures stay until dismissed so their log details remain available. Other short success and error notices expire automatically and pause on hover/focus. Confirmations and service-state indicators remain in their original controls. Save your work before stopping Ubuntu or restarting services.

See [project databases and removal](docs/PROJECT-DATABASES.md) for automatic transport selection, Windows and WSL owner access, SQL objects and retry after interrupted deletion.

## Installable app and notifications

Install the DevStack PWA from **https://devstack.local** in Windows Edge. It uses the same authenticated panel, with its own Start/taskbar icon and window. [Install the PWA from the new address](docs/NOTIFICATIONS.md#install) after a hostname migration.
The header bell opens the local event history. Read, delete individual
entries or clear all without touching projects or Mailpit. Toasts continue
to show operation progress; new mail and service failures also appear when
the panel is open. See [Notifications and PWA](docs/NOTIFICATIONS.md).

For system notifications after the last panel window closes, use the
[local Windows (WinRT) transport](docs/LOCAL-WINDOWS-NOTIFICATIONS.md).
It is an explicit one-time opt-in via `bash scripts/update.sh --windows-local-notifications`;
subsequent ordinary updates preserve it. No Internet connection, Web Push,
browser subscription or external notification provider is required.
After the hostname migration, new Windows notifications open the exact
`https://devstack.local` destination, including the requested screen or event.
Existing PWA pins or old Windows notifications are not rewritten.
Without opt-in, the local history and panel toasts remain available.

## Local test email (optional)

Install Mailpit once in Ubuntu from a reviewed checkout:

```bash
cd ~/projects/devstack-source
sudo bash scripts/install-mailpit.sh
```

Open **E-mail** in DevStack to read, preview isolated styled HTML (including bounded inline images), search, download attachments and delete individual or selected captured messages. Remote HTTPS images are blocked until explicitly enabled for the message. Clearing the entire inbox requires explicit confirmation. Select **Lokalna poczta testowa** when creating a new project to configure its PHP-FPM mail transport and, for Laravel, its private `.env` SMTP settings. Existing projects are never changed automatically. See [Local test email](docs/LOCAL-MAIL.md) for limits, manual configuration and service management.

## Framework installers

Create a plain site without a managed database or choose Laravel and an available frontend technology. The official installer supports conditional options for built-in authentication or no authentication, Livewire components, teams, testing, Boost and npm. [WorkOS is temporarily unavailable](framework-installers/laravel/README.md#workos-availability) while the official starters require a package affected by GHSA-f4x3-g53q-m249. Existing projects are unchanged.

The framework determines the public directory. Manage the official installer in Settings. Laravel requires Composer, PHP, Node.js 20.19+ on 20.x or 22.12+, and npm 11+. Installers require panel authentication or a separate, explicit administrator opt-in for passwordless local use (see [Security](SECURITY.md)).

For Laravel choose SQLite or MariaDB. [New MariaDB projects](docs/PROJECT-DATABASES.md) require HTTPS and isolated PHP. Existing TCP projects retain their connection settings. The official installer creates a fresh directory and runs its normal initial migrations on the selected database. DevStack stores the generated MariaDB connection in the private `.env` and configures hosting. DevStack never runs extra migrations. Existing source directories are never overwritten. Long operations continue independently
of the web request, and interrupted jobs retain files for review. See the
[adapter contract](framework-installers/README.md) for the workflow and acceptance tests.

## Working with Paperclip

On a new Ubuntu 26.04 WSL2 host, install password-protected Core and use the
[fresh Tools installation](extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation)
to prepare Paperclip, its local owner, DevStack Native and two execution
channels. Ordinary Tools updates leave the server and its users in place.

Open [Rozszerzenia → Paperclip](docs/PAPERCLIP-ADMIN.md) in DevStack.
The header works like Tools. **Przegląd** shows local runs and Stop.
**Organizacje**, **Połączenia AI**, **Agenci**, **Historia** and
**Ustawienia** keep the same selected organization.
Connect the owner account, create or select an organization, then confirm
Native enrollment separately. Authorize a personal or shared subscription
in the official Paperclip flow. Use **Agenci → Dodaj agenta** for a new
Codex agent or the existing Qwen Process profile. For a saved Codex draft,
choose [Dokończ konfigurację](docs/PAPERCLIP-ADMIN.md#finish-an-existing-agent-draft)
from that agent's menu. No project is required. Check approval, qualification
and task outcomes separately. For Claude, select Anthropic subscription
or API key and save a [held Paperclip draft](docs/PAPERCLIP-ADMIN.md#other-paperclip-adapters).
Native execution support currently covers the Codex subscription profile.

With the integration enrolled and Tools 0.4.0 or newer installed, choose
**Udostępnij w Paperclip** during project creation or **DevStack Tools →
Paperclip** in an existing eligible project. Sharing starts off. Choose an
organization by name, create the matching project or select an existing one,
then confirm the access limit and optional services together. Paperclip
manages agents, roles, instructions, models and tasks. Sharing starts no work.
Tools 0.4.1 adds the [GitHub section](docs/EXTENSIONS.md#project-cards)
on matching Core. To use it, connect a GitHub App under **Rozszerzenia →
GitHub** and assign repositories under **DevStack Tools → GitHub** in the
project. Select read access or choose how to authorize writes. A local Git
repository is optional and can also be initialized later. Connecting the
app and enabling local Git do not publish files.

Use **Rozszerzenia → Paperclip** to check local execution, stop a run or
block local access. Use **Rozszerzenia → llama.cpp** to [add or remove a
launcher](docs/LOCAL-AI.md#asus-launcher), start one local model or open
a prefilled **Dodaj do Paperclip** form.
For conversations, open Agent Chat in Paperclip. For changes to a checkout,
assign a task in the linked Paperclip project.

After restarting WSL or Core, check access in **DevStack Tools → Paperclip**.
Core can [restore a previously activated grant](docs/PAPERCLIP-ADMIN.md#after-a-wsl-restart)
after verifying cleanup, the same project and scope. Older grants without an
activation receipt require explicit confirmation. No task is replayed.

## Documentation

- [Installation and Windows integration](docs/INSTALL-WINDOWS-WSL.md)
- [Windows widgets](windows/widgets/README.md)
- [Updating](docs/UPGRADING.md)
- [Local test email](docs/LOCAL-MAIL.md)
- [Local HTTPS certificate trust](docs/WINDOWS-CA.md)
- [Backups and recovery](docs/BACKUP-RESTORE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Security](SECURITY.md)
- [Current project access and isolation decisions](docs/PROJECT-ISOLATION-AI.md#current-paperclip-decisions)
- [Local Git, GitHub CLI and project repository access](docs/PAPERCLIP-GITHUB.md)
- [DevStack Tools and project cards](docs/EXTENSIONS.md#project-cards)

Use DevStack for trusted local development. Keep credentials, certificate keys and backups private.

MIT — [LICENSE](LICENSE).

## Managed services and Windows widget selection

The dashboard lists every installed service in the root-owned `daemon/service-catalog.json` registry (including optional Mailpit). Click a service to start, stop or restart it after confirmation. Stopping Nginx/PHP-FPM also stops the dashboard; recover in Ubuntu with `sudo systemctl start nginx php8.5-fpm` or use the widget's existing restart action when available. The panel queues one delayed systemd action; an accepted request is not proof of success. Do not run updates or create projects while changing core services.

Settings → Widżety → Widżet DevStack w Windows saves the selected services independently of the dashboard. Widget 0.5.0.0 reads the selection through the existing authenticated read bridge and retains the original default four tiles; extra tiles scroll. New managed services are added to the registry, not arbitrary systemd services. The original 0.5.0.0 transition requires both the MSIX and service integration update, after the normal Linux updater. Use the matching `Install-Widgets.ps1 -ExpectedUserSid ... -DeferFirstOpenReset` in elevated Windows PowerShell, then run `Install-DevStackWidget.ps1 -SkipFrontend` separately in ordinary PowerShell if integration needs updating. Complete the guided first-open reset afterwards. Later package-only updates do not repeat integration unless required. Never replace a newer dashboard with a static frontend from an older Windows bundle. WSL telemetry and lifecycle are unchanged.
