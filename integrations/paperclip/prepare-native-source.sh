#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo 'Specify a new source checkout directory [--canonical-browser] [--owner-recovery] [--maintenance-startup]' >&2
  exit 2
}
[[ $# -ge 1 && $# -le 4 && ! -e $1 && ! -L $1 ]] || usage
checkout=$1
shift
canonical_browser=0
owner_recovery=0
maintenance_startup=0
for optional; do
  case $optional in
    --canonical-browser) [[ $canonical_browser == 0 ]] || usage; canonical_browser=1 ;;
    --owner-recovery) [[ $owner_recovery == 0 ]] || usage; owner_recovery=1 ;;
    --maintenance-startup) [[ $maintenance_startup == 0 ]] || usage; maintenance_startup=1 ;;
    *) usage ;;
  esac
done
[[ $maintenance_startup == 0 || $canonical_browser == 1 ]] || usage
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

if [[ $maintenance_startup == 1 ]]; then
  # The previous source uses its own reviewed native patch and pin.
  case "$composed" in
    599baebb9e094d95745dab1c22382105449009fe) expected=0821aa54798e421ff97d5642ade28df1c0d6b42d ;;
    c99e769f13cfa995b1ac563bbf41e028ca6c2feb) expected=d9afd1d3e0d9dbc95c83df4d2c1376ceeba59c6b ;;
    7a8dd43581b7584f31d46e2a436727dd4be0d08a) expected=e34f755824194c73a5b9d8eaf12c9d4a97049eb3 ;;
    66baf872ee17446590eeca5d5669918197a07756) expected=f1cb508604a2144f3f413cef5eb3990d3fb9b515 ;;
    260f5fc40ce3dd2c85bf8cd1187e849f834d80fa) expected=4fffa92260c0647b2ac83709abb8371d7d40f564 ;;
    979d1975cac8a999ce3e0ce4da9343c8b28d9b09) expected=5a205666786738e47c60ed32b33c3f790b140d1c ;;
    7910c2f05264fb25663b23616d900806ee34f498) expected=c375952f7d23a9e7dd3695bca160796ecbd6f227 ;;
    919a0655adc79a95619a24d188498a8abff3a0df) expected=8f41d8aeec6511c2bc5bee9602e6937bfe324e93 ;;
    06c8a5f06ff79c42659429fa2ce1a04103f61d67) expected=c91db346d2101d257316bcb4c653e4787665d60f ;;
    43226f3a8438bce3df4b57b6374dcfdefcef2e06) expected=fac5a553d7b44a857aa8db81732556855e4e09ae ;;
    4152254d4e2b8dfb829130d5ae82fa63dcb91986) expected=581867562150d37a26c6dc552e01e5df9b8ed802 ;;
    518485e1dcc344b6b542064245aa95e2e6d7c1f6) expected=f178c7fbfe55705085e11f4cee1551a54e06c017 ;;
    87abac98608654d450316d8d25ba22fea82ca61a) expected=8a50c63009f09023302463fb4d644d36e5d39437 ;;
    *) echo "Unsupported maintenance source tree" >&2; exit 1 ;;
  esac
  hook="$integration/maintenance-startup.patch"
  printf '%s  %s\n' 7e0503996321c65644f28569bb6587bb407fada1091b1778b3b1f37c41ab220a "$hook" | sha256sum --check
  git -C "$checkout" apply --index "$hook"
  [[ $(git -C "$checkout" write-tree) == "$expected" &&
     $(git -C "$checkout" diff --name-only "$composed" "$expected") == server/src/index.ts ]]
  printf 'Paperclip maintenance-capable source tree %s\n' "$expected"
fi
