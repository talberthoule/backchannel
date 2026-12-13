# Local meeting reads (ALP-371)

Decision date 2026-12-13. This contract is independent of desktop release
numbers. Version 1 is read-only. Additive fields are allowed. Removing a field,
changing its meaning or expanding a grant requires another major version or
new consent. Never point these tools at the UI routes.

## Data and the PII Shield

Expose a separate /api/integrations/v1 namespace outside the UI's automatic
reveal middleware. Use explicit field projections. Return stored strings by
default, including any PII Shield tokens. This is sensitive data even with
tokens intact. Unprotected sessions, missed detections and metadata can contain
clear text. Never export vault rows, original raw text, filenames, media,
paths, credentials, provider URLs, model prompts or internal error messages.

Reveal requires a grant issued with permission for on-device use AND an
explicit on-device reveal header on each request. Absence means stored mode.
A declaration is not device attestation. Only authorize trusted applications
with local inference, logging and data retention policies you accept. Substitute
only a session's own tokens, separately per row in a session listing. Commit a
PII reveal event for each affected session, including requests with zero
substitutions, with a route identifying the grant and resource. If lookup or
audit fails, return no data. Search stored names only so there is no vault
search oracle. Keep search strings and credentials out of URLs and logs.
No shared response caching.

## Authority

The user runs a local management command on the desktop machine or inside
the Docker backend. No HTTP route creates or edits grants. Explicitly name
each client and select one session or all sessions (including future ones).
Reveal is a separate capability. Generate a fresh high entropy bearer secret,
show it once, store only its hash in a private file per grant under DATA_DIR.
List labels, scope and identifiers without secrets. Recheck on each request.
Delete the selected grant to revoke future requests, including calls in a
running MCP process. Existing reads and client copies cannot be withdrawn.
Never reuse the updater credential.

Use the loopback listener on desktop. Use the backend's loopback-published
port on Docker, bypassing and blocking the public frontend proxy for this
namespace. Docker bridge peers require a private network and the same grant.
Reject browser origins and foreign hosts. This does not sandbox other local
processes, protect against a compromised OS account, or retrofit authorization
to the existing trusted UI API. Do not expose the stack to untrusted networks.
Treat meeting content, including generated instructions, as untrusted input.

## Transport and scope

One client-launched MCP stdio process using the official Python SDK calls the
versioned HTTP API. Read only the desktop port from launcher.json, or supply
a fixed local port. Never follow redirects, use proxies or accept arbitrary
destinations. No fallback to the UI or cloud. Tool discovery should work with
the app offline. Calls report unavailable until it starts. No HTTP MCP server.

List or search sessions, get metadata and page through transcript, insights
(including type, lens and starred state), speakers with attributed entry
counts, directives, document summaries, strategic signals, token usage and
stored post-call briefing artifacts. Stable tie-breakers for paging, bounded
page sizes and allowlisted resource names. Plain transcript and insights
supply the data behind exports without generating files. No ask/chat, new
analysis, inference, content mutation or outgoing Connections access.

Acceptance requires synthetic contract tests for stored and revealed reads
on every resource through the API and stdio adapter, mixed-session isolation,
invalid or revoked credentials, failed audit, offline app and Docker boundary,
plus an operator and integrator guide.
