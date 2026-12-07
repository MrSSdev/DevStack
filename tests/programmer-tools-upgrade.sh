#!/usr/bin/env bash
set -Eeuo pipefail
[[ $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted && $EUID -ne 0 ]]
base=/opt/devstack-tools
[[ ! -e $base && ! -L $base ]]
protected=3db6b7a37cff4b7a8f4862e77b38e048a47b71f8
old_build=6bd37a1f07ff433d3e04609fe333ccabf26a689110b12d28949fdc9dda632295
stage=$(mktemp -d "$RUNNER_TEMP/programmer-old-tools.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
# Full event checkout includes protected main. Extract only the pinned Tools.
test "$(git rev-parse --verify "$protected^{commit}")" = "$protected"
git archive "$protected" extensions/devstack-tools | tar -x -C "$stage"
bash "$stage/extensions/devstack-tools/install.sh"
old_release=$(readlink -e "$base/current")
test "$(cat "$old_release/BUILD")" = "$old_build"
cmp "$stage/extensions/devstack-tools/mail/mailpit.py" "$old_release/mail/mailpit.py"

# BUILD is the ordered SHA-256 manifest of the distribution, independent
# of Git commit, npm's generated lockfile and the installed release name.
tools_source=extensions/devstack-tools
expected=$(cd "$tools_source" && sha256sum -- package.json manifest.json project-cards.json install.sh publish.sh \
  update.sh uninstall.sh rollback.sh smoke.cjs bin/playwright bin/playwright-cli bin/devstack-mail paperclip-hosts.sh \
  mail/cli.py mail/contract.py mail/mailpit.py mail/message.py skills/devstack-tools/SKILL.md \
  skills/devstack-tools/references/mail.md skills/devstack-playwright/SKILL.md skills/devstack-mail/SKILL.md |
  sha256sum | cut -d' ' -f1)
[[ $expected != "$old_build" ]]
bash "$tools_source/update.sh"
candidate=$(readlink -e "$base/current")
[[ $candidate != "$old_release" && $(readlink -e "$base/previous") == "$old_release" ]]
test "$(cat "$candidate/BUILD")" = "$expected"
cmp "$tools_source/mail/mailpit.py" "$candidate/mail/mailpit.py"
test "$(find "$base/releases" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 2

bash "$tools_source/rollback.sh"
[[ $(readlink -e "$base/current") == "$old_release" && $(cat "$base/current/BUILD") == "$old_build" ]]
bash "$tools_source/rollback.sh"
[[ $(readlink -e "$base/current") == "$candidate" && $(cat "$base/current/BUILD") == "$expected" ]]
echo "PASS installed Tools separate update and rollback: protected=$protected old_BUILD=$old_build checkout=$(git rev-parse HEAD) candidate_BUILD=$expected"
