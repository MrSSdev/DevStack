#!/usr/bin/env bash
# Disposable GitHub runner only; no system services or real accounts.
set -Eeuo pipefail

browser_host=paperclip.local
private_host=paperclip-machine.fixture.test
script_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
browser_renderer="$script_root/integrations/paperclip/render-browser-domain.py"

emit_vhost() {
  local host=$1 port=$2 backend=$3
  # The host, ports and certificates are fixed fixture inputs. This is the
  # loopback/SNI/forwarded-header shape of the earlier DevStack nginx example;
  # the literal historical upstream was intentionally not carried over.
  cat <<NGINX
server {
  listen 127.0.0.1:$port ssl;
  server_name $host;
  allow 127.0.0.1;
  deny all;
  if (\$ssl_server_name != $host) { return 421; }
  if (\$http_host != "$host:$port") { return 421; }
  ssl_certificate $host.pem;
  ssl_certificate_key $host.key;
  ssl_protocols TLSv1.2 TLSv1.3;
  proxy_http_version 1.1;
  proxy_set_header Host "$host:$port";
  proxy_set_header X-Forwarded-Host "$host:$port";
  proxy_set_header X-Forwarded-Proto https;
  proxy_set_header X-Forwarded-Port $port;
  proxy_set_header X-Forwarded-For 127.0.0.1;
  proxy_set_header X-Real-IP 127.0.0.1;
  proxy_set_header Forwarded "";
  proxy_set_header Upgrade \$http_upgrade;
  proxy_set_header Connection \$fixture_connection;
  location / {
    proxy_pass http://127.0.0.1:$backend;
  }
  location ~ "^/api/companies/[^/]+/events/ws\$" {
    if (\$http_origin != "https://$host:$port") { return 403; }
    proxy_pass http://127.0.0.1:$backend;
  }
}
NGINX
}

assert_vhost_config() {
  local host=$1 port=$2 backend=$3 config count
  config=$(emit_vhost "$host" "$port" "$backend")
  grep -Fq "listen 127.0.0.1:$port ssl;" <<<"$config"
  grep -Fq "proxy_set_header X-Forwarded-Host \"$host:$port\";" <<<"$config"
  grep -Fq 'location ~ "^/api/companies/[^/]+/events/ws$" {' <<<"$config"
  grep -Fq "if (\$http_origin != \"https://$host:$port\") { return 403; }" <<<"$config"
  count=$(grep -Fc "proxy_pass http://127.0.0.1:$backend;" <<<"$config")
  [[ "$count" == 2 ]]
}

fixture_certificates() (
  local work=$1 host
  shift
  umask 077
  openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj '/CN=Disposable Paperclip fixture CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout "$work/ca.key" -out "$work/ca.pem" >/dev/null 2>&1
  for host; do
    [[ "$host" =~ ^[a-z0-9][a-z0-9.-]+$ ]]
    openssl req -nodes -newkey rsa:2048 -subj "/CN=$host" -keyout "$work/$host.key" \
      -out "$work/$host.csr" >/dev/null 2>&1
    printf 'subjectAltName=DNS:%s\n' "$host" >"$work/$host.ext"
    openssl x509 -req -in "$work/$host.csr" -CA "$work/ca.pem" -CAkey "$work/ca.key" \
      -CAcreateserial -days 1 -extfile "$work/$host.ext" -out "$work/$host.pem" >/dev/null 2>&1
    openssl verify -x509_strict -purpose sslserver -verify_hostname "$host" \
      -CAfile "$work/ca.pem" "$work/$host.pem" >/dev/null 2>&1
  done
)

fixture_health() {
  "$1" -B - "$2" "$3" <<'PY'
import json, os, sys

try:
    with open(sys.argv[1]) as f:
        data = json.load(f)
except (OSError, ValueError):
    sys.exit("fixture health: missing or invalid JSON")
if not isinstance(data, dict):
    sys.exit("fixture health: expected a JSON object")

expected = {"commit": sys.argv[2], "deploymentMode": "authenticated", "deploymentExposure": "private"}
mismatches = [field for field, value in expected.items() if data.get(field) != value]
status = data.get("status")
if status not in ("ok", "starting"):
    mismatches.append("status")
if mismatches:
    sys.exit("fixture health: mismatched fields " + ", ".join(mismatches))
if status == "starting":
    sys.exit(os.EX_TEMPFAIL)
PY
}

