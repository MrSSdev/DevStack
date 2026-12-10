# Native Paperclip Runner readiness

Reconstruct the Paperclip source in a new directory with
`bash integrations/paperclip/prepare-native-source.sh <new-directory>`.
The script checks the upstream commit, overlay SHA-256, and resulting Git tree.
The overlay includes the native SDK task adapter and its projectless readiness
path. It uses the managed Codex subscription already selected by Paperclip.

The lifecycle check confirms Runner communication, the model configured in the
App Server, and complete resource release for the same operation. The first
authorized project task verifies actual model execution. An incomplete cleanup
keeps the agent in verification. Retry can settle the same stopped operation
without launching another Runner.

The **Paperclip native Runner readiness** workflow exercises the panel Retry
route against a synthetic App Server and disposable cgroups. It also checks the
existing task authorization path.
