# Isolated App Server routed egress

The opt-in Ubuntu 26.04 job uses one enrolled synthetic Paperclip agent and one
disposable project. An exact authenticated release starts the same stock Codex
App Server, bounded private file store, and confined stdio executor as the
reviewed pilot. A fixture-only root-protected helper links the App Server
namespace to a synthetic gateway. The gateway and upstream have no host uplink
or default route. Stock App Server runs the normal task over routed HTTPS. A
fixed client under the App Server identity checks routed WSS on IPv4 and IPv6
while the same assignment is live.

The App namespace limits the routed interface to the dedicated UID. The
gateway's input and forward hooks default to drop. A forwarded request must
match the active session interface, synthetic source, actual destination, port,
and kernel-selected output interface. The installed check withdraws the active
set, changes the same destination's route, and assigns the same address to the
gateway itself. It requires kernel drop counters even though the client is
still live. Normal completion, exact Stop and revoke must remove the session
peer, worker processes, and private mount. The checkout executor's network
stays loopback-only. App Server has a clean environment and no resolver mount.

The gateway's base deny hooks are the trusted kernel boundary. The test covers
missing policy at setup and withdrawal of session eligibility while those hooks
remain in place. Wholesale removal of the base firewall by a privileged host
administrator is outside that boundary. The fixture uses an offline provider,
fake private state and synthetic certificate authorities. Real Codex auth is
still gated on the owner's [subscription-only setup and account verification](PAPERCLIP-CODEX-WSL-PILOT.md).

## Required WSL acceptance

The test can classify every route because it owns both sides of the synthetic
link. Mirrored WSL exposes Windows interfaces, localhost integration, and
virtualized DNS. Linux route and address state alone cannot attest what Windows
will do with the next hop, including a VPN or a LAN using globally routable
prefixes. The host must supply a trusted App-only forwarding interface and an
independent deny policy whose view of Windows, WSL, LAN, and VPN destinations
stays current before each packet can be forwarded. Keep public egress disabled
until the owner verifies that boundary on the actual host. [Mirrored networking and DNS tunneling](https://learn.microsoft.com/en-us/windows/wsl/networking#mirrored-mode-networking)
· [Hyper-V firewall scope](https://learn.microsoft.com/en-us/windows/security/operating-system-security/network-security/windows-firewall/hyper-v-firewall).

Owner acceptance must cover both address families, host locality changes,
VPN transitions and restart, withdrawal or loss of a required policy, resolver
custody without Windows DNS tunneling, and removal of the exact forwarding
scope after Stop and revoke. The credential store stays private, the executor
stays confined, and the native ChatGPT account and workspace must be confirmed
before any authorized Internet task. This draft provides only the disposable
Linux implementation and no Windows or production forwarding configuration.
