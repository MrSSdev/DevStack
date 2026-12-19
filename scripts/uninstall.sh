#!/usr/bin/env bash
# Remove only the standalone Core. Keep hosted projects and all shared services.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && ${SUDO_USER:-root} != root && $# == 1 && $1 == --confirm ]] ||
  { echo 'Usage: sudo bash scripts/uninstall.sh --confirm' >&2; exit 2; }
src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
root=/opt/devstack
site=/etc/nginx/sites-available/devstack-browser-local.conf
link=/etc/nginx/sites-enabled/devstack-browser-local.conf
pool=/etc/php/8.5/fpm/pool.d/devstack-manager.conf
[[ -d $root && ! -L $root && -f $root/core-release.json && -f $root/daemon/project_settings.py ]]
[[ -L $link && $(readlink "$link") == "$site" && -f $site && ! -L $site && ! -L $pool ]]
cmp "$site" "$root/scripts/devstack-browser-local-nginx.conf"
grep -Fxq '[devstack-manager]' "$pool"
units=(devstackd.service devstack-notifications.timer devstack-notifications.service)
for unit in "${units[@]}"; do
  file="/etc/systemd/system/$unit"
  [[ -f $file && ! -L $file ]]
  cmp "$file" "$root/scripts/$unit"
done
exec 8>/var/lib/devstack/update.lock
flock -n -x 8
exec 7>/var/lib/devstack/project-operations.lock
flock -n -x 7
# Keep the separate Mail CLI. An active relay would lose its admin panel.
if [[ -f /opt/devstack-tools/.lock ]]; then
  exec 9</opt/devstack-tools/.lock
  flock -n -x 9
fi
if [[ -e /opt/devstack-tools/current/github/server.py || -e /etc/systemd/system/devstack-tools-github.service ]]; then
  echo 'Disable GitHub first with bash extensions/devstack-tools/update.sh --without-github.' >&2
  exit 1
fi
python3 -I -S "$src/transition.py" check
[[ ! -L /var/backups && ! -L /var/backups/devstack ]]
install -d -o root -g root -m 0700 /var/backups/devstack
backup="$(mktemp -d /var/backups/devstack/uninstall-XXXXXXXX)"
echo "Protected Core rollback directory: $backup"
paths=("$link" "$site" "$pool" /etc/systemd/system/{devstackd.service,devstack-notifications.timer,devstack-notifications.service} "$root")
undo() {
  trap - ERR INT TERM
  set +e
  for path in "${paths[@]}"; do
    if [[ -e "$backup$path" || -L "$backup$path" ]]; then mv -T -- "$backup$path" "$path"; fi
  done
  systemctl daemon-reload
  systemctl enable --now devstackd devstack-notifications.timer
  nginx -t && systemctl reload nginx
  php-fpm8.5 -t && systemctl reload php8.5-fpm
  exit 1
}
trap undo ERR INT TERM
systemctl disable --now devstack-notifications.timer devstackd
systemctl stop devstack-notifications.service
for path in "${paths[@]}"; do
  mkdir -p "$backup$(dirname "$path")"
  mv -T -- "$path" "$backup$path"
done
nginx -t
php-fpm8.5 -t
systemctl daemon-reload
systemctl reload nginx
systemctl reload php8.5-fpm
trap - ERR INT TERM
echo 'Core removed. Projects, their hosting, data, certificates, Windows components, Tools and local services retained.'
