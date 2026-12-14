#!/usr/bin/env bash
# Executed by the installed Programmer terminal, entirely in its granted checkout.
set -Eeuo pipefail
stage=entry
fail_stage() {
  local line=${BASH_LINENO[0]}
  echo "::error file=tests/programmer-workspace.sh,line=$line::Programmer failure during $stage at line $line (exit $1)" >&2
  exit "$1"
}
trap 'fail_stage "$?"' ERR
[[ $PWD == /workspace && $HOME == /tmp/home && $(id -u) != 0 ]]
python3 - <<'CHECK'
import os
from pathlib import Path
status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
assert status['NoNewPrivs'].strip() == '1' and int(status['CapEff'], 16) == 0
assert os.stat('/workspace').st_uid == os.getuid()
interfaces = {row.split(':', 1)[0].strip() for row in Path('/proc/net/dev').read_text().splitlines()[2:]}
assert interfaces == {'lo'}, interfaces
assert not any(row.split()[1] == '00000000' for row in Path('/proc/net/route').read_text().splitlines()[1:])
print('Programmer identity', os.getuid(), 'has zero effective capabilities')
CHECK
test ! -e /run/devstack/control.sock
test ! -e /var/lib/devstack
test ! -e /etc/devstack
test ! -e /root
test ! -e "$1"
test ! -e "$2"
for outside in devstack.local devstack.test programmer-neighbor.test; do
  if getent hosts "$outside"; then fail_stage 1; fi
done
for panel in devstack.local devstack.test; do
  if curl --silent --max-time 2 "https://$panel/api/session" >/dev/null; then fail_stage 1; fi
done
test -z "${SSH_AUTH_SOCK:-}${GITHUB_TOKEN:-}${GH_TOKEN:-}"
grep -Fq '/run/programmer/browser.cjs' .agents/skills/devstack-playwright/SKILL.md
test -s .agents/skills/devstack-mail/SKILL.md
git --version
php --version
composer --version
node --version
npm --version

stage=starter
pin=8e54da01418915757eb9f6e4bbb4f5213651bb17
git init -q
git fetch --quiet .programmer/starter.bundle refs/tags/v1.0.1
test "$(git rev-parse FETCH_HEAD^{commit})" = "$pin"
git checkout -q -f -B acceptance FETCH_HEAD
printf 'Official Livewire starter %s\n' "$(git rev-parse HEAD)"
# The scaffold's package trees and package discovery cache predate this starter.
rm -rf vendor node_modules
rm -f composer.lock bootstrap/cache/{packages,services,config}.php
git config user.name 'Programmer fixture'
git config user.email programmer@example.test
test "$(php -r 'echo json_decode(file_get_contents("composer.json"),true)["name"];')" = laravel/livewire-starter-kit
cp .env.example .env
sed -i -e "s|^APP_URL=.*|APP_URL=https://$DEVSTACK_PROJECT_DOMAIN|" \
  -e 's/^MAIL_MAILER=.*/MAIL_MAILER=smtp/' -e 's/^MAIL_HOST=.*/MAIL_HOST=127.0.0.1/' \
  -e 's/^MAIL_PORT=.*/MAIL_PORT=1025/' -e 's/^QUEUE_CONNECTION=.*/QUEUE_CONNECTION=sync/' .env
# No external font service is needed in this synthetic session.
sed -i '/fonts\.bunny\.net/d' resources/views/partials/head.blade.php
stage=package-policy
# Both denials terminate at our own private package listener, before it
# opens an upstream connection. The genuine installs exercise permitted reads.
status=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -H 'Host: programmer-neighbor.test' \
  https://repo.packagist.org/packages.json)
test "$status" = 403
status=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 -X POST https://registry.npmjs.org/)
test "$status" = 403
echo 'PASS: private package listener rejected neighbor authority and write method locally'
stage=composer
composer install --no-interaction --prefer-dist --no-progress
composer show --name-only livewire/flux
test ! -d vendor/livewire/flux-pro
php artisan key:generate --no-interaction
php artisan config:clear
php artisan migrate:fresh --force
php artisan migrate:status
cat > config/programmer.php <<'PHP'
<?php
return ['fixture' => 'registered-checkout'];
PHP
php artisan config:show programmer | grep -F registered-checkout
# This starter predates Livewire 4's layouts::app default. Point the
# installed framework at the starter's real, tracked Blade layout.
php artisan tinker --execute='dump(config("livewire.component_layout"), view()->exists(config("livewire.component_layout")), view()->exists("components.layouts.app"));'
cat > config/livewire.php <<'PHP'
<?php
return ['component_layout' => 'components.layouts.app'];
PHP
php artisan tinker --execute='App\Models\User::factory()->create(["name" => "Persistent Fixture", "email" => "persistence@example.test"]);'

