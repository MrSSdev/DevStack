# Change checks and release acceptance

## Everyday changes to main

On PRs targeting `main` and pushes to `main`, [DevStack checks](checks.yml) and [Installed isolation check](isolation-check.yml) select tests from [the complete Git diff](../../tests/ci_scope.py). Both run the [scope and security checks](select-tests.yml). Ordinary Markdown documentation needs only those checks. Documents shipped in Windows packages also trigger package tests. Changing the Tools manifest runs Tools and the Tools browser group. Mixed changes combine requirements. Shared code or an uncertain change set triggers the full suite.

The installed isolation workflow runs the selected Bubblewrap backport check separately so a failure can be retried while the Programmer tests continue. A full PR also runs the Paperclip fresh installation, Native readiness and installed PC-01 checks on disposable runners. Candidate jobs exercise the merge commit. Programmer topic jobs check the merge parents before testing the PR head.

Require successful scope checks and a successful result for every selected job and matrix leg. Skips are valid only for work outside the selected scope or event. A green documentation run alone cannot qualify a release.

## Full release coverage

Before deploying `main`, use a successful full push for the exact release SHA or dispatch the full suite below. A full push requires both automatic workflows. A release dispatch runs the backport and Programmer together under `programmer` in `checks.yml`. On `main-dot` all 15 workflows still run on every push, including documentation changes. Its PR filters are unchanged.

| Main push jobs | Main-dot workflows | Required release evidence |
| --- | --- | --- |
| `core` | `final-cloud-acceptance.yml` | Ubuntu 26.04 fresh Core install and direct upgrade from `a4c7cc737746ea81fdc21e03b7de56d0f471bfd3`, including rollback, persisted state and retry |
| `backport`, `programmer` | `bubblewrap-backport.yml` | Authenticated temporary backport rebuild and rollback, installed Programmer, AI adapter, desktop/mobile panel and Tools upgrade/rollback |
| `ci`, `tools` | `ci.yml`, `devstack-tools.yml` | PHP/Python/security, frontend/build, Windows PowerShell, installed Tools and real read-only Mailpit |
| `browser`, `mailpit` | `browser-main-dot.yml`, `mailpit-main-dot.yml` | All installed browser groups, real mailbox and Mailpit smoke checks |
| `laravel`, `services` | `laravel-installer-main-dot.yml`, `optional-services.yml` | Official Laravel installer matrix and Core-only fresh/upgrade/stopped-services scenarios |
| `isolation`, `runtime` | `project-isolation.yml`, `project-runtime.yml` | Hosted isolation fixtures and installed PHP runtime |
| `reader`, `source` | `widget-reader-main-dot.yml`, `widgets-source-main-dot.yml` | Linux reader/service contracts and exact source archive verification |
| `widgets`, `telemetry` | `widgets-main-dot.yml` | Windows MSIX, installer and first-installation package verification, Linux metrics and Windows telemetry installer checks |
| `layout`, `notifications` | `windows-component-layout-main-dot.yml`, `windows-local-notifications-main-dot.yml` | Windows component layout, migration and notification launcher |

## Verify the promoted revision

Set `branch` to the target branch and `sha` to its approved full commit ID. Verify the remote tip and list runs for that revision.

```bash
repo=MrSSdev/DevStack
[[ $sha =~ ^[0-9a-f]{40}$ ]] &&
  test "$(git ls-remote "https://github.com/$repo.git" "refs/heads/$branch" | cut -f1)" = "$sha" &&
  gh run list --repo "$repo" --branch "$branch" --commit "$sha" --limit 100 \
    --json databaseId,workflowName,event,headBranch,headSha,status,conclusion,url
```

If the approved `main` tip has only partial coverage, start the release run once. A changed tip fails the SHA check. Repeat the listing above to find the run.

```bash
test "$branch" = main &&
  gh workflow run checks.yml --repo "$repo" --ref main -f expected_sha="$sha"
```

For each required run, set `run` to its `databaseId` and inspect all jobs, including matrix legs.

```bash
gh api --paginate "repos/$repo/actions/runs/$run/jobs?filter=latest&per_page=100" \
  --jq '.jobs[] | [.name, .status, .conclusion] | @tsv'
```

Each required job must be present, completed and successful. Check both final Core artifacts and the Programmer revision artifact for the intended branch ref and matching `workflow_sha` and `checkout`. A push requires `event=push`, `mode=integrated` and a matching `after`. The full `main` dispatch requires `event=workflow_dispatch` and `mode=manual`. PR runs, individual workflow dispatches and runs on other branches cannot replace this evidence. Record the Core scenario results, Programmer log, panel screenshots and run links. Recheck the tip before deployment.

The historical `core-baseline.yml` remains a pinned release test. The explicit `first-installation.yml` dispatch and eligible non-push backport builds retain their workflow artifact routes. Acceptance pushes keep verification evidence and temporary inter-job build inputs. The temporary backport, widget, first-installation and notification packages are verified on the runners. The workflow permissions are read-only.
