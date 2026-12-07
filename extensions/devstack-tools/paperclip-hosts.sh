#!/usr/bin/env bash
# The separately provisioned Paperclip vhost is the persistent configuration
# signal. The loopback mapping confers no authority over Nginx or Paperclip.
paperclip_local_vhost() {
  local file="$1" domain="$2" path mode owner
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
  paperclip_loopback_vhost "$domain" < "$file"
}

# Recognize only the supported single-server layout. Includes, additional
# locations and reordered or repeated access rules can change its meaning.
paperclip_loopback_vhost() {
  local domain="$1"
  [[ "$domain" == paperclip.test || "$domain" == paperclip.local ]] || return 1
  awk -v domain="$domain" '
    BEGIN {
      connection = domain == "paperclip.test" ? "$pc01_paperclip_connection" : "$pc01_paperclip_local_connection"
      headers["Host"] = headers["X-Forwarded-Host"] = domain ";"
      headers["X-Forwarded-Proto"] = "https;"
      headers["X-Forwarded-Port"] = "443;"
      headers["X-Forwarded-For"] = headers["X-Real-IP"] = "127.0.0.1;"
      headers["Forwarded"] = "\"\";"
      headers["Authorization"] = "$http_authorization;"
      headers["X-Paperclip-Run-Id"] = "$http_x_paperclip_run_id;"
      headers["Upgrade"] = "$http_upgrade;"
      headers["Connection"] = connection ";"
    }
    {
      sub(/#.*/, "")
      sub(/^[[:space:]]+/, "")
      sub(/[[:space:]]+$/, "")
      gsub(/[[:space:]]+/, " ")
      if ($0 == "") next
    }
    stage == 0 && $0 == "map $http_upgrade " connection " {" { stage = 1; next }
    stage == 1 && $0 == "default upgrade;" { stage = 2; next }
    stage == 2 && $0 == "\047\047 close;" { stage = 3; next }
    stage == 3 && $0 == "}" { stage = 4; has_map = 1; next }
    (stage == 0 || stage == 4) && $0 == "server {" { stage = 5; next }
    stage == 5 && $0 == "listen 127.0.0.1:443 ssl;" { stage = 6; next }
    stage == 6 && $0 == "server_name " domain ";" { stage = 7; next }
    stage == 7 && $0 == "allow 127.0.0.1;" { stage = 8; next }
    stage == 8 && $0 == "deny all;" { stage = 9; next }

    stage == 9 && $0 == "location / {" { stage = 10; next }
    stage == 9 && $0 == "if ($ssl_server_name != " domain ") { return 421; }" && !seen["sni"]++ { next }
    stage == 9 && $0 == "if ($http_host != " domain ") { return 421; }" && !seen["host"]++ { next }
    stage == 9 && ($0 == "access_log off;" || $0 == "ssl_protocols TLSv1.2 TLSv1.3;" ||
        $0 ~ /^ssl_certificate(_key)? \/[a-zA-Z0-9_./-]+;$/) && !seen[$1]++ { next }

    stage == 10 && $0 ~ /^proxy_pass http:\/\/127\.0\.0\.1:[1-9][0-9]*;$/ {
      port = $2
      sub(/^http:\/\/127\.0\.0\.1:/, "", port)
      if ((port + 0) > 65535) exit 1
      stage = 11
      next
    }
    stage == 11 && $0 == "proxy_http_version 1.1;" && !seen[$1]++ { next }
    stage == 11 && $1 == "proxy_set_header" && NF == 3 && ($2 in headers) &&
        $3 == headers[$2] && ($2 != "Connection" || has_map) && !seen[$2]++ { next }
    stage == 11 && $0 == "}" { stage = 12; next }
    stage == 12 && $0 == "}" { stage = 13; next }
    { exit 1 }
    END { if (stage != 13) exit 1 }
  '
}

sync_paperclip_tool_domain() {
  [[ -f /opt/devstack/daemon/tool_domains.py ]] || return 0
  local domain
  for domain in paperclip.test paperclip.local; do
    if paperclip_local_vhost "/etc/nginx/sites-enabled/zz-$domain.conf" "$domain"; then
      sudo -- /usr/bin/python3 -I /opt/devstack/daemon/devstackd.py --register-tool-domain "$domain" || return
    fi
  done
}
