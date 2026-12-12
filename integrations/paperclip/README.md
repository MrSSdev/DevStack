# Native Paperclip Runner readiness

Reconstruct the Paperclip source in a new directory with
`bash integrations/paperclip/prepare-native-source.sh <new-directory>`.
The script checks the upstream commit, overlay SHA-256, and resulting Git tree.
The overlay includes the native SDK task adapter and its projectless readiness
path. It uses the managed Codex subscription already selected by Paperclip.
The one-shot App Server disables the implicit ChatGPT Apps MCP client with
`--disable apps`. MCP startup notifications still fail the check.

The lifecycle check confirms Runner communication, the model configured in the
App Server, and complete resource release for the same operation. The first
authorized project task verifies actual model execution. An incomplete cleanup
keeps the agent in verification. Retry can settle the same stopped operation
without launching another Runner.

For a failed check, the protected settlement record can retain a fixed
`failure.phase` (`start`, `initialize`, `thread_start`, `shutdown`, or
`receipt`) and `failure.appServerShutdown` (`confirmed`, `unconfirmed`, or
`unknown`). The phase is the first observed failure. The optional fixed
`failure.detail` distinguishes shutdown read/drain, rejected frame class,
process wait/reap/exit, and elapsed deadline. It also distinguishes a Runner
signal and the owner's output deadline from an unexplained missing receipt.
The record's state separately tracks owner cleanup. Only the existing valid
success receipt and completed settlement can qualify the agent.

The **Paperclip native Runner readiness** workflow exercises the panel Retry
route against a synthetic App Server and disposable cgroups. It also checks the
existing task authorization path.

For the staged bundle smoke, keep project task admission closed and use the
panel's Retry action through the installed Core, provider, and protected owner.
Check the installed artifacts against the staged bundle digests before running
the check. The same operation must report the configured model and confirmed
release, with no project lease or project worker. Use this readiness check as
the smoke for that bundle after its version change.

## After an ordinary Core update

Core restores the already-active optional native listener after restarting
`devstackd`; an inactive or absent listener stays inactive. The native worker
can receive a fresh socket through the existing trusted Core IPC without a
plugin restart. Only the transport is retried. The worker refuses stale
allocations and never resends interrupted operations. Project task admission
and grants are untouched. A protected readiness probe, not the mere presence
of the listener, is the check that the replacement channel works. A bound on
automatic attempts avoids reconnect churn; a later projectless readiness
probe can request the trusted channel again. This does not requalify a new
provider or Runner artifact; the existing credential-bearing qualification
checks stay separate.


## Cold start of the optional socket

An enrolled installation can add the native SDK socket to
`multi-user.target`. The socket waits for `devstackd.service`, so it must
not also use systemd's implicit ordering before `sockets.target`.
The unit retains the initialization and shutdown edges explicitly. This
does not enable the socket, start a Runner, or change its permissions.

For an existing deployment, verify the installed socket unit points to
the matching versioned fragment. If the deployment copied the unit
rather than linking it, refresh that protected copy through the existing
installation procedure. Reload systemd after the fragment changes and
verify the boot graph before relying on cold startup. The Core update's
optional listener restoration does not replace an installed copy.
