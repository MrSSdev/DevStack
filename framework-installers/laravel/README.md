# Laravel

## Official tool

DevStack uses the official Laravel Installer from Composer's global package
`laravel/installer` for the developer. Settings can check, install and update
the tool. There is no custom fork, patched vendor file or duplicated installer
implementation. PHP CLI, Composer, Node.js 20.19+ (20.x) or 22.12+, and npm 11+
are required.

The adapter invokes the ordinary official command in the Linux projects
directory with a fresh identifier and reviewed non-interactive options:

```sh
laravel new example --no-interaction --no-ansi --database=sqlite --pest --npm --no-boost
laravel new example --no-interaction --no-ansi --database=mariadb --pest --npm --no-boost --livewire
```

## Discovering starter kits

The dropdown is not a maintained list of kit names. The adapter invokes the
installed binary as the developer:

```sh
laravel help new --format=json --no-interaction --no-ansi
```

Symfony Console supplies the command definition. The adapter recognizes
value-less switches described by the installer as "Install the ... Starter Kit"
and offers only frontend technologies: Blade (no additional scaffolding)
and each recognized first-party stack. In Installer 5.33.0 this yields Blade,
React, Svelte, Vue and Livewire, without duplicate authenticated/blank entries.
Application authentication is a separate conditional option. Existing
projects retain their saved starter-kit IDs and labels, including historical
`blank-*` IDs; no existing project is migrated or recreated. Status is read when opening/selecting the framework
form, manually refreshing it, and after an installer job; the server and
worker validate the choice again before installation. There is no periodic
background discovery or network lookup for this list.

The JSON help is official, but its descriptions are not a dedicated stable
starter-kit schema. If the option metadata changes incompatibly, discovery
fails closed while the installer version and maintenance remain available.
Do not forward arbitrary flags or package URLs. Community starter kits
(`--using`) are unbounded external package choices and are not automatically
listed.

## Installer options

The adapter publishes conditional fields only when the installed CLI exposes
the corresponding switches. Symfony's help does not describe interactive
dependencies, so the Laravel adapter mirrors the reviewed upstream rules
(v5.33.0); it never parses terminal screens or patches vendor code.

- React, Svelte, Vue and Livewire support built-in Laravel authentication
  (default) or no authentication (`--no-authentication`, selects the official
  blank kit), according to available switches. Blade does not add
  authentication scaffolding and has no authentication selector. These
  choices do not change the DevStack dashboard's login policy.
- Livewire with built-in authentication: single-file components (default)
  or stand-alone classes (`--livewire-class-components`).
- Built-in authenticated kits with single-file components when applicable:
  optional Teams (`--teams`). The official interactive installer does not
  ask for Teams with WorkOS, blank kits or class-based Livewire.
- Testing: Pest (default) or PHPUnit.
- Laravel Boost: optional, off by default.
- Install/build npm dependencies: on by default, optional skip
  (`--no-node`); when skipped the environment is registered but the developer
  must build assets before using pages that require them. Other package
  managers are not managed by this adapter. No external repository creation,
  arbitrary community packages or development-release flags are exposed.

### WorkOS availability

