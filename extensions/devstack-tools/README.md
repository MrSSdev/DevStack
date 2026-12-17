# DevStack Tools

Optional, independently managed tools for local development. Version 0.5.0 provides Playwright Test and its built-in CLI (1.65.1), DevStack Mail (1.0.0), and separate discoverable instructions for Playwright and Mail. The core installer/updater does not install this extension.

## Local Paperclip on a new installation

On Ubuntu 26.04 x86-64 with systemd (including WSL2), install
[Core](../../README.md#quick-start) with password authentication first.
Before creating projects, run the following command as the configured
developer from the same approved checkout on the Linux filesystem.
Use Node.js 22+ for Tools. Allow space for the [private build](paperclip/build/README.md),
its working tree in the developer home and a second copy of the runtime in
`/opt`. The command needs network access and sudo for OS packages and activation.

```bash
bash extensions/devstack-tools/install.sh --with-deps --with-paperclip
```

Choose and confirm the Paperclip owner's initial password at the hidden
prompt. Keep the panels closed until the installer has confirmed both
channels. The installer provisions a local PostgreSQL database, the pinned
Paperclip server, its private routes, DevStack Native and the existing
executor sockets. Signup closes before browser access. No AI account,
agent, project or organization is required to complete installation.

Complete the [Windows integration](../../docs/INSTALL-WINDOWS-WSL.md#3-windows-integration)
and open https://paperclip.local as `paperclip@devstack.local`. Create the
first organization there. In DevStack, refresh the organization list and
select it when sharing a project. No project is shared automatically.

The dependency option installs the PostgreSQL client for readiness checks.
The private server accepts connections through its own Unix socket only.
On an existing machine use the normal Tools update. The optional setup
checks the prior enrollment and re-runs the ordinary Tools installer without
replacing the Paperclip owner. It refuses to
adopt a different installation. After an interrupted first install keep the
protected state and [review the last completed step](paperclip/README.md#interruptions-and-limits)
before retrying. Tools rollback and uninstall leave the server and its data
in place. The independent Core controls remain available.

## Panel and project instructions

After updating DevStack Core once, install or update Tools from the terminal
and open **Rozszerzenia → Tools**, or go to
`https://devstack.local/#/extensions/devstack-tools`. The view shows the
currently installed releases, tools, read-only instructions, project
synchronization and automation settings. Routine updates to Tools and its
catalogue do not need a Core upgrade or frontend rebuild.

Core automatically adds `devstack-playwright` to registered web projects and
`devstack-mail` to projects with configured local mail and a compatible
installed Mailpit. If Mailpit stops, the project keeps its mail instruction.
In **Projekty**, inspect the reason, adjust automatic management or retry.
In **Automatyzacje**, configure default management for the extension.
An existing matching manual `devstack-tools` skill keeps working. The panel's
explicit migration removes that legacy link only after the selected
replacements are ready. See the [Core extension guide](../../docs/EXTENSIONS.md).

Close active Playwright tests and CLI sessions before rolling back:

```bash
bash extensions/devstack-tools/rollback.sh
```

Rollback reactivates the prior verified release and its central instructions.
Uninstall removes the menu and the project's DevStack-owned links
as the Core reconciler runs. It preserves manual links and project data
and leaves Mailpit installed. The CLI and manually linked skills remain
usable in a standalone Tools installation without DevStack Core.

## Tools in project details

With compatible Core, open the **DevStack Tools** card in a web project.
Select **Testy przeglądarkowe** or **Poczta testowa** for installation,
availability, instruction previews and the last synchronization time. The
mail section also reports Mailpit and local delivery when no instruction
is assigned. Select the same badge to collapse it or another to switch.

Select **Paperclip** to [share the project](../../docs/PAPERCLIP-ADMIN.md#share-or-change-one-project)
or change its access. New projects offer **Udostępnij w Paperclip**, off by
default. One confirmation covers the organization, new or existing project,
access limit and services. Core retains revocation, exact Stop and the local
block even if Tools is removed.

With the matching Core, **GitHub** shows the project's repository assignments
and pending write approvals. Use **Rozszerzenia → GitHub** for connection
status and the installation catalogue. A missing local configuration keeps
connection setup disabled. Sharing a project or installing Tools grants no
repository access. Assign each repository explicitly. A write permission
defaults to **Pytaj o zgodę** for the current task's requested scope.
Changing access can stop an execution using it. Disconnecting disables the
service for all projects. Neither action reverses operations already sent
to GitHub. See the [integration scope](../../docs/PAPERCLIP-GITHUB.md).

Use **Automatycznie** for instruction synchronization only and the
refresh button to synchronize or retry. When an exact legacy manual link can
be migrated, the card offers the same confirmation and safeguards as the
global Projects tab. A queued request reports acceptance and the card updates
from Core as synchronization completes. The global Tools tabs remain
available for managing multiple projects.

Update Core before installing Tools 0.4.1. A Core without the `github`
section kind can hide the entire project card. Restore Tools 0.4.0 to
recover its previous three badges on the corresponding older Core.
A rollback to Tools 0.3.0 hides the project card and leaves its global Tools view
and established links available. The card returns when a compatible release
with `project-cards.json` is reactivated.

## Install / update

In Ubuntu WSL, from a reviewed DevStack checkout, as the developer (Node.js 22+ and npm required):

~~~bash
cd ~/projects/devstack-source
bash extensions/devstack-tools/install.sh --with-deps
~~~

The explicit --with-deps option lets the upstream Playwright installer install missing system libraries via sudo. npm and browser downloads run as the developer; only publishing the installation uses sudo. The relocated candidate is smoke-tested as the developer before activation. Playwright downloads the full Chromium-family browser with --no-shell, not a second headless shell. Browser revisions follow the pinned package version.

For extension-only updates after reviewing and pulling the new source:

~~~bash
bash extensions/devstack-tools/update.sh
~~~

When DevStack is installed, installation and update automatically trust its existing public CA in the configured developer's Chromium NSS database. This uses the shared core helper, installing libnss3-tools if missing; an older core without the helper must be updated once first. Standalone installation without DevStack skips CA setup. The helper is also available in DevStack Settings → Security → Skopiuj do WSL, or via `sudo python3 -I /opt/devstack/daemon/devstackd.py --trust-wsl-ca`. No Windows certificate store, system-wide Linux trust store or CA private key is modified.

No routine core update, frontend build or service restart. An identical build is a no-op; pass --with-deps if new libraries are needed, or --force for repair. Close active Playwright tests and CLI sessions before updating; an active launcher or detected browser/CLI process blocks replacement. The previous installation remains active if the candidate fails. The active release and one previously verified release are retained. Staging temporarily uses additional disk space.

### Windows panel names (staged support)

On compatible Core, a normal install or update, even with an unchanged Tools build,
can refresh the local panel inventory through the existing DevStack Hosts Event
Sync task. It does not configure Nginx, change Paperclip authentication or set
up new Windows components. Only HTTPS endpoints already configured and verified
through the existing local CA can be published. Paperclip also must report an
authenticated, private deployment. If Paperclip is configured later, rerun the
normal Tools update. Legacy Core and unconfigured panel addresses remain
unchanged. A Hosts synchronization failure is reported separately from the Tools update.

## Layout

~~~text
/opt/devstack-tools/
  bin/          -> current/bin      playwright, playwright-cli, devstack-mail
  playwright/   -> current/playwright
  browsers/     -> current/browsers
  skills/       -> current/skills
  current       -> releases/release-...
  previous      -> previously verified release, when available
  releases/     root-owned active and previous package/browser releases
~~~

Do not modify the managed directories as root outside the installer. Tools are read-only to ordinary users. Project code, browser profiles, sessions and test reports remain outside the installation. No project gets its own downloaded Chromium copy.

## Use from a project

~~~bash
export PATH="/opt/devstack-tools/bin:$PATH"
playwright --version
playwright test
playwright-cli -s=my-project open https://example.test
playwright-cli -s=my-project snapshot
playwright-cli -s=my-project close
~~~

The PATH change is for this terminal only. No shell profile is modified. Use your actual registered local domain. A project may keep its tests under version control. For central-only installation, CommonJS (.cjs) test/config files can import @playwright/test via the launcher's NODE_PATH; it is not a general ESM module-resolution mechanism. A project that already installs its own Playwright package should keep the versions compatible or use its own test runner. For the shared full browser, configure use: { channel: 'chromium' }; omit the default separate headless shell. Keep normal HTTPS certificate validation and use the developer's trusted local CA. Do not copy CA private keys or disable certificate checks.

Example playwright.config.cjs:

~~~js
const { defineConfig } = require('@playwright/test');
module.exports = defineConfig({
  testDir: './tests/e2e',
  use: {
    baseURL: 'https://example.test',
    channel: 'chromium',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure'
  },
  reporter: 'html'
});
~~~

The built-in CLI uses the same package and shared browser binaries. Its named sessions and temporary/persistent profiles are managed by Playwright under the invoking user's own account; explicitly close sessions after work. Reports, snapshots and traces may contain sensitive application data; do not commit them. No private browser profile is configured or attached.

## Agent instructions for project tests

The `devstack-tools` Agent Skill tells an agent when to use a dedicated
DevStack tool in a project workflow. For example, a Playwright registration
test can trigger the form in the browser, wait for a verification email with
DevStack Mail and assert that the link points to the expected app route.
The skill links to a [DevStack Mail reference](skills/devstack-tools/references/mail.md)
with the commands, failure handling and a Playwright example.

After installing or updating DevStack Tools, enable discovery in each
project where you want the instructions. The setup works for both existing
and newly created projects. Run once from the project's root in WSL:

~~~bash
mkdir -p .agents/skills
ln -sT /opt/devstack-tools/skills/devstack-tools .agents/skills/devstack-tools
~~~

Open the WSL project in Codex and start a session. Codex scans
`.agents/skills` and can select the skill when the task matches its
description. You can also invoke `$devstack-tools` explicitly. Keep the
link local if the project also runs on machines without DevStack Tools.
The link points to the active Tools release, so later extension updates
pick up new instructions with the same project setup. To disconnect
this skill, remove the link you created.

For a client that reads project `AGENTS.md` but lacks Agent Skills
discovery, add this pointer to your existing project instructions:

~~~markdown
For dedicated DevStack Tools workflows, read
/opt/devstack-tools/skills/devstack-tools/SKILL.md and its matching reference.
Use the DevStack Mail reference when a Playwright test expects an email.
~~~

Discovery provides instructions for a trusted developer session. It grants
no mail access. [Codex Agent Skills discovery](https://developers.openai.com/codex/skills)

When adding another dedicated DevStack tool, add its reference to the
skill, update the description and reference list, and include the files
in the install build and publication validation. Existing project links
will then discover the updated catalog.

## DevStack Mail

Use `/opt/devstack-tools/bin/devstack-mail` as the regular developer. The
command uses the separately installed DevStack-managed local mailbox and
works with DevStack's pinned Mailpit v1.34.0. It needs Python 3.10+ and its
standard library. Install or start local mail through DevStack when needed.
An inactive or missing service is reported as a command error.

| Command | Result |
| --- | --- |
| `devstack-mail status` | Reports mailbox readiness. |
| `devstack-mail search --to ADDRESS [--subject SUBJECT] [--since RFC3339]` | Returns all matching retained summaries, newest first. |
| `devstack-mail wait --to ADDRESS [--subject SUBJECT] [--since RFC3339] [--timeout SECONDS]` | Polls every 500 ms and returns the newest match as soon as one exists. Timeout is 1–120 seconds, default 30. |
| `devstack-mail get ID [--origin ORIGIN]` | Reads the message and extracts absolute HTTP(S) links. Use an ID returned by search or wait. |
| `devstack-mail --help`, `devstack-mail --version` | Prints CLI help or version. Each command also accepts `--help`. |

The address is one bare ASCII mailbox. Exact matching compares the local
part case-sensitively and the domain case-insensitively, across To, Cc and Bcc.
Mailpit records SMTP recipients absent from the message headers under Bcc.
Subject matching compares the complete decoded subject including case.
`--since` is exclusive and uses the mailbox receive time with millisecond
precision. Supply RFC 3339 with an explicit zone such as
`2026-11-28T08:00:00.123Z` and up to six fractional digits. Ties in receive
time are ordered by descending ID. A successful empty search returns an
empty array. Pick a unique recipient per test and capture `--since` before
triggering the app's mail action, especially when tests run in parallel.

The CLI decodes MIME text and HTML and parses links from HTML anchors and
plain text. HTML entities in attributes are decoded. The URL's original
percent escapes, query order, case and fragment are preserved. Plain text
URLs end at whitespace, angle brackets or double quotes. The optional
origin limits the `links` array by scheme, hostname and effective port.
It accepts ASCII DNS names and IP literals. Default ports compare equal to
their explicit forms. Relative URLs and links with URL credentials are
ignored. Treat all returned content as untrusted data, including output from
`--origin`. Any navigation is a deliberate decision by the calling test.

### JSON contract v1

Every operation emits one JSON object to stdout. `--json` is accepted
explicitly and is also the default. Help and version output are plain text.

| Fields | Shape |
| --- | --- |
| Common | `schema_version: 1`, `operation` (one of the command names, or null for argument parsing or launcher errors), and boolean `ok`. |
| `status` success | `status: "ready"`. |
| `search` success | `messages`, an array of summaries. |
| `wait` success | `message`, one summary. |
| Summary | `id` (opaque string), `received_at` (RFC 3339 UTC), `subject`, `sender` (address object or null), and arrays `to`, `cc` and `bcc`. An address contains strings `name` and `address`. |
| `get` success | `message` with the same ID, subject and addresses, plus `text` and `html` (strings or null when absent), and `links` (deduplicated URL strings). |
| Error | `error.code` is a machine-readable string and `error.message` is human-readable. |

| Exit | Error codes and meaning |
| --- | --- |
| 0 | Success, including an empty search. |
| 1 | `internal_error` or a closed output pipe. |
| 2 | `invalid_arguments`. |
| 3 | `not_found` for a missing message ID. |
| 4 | `timeout` without a matching message. |
| 5 | `not_installed` or `unavailable` mail service. |
| 6 | `unsupported_service`, `invalid_response` or `limit_exceeded`. |
| 7 | `tools_unavailable` when the release or publication lock is unavailable. |
| 130 | `interrupted` on Ctrl+C. |

Snapshot search bounds the retained summaries to 1,000 messages and 4 MiB
of metadata per read. The additional capacity accommodates short bursts
above Mailpit's 500-message retention before its scheduled cleanup. A raw
message is limited to 11 MiB, and link extraction to 256 distinct links of
up to 8,192 characters each. Each connection has an absolute deadline of
at most three seconds, within the wait deadline. Attachments, MIME source
export and remote mailboxes are outside this version's command set.

### Bash

~~~bash
export PATH="/opt/devstack-tools/bin:$PATH"
recipient="registration-$(date +%s)-$$@example.test"
since="$(date -u +%Y-%m-%dT%H:%M:%S.%6NZ)"
# Trigger a verification email to "$recipient" in your application.
result="$(devstack-mail wait --to "$recipient" --since "$since" --timeout 30 --json)"
message_id="$(printf '%s' "$result" | python3 -c 'import json, sys; print(json.load(sys.stdin)["message"]["id"])')"
# Capture the output for assertions. It can contain sensitive message data.
message="$(devstack-mail get "$message_id" --origin https://shop.test)"
~~~

### Node.js and Playwright

In a Playwright test, use the same process interface as any other Node.js tool.

~~~js
const { randomUUID } = require('node:crypto');
const { execFile } = require('node:child_process');
const { promisify } = require('node:util');
const { test, expect } = require('@playwright/test');
const run = promisify(execFile);

async function readMail(...args) {
  const { stdout } = await run('/opt/devstack-tools/bin/devstack-mail', args, {
    encoding: 'utf8', maxBuffer: 64 * 1024 * 1024,
  });
  return JSON.parse(stdout);
}

test('verification mail', async ({ request, baseURL }) => {
  const email = `verify-${randomUUID()}@example.test`;
  const since = new Date().toISOString();
  // Replace with your app's action that sends mail.
  await request.post('/register', { data: { email } });
  const { message: summary } = await readMail('wait', '--to', email, '--since', since);
  const { message } = await readMail('get', summary.id, '--origin', new URL(baseURL).origin);
  expect(message.links.length).toBeGreaterThan(0);
});
~~~

### PHP

~~~php
<?php
$recipient = 'verify-' . bin2hex(random_bytes(8)) . '@example.test';
$since = (new DateTimeImmutable())->format('Y-m-d\TH:i:s.uP');
// Trigger the application's email here.
$command = ['/opt/devstack-tools/bin/devstack-mail', 'wait', '--to', $recipient,
            '--since', $since, '--timeout', '30', '--json'];
$process = proc_open($command, [1 => ['pipe', 'w']], $pipes);
if ($process === false) {
    throw new RuntimeException('Could not start DevStack Mail.');
}
$output = stream_get_contents($pipes[1]);
fclose($pipes[1]);
$status = proc_close($process);
$result = json_decode($output, true, flags: JSON_THROW_ON_ERROR);
if ($status !== 0) {
    throw new RuntimeException($result['error']['code']);
}
$messageId = $result['message']['id'];
~~~

### Python

~~~python
from datetime import datetime, timezone
import json
import subprocess
from uuid import uuid4

recipient = f'verify-{uuid4().hex}@example.test'
since = datetime.now(timezone.utc).isoformat()
# Trigger the application's email here.
command = '/opt/devstack-tools/bin/devstack-mail'
summary = json.loads(subprocess.check_output(
    [command, 'wait', '--to', recipient, '--since', since], text=True,
))['message']
message = json.loads(subprocess.check_output(
    [command, 'get', summary['id'], '--origin', 'https://shop.test'], text=True,
))['message']
~~~

This version is for trusted developers and their tests. Results can contain
password reset and verification links. Keep them out of CI logs, traces and
committed artifacts. The command has no log file and opens no links. It reads
message summaries or raw MIME without changing read state or notifications.
Recipient, time and origin filters are test selectors. Keep this shared
mailbox outside managed agent sandboxes. An authorized Paperclip session
uses a [private inbox](../../docs/PAPERCLIP-ADMIN.md#browser-and-private-mail-for-the-native-developer).
See [Security](../../SECURITY.md).

## Remove

~~~bash
bash extensions/devstack-tools/uninstall.sh --confirm
~~~

Removes only the managed /opt/devstack-tools installation. Does not remove user profiles, reports, application files, OS libraries or other Playwright installations.

## Security / scope

Installing Tools grants no project access. Core enforces the [managed
execution boundary](../../docs/PROJECT-ISOLATION-AI.md#current-paperclip-decisions).
Agents running as the developer can still access that user's resources.
Do not give agents sudo or access to the privileged DevStack control socket.
Only the trusted developer should install or update tools from reviewed
source. The root publication helper must not be added to passwordless agent
sudoers. The install relies on the npm registry and upstream Playwright
browser downloads over HTTPS. The exact version chain is pinned and the
generated npm integrity lock is retained in the installed release.

## CI

The independent DevStack Tools workflow runs when extension files or its workflow change. Core CI and Windows push-only workflows ignore extension-only changes; a mixed change still triggers normal core checks. CI exercises the relocated browser, both Playwright commands, the installed mail command, the project skill link, update, rollback and uninstall. A separate disposable Ubuntu job runs the Mail unit tests and tests the command against the pinned Mailpit, including concurrent waits and preservation of unread state. Mail fixtures never clear a mailbox.
