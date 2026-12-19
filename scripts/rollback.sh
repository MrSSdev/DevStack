#!/usr/bin/env bash
# Undo the last successful code deployment before accepting new project changes.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && ${SUDO_USER:-root} != root && $# == 1 &&
   $1 =~ ^/var/backups/devstack/update-[A-Za-z0-9]{8}$ ]] || exit 2
backup="$1"
src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
for dir in /var/backups/devstack "$backup"; do
  [[ ! -L $dir && $(stat -c '%u:%a' "$dir") == 0:700 ]]
done
[[ -d $backup/installed && ! -L $backup/installed && -f $backup/installed/core-release.json &&
   -d /opt/devstack && ! -L /opt/devstack && ! -e $backup/replaced ]]
exec 8>/var/lib/devstack/update.lock
flock -n -x 8
exec 7>/var/lib/devstack/project-operations.lock
flock -n -x 7
python3 -I -S "$src/transition.py" check
sha256sum --check "$backup/deployed.sha256"
nginx -t
php-fpm8.5 -t
stage="$(mktemp -d /opt/.devstack-rollback.XXXXXXXX)"
cp -aT "$backup/installed" "$stage"
trap 'echo "Rollback interrupted. Preserve $backup and $stage and check the services." >&2' ERR INT TERM
systemctl stop devstack-notifications.timer devstack-notifications.service devstackd
sha256sum --check "$backup/deployed.sha256"
mv -T /opt/devstack "$backup/replaced"
mv -T "$stage" /opt/devstack
python3 -I -S "$src/transition.py" rollback "$backup"
flock -u 7
systemctl start devstackd
systemctl reload php8.5-fpm
systemctl start devstack-notifications.timer
systemctl is-active --quiet devstackd
python3 -I -S /opt/devstack/scripts/core-release.py check-dashboard /opt/devstack
trap - ERR INT TERM
echo 'Previous release restored. Project data and credentials were left in place.'
