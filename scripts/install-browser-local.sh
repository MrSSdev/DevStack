#!/usr/bin/env bash
# Browser-only vhost, shared by fresh Core install and the ordinary updater.
# Only the canonical browser files are prepared here. The installer/updater\n# separately changes browser admission for its fixed private Runner vhost.
set -Eeuo pipefail
umask 077

if [[ "$EUID" -ne 0 || "${BASH_SOURCE[0]}" != /opt/devstack/scripts/install-browser-local.sh ]]; then
  echo 'Run only from the installed Core install/update entry point.' >&2
  exit 2
fi
mode=fresh
receipt=''
if [[ "$#" -ne 0 ]]; then
  if [[ "$#" -ne 2 || ( "$1" != --prepare-update && "$1" != --rollback-update ) ||
    ! "$2" =~ ^/var/backups/devstack/update-[A-Za-z0-9]{8}$ ]]; then
    echo 'Expected a protected Core update backup.' >&2
    exit 2
  fi
  mode="$1"
  for dir in /var/backups /var/backups/devstack "$2"; do
    [[ -d "$dir" && ! -L "$dir" && "$(stat -c '%u' -- "$dir")" == 0 &&
      $((8#$(stat -c '%a' -- "$dir") & 022)) -eq 0 ]] || {
      echo 'Unsafe DevStack browser update backup.' >&2
      exit 1
    }
  done
  [[ "$(stat -c '%a' -- "$2")" == 700 ]] || {
    echo 'DevStack browser update backup is not private.' >&2
    exit 1
  }
  receipt="$2/browser-local.pending"
fi

certs=/etc/devstack/certs
ca=/var/lib/devstack/ca
available=/etc/nginx/sites-available/devstack-browser-local.conf
enabled=/etc/nginx/sites-enabled/devstack-browser-local.conf
leaf="$certs/devstack.local.pem"
key="$certs/devstack.local-key.pem"
template=/opt/devstack/scripts/devstack-browser-local-nginx.conf

for dir in /opt/devstack /opt/devstack/scripts /etc/devstack "$certs" /var/lib/devstack "$ca" /etc/nginx /etc/nginx/sites-available /etc/nginx/sites-enabled; do
  [[ -d "$dir" && ! -L "$dir" && "$(stat -c '%u' -- "$dir")" == 0 &&
    $((8#$(stat -c '%a' -- "$dir") & 022)) -eq 0 ]] || {
    echo 'Unsafe DevStack browser installation directory.' >&2
    exit 1
  }
done

files=("$leaf" "$key" "$available" "$enabled")
# Exact pre-callback browser template. A custom site is never upgraded.
previous_browser_sha=93ed2f17778d108c9b992f40b88418afd51666584bff45cd75ce9a2a21dd039f

sha256() {
  sha256sum -- "$1" | cut -d' ' -f1
}

identity() {
  stat -c '%d:%i' -- "$1"
}

owns_artifact() {
  local file="$1" record="$2" id digest
  read -r id digest <<< "$record"
  [[ "$id" =~ ^[0-9]+:[0-9]+$ && "$(identity "$file")" == "$id" &&
    "$(stat -c '%u' -- "$file")" == 0 ]] || return 1
  if [[ "$file" == "$enabled" ]]; then
    [[ "$digest" == symlink && -L "$file" && "$(readlink -- "$file")" == "$available" ]]
  else
    [[ "$digest" =~ ^[0-9a-f]{64}$ && -f "$file" && ! -L "$file" &&
      "$(sha256 "$file")" == "$digest" ]]
  fi
}

rollback_prepared_site() {
  local file i id digest
  [[ -f "$receipt" && ! -L "$receipt" && "$(stat -c '%u %a %h' -- "$receipt")" == '0 600 1' ]] || {
    echo 'Missing protected DevStack browser rollback record.' >&2
    return 1
  }
  local -a expected=()
  mapfile -t expected < "$receipt"
  if [[ "${expected[0]:-}" == replace-browser-vhost ]]; then
    [[ "${#expected[@]}" -eq 4 || "${#expected[@]}" -eq 5 ]] || return 1
    replace_browser_vhost restore "${expected[@]:1}"
    nginx -t && systemctl reload nginx || return 1
    rm -f -- "$receipt"
    return
  fi
  [[ "${#expected[@]}" -eq "${#files[@]}" ]] || return 1
  for i in "${!files[@]}"; do
    file="${files[i]}"
    read -r id digest <<< "${expected[i]}"
    [[ "$id" =~ ^[0-9]+:[0-9]+$ && ( "$file" == "$enabled" && "$digest" == symlink ||
       "$file" != "$enabled" && "$digest" =~ ^[0-9a-f]{64}$ ) ]] || return 1
    if [[ -e "$file" || -L "$file" ]] && ! owns_artifact "$file" "${expected[i]}"; then
      echo 'A browser artifact changed after preparation; not removing it.' >&2
      return 1
    fi
  done
  rm -f -- "$enabled" "$available" "$key" "$leaf"
  nginx -t && systemctl reload nginx || return 1
  rm -f -- "$receipt"
}

protected_browser_file() {
  local file="$1" mode="$2"
  [[ -f "$file" && ! -L "$file" &&
     "$(stat -c '%u %a %h' -- "$file")" == "0 $mode 1" ]]
}

has_protected_browser_site() {
  protected_browser_file "$leaf" 644 &&
    protected_browser_file "$key" 600 &&
    protected_browser_file "$available" 644 &&
    protected_browser_file "$template" 644 &&
    [[ -L "$enabled" && "$(stat -c '%u' -- "$enabled")" == 0 &&
       "$(readlink -- "$enabled")" == "$available" ]]
}

browser_witness() {
  /usr/bin/python3 -I -B -c "import sys; sys.path.insert(0, '/opt/devstack/daemon'); from panel_domains import verify_required_browser; verify_required_browser()"
}

check_browser_nginx() {
  local nginx_check
  if ! nginx_check="$(LC_ALL=C nginx -t 2>&1)"; then
    printf '%s\n' "$nginx_check" >&2
    return 1
  fi
  if [[ "$nginx_check" == *'conflicting server name "devstack.local"'* ]]; then
    echo 'An existing Nginx vhost claims devstack.local; no browser mapping was added.' >&2
    return 1
  fi
}

# Keep the prior vhost and the exact planned replacement identity in the
# existing private update receipt. No key, certificate or link is replaced.
replace_browser_vhost() (
  local stage record='' expected prior
  stage="$(mktemp -- "${available%/*}/.browser-vhost.XXXXXXXX")"
  trap 'rm -f -- "$stage"; if [[ -n "$record" ]]; then rm -f -- "$record"; fi' EXIT
  if [[ "$1" == prepare ]]; then
    expected="$(identity "$available") $previous_browser_sha"
    install -m 0644 -o root -g root "$template" "$stage"
    record="$(mktemp -- "${receipt}.XXXXXXXX")"
    printf '%s\n' replace-browser-vhost "$expected" "$(identity "$stage") $(sha256 "$stage")" > "$record"
    base64 -w0 -- "$available" >> "$record"
    ln -T -- "$record" "$receipt"
    rm -- "$record"
    record=''
    sync -f "$receipt"
  else
    prior="$2"
    expected="$3"
    [[ "${prior#* }" == "$previous_browser_sha" && "${expected#* }" == "$(sha256 "$template")" ]] || exit 1
    has_protected_browser_site || exit 1
    if [[ "$#" -eq 5 ]]; then
      [[ "${5#* }" == "$previous_browser_sha" ]] || exit 1
      if owns_artifact "$available" "$5"; then exit 0; fi # restored, reload still pending
    elif owns_artifact "$available" "$prior"; then
      exit 0 # interrupted before upgrade
    fi
    owns_artifact "$available" "$expected" || exit 1
    base64 --decode <<< "$4" > "$stage"
    [[ "$(sha256 "$stage")" == "$previous_browser_sha" ]] || exit 1
    chmod 0644 -- "$stage"
    # Persist the planned restore inode before the rename. A retry can
    # finish the reload without adopting an identical operator replacement.
    record="$(mktemp -- "${receipt}.XXXXXXXX")"
    printf '%s\n' replace-browser-vhost "$prior" "$expected" "$4" "$(identity "$stage") $previous_browser_sha" > "$record"
    mv -T -- "$record" "$receipt"
    record=''
    sync -f "$receipt"
  fi
  if ! has_protected_browser_site || ! owns_artifact "$available" "$expected"; then
    echo 'The managed browser vhost changed; refusing to replace it.' >&2
    exit 1
  fi
  mv -T -- "$stage" "$available"
  sync -f "$available"
)

if [[ "$mode" == --rollback-update ]]; then
  rollback_prepared_site
  exit
fi

for file in "$leaf" "$key" "$available" "$enabled"; do
  if [[ -e "$file" || -L "$file" ]]; then
    # A deliberate downgrade can withdraw the publication but leave its
    # managed vhost. Reuse only the exact protected site after a new trusted
    # witness, or replace the one supported older template under receipt.
    if [[ "$mode" == --prepare-update ]] && has_protected_browser_site; then
      if cmp -s -- "$template" "$available"; then
        browser_witness
        exit 0
      fi
      if [[ "$(sha256 "$available")" == "$previous_browser_sha" ]]; then
        replace_browser_vhost prepare
        if ! check_browser_nginx || ! systemctl reload nginx || ! browser_witness; then
          rollback_prepared_site
          exit 1
        fi
        exit 0
      fi
    fi
    echo 'A browser certificate or vhost already exists; refusing to replace or adopt it.' >&2
    if [[ "$mode" == --prepare-update ]]; then exit 3; fi
    exit 1
  fi
done
if [[ "$mode" == --prepare-update && -f "$2/panel-domains.before.json" ]]; then
  echo 'Previously published browser site is missing; refusing to recreate it.' >&2
  exit 1
fi
for file in "$ca/rootCA.pem" "$ca/rootCA-key.pem" "$template"; do
  [[ -f "$file" && ! -L "$file" && "$(stat -c '%u %h' -- "$file")" == '0 1' &&
    $((8#$(stat -c '%a' -- "$file") & 022)) -eq 0 ]] || {
    echo 'Expected the existing protected DevStack CA and browser template.' >&2
    exit 1
  }
done
[[ "$(stat -c '%a' -- "$ca/rootCA-key.pem")" == 600 ]] || {
  echo 'Existing DevStack CA key permissions are unsafe.' >&2
  exit 1
}

scratch=''
site_stage=''
link_stage=''
receipt_stage=''
receipt_created=0
staged=()
created=()
expected=()
activated=0
reload_attempted=0
cleanup() {
  local status="$?" i file cleanup_ok=1
  if [[ "$activated" -eq 0 ]]; then
    for ((i=${#created[@]} - 1; i >= 0; i--)); do
      file="${files[created[i]]}"
      if [[ -e "$file" || -L "$file" ]]; then
        if owns_artifact "$file" "${expected[created[i]]}"; then
          rm -f -- "$file" || cleanup_ok=0
        else
          echo 'A browser artifact changed after creation; not removing it.' >&2
          cleanup_ok=0
        fi
      fi
    done
    if [[ "$reload_attempted" -eq 1 ]] && ! { nginx -t && systemctl reload nginx; }; then
      echo 'Review the existing Nginx configuration before retrying.' >&2
      cleanup_ok=0
    fi
  fi
  if [[ "${#staged[@]}" -ne 0 ]]; then rm -f -- "${staged[@]}"; fi
  if [[ -n "$scratch" ]]; then rmdir -- "$scratch" || true; fi
  if [[ -n "$site_stage" ]]; then rmdir -- "$site_stage" || true; fi
  if [[ -n "$link_stage" ]]; then rmdir -- "$link_stage" || true; fi
  if [[ -n "$receipt_stage" ]]; then rm -f -- "$receipt_stage"; fi
  if [[ "$activated" -eq 0 && "$receipt_created" -eq 1 && "$cleanup_ok" -eq 1 ]]; then
    rm -f -- "$receipt"
  fi
  # Code 3 means only the deliberate no-adoption exit above this trap.
  if [[ "$cleanup_ok" -eq 0 || "$status" -eq 3 ]]; then exit 1; fi
}
trap cleanup EXIT

# Stage each artifact on the same filesystem as its destination. Linux
# hardlinks atomically refuse a concurrently created path, unlike install
# and mv. The pending record binds the planned names to these exact inodes.
scratch="$(mktemp -d "$certs/.browser-local.XXXXXXXX")"
site_stage="$(mktemp -d "${available%/*}/.browser-local.XXXXXXXX")"
link_stage="$(mktemp -d "${enabled%/*}/.browser-local.XXXXXXXX")"
staged=("$scratch/leaf.pem" "$scratch/key.pem" "$site_stage/site.conf" "$link_stage/site.conf")
CAROOT="$ca" mkcert -cert-file "${staged[0]}" -key-file "${staged[1]}" devstack.local
chmod 0644 -- "${staged[0]}"
chmod 0600 -- "${staged[1]}"
install -m 0644 -o root -g root "$template" "${staged[2]}"
ln -s -- "$available" "${staged[3]}"
for i in 0 1 2; do
  id="$(identity "${staged[i]}")"
  digest="$(sha256 "${staged[i]}")"
  expected+=("$id $digest")
done
id="$(identity "${staged[3]}")"
expected+=("$id symlink")
if [[ "$mode" == --prepare-update ]]; then
  [[ ! -e "$receipt" && ! -L "$receipt" ]] || exit 1
  receipt_stage="$(mktemp -- "${receipt}.XXXXXXXX")"
  printf '%s\n' "${expected[@]}" > "$receipt_stage"
  ln -T -- "$receipt_stage" "$receipt"
  receipt_created=1
  rm -- "$receipt_stage"
  sync -f "$receipt"
fi
for i in "${!files[@]}"; do
  ln -P -T -- "${staged[i]}" "${files[i]}"
  created+=("$i")
  rm -- "${staged[i]}"
done
rmdir -- "$link_stage"
link_stage=''
check_browser_nginx
reload_attempted=1
systemctl reload nginx
browser_witness
activated=1
if [[ "$mode" == --prepare-update ]]; then exit 0; fi

# A fresh install can notify immediately. The updater publishes separately
# while holding the existing executor update guard, then notifies after unlock.
/usr/bin/python3 -I -B /opt/devstack/daemon/devstackd.py --require-core-browser-domain
