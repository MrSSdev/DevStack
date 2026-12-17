# Project databases

Core uses one local MariaDB service. All new managed MariaDB databases require Laravel, HTTPS and isolated PHP, independently of sharing with Paperclip.

| Project | Choice | Connection |
| --- | --- | --- |
| Plain site | No managed database | None |
| Laravel without HTTPS | SQLite | Local file |
| Laravel with HTTPS | SQLite or MariaDB | Local file or isolated Unix socket |

SQLite stays inside the Laravel directory. A project can use local test mail with either Laravel database. The shared Mailpit inbox and the private mailbox of an execution have separate authorizations.

The Laravel installer retains its standard migrations. The form explains the MariaDB requirements and disables incompatible choices. Turning off HTTPS after selecting MariaDB blocks submission until you re-enable HTTPS or choose another database. Both the HTTP API and the helper reject unsupported combinations. An unavailable required isolation component blocks publication. Older clients sending `database: true` for Laravel with HTTPS also get isolated MariaDB. Existing TCP registrations remain supported. Updates preserve their data and credentials. See the [installer contract](../framework-installers/laravel/README.md).

## Access from Windows and WSL

Keep the MariaDB listener on 127.0.0.1 port 3306. Use a standard MariaDB client, DBeaver or HeidiSQL with WSL localhost forwarding. Keep the port private. For a legacy TCP project the dashboard exposes the project login to the authenticated owner. For an isolated project the application uses its own restricted socket login.

1. Sign in with a DevStack administrator password. In the project's **MariaDB** card, expand **Dostęp właściciela z Windows i WSL**. Close existing SQL connections for that owner account.
2. Confirm the DevStack administrator password and select **Włącz i ustaw nowe hasło**. Each use changes the separate owner's password. Enter the displayed schema, login and password in the client on `127.0.0.1:3306`. The password disappears after 60 seconds or when you close the section or hide the browser tab. This clears the display only.
3. To block the login, close its SQL connections, confirm the administrator password again and choose **Wyłącz dostęp**. If the result is uncertain, close the connections and explicitly repeat the intended operation. The application login is independent.

The configured developer can also use the existing CLI from the Core checkout.

```bash
sudo bash scripts/project-db-owner.sh demo enable
mariadb --protocol=tcp -h 127.0.0.1 -P 3306 -u ACCOUNT -p SCHEMA
sudo bash scripts/project-db-owner.sh demo disable
```

Replace demo with the slug. The first command shows the account, schema and one-time password display on the local terminal. Keep the password out of the application, agent workspace and command history. Close open SQL clients before disabling or rotating access. Enabling again issues a new password. Disabling locks the account so existing views, routines and triggers retain a valid definer. Project removal drops it with the application account. An interrupted creation can be reconciled by repeating enable or disable with unchanged identity.

The administrative account can manage tables, views, procedures, functions and triggers within its schema. Server settings still govern routines and scheduled events. No global SQL privileges or delegation are required. Run owner-only SQL through that client. Do not copy the password into Laravel to make a migration run. The application and agents keep their restricted privileges. Agent access requires an isolated eligible project, the developer profile and explicit MariaDB consent. Revoking the grant ends that execution without deleting the database or disabling the owner login.

See [backup, rehearsal and restore](BACKUP-RESTORE.md) before any destructive operation.

## Remove a project

1. Stop writers and close SQL clients. If linked, unlink Paperclip in Tools and wait for confirmation. Remote projects are managed in Paperclip.
2. Open the project removal dialog, enter the exact identifier and confirm destruction of the managed MariaDB database if applicable.
3. By default the directory stays on disk, including SQLite and local Git. Permanent directory removal requires the password-protected panel, a separate selection and repetition of the identifier. It includes local Git history. Remote repositories remain untouched.
4. After an interruption refresh the project and repeat the same confirmation. Core records the registration, scope, file identities and SQL progress before irreversible steps. A missing reply does not authorize removal of a replacement resource. A new registration of the same slug receives a new identity and no old grants.

A pending removal is unavailable for new work. Confirm the result before reusing a name, especially after a browser timeout. Changed ownership, unexpected mounts, unknown SQL grants, incomplete reservations or unconfirmed execution cleanup require reconciliation. Do not delete control files by hand. For an unregistered failed scaffold follow [held reservation cleanup](../framework-installers/laravel/README.md).
