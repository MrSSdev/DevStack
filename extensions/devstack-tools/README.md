# DevStack Tools

Install the read-only Mail CLI as the developer with `bash extensions/devstack-tools/install.sh`.
Use `update.sh` to publish a replacement, `sudo bash publish.sh rollback` to reselect the previous release
and `bash uninstall.sh --confirm` to deactivate the CLI. These scripts keep the previous
release files in the protected installation tree. Check dependent consumers before switching a legacy installation.

Mailpit has a separate [installer and local inbox](../../docs/LOCAL-MAIL.md).
See the [command guide](../../daemon/devstack-mail.md) for status, exact recipient matching, deadlines,
signed URLs and examples. CLI access is read-only. The local Mailpit API itself has no login.
Use unique synthetic recipients and limit access to the developer workstation.