DevStack temporarily rejects WorkOS on new projects before reserving a
database or creating the project directory. Existing projects are unchanged.
The [Vue](https://github.com/laravel/vue-starter-kit/blob/18a4d16eb3305fbdc25ccc9989eba9ca549a516c/composer.json)
and [Livewire](https://github.com/laravel/livewire-starter-kit/blob/1cf9ee309f9516893bc44ed157117e30b5061c93/composer.json)
WorkOS starters, like React and Svelte, require `laravel/workos ^0.6.0`.
[GHSA-f4x3-g53q-m249](https://github.com/laravel/workos/security/advisories/GHSA-f4x3-g53q-m249)
requires at least 0.7.0. Keep Composer security checks enabled.

The two WorkOS CI cases verify refusal and the exact upstream dependency
conflict using official starter manifests and Composer in dry-run mode.
They provide no installation evidence during the block. When the requirement
changes, recheck all four starters, clear `WORKOS_ADVISORY` in the adapter
in a reviewed change and require real WorkOS installs in those same CI cases
before release. Functional sign-in needs a separate WorkOS account and setup.

A newly discovered frontend kit is listed automatically; advanced
branch-specific capabilities are restricted to reviewed compatible stacks.
New interactive dependencies may require an adapter update. The original
Laravel CLI handles all selected steps. The adapter checks requested
dependencies, team migration files/class components where applicable, actual
migration status and the asset manifest when the build was requested. No
extra Composer installation or migration is added by DevStack.

The public webroot is always `public` for Laravel, supplied by the
root-owned framework catalog and verified after scaffolding. The panel
does not let users override the framework's public directory.

## Standard migrations

The Laravel Installer v5.33.0 does not provide a no-migrations option. Its
normal initial migrations and Composer hooks are therefore retained, on the
database selected in the panel. DevStack does not run artisan migrate or
seed commands separately. A read-only migration-status check verifies the
installer result.

## Database choice and local mail

The form offers SQLite and MariaDB for Laravel. The installer runs initial
migrations, so only projects without a framework installer can select
`none`. For `sqlite`, Laravel creates and migrates its default local file.

For `mariadb`, DevStack reserves a schema and a dedicated account on the
local MariaDB server. The worker receives credentials through private
stdin and supplies the `DB_*` process environment to the official installer
and its child processes, including early Composer hooks. The adapter
persists the same connection and `APP_URL` in the private `.env` before
publishing hosting.

| Laravel configuration | Connection selected by Core |
|---|---|
| MariaDB with HTTPS | Isolated PHP with `DB_HOST=localhost` and `DB_SOCKET=/run/mysqld/mysqld.sock` |
| MariaDB with HTTPS disabled | Creation blocked before reserving resources |

Core checks the required isolation before provisioning and again before
publishing. If verification fails, creation stops. Paperclip sharing and
GitHub assignment at creation require isolated HTTPS. The legacy Boolean
API (`database: true`) follows the same isolation requirement. Older clients
may include `database_transport: isolated-unix` with that Boolean. New callers
send the database name only. Existing TCP projects keep their connection
settings. Creating a plain site with a managed MariaDB database is disabled.

The optional local mail setting requires running Mailpit. Laravel uses
SMTP at `127.0.0.1:1025`. In isolated PHP this address reaches the existing
relay to the shared local inbox while the database uses the mounted socket.
The separate Paperclip session mailbox still requires its own project service
permission.

Real values are generated per project and written only to .env and protected
DevStack credential storage, never .env.example. The original installer
configuration, dependency resolution, feature selection and asset build are
not reimplemented. All subsequent development, migrations and application
configuration belong to the developer.

## Failure and maintenance

Existing source directories are never overwritten. Do not use `--force`.
On failure DevStack keeps partial files. An unregistered TCP reservation
can be rolled back once the worker is confirmed stopped. For an isolated
scaffold failure, Core can move the ready reservation to a protected
per-project file after confirming that the worker has exited. This
preserves the original ownership proof and frees the global installer slot.

For a failed **unregistered** project, preview the held reservation using
the configured developer's WSL account. Replace `demo` with its exact slug.

```bash
sudo /usr/bin/python3 -ISB /opt/devstack/scripts/cleanup-failed-db.py demo
```

By default this operation leaves source files on disk. For permanent
file removal, include `--delete-files demo` in the preview. Only directories
created within the verified installation window qualify. Check the scope,
then repeat the command with the printed `--confirm` hash. On interruption
repeat the same command with the same scope. The initial operation requires
the original MariaDB socket. Once the protected reservation records the
confirmed scope, a retry after a normal restart can use a new socket after
checking the server data directory and the remaining SQL identities.

Use the normal deletion flow for registered projects. If ownership, the
required connection proof, or worker termination cannot be verified, keep
the protected records for administrator reconciliation. An uncertain
global reservation in `/var/lib/devstack/engine-db-reservation.json` blocks
another database installation. Never print these files or drop resources
based only on their names. Updating the installer leaves existing projects
unchanged.

Upstream: [Laravel Installer](https://github.com/laravel/installer),
[official installation documentation](https://laravel.com/docs/13.x/installation).
