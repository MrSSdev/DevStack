#!/usr/bin/env bash
# Run only in the same disposable hosted job that provisioned the pinned Codex/Bubblewrap.
set -Eeuo pipefail
[[ $# == 1 && $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted && $EUID != 0 ]]
[[ $(ps -p 1 -o comm=) == systemd && $(. /etc/os-release && printf '%s %s' "$ID" "$VERSION_ID") == 'ubuntu 26.04' ]]
[[ $(/usr/bin/bwrap --version) == 'bubblewrap 0.13.1' && -z $(getcap /usr/bin/bwrap) ]]
source_root=$(git rev-parse --show-toplevel)
revision=$(git rev-parse HEAD)
[[ $revision == "$TOPIC_SHA" ]]
paperclip=$(realpath "$1")
[[ $(git -C "$paperclip" rev-parse HEAD) == 89c6e38ad182962d6deb99f58580b822131316f2 ]]
expected_tree=$(awk '$1 == "tree" { print $2 }' integrations/paperclip/native-readiness.pin)
[[ $(git -C "$paperclip" write-tree) == "$expected_tree" ]]
runner="$paperclip/packages/paperclip-runner/runner/target/debug/paperclip-runnerd"
[[ -x $runner && $(sha256sum /opt/devstack-pc01-codex/codex | cut -d' ' -f1) == 880819aab735adcf16f36cd628940b9f1e652a36c01d10a5d32f83cc84902971 ]]

root=/run/devstack-native-php-ci
account=devstack-native-php-ci
cases=(fixture mapped mariadb)
declare -A slugs=([fixture]=executor-accept-paperclip-a [mapped]=native-mapped-workspace [mariadb]=native-db-workspace)
fixture="$paperclip/packages/paperclip-runner/src/live/devstack-installed-php-login.test.ts"
ca=/usr/local/share/ca-certificates/devstack-activation.crt
[[ ! -e $root && ! -e /etc/devstack/paperclip-pc01.json && ! -e $fixture && ! -e $ca ]]
for kind in "${cases[@]}"; do [[ ! -e $HOME/projects/${slugs[$kind]} ]]; done
! getent passwd "$account" >/dev/null
old_hosts=$(mktemp "$RUNNER_TEMP/devstack-native-hosts.XXXXXXXX")
cp /etc/hosts "$old_hosts"
root_created=false
user_created=false
workspace_created=false
attempted=()
ca_created=false
native_site_changed=false
native_site=/etc/nginx/sites-available/devstack-manager.conf
fixture_created=false
crash_attempted=false
cleanup() {
  local result=$?
  trap - EXIT
  local slug
  if [[ $root_created == true ]] && sudo test -e "$root/mapped/sequence.json"; then
    sudo -n /usr/bin/python3 -I -S "$root/owner.py" cleanup-mapped || result=1
  fi
  for slug in "${attempted[@]}"; do
    # Deliberately leave the interrupted checkout fenced in this disposable VM.
    if [[ $crash_attempted == true && $slug == "${slugs[mapped]}" ]]; then continue; fi
    python3 - "$source_root/tests/project-activation-smoke.py" "$slug" <<'PY' || result=1
import runpy
import sys
support = runpy.run_path(sys.argv[1])
if sys.argv[2] in support['registry']():
    slug = sys.argv[2]
    if slug == 'native-db-workspace':
        project, = [p for p in support['rpc']('status')['projects'] if p['slug'] == slug]
        assert project['isolated_database']
        support['rpc']('delete_project', slug=slug, confirmation=slug, delete_database=True,
                       deletion_revision=project['deletion_revision'])
        assert slug not in support['registry']()
    else:
        support['delete'](slug)
PY
  done
  if [[ $fixture_created == true ]]; then rm -- "$fixture" || result=1; fi
  if [[ $native_site_changed == true ]]; then
    sudo install -o root -g root -m 0644 "$root/manager-before.conf" "$native_site" &&
      sudo nginx -t && sudo systemctl reload nginx || result=1
  fi
  if [[ $root_created == true ]]; then sudo rm -rf -- "$root" || result=1; fi
  if [[ $user_created == true ]]; then sudo userdel "$account" || result=1; fi
  if [[ $workspace_created == true ]]; then sudo rmdir /workspace || result=1; fi
  if [[ $ca_created == true ]]; then sudo rm -- "$ca" || result=1; fi
  sudo cp -- "$old_hosts" /etc/hosts || result=1
  rm -- "$old_hosts" || result=1
  sudo test ! -e /etc/devstack/paperclip-pc01.json || result=1
  exit "$result"
}
trap cleanup EXIT

mkdir -p "$HOME/projects" "$HOME/.local/bin"
ln -sf "$(command -v node)" "$HOME/.local/bin/node"
ln -sf "$(command -v npm)" "$HOME/.local/bin/npm"
# Match the installed Programmer fixture. Hosted Chrome can have writable
# package paths, which the protected browser service correctly refuses.
bash tests/programmer-installed-ci.sh chrome-only
composer global require laravel/installer --no-interaction --no-ansi --no-progress --prefer-dist
bash scripts/build-frontend.sh
printf '2\nDISABLE\n' | sudo bash scripts/install.sh --core-only
sudo bash scripts/install-mailpit.sh
bash extensions/devstack-tools/install.sh
[[ $(jq -er '.revision' /opt/devstack/core-release.json) == "$revision" ]]
for module in project_executor paperclip_native_exec paperclip_native_lifetime project_executor_sessions paperclip_pc01 paperclip_project_cap; do
  cmp "$source_root/daemon/$module.py" "/opt/devstack/daemon/$module.py"
done
printf 'allow-passwordless\n' | sudo tee /etc/devstack/engine-access.mode >/dev/null
sudo install -m 0644 /var/lib/devstack/ca/rootCA.pem "$ca"
ca_created=true
# The browser readiness probe uses the canonical panel. Core provides its
# own private Runner transport name independently.
printf '127.0.0.1 devstack.local %s.test %s.test %s.test\n' "${slugs[fixture]}" "${slugs[mapped]}" "${slugs[mariadb]}" | sudo tee -a /etc/hosts >/dev/null
if [[ ! -e /workspace ]]; then
  sudo mkdir -m 0755 /workspace
  workspace_created=true
fi
[[ -d /workspace && ! -L /workspace && $(stat -c '%u %a' /workspace) == '0 755' && -z $(ls -A /workspace) ]]

sudo mkdir -m 0755 -- "$root"
root_created=true
# Install the exact existing private Runner location inside the disposable
# VM's DevStack TLS site. Never use a plaintext or externally routed endpoint.
sudo install -o root -g root -m 0644 "$native_site" "$root/manager-before.conf"
python3 - "$root/manager-before.conf" <<'PY' | sudo install -o root -g root -m 0644 /dev/stdin "$root/manager-fixture.conf"
from pathlib import Path
import sys

config = Path(sys.argv[1]).read_text()
needle = '    if ($http_host != devstack.test) { return 421; }\n'
fragment = '/opt/devstack/scripts/devstack-paperclip-native-nginx.conf'
assert config.count(needle) == 1 and fragment not in config
sys.stdout.write(config.replace(needle, needle + f'    include {fragment};\n'))
PY
native_site_changed=true
sudo install -o root -g root -m 0644 "$root/manager-fixture.conf" "$native_site"
sudo nginx -t
sudo systemctl reload nginx
sudo useradd --system --user-group --no-create-home --home-dir "$root/fixture/private" --shell /usr/sbin/nologin "$account"
user_created=true
sudo install -o root -g root -m 0755 "$runner" "$root/paperclip-runnerd"
sudo install -o root -g root -m 0644 tests/fixtures/paperclip-pc01/native-php-login-owner.py "$root/owner.py"
digest="sha256:$(sha256sum "$runner" | cut -d' ' -f1)"
for kind in "${cases[@]}"; do
  case_root="$root/$kind"
  sudo install -d -o root -g root -m 0755 "$case_root"
  sudo install -d -o "$account" -g "$account" -m 0700 \
    "$case_root/private" "$case_root/private/codex" "$case_root/private/runner"
  if [[ $kind == mariadb ]]; then sudo systemctl start mariadb.service; fi
  slug=${slugs[$kind]}
  attempted+=("$slug")
  project=$(python3 - "$source_root/tests/project-activation-smoke.py" "$slug" "$kind" <<'PY'
import runpy
import subprocess
import sys

support = runpy.run_path(sys.argv[1])
slug = sys.argv[2]
assert slug not in support['registry']()
support['wait_manager']()
database = sys.argv[3] == 'mariadb'
if database:
    accepted = support['rpc']('create', slug=slug, domain=slug + '.test', name=slug, webroot='public',
                              database=True, database_transport='isolated-unix', https=True, local_mail=False,
                              engine='laravel', starter_kit='none', installer_options={})
else:
    accepted = support['create'](slug, laravel=True, starter_kit='none', local_mail=False)
project = support['wait_installer'](slug, expected_job_id=accepted['job_id'])
if not database:
    assert support['pilot']('activate', slug)['project_id'] == project
checkout = support['PROJECTS'] / slug
checkout.chmod(0o700)
if database:
    assert support['registry']()[slug]['isolation_id'] == project
    # Run an actual pending migration and test the same application connection.
    with (checkout / 'database/migrations/2026_01_01_000000_native_probe.php').open('x') as migration:
        migration.write(r'''<?php
use Illuminate\Database\Migrations\Migration;
use Illuminate\Support\Facades\Schema;
return new class extends Migration {
    public function up(): void {
        Schema::create('native_probe', function ($table) { $table->integer('value'); });
    }
};
''')
    with (checkout / 'native-db-test.php').open('x') as test:
        test.write(r'''<?php
if (getenv('DB_PASSWORD') !== false || getenv('DB_URL') !== false) exit(1);
require __DIR__.'/vendor/autoload.php';
$app = require __DIR__.'/bootstrap/app.php';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
$db = $app['db']->connection();
if ($db->getDriverName() !== 'mariadb' || $db->getConfig('unix_socket') !== '/run/mysqld/mysqld.sock'
    || !str_contains($db->getPdo()->getAttribute(PDO::ATTR_CONNECTION_STATUS), 'UNIX socket')) exit(2);
$db->table('native_probe')->insert(['value' => 208]);
if ((int) $db->table('native_probe')->value('value') !== 208) exit(3);
''')
    from pathlib import Path
    ui = checkout / 'native-ui'
    ui.mkdir()
    (ui / 'form.spec.cjs').write_bytes(Path('tests/fixtures/paperclip-pc01/native-php-login-browser.spec.cjs').read_bytes())
    (ui / 'playwright.config.cjs').write_text("module.exports = { workers: 1, reporter: 'list', outputDir: '/tmp/report' };")
    (ui / 'vite.config.mjs').write_text('''
import { mergeConfig } from 'vite';
import { writeFileSync } from 'node:fs';
import base from '../vite.config.js';
const host = process.env.DEVSTACK_PROJECT_DOMAIN;
// The first stylesheet can load before Vite has an HMR subscriber.
const connected = {
    name: 'native-form-hmr-ready',
    configureServer(server) {
        server.ws.on('connection', () => writeFileSync('/tmp/native-vite-connected', 'ready'));
    },
};
export default mergeConfig(base, {plugins: [connected], server: {
    host: '127.0.0.1', port: 5173, strictPort: true, allowedHosts: [host],
    // The Laravel plugin otherwise uses the asset origin for CORS too.
    cors: { origin: 'https://' + host },
    origin: 'https://' + host + ':5174', hmr: { protocol: 'wss', host, clientPort: 5174 }
}});
''')
    (ui / 'check.sh').write_text('''set -eu
php -S 127.0.0.1:8000 -t public /run/programmer/laravel-router.php &
php_server=$!
node node_modules/vite/bin/vite.js --config native-ui/vite.config.mjs &
vite_server=$!
trap 'kill "$php_server" "$vite_server" 2>/dev/null || true; wait || true' EXIT
for ((i=0; i<50; i++)); do
    if [[ -s public/hot ]] && curl -fsS "https://$DEVSTACK_PROJECT_DOMAIN/up" >/dev/null; then
        /opt/devstack-tools/bin/playwright test --config native-ui/playwright.config.cjs
        exit 0
    fi
    sleep .1
done
exit 1
''')
    with (checkout / 'resources/css/app.css').open('a') as css:
        css.write('\n:root { --native-paperclip: ready; }\n')
    (checkout / 'resources/views/native-form.blade.php').write_text('''
<!DOCTYPE html><html><head>@vite('resources/css/app.css')</head>
<body><main><h1>Native UI</h1>
<label>Size<select><option>Small</option><option>Large</option></select></label>
<label>Preview<input type="checkbox"></label>
<form method="post">@csrf
<label>Email<input name="email"></label><button>Send</button>
</form><a href="/up">Health</a>
<footer style="margin-top:1100px">End</footer></main>
<script>console.error('synthetic'); fetch('/native-missing?test=omitted')</script>
</body></html>
''')
    with (checkout / 'routes/web.php').open('a') as routes:
        routes.write(r'''
\Illuminate\Support\Facades\Route::get('/native-db-check', static function () {
    return (int) \Illuminate\Support\Facades\DB::table('native_probe')->value('value') === 208
        ? 'native-db-host-ok' : abort(500);
});
if (PHP_SAPI === 'cli-server') {
    \Illuminate\Support\Facades\Route::view('/native-form', 'native-form');
    \Illuminate\Support\Facades\Route::post('/native-form', static function () {
        abort_unless(request('email') === 'native-inbox@example.test', 422);
        $url = \Illuminate\Support\Facades\URL::temporarySignedRoute('native-confirm', now()->addMinute());
        \Illuminate\Support\Facades\Mail::raw($url, fn ($mail) => $mail->to(request('email'))->subject('Native form'));
        return 'Sent';
    });
    \Illuminate\Support\Facades\Route::get('/native-confirm', static fn () => 'Confirmed')
        ->name('native-confirm')->middleware('signed');
}
''')
    print(project)
    raise SystemExit(0)
if sys.argv[3] == 'mapped':
    with (checkout / 'native-mapping-proof.txt').open('x') as witness:
        witness.write('native-mapped-workspace-only\n')
    print(project)
    raise SystemExit(0)
# Commit only the synthetic application setting, never scaffold credentials.
assert not (checkout / '.git').exists()
setting = 'config/devstack_native_fixture.php'
with (checkout / setting).open('x') as config:
    config.write("<?php return ['label' => 'baseline'];\n")
subprocess.run(['git', 'init', '-q'], cwd=checkout, check=True)
subprocess.run(['git', 'add', '--', setting], cwd=checkout, check=True)
subprocess.run(['git', '-c', 'user.name=DevStack fixture', '-c', 'user.email=fixture@example.invalid',
                '-c', 'commit.gpgsign=false', 'commit', '-qm', 'Native PHP fixture'],
               cwd=checkout, check=True)
# Exercise standard Artisan/Collision, Laravel configuration, SQLite and Blade.
with (checkout / 'resources/views/devstack-native-large.blade.php').open('x') as view:
    view.write('<p>DevStack native Blade fixture row</p>\n' * 1800 + '{{ $proof }}')
with (checkout / 'tests/Feature/DevStackNativePhpEnvironmentTest.php').open('x') as fixture:
    fixture.write(r'''<?php
namespace Tests\Feature;

use Tests\TestCase;

final class DevStackNativePhpEnvironmentTest extends TestCase
{
    public function test_exec_server_php_runtime(): void
    {
        $this->assertTrue(PHP_BINARY !== '' && is_executable(PHP_BINARY)
            && realpath(PHP_BINARY) === realpath('/usr/bin/php'));
        $this->assertSame('/etc/php/devstack-cli', getenv('PHP_INI_SCAN_DIR'));
        $this->assertTrue(extension_loaded('iconv'));
        $this->assertSame('native-edited', config('devstack_native_fixture.label'));
        $database = database_path('devstack-native-fixture.sqlite');
        $this->assertFileDoesNotExist($database);
        $sqlite = new \PDO('sqlite:' . $database);
        $sqlite->exec('CREATE TABLE fixture (value INTEGER NOT NULL)');
        $sqlite->exec('INSERT INTO fixture VALUES (203)');
        $this->assertSame(203, (int) $sqlite->query('SELECT value FROM fixture')->fetchColumn());
        $this->assertFileExists($database);

        $source = resource_path('views/devstack-native-large.blade.php');
        $compiled = app('blade.compiler')->getCompiledPath($source);
        $rows = str_repeat("<p>DevStack native Blade fixture row</p>\n", 1800);
        $this->assertFileDoesNotExist($compiled);
        $html = view()->file($source, ['proof' => '<native-writer-ok>'])->render();
        $this->assertSame(hash('sha256', $rows . '&lt;native-writer-ok&gt;'), hash('sha256', $html));
        $this->assertFileExists($compiled);
        $this->assertGreaterThan(64 * 1024, filesize($compiled));
        $this->assertSame(hash('sha256', $rows),
            hash('sha256', substr(file_get_contents($compiled), 0, strlen($rows))));
    }
}
''')
print(project)
PY
  )
  jq -n --arg revision "$revision" --arg project "$project" --arg digest "$digest" \
    --arg slug "$slug" --argjson developer_uid "$UID" \
    '{revision:$revision,project:$project,digest:$digest,slug:$slug,developer_uid:$developer_uid}' \
    | sudo install -o root -g root -m 0600 /dev/stdin "$case_root/installed.json"
done
# Reuse the same disposable mapped checkout, but never a Runner home or run.
for fault in runner-kill runner-wedge mapped-next; do
  sudo install -d -o root -g root -m 0755 "$root/$fault"
  sudo install -d -o "$account" -g "$account" -m 0700 \
    "$root/$fault/private" "$root/$fault/private/codex" "$root/$fault/private/runner"
done
cp tests/fixtures/paperclip-pc01/native-php-login.test.ts "$fixture"
fixture_created=true
cmp tests/fixtures/paperclip-pc01/native-php-login.test.ts "$fixture"
(
  cd "$paperclip/packages/paperclip-runner"
  pnpm --filter @paperclipai/paperclip-eval-kernel build
  report="$(mktemp)"
  trap 'rm -- "$report"' EXIT
  NODE_EXTRA_CA_CERTS="$ca" DEVSTACK_INSTALLED_NATIVE_CI=1 pnpm exec vitest run src/live/devstack-installed-php-login.test.ts \
    --maxWorkers 1 --reporter=default --reporter=json --outputFile.json="$report"
  python3 - "$report" <<'PY'
import json
from pathlib import Path
import sys

results = json.loads(Path(sys.argv[1]).read_text())['testResults']
cases = [case for result in results if result['name'].endswith('/devstack-installed-php-login.test.ts')
         for case in result['assertionResults']]
expected = {f'runs the installed native Codex path and settles ({kind})'
            for kind in ('fixture', 'mariadb', 'runner-kill', 'runner-wedge')}
expected.add('reuses the established mapped project grant across two distinct agents and installed Runner tasks')
expected.add('routes a wedge close deadline through one scoped owner stop without killing the receipt client')
assert len(cases) == len(expected) and {case['title'] for case in cases if case['status'] == 'passed'} == expected
PY
)

# The isolated web runtime must still serve the same project after Stop and revoke.
[[ $(curl --fail --silent --show-error --cacert "$ca" "https://${slugs[mariadb]}.test/native-db-check") == native-db-host-ok ]]

# Exercise hard owner death last; its non-settled journal must survive until
# the disposable hosted VM is destroyed, not be overwritten to make deletion pass.
sudo install -o root -g root -m 0644 tests/fixtures/paperclip-pc01/native-php-login-crash.py "$root/crash.py"
crash_attempted=true
sudo -n /usr/bin/python3 -I -S "$root/crash.py" check
