#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo 'Specify a new source checkout directory [--canonical-browser] [--owner-recovery]' >&2
  exit 2
}
[[ $# -ge 1 && $# -le 3 && ! -e $1 && ! -L $1 ]] || usage
checkout=$1
shift
canonical_browser=0
owner_recovery=0
for optional; do
  case $optional in
    --canonical-browser) [[ $canonical_browser == 0 ]] || usage; canonical_browser=1 ;;
    --owner-recovery) [[ $owner_recovery == 0 ]] || usage; owner_recovery=1 ;;
    *) usage ;;
  esac
done
integration=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
{
  read -r upstream_key upstream
  read -r tree_key tree
  read -r overlay_key overlay_sha
  ! read -r extra
} < "$integration/native-readiness.pin"
[[ $upstream_key == upstream && $upstream =~ ^[0-9a-f]{40}$ &&
   $tree_key == tree && $tree =~ ^[0-9a-f]{40}$ &&
   $overlay_key == overlay_sha256 && $overlay_sha =~ ^[0-9a-f]{64}$ ]]
printf '%s  %s\n' "$overlay_sha" "$integration/native-readiness.patch" | sha256sum --check
git init --quiet "$checkout"
git -C "$checkout" fetch --no-tags --depth=1 https://github.com/paperclipai/paperclip.git "$upstream"
[[ $(git -C "$checkout" rev-parse FETCH_HEAD) == "$upstream" ]]
git -C "$checkout" checkout --quiet --detach "$upstream"
git -C "$checkout" apply --index --whitespace=nowarn "$integration/native-readiness.patch"
[[ $(git -C "$checkout" write-tree) == "$tree" ]]
printf 'Paperclip source %s overlay tree %s\n' "$upstream" "$tree"

if [[ $owner_recovery == 1 ]]; then
  {
    read -r base_key native_base_tree
    read -r tree_key recovery_tree
    read -r overlay_key recovery_sha
    ! read -r extra
  } < "$integration/owner-recovery.pin"
  [[ $base_key == native_base_tree && $native_base_tree == "$tree" &&
     $tree_key == tree && $recovery_tree =~ ^[0-9a-f]{40}$ &&
     $overlay_key == overlay_sha256 && $recovery_sha =~ ^[0-9a-f]{64}$ ]]
  printf '%s  %s\n' "$recovery_sha" "$integration/owner-recovery.patch" | sha256sum --check
  git -C "$checkout" apply --index --whitespace=nowarn "$integration/owner-recovery.patch"
  [[ $(git -C "$checkout" write-tree) == "$recovery_tree" ]]
  tree=$recovery_tree
  printf 'Paperclip optional owner-recovery overlay tree %s\n' "$tree"
fi

if [[ $canonical_browser == 1 ]]; then
  {
    read -r before_key before
    read -r after_key after
    read -r patch_key patch_sha
    ! read -r extra
  } < "$integration/canonical-browser.pin"
  [[ $before_key == app_before && $before =~ ^[0-9a-f]{40}$ &&
     $after_key == app_after && $after =~ ^[0-9a-f]{40}$ &&
     $patch_key == patch_sha256 && $patch_sha =~ ^[0-9a-f]{64}$ ]]
  printf '%s  %s\n' "$patch_sha" "$integration/canonical-browser.patch" | sha256sum --check
  [[ $(git -C "$checkout" rev-parse :server/src/app.ts) == "$before" ]]
  git -C "$checkout" apply --unidiff-zero --index "$integration/canonical-browser.patch"
  composed=$(git -C "$checkout" write-tree)
  [[ $(git -C "$checkout" rev-parse :server/src/app.ts) == "$after" &&
     $(git -C "$checkout" diff --name-only "$tree" "$composed") == server/src/app.ts ]]
  printf 'Paperclip canonical-browser overlay tree %s\n' "$composed"
fi
