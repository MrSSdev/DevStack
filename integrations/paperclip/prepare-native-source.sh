#!/usr/bin/env bash
set -euo pipefail

[[ $# -eq 1 && ! -e $1 && ! -L $1 ]] || { echo 'Specify a new source checkout directory' >&2; exit 2; }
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
