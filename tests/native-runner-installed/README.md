# Installed native Runner stdio test

Run from the candidate DevStack checkout on the existing fresh Ubuntu 26.04
hosted job once Core and the Bubblewrap 0.13.1 backport are installed. The
stock Codex 0.170.0 binary must be at the existing protected CI path,
`/opt/devstack-pc01-codex/codex`. Run before that job writes a Paperclip
Process policy. Use a pristine Paperclip `v2026.1207.0` checkout at
`89c6e38ad182962d6deb99f58580b822131316f2` with the installed test source
`packages/paperclip-runner/src/live/devstack-installed-native-runner.test.ts`.
Build stock Runner. The host must provide Linux `SO_PEERPIDFD`.

```sh
bash tests/native-runner-installed/run.sh "$PAPERCLIP_CHECKOUT"
```

The test uses Paperclip's `createCapabilityRunnerdCodexTransport`, its
`runnerProcessLauncher` hook and native PRP. The local CI owner installs the
policy for one newly registered Laravel project and injects one bounded
synthetic Core authorization into the existing DevStack reservation. It
starts a digest-pinned Runner with closed inherited descriptors under a
separate account. The private one-shot relay checks the pinned App Server
parent and transfers an Exec Server stream with `SCM_RIGHTS` and
`MSG_CMSG_CLOEXEC`. Real Codex App Server sends three ordinary exec requests into the
real isolated stock Exec Server and a loopback-only deterministic model
supplies the test turn. The test checks original text, edited text and the
shell test result. While the turn is still active it invokes the same
reservation's Stop, checks the exact receipt, worker cgroup, removed session
socket and reusable grant, then verifies Runner exit and lineage. It releases
the test grant and removes the disposable project.

The CI owner is a test entry point. The production driver registration still
needs an authenticated installation binding between the SDK task/stop hooks
and this protected owner. The narrow binding is an exact native submit
delegating to `launch_runner(reservation, authorize_start, ...)` and
the matching Stop/release delegating to that reservation and waiting for
its confirmed settlement. The SDK must supply the existing authenticated
decision in `authorize_start`. No project-controlled path, program,
environment, or credential data belongs in that binding. The currently wired
host process owner connects to a local built-in PRP endpoint at
`/durableRecovery/connect`.

The script first runs `no-local-fallback.py` against the pinned stock App
Server. The test uses the production environment selection (`local`
disabled), a loopback model and a single disposable marker. It checks
unavailability on the first ordinary operation and after a working
connection is closed. The synthetic relay only supplies connection
lifecycle for this check. The installed scenario below then exercises the
protected relay and Bubblewrap with the real worker.
