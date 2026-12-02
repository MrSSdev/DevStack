# Acceptance for an exact integrated SHA

Every push to `main` or `main-dot` in `MrSSdev/DevStack` schedules the following live-code checks, including pushes that change only documentation. PR checks keep their path filters. Candidate jobs exercise the GitHub merge commit. The installed Programmer topic job verifies that merge commit's two parents before switching to and testing the exact PR head separately.

| Workflow files | Required push evidence |
| --- | --- |
| `final-cloud-acceptance.yml` | Ubuntu 26.04 fresh Core install and direct upgrade from `a4c7cc737746ea81fdc21e03b7de56d0f471bfd3`, including rollback, persisted state and retry |
| `bubblewrap-backport.yml` | Authenticated temporary backport rebuild and rollback, plus installed Programmer, AI adapter, desktop/mobile panel and the separate Tools upgrade/rollback |
| `ci.yml`, `devstack-tools.yml` | PHP/Python/security, frontend/build, Windows PowerShell, installed Tools and real read-only Mailpit |
| `browser-main-dot.yml`, `mailpit-main-dot.yml` | Full installed browser groups, real mailbox and Mailpit smoke checks |
| `laravel-installer-main-dot.yml`, `optional-services.yml` | Official Laravel installer matrix and the Core-only fresh/upgrade/stopped-services scenarios |
| `project-isolation.yml`, `project-runtime.yml` | Hosted isolation fixtures and installed PHP runtime |
| `widget-reader-main-dot.yml`, `widgets-source-main-dot.yml` | Linux reader/service contracts and exact source archive verification |
| `widgets-main-dot.yml` | Windows MSIX, installer and first-installation package verification, Linux metrics and Windows telemetry installer checks |
| `windows-component-layout-main-dot.yml`, `windows-local-notifications-main-dot.yml` | Windows component layout, migration and notification launcher |

## Verify the promoted revision

After a separately authorized push, set `branch` to the target branch and `sha` to its full promoted commit. Compare the remote tip and query the Actions runs for that exact branch, event and commit.

```bash
test "$(git ls-remote https://github.com/MrSSdev/DevStack.git "refs/heads/$branch" | cut -f1)" = "$sha"
gh run list --repo MrSSdev/DevStack --branch "$branch" --commit "$sha" --event push \
  --limit 100 --json workflowName,event,headBranch,headSha,conclusion,url
```

Require a successful push run for every workflow in the table. Inspect each expected job and matrix leg with `gh run view RUN_ID --repo MrSSdev/DevStack --json jobs`. An absent, skipped, cancelled or failed run or job leaves the gate incomplete. In both final Core artifacts and the integrated Programmer revision artifact, require `event=push`, the intended `refs/heads/` ref, and the promoted SHA in the workflow, checkout and after fields. Record the two Core scenario results, Programmer log and panel screenshots alongside the supporting run links. A manual dispatch, a PR check, or a run on the other branch is separate evidence even if its tree matches. Repeat the tip and run checks for a later promoted SHA.

The historical `core-baseline.yml` remains a pinned release test. The explicit `first-installation.yml` dispatch and eligible non-push backport builds retain their workflow artifact routes. Acceptance pushes keep verification evidence and temporary inter-job build inputs. The temporary backport, widget, first-installation and notification packages are verified on the runners. The workflow permissions are read-only.
