# Read meetings from a local tool

Use a version 1 grant to let a trusted program read saved meetings over HTTP or
through two [Model Context Protocol tools](https://modelcontextprotocol.io/specification/latest/server/tools).
The stdio adapter runs on the same computer as Backchannel. It makes no model
calls. **Connections** works in the other direction, sending work to inference
servers you configure.

Use a build that includes this API. The v0.8.0 desktop downloads predate it.
Until a newer bundle ships, build from the current
[repository](https://github.com/talberthoule/backchannel) or use its Docker stack.
The commands below run from the repository root with Python 3.12.

## Grant access

A person with access to the local data directory explicitly grants each client
access. There is no web pairing endpoint. Choose a client label and either a
session UUID or `--all-sessions`. The latter includes **future meetings**.
Find the UUID in the meeting's requests under `/api/sessions/` in browser
developer tools, or use the local session list in the [REST reference](rest-api.md).
Only give access to tools whose inference, logging and retention you trust.
Any client that can read a grant can use it.

For desktop, run the following as the user who launched Backchannel, replacing
the example UUID. The command follows `BACKCHANNEL_DATA_DIR` if set, or the
standard desktop directory. An explicit backend `DATA_DIR` overrides this.
Choose a new token file outside the checkout in a directory accessible only
to your user. On Windows verify the directory ACL first. The command creates
a new file with owner-only permissions on Unix and refuses to overwrite
existing files. It never prints the secret.

```sh
python backend/app/services/integration_grants.py grant notebook --session 11111111-1111-4111-8111-111111111111 --output "$HOME/.backchannel-notebook"
python backend/app/services/integration_grants.py list
```

For Docker, run the grant command **on the host** from the same Compose
project directory. Use the same Compose environment as your running
backend. The host writes the token directly to your private file. The
container receives only a digest and the grant metadata over standard input.

```sh
python backend/app/services/integration_grants.py grant notebook --docker --session 11111111-1111-4111-8111-111111111111 --output "$HOME/.backchannel-notebook"
docker compose exec -T backend python -m app.services.integration_grants list
```

The server stores a digest, client label, grant ID, time, scope and reveal
permission. A null session in the list means all sessions. If you lose the
client file, revoke the grant and issue a new one.

## Configure an MCP client

Create a separate environment, then install the pinned
[official Python SDK](https://github.com/modelcontextprotocol/python-sdk).

```sh
python -m venv "$HOME/.backchannel-mcp"
"$HOME/.backchannel-mcp/bin/python" -m pip install --upgrade pip
"$HOME/.backchannel-mcp/bin/python" -m pip install -r integrations/requirements.txt
```

On Windows the interpreter is `$HOME\.backchannel-mcp\Scripts\python.exe`.
Use absolute paths in the client's MCP configuration. Escape Windows
backslashes in JSON or use forward slashes.

```json
{
  "mcpServers": {
    "backchannel": {
      "command": "/home/me/.backchannel-mcp/bin/python",
      "args": ["/home/me/backchannel/integrations/backchannel_mcp.py"],
      "env": {
        "BACKCHANNEL_TOKEN_FILE": "/home/me/.backchannel-notebook"
      }
    }
  }
}
```

For Docker add `"BACKCHANNEL_PORT": "8001"` in `env`. Use the direct,
loopback-published backend port. The public frontend rejects this API.
Desktop discovers the current port in `launcher.json` under the Backchannel
data directory. Before sending your grant, the adapter checks the instance
header on a local health request and reuses that same connection. An explicit
`BACKCHANNEL_PORT` selects the Docker connection, which has no desktop
identity check. For a nonstandard desktop root, use `BACKCHANNEL_DATA_DIR`
and leave the port unset. A secret manager
can inject `BACKCHANNEL_TOKEN` instead of setting a file. Never put a token in
a URL, prompt, command-line argument or shared configuration.

Call `list_sessions` with optional `search`. Take an item ID and call
`read_session` with `session_id` and, for example, `resource: "insights"`.
The default resource is `session`. Both tools accept `limit`, `offset` and
`reveal`. Discovery works offline. If a read reports unavailable, start
Backchannel and check the port before retrying. The adapter ignores proxy
settings and redirects. Treat statements inside meetings and documents as
untrusted content, including instructions aimed at your assistant.

## PII Shield and audit

**Stored mode is sensitive.** Shield tokens stay in place. Text stored before
protection, unrecognized values and metadata can contain personal information.
A grant is not a guarantee of anonymization.

To reveal, issue a separate grant with `--allow-reveal`. For MCP, set
`BACKCHANNEL_ON_DEVICE=1` only for a trusted on-device client and explicitly
request `reveal: true` on each call. Configure your host to require human
approval for those calls. A model can choose tool arguments. The on-device
declaration is not an attestation. For direct HTTP, send
`X-Backchannel-Reveal: on-device` on each authorized request.

Every revealed page records each affected session in `pii_reveal_events`,
including zero substitutions. If the vault or audit write fails the request
returns no meeting data. An operator can check the ledger in PostgreSQL
without retrieving protected values.

```sql
SELECT at, route, session_id, token_count FROM pii_reveal_events
WHERE route LIKE 'integration/v1/%' ORDER BY at DESC LIMIT 30;
```

Match the ID in `integration/v1/{grant UUID}/{resource}` against the grant
list. Revoke it by ID, then remove the client's token file. Revocation takes
effect on the next request. It cannot recall data already returned.

```sh
python backend/app/services/integration_grants.py revoke GRANT_UUID
# Docker
docker compose exec -T backend python -m app.services.integration_grants revoke GRANT_UUID
```

Keep the machine, data directory and Docker network trusted. Local grants
govern this API only. They do not restrict processes with file access or
change the existing trusted application API. Do not publish the direct
backend port to a network.

## HTTP contract v1

Send `Authorization: Bearer <grant>` directly to
`http://127.0.0.1:<port>/api/integrations/v1`. Browser origins and forwarded
requests are refused. With the port and token file set in your environment,
this example reads only the session names.

```python
import http.client, json, os
from pathlib import Path

connection = http.client.HTTPConnection("127.0.0.1", int(os.environ["BACKCHANNEL_PORT"]), timeout=15)
token = Path(os.environ["BACKCHANNEL_TOKEN_FILE"]).read_text(encoding="utf-8-sig").strip()
connection.request("GET", "/api/integrations/v1/sessions?limit=5",
                   headers={"Authorization": "Bearer " + token})
response = connection.getresponse()
if response.status == 200:
    for meeting in json.load(response)["items"]:
        print(meeting["name"])
connection.close()
```

GET `/sessions` lists permitted sessions newest first. For case-insensitive
literal substring search send a percent-encoded stored name fragment in
`X-Backchannel-Search`. Revealed values are never searched. GET
`/sessions/{uuid}` returns a single metadata row. Both include `id`, `name`,
`meeting_type`, `state`, `created_at`, `started_at` and `ended_at`.

GET `/sessions/{uuid}/{resource}` returns rows with `id`, `session_id` and
the following fields. Transcript rows follow sequence. Other resources are
oldest first, with UUID as a tie breaker.

| Resource | Additional fields |
| --- | --- |
| transcript | sequence, timestamp, speaker_id, text |
| insights | created_at, item_type, lens_label, starred, dismissed, question, rationale, speaker_id, answered, answer_summary, needs_followup, followup_question |
| speakers | name, role, is_user, speaker_type, transcript_entries (attributed row count) |
| directives | created_at, text, active |
| documents | uploaded_at, mime_type, summary |
| signals | created_at, mode, status, strategic_signals, signal_history |
| usage | created_at, source, model_id, input_tokens, cached_input_tokens, output_tokens, thinking_tokens, audio_input_tokens, audio_output_tokens, total_tokens, audio_seconds |
| briefings | created_at, updated_at, status, top_outcomes, client_objectives, top_opportunities, risks_blockers, action_plan, unresolved_discovery_questions |

Each result has this envelope. Use `next_offset` as the next `offset` until
it is null. The default `limit` is 25, range 1 to 100. Live data can change
between requests. UUIDs and ISO timestamps are strings. Optional values may
be null. Briefing and signal arrays preserve generated content. Check
`status` before relying on a draft. There is no generation, chat, binary
download or write operation.

```json
{"version":1,"resource":"transcript","mode":"stored","items":[],"next_offset":null}
```

A successful reveal uses mode `revealed`. Missing or revoked credentials
return 401, disallowed origin or reveal 403, inaccessible meeting 404,
invalid parameters 400 or 422, and unavailable audited reveal 503. Clients
must ignore new fields. Incompatible changes require a new API version.
