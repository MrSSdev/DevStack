# Codex private state fixture

This opt-in installed test covers stock Codex 0.170.0 under the dedicated App
Server identity. A disposable Ubuntu runner provides an 8 MiB tmpfs with 128
inodes. The App Server binds the single identity-owned mode-0700 directory as
`CODEX_HOME`. The controller neither creates the backing mount nor grants the
checkout access to it. Config and environment files are read-only overlays.
SQLite, logs, and scratch use the existing per-run tmpfs. The fixture disables
history persistence and uses an ephemeral thread.

Stock Codex `cli_auth_credentials_store = "file"` selects `CODEX_HOME/auth.json`.
The file backend writes a mode-0600 replacement in the same directory and renames
it into place. It also uses a write lock for account updates. A single writable
private directory therefore accommodates both the lock and the atomic update.
[Store selection](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/storage.rs#L709-L727)
· [File storage and replacement](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/storage.rs#L259-L295)
· [Refresh commit](https://github.com/openai/codex/blob/29eb79e9866b3262a777fdf8195c1b9e63684c91/codex-rs/login/src/auth/manager.rs#L1759-L1803).

The fixed prelaunch fixture creates and replaces `private-state.canary` under
the same UID and mounts that stock App Server will use. Normal App Server
startup checks `account/read` with refresh disabled. Real auth data is neither
created nor read by the test. Three exact Paperclip runs check the new canary
generation, unchanged backing filesystem and inode, and a fresh scratch tree.
The observer verifies mount invisibility in the checkout executor and removal of
each App Server mount namespace on completion, Stop, or revoke. CI unmounts the
backing tmpfs after the scenarios.

The mount lasts across disposable worker restarts only. Supporting WSL restarts
would require an operator-selected bounded Linux filesystem for one stable
dedicated UID/GID and App Server-only access to it. Official owner sign-in,
refresh, logout, and the retention of any other Codex home files require
separate acceptance before using such a store. This fixture installs no host
storage policy.
