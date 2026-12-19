# DevStack Tools

Install the read-only Mail CLI as the developer with `bash extensions/devstack-tools/install.sh`.
Use `update.sh` to publish a replacement, `sudo bash publish.sh rollback` to reselect the previous release
and `bash uninstall.sh --confirm` to deactivate the CLI. These scripts keep the previous
release files in the protected installation tree. Check dependent consumers before switching a legacy installation.

Mailpit has a separate [installer and local inbox](../../docs/LOCAL-MAIL.md).
See the [command guide](../../daemon/devstack-mail.md) for status, exact recipient matching, deadlines,
signed URLs and examples. CLI access is read-only. The local Mailpit API itself has no login.
Use unique synthetic recipients and limit access to the developer workstation.

## Optional GitHub App

The extension works with the password-protected local DevStack dashboard and the developer's Ubuntu account. GitHub.com hosts the App, repositories and workflows. No agent runtime, external control plane or account with another provider is required.

### Enable and connect

1. Install or update Core from the same supported revision. Keep password authentication enabled. Install Git, GitHub CLI and OpenSSL in Ubuntu. A personal `gh auth login` is unnecessary.
2. As administrator, check whether `/etc/devstack/github-projects.json` already exists. Keep an existing owner, restricted repository list and registration intact. **Only for a new personal installation**, replace `YOUR-LOGIN` below with the exact GitHub account login and create the file once.

   ```bash
   sudo test ! -e /etc/devstack/github-projects.json &&
     printf '%s\n' '{"owner":"YOUR-LOGIN","mode":"installation"}' |
     sudo install -o root -g root -m 0600 /dev/stdin /etc/devstack/github-projects.json
   ```

3. Run `bash extensions/devstack-tools/install.sh --github` as the developer. Check `systemctl is-active devstack-tools-github` and `/opt/devstack-tools/bin/devstack-github --version`.
4. In **Rozszerzenia → GitHub** use **Połącz**. Follow the [GitHub App manifest flow](https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest). Select repositories in GitHub and refresh the catalogue. A local reconnect reuses the saved registration and installation identity. A changed installation ID or owner requires administrative reconciliation. The local callback requires the updated HTTPS site.
5. Under **Projekt → DevStack Tools → GitHub**, or while creating a project, choose repositories and grant read, write with approval or automatic write. Repeat independently for each project. Discovery alone gives no access. Check the project if creation completes with an assignment warning. A changed catalogue or project directory may require explicit withdrawal and reassignment.

An existing `acceptance` configuration restricts verification to two pinned private repository IDs. Keep this mode for the acceptance workstation. The general `installation` mode pages through installation metadata (up to 5,000 repositories, fails closed above the limit). Each project can select up to 256. Select only repositories the App needs. Each Git or REST request receives a separate [installation token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) restricted to one repository and read or write permissions. The relay verifies the scope and revokes the token after the exchange. The private key remains under root-only `/var/lib/devstack/github-service`.

### Use from a trusted developer tool

A project capability is a bearer secret for a trusted client. An administrator supplies exactly one grant from the protected `clients` directory to the process. The filename uses the DevStack `project_id` from the protected project registry. Never put this file in a checkout, terminal transcript, agent environment or user profile. The following example uses a one-command systemd credential. Set `PROJECT_ID` to the verified local registration ID and replace the example repository. Run from a trusted project root or worktree as its configured developer.

```bash
[[ $PROJECT_ID =~ ^[0-9a-f]{32}$ ]] &&
  sudo systemd-run --quiet --collect --wait --pipe --uid="$(id -un)" \
    --working-directory="$PWD" \
    -p "LoadCredential=project:/var/lib/devstack/github-service/clients/$PROJECT_ID.json" \
    /bin/sh -eu -c 'exec /opt/devstack-tools/bin/devstack-github --credential "$CREDENTIALS_DIRECTORY/project" -- "$@"' \
    sh git ls-remote https://github.com/OWNER/REPOSITORY.git
```

Replace the arguments after `sh` with `git clone`, `git fetch`, `git pull --ff-only`, `git push` or `gh api repos/OWNER/REPOSITORY/pulls --jq '.[].number'`. Use explicit HTTPS URLs. Ordinary local Git manages branches, worktrees, history and commits. An untrusted caller must never receive sudo access or select a credential by supplying an ID. The trusted execution host must independently verify its project and worktree, restrict its commands and keep the grant out of the untrusted process. No changes to the caller's Git credentials, GitHub CLI login or certificate store are made.

**Pytaj o zgodę** creates a request on the first write, including receive-pack discovery. The initial operation returns HTTP 403. The developer can open the notification or project settings. One decision applies across all clients of this project and repository for the remainder of 15 minutes measured from the request. Denial blocks further writes during the same window. Approval never replays a command. Check the remote state before resubmitting. A restart expires all decisions. A policy edit rotates the credential and invalidates outstanding requests. A dispatched write might already have reached GitHub before a timeout or revocation.

### Protocol and limits

Git uses smart HTTPS. The CLI starts a single-use loopback proxy with an invocation-specific trust file and authenticates to the Unix relay. Git and gh never receive a GitHub App token. The relay checks the developer UID, project capability, project registration, directory identity, installation and live repository policy. A directory or an environment variable alone cannot grant access. DevStack does not isolate arbitrary processes running as the same Ubuntu user. Treat the developer account and the client that holds the grant as trusted.

The [REST allowlist](github/github_transport.py) covers issues, comments, pull requests, reviews, merges, checks, Actions results and job logs, refs, tags, releases and assets. Use `gh api`, explicit page numbers and a specific SHA for review and merge. GitHub still applies repository rules and App permissions. Actions are read-only. General GraphQL queries, arbitrary redirects, personal credential helpers, workflow administration, arbitrary hosts and an MCP server are outside this extension. The relay limits REST request bodies to 1 MiB and Git transfers, uploads and replies to 32 MiB per exchange. Large clones may need a shallow checkout. Tooling that requires raw tokens or GraphQL-only commands needs a different authorized client.

The relay uses read-only tokens for GET requests, even in a project with write access. [GitHub hides draft releases from readers without push access](https://docs.github.com/en/rest/releases/releases#list-releases). Record the ID returned when creating a draft. An empty list or a 403 does not prove deletion. After an ambiguous write response, stop and ask an authorized maintainer to check the exact draft in GitHub before retrying. Do not pass a maintainer's credentials to the client.

The App is the publishing identity. Commit authorship and a tool's internal review record are separate. Two clients using the same App cannot satisfy GitHub's independent approval requirement for the App's own PR. Use another authorized GitHub reviewer when required. Never relax branch rules.

### Update, disconnect and remove

`bash extensions/devstack-tools/update.sh` preserves the selected modules. Use `--github` to opt in on an existing Mail-only installation. Worker restart invalidates pending and approved decisions. Disconnect in the dashboard to retire grants while keeping the protected App registration. To revoke access at GitHub as well, use the installation settings there. Disabling via `update.sh --without-github` retires project grants and removes the relay while leaving Mail running. Re-enabling requires fresh project grants. Disable GitHub before uninstalling Core. Use `uninstall.sh --confirm` to deactivate both CLIs. None of these commands deletes local repositories, databases or mail. The existing Tools publisher retains protected release files for managed rollback. Check any retained releases separately when decommissioning.

For regression tests run `python3 -B -m unittest discover -s extensions/devstack-tools/tests`. The hosted disposable-runner smoke test exercises fresh installation, failure recovery, update, rollback, removal and reconnection setup without registering an App. It must never run on a developer host.