stage=npm
npm ci --no-audit --no-fund
npm run build
sha256sum composer.lock package-lock.json
test -s public/build/manifest.json
php artisan test --filter=ProfileUpdateTest
git add resources/views/partials/head.blade.php
git commit -qm 'Load profile assets from the local project'
git log -1 --format='%H %s'
# The TLS listeners terminate at the project development servers on private loopback.
cat > .programmer/vite.config.mjs <<'JS'
import { defineConfig, mergeConfig } from 'vite';
import base from '../vite.config.js';
const domain = process.env.DEVSTACK_PROJECT_DOMAIN;
export default defineConfig(mergeConfig(base, {
    server: {
        host: '127.0.0.1', port: 5173, strictPort: true,
        origin: 'https://' + domain + ':5174', allowedHosts: [domain],
        hmr: { protocol: 'wss', host: domain, clientPort: 5174 },
    },
}));
JS
stage=services
php -S 127.0.0.1:8000 -t public /run/programmer/laravel-router.php >/tmp/php.log 2>&1 &
npm run dev -- --config .programmer/vite.config.mjs >/tmp/vite.log 2>&1 &
ready=false
for ((attempt=0; attempt<100; attempt++)); do
  if [[ -s public/hot ]] && curl -fsS \
    "https://$DEVSTACK_PROJECT_DOMAIN/up" >/dev/null && devstack-mail status >/dev/null; then
    ready=true
    break
  fi
  sleep .2
done
if ! $ready; then cat /tmp/{php,vite}.log; fail_stage 1; fi
# Even an explicit address for the owned neighboring fixture reaches only
# this session's TLS listener, which accepts its registered name.
if curl --silent --max-time 3 --resolve programmer-neighbor.test:443:127.0.0.1 \
    https://programmer-neighbor.test/ >/dev/null; then fail_stage 1; fi
devstack-mail search --to outside-mailbox@example.test | python3 -c 'import json,sys; assert json.load(sys.stdin)["messages"] == []'
devstack-mail search --to programmer@example.test --subject 'Neighbor only' | python3 -c 'import json,sys; assert json.load(sys.stdin)["messages"] == []'
echo 'PASS: host message and same-recipient neighbor message outside the session mailbox'
php artisan tinker --execute='Mail::raw("Fixture delivery", function ($message) { $message->to("programmer@example.test")->subject("Project fixture"); });'
devstack-mail wait --to programmer@example.test --subject 'Project fixture' --timeout 10 |
  python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["ok"] and r["message"]["subject"]=="Project fixture"'
echo 'PASS: project Laravel SMTP message delivered to the independent session Mailpit'
curl --fail --silent --show-error "https://$DEVSTACK_PROJECT_DOMAIN/register" > /tmp/registration.html
grep -Fq 'wire:submit="register"' /tmp/registration.html
grep -Fq 'data-flux-' /tmp/registration.html
echo 'PASS: trusted project HTTPS served the starter registration form with Livewire and Flux'
stage=browser
mkdir -p .programmer/checks
cp .programmer/programmer-browser.spec.cjs .programmer/checks/
cat > .programmer/playwright.config.cjs <<'JS'
module.exports = { testDir: './checks', workers: 1, reporter: 'list', outputDir: './results' };
JS
playwright test --config .programmer/playwright.config.cjs || {
  tail -n 30 /tmp/{vite,php}.log
  # Identify the policy in effect for this installed session after a normal launch failure.
  for info in /proc/self/attr/current /proc/sys/kernel/apparmor_restrict_unprivileged_userns /proc/sys/user/max_user_namespaces; do
    if [[ -r $info ]]; then printf '%s ' "$info"; cat "$info"; echo; fi
  done
  fail_stage 1
}
stage=mail
devstack-mail wait --to programmer@example.test --subject 'Reset Password Notification' --timeout 15 > /tmp/delivery.json
python3 - /tmp/delivery.json <<'PY'
import json, sys
result = json.load(open(sys.argv[1]))
assert result['ok'] and result['message']['subject'] == 'Reset Password Notification'
print('PASS: Laravel reset message delivered through private SMTP and read with DevStack Mail')
PY
php -r '$db = new PDO("sqlite:database/database.sqlite"); $st = $db->prepare("SELECT name FROM users WHERE email=?"); $st->execute(["programmer@example.test"]); if ($st->fetchColumn() !== "Programmer Saved") exit(1);'
rm -f public/hot
echo 'PASS: registered developer terminal, Git commit, real package installs, Artisan, SQLite and project configuration'
