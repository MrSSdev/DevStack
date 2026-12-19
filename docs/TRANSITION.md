# Moving from Beta 1 to standalone DevStack

The review branch is `codex/standalone-devstack`. Until it is accepted, the default branch and [Beta 1](https://github.com/MrSSdev/DevStack/releases/tag/v0.2.0-beta.1) still contain the earlier product. Always inspect the exact candidate and its checks.

## Why this base

The tree starts from [#29 at 88dbba4](https://github.com/MrSSdev/DevStack/commit/88dbba46d3a90e3a13694aaefe4173d8da5201cc). The branch retains [the Beta 1 commit](https://github.com/MrSSdev/DevStack/commit/ff9a35d4c2f47ee39e7eb70157420bcca8c4704b) in its ancestry. The earlier implementation brings back normal PHP-FPM pools, a developer-owned application tree, system MariaDB and ordinary project creation. The existing public-directory ACL for Nginx, restricted dashboard account, service hardening and mail preview protections remain necessary.

| Candidate | Recorded acceptance and differences |
| --- | --- |
| [#26](https://github.com/MrSSdev/DevStack/pull/26) | 5/5 checks, optional service status. Missing later CA and notification work. |
| [#27](https://github.com/MrSSdev/DevStack/pull/27) | 3/3 checks. Added shared browser tooling that is outside this scope. |
| [#28](https://github.com/MrSSdev/DevStack/pull/28) | 6/6 checks. Added WSL CA trust and notification fixes. |
| [#29](https://github.com/MrSSdev/DevStack/pull/29) | Common operation feedback, notification history and acceptance on WSL. Recorded [CI](https://github.com/MrSSdev/DevStack/actions/runs/46010865032), [mail](https://github.com/MrSSdev/DevStack/actions/runs/46010864855), [services](https://github.com/MrSSdev/DevStack/actions/runs/46010864832) and [17 browser tests](https://github.com/MrSSdev/DevStack/actions/runs/46010864739) passed. |
| [#30](https://github.com/MrSSdev/DevStack/pull/30) and later | First project isolation contract and probe, followed by dedicated execution and automatic provisioning. |

Counts come from contemporary acceptance records. Historical runs are no longer all available through the checks API. The comparison with Beta 1 covered 476 changed files. Selected later work includes the Windows tree and widget packaging, version diagnostics, local HTTPS dashboard, authentication and session changes, pinned builds, service watchdog, local Git, scoped SQL backups and restoration, Mail CLI and notifications. The old browser and assistant management layers are excluded.

## Before changing a machine

1. Stop project jobs and writes. Make and independently verify [database dumps and a private WSL backup](BACKUP-RESTORE.md). Keep a copy of the exact old source and Windows packages. A code backup does not include project data.
2. Check any external consumers of `/opt/devstack-tools`. Move browser dependencies out of that tree first. Test their own browser with its native sandbox, CLI paths, and permitted local connectivity. Keep the existing Tools release selected until all consumers are ready. The Core update does not switch Tools.
3. Review the installed services, overrides, timers, sudoers and custom sites. The updater recognizes the stock Beta 1 dashboard and retires only its legacy private site and DevStack-owned bridge units. The independent `paperclip.local` virtual host, certificates and process remain under their existing owner. The Windows inventory always includes `devstack.local` and `paperclip.local` on loopback alongside registered `.test` domains. Manual hosts aliases take precedence. DNS alone cannot provision a separate HTTPS endpoint.
4. From a clean candidate checkout under `~/projects/devstack-source`, run the preflight. It reads state without activating services.

```bash
sudo python3 -I -S scripts/transition.py check
```

An active installation job, a pending database reservation, a deletion in progress or a managed legacy runtime blocks the update. Do not edit the registry to bypass the check. For a legacy isolated project, keep Beta 1 running in the source environment. Export its application files, environment, uploads, database and private certificates. Rehearse a separate clean installation, import the source, supply a new standard database account and transfer the data with the original application's trusted export procedure. Verify schema, row counts, application access, mail and HTTPS before retiring the old machine. **There is no automatic conversion of those runtimes.**

## Apply and verify

For a review installation, compare `git rev-parse HEAD` with the reviewed 40-character SHA and supply the reviewed value to the updater. Use a disposable machine first.

```bash
git status --short
git rev-parse HEAD
bash scripts/update.sh --expected-sha "$REVIEWED_SHA"
sudo python3 -I -S /opt/devstack/scripts/list-domains.py --panel-domains-v2
sudo nginx -t
sudo php-fpm8.5 -t
systemctl is-active devstackd devstack-notifications.timer
```

Save the printed update backup path. Check the original project's HTTPS page, database connection, login, credentials, preferences and notification history before enabling new work. Compare the CA fingerprints and verify any other local HTTPS sites. The project registry, protected credentials, application files, existing SQL servers and SQLite journals stay in place. Check the [Windows launcher and widget versions](UPGRADING.md) separately.

Once consumers have moved, run `bash extensions/devstack-tools/update.sh` as the developer. Check `/opt/devstack-tools/bin/devstack-mail status --json`. Review existing projects with mail enabled and use **Odśwież instrukcję** in each to publish the current guide. No bulk rewrite of user files takes place.

## Project lifecycle

Use **Nowy projekt** for a new application or an import. For import, select **Bez frameworka**, specify the folder already under `~/projects` and its relative public directory. Keep database creation off when preserving an existing `.env`. Choose Laravel for a new scaffold, including Livewire with Flux and Tailwind, and select SQLite or MariaDB. Laravel runs its own migrations. The system MariaDB service uses TCP on `127.0.0.1:3306`, a separate schema and a randomly credentialed account per managed project. New local environments get project-specific Redis and cache prefixes unless already configured. Never issue server-wide flushes on a shared Redis server. Prefixes prevent accidental key collisions and confer no authorization.

Only import trusted code. PHP pools share the developer identity. Back up existing configuration first and review the private `.env` and Git exclusions before committing files. Clear a cached Laravel configuration with `php artisan config:clear`. Follow the [mail instructions](LOCAL-MAIL.md) and check a unique recipient. Removing a project unregisters it and removes the managed site, PHP pool, project certificate and confirmed managed database. Its source directory stays on disk by default. Permanent directory removal requires a password-authenticated session, a separate checkbox and a second typed confirmation. A changed registration or directory invalidates the confirmation. Back up files and SQLite data first.

## Rollback and removal

A failed Core deployment invokes automatic recovery. For a **successful** deployment, before changing the registry, run the following from the reviewed candidate checkout, substituting the exact directory printed during the update.

```bash
sudo bash scripts/rollback.sh /var/backups/devstack/update-XXXXXXXX
```

The helper checks the deployed version and registry digest and restores the previous installed code, dashboard routing and saved units. Recheck HTTPS and the timer. The helper does not rewind application data, Windows packages or subsequent changes. If state has diverged, stop writes and rehearse the verified full backup under another distribution name. Keep the current machine intact until acceptance. If Tools were switched separately, use `sudo bash extensions/devstack-tools/publish.sh rollback`. Keep the older Windows package for its own rollback.

`sudo bash scripts/uninstall.sh --confirm` removes standalone Core and saves its files under a protected `uninstall-*` directory. The operation retains existing project hosting, data, TLS material, Mailpit, Tools, shared services and Windows components. Remove optional components separately only after checking consumers. An uninstall is not a factory reset.
