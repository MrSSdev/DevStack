#!/usr/bin/env bash
# Check the GitHub event against the revision actually used by an installed job.
set -euo pipefail

fail() {
    printf 'CI revision verification failed: %s\n' "$*" >&2
    exit 1
}

[[ $# == 1 ]] || fail 'expected exactly one revision mode'
[[ $GITHUB_REPOSITORY == MrSSdev/DevStack ]] || fail 'unexpected repository'
[[ $GITHUB_SHA =~ ^[0-9a-f]{40}$ ]] || fail 'invalid workflow SHA'
checkout=$(git rev-parse HEAD)
parents=$(git show -s --format=%P HEAD)

case "$GITHUB_EVENT_NAME:$1" in
    push:integrated)
        case "$GITHUB_REF" in
            refs/heads/main|refs/heads/main-dot) ;;
            *) fail 'push ref is outside the acceptance branches' ;;
        esac
        [[ $EVENT_REF == "$GITHUB_REF" && $EVENT_DELETED == false ]] ||
            fail 'push payload ref or deletion status does not match'
        [[ $EVENT_AFTER == "$GITHUB_SHA" && $checkout == "$GITHUB_SHA" ]] ||
            fail 'checkout does not match the event after SHA'
        ;;
    pull_request:candidate|pull_request:topic)
        case "$GITHUB_BASE_REF" in
            main|main-dot) ;;
            *) fail 'PR base is outside the acceptance branches' ;;
        esac
        [[ $GITHUB_REF =~ ^refs/pull/[0-9]+/merge$ &&
            $EVENT_REF == "refs/heads/$GITHUB_BASE_REF" &&
            $EVENT_BASE =~ ^[0-9a-f]{40}$ &&
            $EVENT_TOPIC =~ ^[0-9a-f]{40}$ ]] ||
            fail 'invalid PR merge ref, base, or topic'
        if [[ $1 == candidate ]]; then
            [[ $checkout == "$GITHUB_SHA" && $parents == "$EVENT_BASE $EVENT_TOPIC" ]] ||
                fail 'checkout is not the event merge candidate with both expected parents'
        else
            [[ $checkout == "$EVENT_TOPIC" ]] || fail 'checkout does not match the PR topic SHA'
        fi
        ;;
    workflow_dispatch:manual)
        case "$GITHUB_REF" in
            refs/heads/main|refs/heads/main-dot) ;;
            *) fail 'manual ref is outside the acceptance branches' ;;
        esac
        [[ $checkout == "$GITHUB_SHA" ]] || fail 'checkout does not match the workflow SHA'
        ;;
    *) fail "unexpected event and revision mode ($GITHUB_EVENT_NAME:$1)" ;;
esac

printf 'repository=%s event=%s ref=%s mode=%s workflow_sha=%s checkout=%s tree=%s parents="%s" before=%s after=%s pr_base=%s pr_topic=%s\n' \
    "$GITHUB_REPOSITORY" "$GITHUB_EVENT_NAME" "$GITHUB_REF" "$1" "$GITHUB_SHA" \
    "$checkout" "$(git rev-parse 'HEAD^{tree}')" "$parents" \
    "${EVENT_BEFORE:-}" "${EVENT_AFTER:-}" "${EVENT_BASE:-}" "${EVENT_TOPIC:-}"
