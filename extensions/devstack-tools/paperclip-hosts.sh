#!/usr/bin/env bash
# The separately provisioned Paperclip vhost is the persistent configuration
# signal. The loopback mapping confers no authority over Nginx or Paperclip.
paperclip_local_vhost() {
  local file="$1" path mode owner
  for path in /etc /etc/nginx /etc/nginx/sites-enabled; do
    [[ -d "$path" && ! -L "$path" ]] || return 1
    read -r owner mode < <(stat -c '%u %a' -- "$path")
    [[ "$owner" == 0 && "$mode" =~ ^[0-7]+$ ]] || return 1
    (( (8#$mode & 022) == 0 )) || return 1
  done
  [[ -f "$file" && ! -L "$file" ]] || return 1
  read -r owner mode < <(stat -c '%u %a' -- "$file")
  [[ "$owner" == 0 && "$mode" =~ ^[0-7]+$ ]] || return 1
  (( (8#$mode & 022) == 0 )) || return 1
  paperclip_loopback_vhost < "$file"
}

# Recognize the supported vhost layout without querying a running service.
paperclip_loopback_vhost() {
  awk '
    { sub(/#.*/, ""); sub(/^[[:space:]]+/, ""); sub(/[[:space:]]+$/, "") }
    /^listen[[:space:]]/ { listeners++; loopback += ($0 ~ /^listen[[:space:]]+127\.0\.0\.1:443[[:space:]]+ssl;$/) }
    /^server_name[[:space:]]/ { names++; paperclip += ($0 ~ /^server_name[[:space:]]+paperclip\.test;$/) }
    /^allow[[:space:]]+127\.0\.0\.1;$/ { loopback_allowed = 1 }
    /^deny[[:space:]]+all;$/ { others_denied = 1 }
    /^proxy_pass[[:space:]]+http:\/\/127\.0\.0\.1:[0-9]+;$/ { local_upstream = 1 }
    END { exit !(listeners == 1 && loopback == 1 && names == 1 && paperclip == 1 &&
                 loopback_allowed && others_denied && local_upstream) }
  '
}

sync_paperclip_tool_domain() {
  [[ -f /opt/devstack/daemon/tool_domains.py ]] || return 0
  paperclip_local_vhost /etc/nginx/sites-enabled/zz-paperclip.test.conf || return 0
  sudo -- /usr/bin/python3 -I /opt/devstack/daemon/devstackd.py --register-tool-domain paperclip.test
}
