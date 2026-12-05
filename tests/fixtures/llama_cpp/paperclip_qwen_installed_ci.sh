#!/usr/bin/env bash
set -Eeuo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID -ne 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(. /etc/os-release && printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]]

stack="$PWD/qwen-stack"
bootstrap="$PWD/pc01-bootstrap"
export PC01_EVIDENCE_DIR="$RUNNER_TEMP/qwen-installed-evidence"
mkdir "$PC01_EVIDENCE_DIR"
test "$(git -C "$stack" rev-parse HEAD)" = "$QWEN_STACK"
test "$(git -C "$bootstrap" rev-parse HEAD)" = "$PC01_BOOTSTRAP"
git -C "$stack" fetch --no-tags origin "$QWEN_RUNTIME"
test "$(git -C "$stack" rev-parse FETCH_HEAD)" = "$QWEN_RUNTIME"
git -C "$stack" diff --exit-code "$QWEN_RUNTIME" "$QWEN_STACK" -- \
  daemon/paperclip_pc01.py daemon/paperclip_qwen.py daemon/project_executor_sessions.py daemon/ai_project_tools.py \
  scripts/core-release.py scripts/devstack-paperclip.socket scripts/devstack-paperclip-instance.service
printf 'harness=%s stack=%s qwen_runtime=%s pc01_bootstrap=%s\n' \
  "$(git rev-parse HEAD)" "$QWEN_STACK" "$QWEN_RUNTIME" "$PC01_BOOTSTRAP" | tee "$PC01_EVIDENCE_DIR/revisions.txt"

export QWEN_ENTRY="$PWD/tests/fixtures/llama_cpp/paperclip_qwen_installed_entry.py"
export QWEN_BOOTSTRAP_DIR="$bootstrap/tests/fixtures/paperclip-pc01"
export QWEN_PLAYWRIGHT="$RUNNER_TEMP/qwen-playwright"
mkdir "$QWEN_PLAYWRIGHT"
cp "$stack/extensions/devstack-tools/package.json" "$QWEN_PLAYWRIGHT/"
(cd "$QWEN_PLAYWRIGHT" && npm install --ignore-scripts --no-audit --no-fund --registry=https://registry.npmjs.org/)

# Reuse the pinned PC-01 prerequisite installation and cleanup. Only its final
# test command is replaced in the temporary copy. The checkout stays at the pin.
python3 -I - "$QWEN_BOOTSTRAP_DIR/installed-ci.sh" "$RUNNER_TEMP/qwen-bootstrap.sh" <<'PY'
from pathlib import Path
import sys

source = Path(sys.argv[1]).read_text()
hook = '''sudo install -o root -g root -m 0600 tests/fixtures/paperclip-pc01/probe.py /etc/devstack/paperclip-pc01-probe.py
python3 -I tests/fixtures/paperclip-pc01/installed-smoke.py "$work" "$(command -v node)"
'''
assert source.count(hook) == 1 and source.endswith(hook)
Path(sys.argv[2]).write_text(source.replace(hook, '''sudo apt-get install -y --no-install-recommends strace
python3 -I "$QWEN_ENTRY" "$work" "$(command -v node)"
'''))
PY
cd "$stack"
bash "$RUNNER_TEMP/qwen-bootstrap.sh" | tee "$PC01_EVIDENCE_DIR/run.log"
