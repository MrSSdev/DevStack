#!/usr/bin/env bash
set -euo pipefail

[[ ( $# -eq 1 || ( $# -eq 2 && $2 == --canonical-browser ) ) && ! -e $1 && ! -L $1 ]] ||
  { echo 'Specify a new source checkout directory [--canonical-browser]' >&2; exit 2; }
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
git init --quiet "$1"
git -C "$1" fetch --no-tags --depth=1 https://github.com/paperclipai/paperclip.git "$upstream"
[[ $(git -C "$1" rev-parse FETCH_HEAD) == "$upstream" ]]
git -C "$1" checkout --quiet --detach "$upstream"
git -C "$1" apply --index --whitespace=nowarn "$integration/native-readiness.patch"
[[ $(git -C "$1" write-tree) == "$tree" ]]
printf 'Paperclip source %s overlay tree %s\n' "$upstream" "$tree"

if [[ ${2:-} == --canonical-browser ]]; then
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
  [[ $(git -C "$1" rev-parse :server/src/app.ts) == "$before" ]]
  git -C "$1" apply --unidiff-zero --index "$integration/canonical-browser.patch"
  composed=$(git -C "$1" write-tree)
  [[ $(git -C "$1" rev-parse :server/src/app.ts) == "$after" &&
     $(git -C "$1" diff --name-only "$tree" "$composed") == server/src/app.ts ]]
  printf 'Paperclip canonical-browser overlay tree %s\n' "$composed"
fi