if [[ ${1:-} == --fixture-certificates && $# -ge 3 ]]; then
  shift
  fixture_certificates "$@"
  exit
fi
if [[ ${1:-} == --fixture-health && $# == 4 ]]; then
  shift
  fixture_health "$@"
  exit
fi

if [[ ${1:-} == --check-config && $# == 1 ]]; then
  python3 -B "$script_root/tests/test_paperclip_browser_route.py"
  assert_vhost_config "$private_host" 17443 17310
  echo 'Paperclip disposable nginx configuration contract PASS'
  exit 0
fi

if [[ $# != 2 || ${CI:-} != true || ${GITHUB_ACTIONS:-} != true || ! -d ${RUNNER_TEMP:-} || $EUID == 0 ]]; then
  echo 'Use a disposable non-root GitHub runner: paperclip-browser-domain-ci.sh PAPERCLIP_SOURCE PYTHON' >&2
  exit 2
fi
root=$(git rev-parse --show-toplevel)
source_dir=$(realpath -e -- "$1")
python=$2  # Preserve the virtualenv entry point, even when it is a symlink.
runner_temp=$(realpath -e -- "$RUNNER_TEMP")
pin=$(awk '$1 == "upstream" {print $2}' "$root/integrations/paperclip/native-readiness.pin")
[[ "$source_dir" == "$runner_temp"/* && "$python" == "$runner_temp"/* && "$pin" =~ ^[0-9a-f]{40}$ ]]
[[ $(git -C "$source_dir" rev-parse HEAD) == "$pin" && -r "$source_dir/ui/dist/index.html" && -x "$python" ]]
# The fixture does not install a server bundle or register a production route.
# This digest names its already verified disposable source overlay instead.
fixture_bundle=$(git -C "$source_dir" write-tree | sha256sum | cut -d' ' -f1)
for command in curl certutil openssl nginx node; do command -v "$command" >/dev/null; done
browser=$(command -v google-chrome || command -v chromium)
pg_ctl=$(find "$source_dir/node_modules/.pnpm" -path '*/@embedded-postgres/linux-x64/native/bin/pg_ctl' -print -quit)
[[ -n "$pg_ctl" && -x "$pg_ctl" ]] || { echo "Pinned embedded PostgreSQL binary is missing" >&2; exit 1; }
nginx=$(command -v nginx)
node=$(command -v node)

umask 077
work=$(mktemp -d "$runner_temp/paperclip-browser-domain.XXXXXXXX")
server_pid=
nginx_pid=
stage=setup
cleanup() {
  local result=$? p
  trap - EXIT INT TERM
  for p in "$server_pid" "$nginx_pid"; do
    if [[ -n "$p" ]]; then
      kill -TERM "$p" 2>/dev/null || true
      for _ in {1..100}; do
        kill -0 "$p" 2>/dev/null || break
        sleep 0.1
      done
      if kill -0 "$p" 2>/dev/null; then
        kill -KILL "$p" 2>/dev/null || true
        result=1
      fi
      wait "$p" 2>/dev/null || true
    fi
  done
  if [[ -f "$work/db/postmaster.pid" ]]; then
    "$pg_ctl" -D "$work/db" -m fast -w -t 10 stop >/dev/null 2>&1 || result=1
  fi
  if [[ -f "$work/db/postmaster.pid" ]]; then
    result=1
    printf '%s\n' 'Paperclip disposable database cleanup was not confirmed' >&2
  else
    rm -rf -- "$work" || result=1
  fi
  if (( result != 0 )); then
    printf '%s\n' "Paperclip disposable browser-domain check FAILED stage=$stage" >&2
  fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$work/home/.pki/nssdb" "$work/body" "$work/proxy"
export PAPERCLIP_BROWSER_FIXTURE_PASSWORD
PAPERCLIP_BROWSER_FIXTURE_PASSWORD=$(openssl rand -hex 24)
signing_key=$(openssl rand -hex 32)
session_key=$(openssl rand -hex 32)
read -r backend db_port private_port browser_port < <("$python" -B - <<'PY'
import socket
from contextlib import ExitStack
with ExitStack() as stack:
    sockets = [stack.enter_context(socket.socket()) for _ in range(4)]
    for s in sockets:
        s.bind(("127.0.0.1", 0))
    print(*(s.getsockname()[1] for s in sockets))
PY
)
old_origin="https://$private_host:$private_port"
new_origin="https://$browser_host:$browser_port"
[[ "$backend $db_port $private_port $browser_port" =~ ^[0-9]+\ [0-9]+\ [0-9]+\ [0-9]+$ ]]

stage=tls-config
fixture_certificates "$work" "$private_host" "$browser_host"
certutil -d "sql:$work/home/.pki/nssdb" -N --empty-password >/dev/null 2>&1
certutil -d "sql:$work/home/.pki/nssdb" -A -n paperclip-fixture-ca -t 'C,,' -i "$work/ca.pem" >/dev/null 2>&1
assert_vhost_config "$private_host" "$private_port" "$backend"
"$python" -B "$browser_renderer" --backend-port "$backend" --fixture-tls-port "$browser_port" \
  --certificate "$work/$browser_host.pem" --certificate-key "$work/$browser_host.key" \
  --paperclip-commit "$pin" --server-bundle-digest "$fixture_bundle" >"$work/browser-site.conf"
browser_route_witness=$(sed -n 's/^[[:space:]]*add_header X-DevStack-Paperclip-Route "\([0-9a-f]\{64\}\)" always;$/\1/p' "$work/browser-site.conf")
[[ "$browser_route_witness" =~ ^[0-9a-f]{64}$ ]]
{
  cat <<NGINX
worker_processes 1;
pid "$work/nginx.pid";
lock_file "$work/nginx.lock";
error_log "$work/nginx.log";
events { worker_connections 64; }
http {
  access_log off;
  client_body_temp_path "$work/body";
  proxy_temp_path "$work/proxy";
  fastcgi_temp_path "$work/fastcgi";
  uwsgi_temp_path "$work/uwsgi";
  scgi_temp_path "$work/scgi";
  map \$http_upgrade \$fixture_connection { default upgrade; '' close; }
NGINX
  emit_vhost "$private_host" "$private_port" "$backend"
  cat "$work/browser-site.conf"
  echo '}'
} >"$work/nginx.conf"
"$nginx" -p "$work/" -c "$work/nginx.conf" -t >/dev/null 2>&1
"$nginx" -p "$work/" -c "$work/nginx.conf" -g 'daemon off;' >"$work/nginx.stdout" 2>&1 &
nginx_pid=$!

# No inherited auth, subscription, deployment, database, or model variables.
# The same dedicated HOME, DB path, keys and listener are used across both phases.
clean=(
  env -i "PATH=$PATH" "HOME=$work/home" "LANG=C.UTF-8"
  "PAPERCLIP_HOME=$work/home/.paperclip" 'PAPERCLIP_INSTANCE_ID=browser-domain-fixture'
  "PAPERCLIP_CONFIG=$work/config.json"
  'HEARTBEAT_SCHEDULER_ENABLED=false'
  'PAPERCLIP_MIGRATION_PROMPT=never' 'PAPERCLIP_MIGRATION_AUTO_APPLY=true'
  "BETTER_AUTH_SECRET=$session_key" "PAPERCLIP_AGENT_JWT_SECRET=$signing_key"
)
write_config() {
  "$python" -B - "$work" "$backend" "$db_port" "$1" "$2" "$private_host" <<'PY'
import datetime, json, pathlib, sys
home, port, db_port, base, signup_closed, private_host = sys.argv[1:]
work = pathlib.Path(home)
config = {
    "$meta": {"version": 1, "source": "configure",
              "updatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat()},
    "database": {"mode": "embedded-postgres", "embeddedPostgresPort": int(db_port),
                 "embeddedPostgresDataDir": str(work / "db"), "backup": {"enabled": False}},
    "logging": {"mode": "file"},
    "server": {"deploymentMode": "authenticated", "exposure": "private", "bind": "loopback",
               "host": "127.0.0.1", "port": int(port), "serveUi": True,
               "allowedHostnames": [private_host] if signup_closed == "yes" else []},
    "auth": {"baseUrlMode": "explicit", "publicBaseUrl": base,
             "disableSignUp": signup_closed == "yes"},
    "telemetry": {"enabled": False}, "updates": {"checkEnabled": False},
}
(work / "config.json").write_text(json.dumps(config), encoding="utf-8")
PY
}
start_server() {
  local stable_api=$1
  (
    cd "$source_dir/server"
    if [[ -n "$stable_api" ]]; then
      exec "${clean[@]}" "PAPERCLIP_API_URL=$stable_api" "$node" --import tsx src/index.ts
    else
      exec "${clean[@]}" "$node" --import tsx src/index.ts
    fi
  ) >"$work/paperclip.log" 2>&1 &
  server_pid=$!
}
stop_server() {
  kill -TERM "$server_pid"
  for _ in {1..150}; do
    kill -0 "$server_pid" 2>/dev/null || break
    sleep 0.2
  done
  if kill -0 "$server_pid" 2>/dev/null; then return 1; fi
  wait "$server_pid"
  server_pid=
  [[ ! -f "$work/db/postmaster.pid" ]]
}
private_curl() {
  curl --disable --silent --fail --noproxy '*' --proto '=https' --max-time 8 \
    --resolve "$private_host:$private_port:127.0.0.1" --cacert "$work/ca.pem" "$@"
}
wait_for_health() {
  for _ in {1..120}; do
    kill -0 "$server_pid" 2>/dev/null || return 1
    if private_curl "$old_origin/api/health" -o "$work/health.json" &&
       fixture_health "$python" "$work/health.json" "$pin"
    then return 0; fi
    sleep 1
  done
  return 1
}

stage=bootstrap-start
write_config "$old_origin" no
start_server ''
wait_for_health

stage=stock-bootstrap
bootstrap_rc=0
(
  cd "$source_dir/cli"
  exec timeout --kill-after=5s 30s "${clean[@]}" "$node" --import tsx src/index.ts auth bootstrap-ceo \
    --config "$work/config.json" --base-url "$old_origin" --expires-hours 1
) >"$work/invite.out" 2>&1 || bootstrap_rc=$?
# Stock smoke accepts a timeout only if an actual emitted invite is then consumed.
[[ "$bootstrap_rc" == 0 || "$bootstrap_rc" == 124 ]]
"$python" -B - "$work" "$old_origin" <<'PY'
import json, os, pathlib, re, sys
work = pathlib.Path(sys.argv[1])
found = re.findall(r"/invite/(pcp_bootstrap_[0-9a-f]{48})", (work / "invite.out").read_text())
assert len(found) == 1
(work / "accept.curl").write_text(f'url = "{sys.argv[2]}/api/invites/{found[0]}/accept"\n')
(work / "invite.out").unlink()
(work / "sign-up.json").write_text(json.dumps({
    "name": "Disposable board", "email": "board-fixture@paperclip.invalid",
    "password": os.environ["PAPERCLIP_BROWSER_FIXTURE_PASSWORD"],
}))
PY
post=(
  -c "$work/board.cookies" -b "$work/board.cookies"
  -H "Origin: $old_origin" -H 'Content-Type: application/json'
)
private_curl "${post[@]}" --data-binary "@$work/sign-up.json" "$old_origin/api/auth/sign-up/email" -o /dev/null
private_curl "${post[@]}" --data '{"requestType":"human"}' --config "$work/accept.curl" -o /dev/null
private_curl "${post[@]}" --data '{"name":"Disposable browser domain"}' "$old_origin/api/companies" -o "$work/company.json"
rm -- "$work/accept.curl" "$work/sign-up.json"
company=$("$python" -B - "$work/company.json" <<'PY'
import json, sys, uuid
with open(sys.argv[1]) as f:
    print(uuid.UUID(json.load(f)["id"]))
PY
)
run_browser() {
  HOME="$work/home" "$python" -B "$root/tests/fixtures/paperclip-pc01/paperclip-browser-domain.py" \
    --ca "$work/ca.pem" --private-origin "$old_origin" --company "$company" --chromium "$browser" "$@"
}

stage=baseline-browser
stop_server
write_config "$old_origin" yes
start_server ''
wait_for_health
run_browser --phase baseline

stage=migrated-browser
stop_server
write_config "$new_origin" yes
start_server "$old_origin"
wait_for_health
run_browser --phase migrated --browser-origin "$new_origin" --browser-route-witness "$browser_route_witness"

# This client deliberately stays on the old machine ingress after the browser
# switch. Its original fixture-only cookie is not copied into Chromium.
stage=old-private-api
private_curl -b "$work/board.cookies" "$old_origin/api/companies" -o "$work/private-company.json"
"$python" -B - "$work/private-company.json" "$company" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    rows = json.load(f)
assert isinstance(rows, list) and any(row["id"] == sys.argv[2] for row in rows)
PY
# Preserve a known pinned machine route outside /api as well; do not make a
# prefix allowlist at the proxy or rely on health alone for this check.
private_curl -b "$work/board.cookies" "$old_origin/llms/agent-configuration.txt" -o "$work/private-machine.txt"
grep -qFx '# Paperclip Agent Configuration Index' "$work/private-machine.txt"
stage=drain
stop_server
echo 'Paperclip disposable old private API preserved; both browser phases completed'
