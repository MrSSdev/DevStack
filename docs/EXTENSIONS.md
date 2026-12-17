# DevStack extensions

Tools 0.5.0 adds [optional first-time Paperclip setup](../extensions/devstack-tools/README.md#local-paperclip-on-a-new-installation)
to the installer. It runs only on explicit request from the release checkout.
The installed cards and manifest run no setup or service commands.

Core discovers approved extensions in local, administrator-managed release
directories. DevStack Tools is the first implementation. Install it in
Ubuntu with the terminal commands in the [Tools guide](../extensions/devstack-tools/README.md).
When a compatible release becomes active, the dashboard shows **Rozszerzenia
→ Tools** at `https://devstack.local/#/extensions/devstack-tools`. The regular
refresh button updates the menu. An open extension view checks for changes
every five seconds while visible.

Core also registers the [Paperclip execution monitor](PAPERCLIP-ADMIN.md)
at `/#/extensions/local-ai` (the existing bookmark) and the [Qwen server
controls](LOCAL-AI.md) at `/#/extensions/qwen`. Both use the authenticated
panel API and remain available independently of Tools.

## Contract 1

Core registers each approved extension ID, install root and ownership marker
in `daemon/extension_manifest.py`. The publisher supplies a root-owned
`.managed` marker and shared `.lock`, the `releases` directory, and an atomic
`current → releases/release-XXXXXXXX` pointer. Consumers use only the active
release. A candidate can be checked with the deployed validator:

```bash
python3 -IB /opt/devstack/daemon/extension_manifest.py devstack-tools PATH_TO_PROTECTED_RELEASE
```

The [Tools manifest](../extensions/devstack-tools/manifest.json) is the working
example. Each top-level field is required. Arrays may be empty when the
feature is unused.

| Fields | Meaning |
| --- | --- |
| `id`, `name`, `description`, `version` | Registered slug, plain text, and release version as `X.Y.Z`. |
| `contract`, `core_contract` | Integer format and required Core contract. This implementation requires `1` for both. |
| `menu` | Null for no sidebar entry, or a label, integer sort order, `wrench`/`package`/`book` icon and declared view ID. |
| `view` | Stable view ID, title and ordered sections with stable IDs, labels and a supported component kind. |
| `terminal` | Labeled commands presented as plain text for the user to copy. |
| `tools` | Tool IDs, name, description, version, protected relative installation markers, optional fixed Chromium readiness probe or known service, dependency labels, HTTPS documentation URL and copyable example. |
| `instructions` | Instruction IDs, title, description, format, related tools, eligibility facts, selection explanation and intended audience. |
| `legacy` | Retained Agent Skills IDs eligible for explicit migration from an exact manual symlink. |
| `automations` | Named `reconcile_instructions` rules connected to supported lifecycle events. |
| `operations` | Explicitly enabled `sync`, `set_automatic` and `migrate` panel operations. |

The reusable section kinds are `overview`, `instructions`, `projects` and
`automations`. Titles, ordering, sections, tool and instruction metadata
come from the active manifest. React renders text and generic controls.
Core rejects unknown shapes, operation names and component kinds. Documentation
links must use HTTPS. Instruction previews show escaped source text. The
authenticated API uses the existing CSRF, permission and notification paths.
Release changes remain terminal operations.

For a new approved extension, register a dedicated install path and marker,
implement protected publication with the same contract, add a compatible
manifest, and test installation, candidate rejection, upgrade and removal.
Changes that use existing components, rules, tools, and formats are delivered
by the extension alone. New renderer kinds, trusted probes, operations or
distribution formats require an accompanying Core capability and tests.

## Project cards

An active release may include a protected `project-cards.json` next to
`manifest.json`. It extends contract 1 without changing the base manifest.
The companion file is included in the Tools BUILD and validated before
publication by compatible Core. An older release without it still supplies
its global view. A malformed or unavailable companion hides its project cards
while Core continues to serve the project and the base manifest.

The top-level object has `contract: 1` and a `cards` array. Each card declares
a stable `id`, plain `title`, a known `icon`, sort `order`, `slot`,
`requires` applicability facts and ordered `sections`. Core places
`project-details` cards near the project header. `project-mail` places a
section alongside the project's local-mail setting. An empty slot occupies
no space. A section declares its `id`, accessible `label`, typed `kind`, and
an `operations` subset of those permitted by the extension's base manifest.
The `project-create` slot accepts one `paperclip` section with no prerequisites
or extension operations. Core reads it at `GET /api/extensions/project-cards`.
The slug-specific route still supplies existing project cards. Tools 0.4.1
adds `github` to the existing `browser`, `mail`, `paperclip` and `instructions`
sections in one card. Only `project-details` accepts `github`. Update Core
first. Older Core versions can reject the entire companion file. Tools 0.4.0
continues to work with the previous three badges on the new Core.
Only the instruction section may declare operations. The other sections select
fixed Core views. Neither the execution policy nor any API key is part of the
manifest. [Tools example](../extensions/devstack-tools/project-cards.json)

The GitHub badge reflects a local repository assignment. Its initial read
uses the registered project slug. Only the expanded section polls for
requests to approve or deny a write scope. The central **GitHub** view
refreshes the installation catalogue when returning from GitHub. Neither
installing Tools nor sharing the project in Paperclip grants repository
access. Changing the scope can stop an execution using the service.
Disconnecting disables the service for every project. Operations already
sent to GitHub cannot be undone by this change.

The browser and mail buttons report installation, runtime and project
configuration separately from the instruction links. Mail remains visible
when local delivery is disabled. Local Mailpit is separate from the private
inbox of a Paperclip session. **Automatycznie** controls only instructions.
With Tools absent, disabled or rolled back, Core keeps the global block,
exact Stop and a project-level revoke for existing assignments.

Cards reuse the instruction registry, queue, notifications and controls in the
global Projects view. Instruction previews and mutations are
bound to the active card, its supported capabilities and the current project
registration ID. The project API checks these again after a rollback or a
project's re-registration. Card metadata never declares paths, endpoints or
executable code.

## Eligibility and project lifecycle

The format is independent of the client. Contract 1's adapter recognizes
`agent-skill` and reads `skills/<instruction-id>/SKILL.md` from the active
release. Its current audience is `trusted-developer`. Each selected
instruction is a symlink in `.agents/skills/` to the stable installed skill
alias. Contents update centrally. A future adapter can use the central
source with a different client format and permissions policy.

Core uses the configured developer's authoritative registry and requires
successful project/framework setup. Contract 1 facts are `web` (a registered
web environment), `local_mail` (project opted into local mail) and
`mailpit_installed` (the supported Mailpit release is installed). Each rule
also requires its declared tools. A stopped Mailpit affects readiness in
Overview while the mail instruction remains selected. Technology reporting
uses registered settings and the existing read-only Composer metadata
detector. Project code is never executed to select instructions.

The existing daemon observes committed project registrations, configuration
and removals, successful framework jobs, and protected extension activations.
It reconciles on startup while Ubuntu is running, after changes, and
periodically to repair drift. An extension update, rollback or removal
performed from the terminal is observed without restarting the panel.
The project registry lock precedes any shared release locks. Publication
uses the extension lock alone. A failed instruction operation is recorded
for retry and never participates in the project's hosting transaction.
The instruction POST endpoint returns an informational acknowledgement with an
opaque `receipt` for `sync`, `set_automatic` and `migrate`. The daemon correlates
each accepted operation with the targeted registration IDs and active release.
It commits one terminal receipt together with the reconciled state, after the
worker finishes. A global request summarizes the registrations present when
accepted and waits for all of them across worker batches. An empty batch,
unchanged settings, retained manual links, and work superseded or removed
before reconciliation have explicit informational outcomes. Worker failures,
unsafe or replaced directories, conflicts, unavailable releases and expired
work do not produce success. A superseded or failed reconciliation does not
roll back any preference that was already saved.

The receipt queues are bounded to 64 pending operations and 64 terminal
results, with a one-hour wait limit for unfinished work and a 30-day result
retention limit. Uncommitted final writes are retried after restart. A migration
needs evidence from the worker that it removed the recorded old link. If a
restart loses that report and the old link is already gone, the result only
describes the verified current configuration. Automatic audits and retries
can update the project state without generating another notification for a
settled operation. [Notifications and delivery](NOTIFICATIONS.md)

## Ownership and removal

Core keeps durable settings, results and ownership receipts under
`/var/lib/devstack/extension-instructions.json`. It uses stable project
registration IDs, plus the opened directory identity to detect replacement.
A bounded fixed worker runs as the developer with restricted systemd
permissions, no network access and no access to the privileged socket. It
walks project directories by descriptor and rejects symlink parents,
different mounts and unexpected directory ownership. It stages a unique link,
records the inode before publication and installs it with an atomic
no-replace rename. On retry it recognizes staged or already published links
from the durable record. Cleanup checks both recorded link identity and
the exact destination. A developer with access to the project can still
modify their workspace, so this is an ownership and safety mechanism for
managed files. It does not enforce an agent's isolation.

Disabling automatic management for an extension or project detaches its
owned links. Re-enabling runs selection again. User files, foreign links and
pre-existing matching links are preserved. A matching manual `devstack-tools`
link suppresses redundant automatic attachment. **Migruj ręczne
dowiązanie** checks the recorded legacy link and removes it only after the
applicable replacements are ready. Conflicts can be resolved by the owner
and retried from the Projects section. DevStack leaves `AGENTS.md`, other
client configuration, and all source and database files intact. Retired
registrations are cleaned using ownership records even if the extension has
been uninstalled or the same directory name is registered again.
