# Module-database bridge for the five Amo plugins

The five plugins use one shared client implementation at
`plugins/DeepSeek_Harness_Amo/amo_terminal/amo_shared/knowledge_link.py`.
The public `knowledge_link.py` files in each plugin are shims only. The shared
client calls the independently deployed Module-database HTTP API; it does not
open Terminal's local SQLite knowledge database and never receives PostgreSQL
credentials.

## Required deployment configuration

Set these variables in the AstrBot process environment (not in Git and not in
plugin source files):

| Variable | Purpose |
|---|---|
| `AMO_DATA_API_URL` | Base URL of Module-database, e.g. `https://memory.example.com` |
| `AMO_DATA_API_TOKEN_TERMINAL` | Dedicated bearer token for Terminal |
| `AMO_DATA_API_TOKEN_FINANCE` | Dedicated bearer token for Finance |
| `AMO_DATA_API_TOKEN_MEDICAL` | Dedicated bearer token for Medical |
| `AMO_DATA_API_TOKEN_MARKET` | Dedicated bearer token for Market |
| `AMO_DATA_API_TOKEN_RELATIONSHIP` | Dedicated bearer token for Relationship |
| `AMO_DATA_OWNER_ENTITY_ID` | Canonical owner entity UUID used for PRIVATE retrieval and memory writes |
| `AMO_DATA_API_TIMEOUT` | Optional HTTP timeout in seconds (default 5, maximum 20) |
| `AMO_KNOWLEDGE_DISABLE` | Set to `1` to disable the bridge |

A module-specific owner override is supported, for example
`AMO_DATA_OWNER_ENTITY_ID_FINANCE`. Prefer one canonical owner UUID shared by
all five modules unless the data model intentionally uses separate owners.

Terminal's primary conversation gateway prefers
`AMO_DATA_API_TOKEN_TERMINAL` and `AMO_DATA_OWNER_ENTITY_ID_TERMINAL`, then
falls back to the legacy generic `AMO_DATA_API_TOKEN` and
`AMO_DATA_OWNER_ENTITY_ID`. Both the Terminal gateway and the five-plugin
client load missing `AMO_DATA_*` values from
`/AstrBot/data/amo_data.env` (override with `AMO_DATA_ENV_FILE`) without
overwriting variables already supplied by the process environment. Keep this
file readable only by the AstrBot service account (mode 600).

Terminal group memory additionally needs `AMO_DATA_GROUP_ENTITY_MAP`, a JSON
object mapping chat group IDs to registered group entity UUIDs. Private shared
memory writes are deliberately gated by `AMO_DATA_RELATIONSHIP_UID`; the
sender UID must match this configured relationship identity.

The generic `AMO_DATA_API_TOKEN` is ignored by default. It is accepted only
when `AMO_DATA_ALLOW_SHARED_TOKEN=1` is explicitly set. Production should use
five distinct credentials.

## Minimum credential scopes

For each module `M`, where `M` is terminal / finance / medical / market /
relationship, provision a principal and token with:

- `data:read`
- `data:read:private`
- `data:read:domain:module.M`
- `data:write:memory`
- `data:write:private`
- `data:write:domain:module.M`

Terminal's conversation gateway also needs explicit shared-memory scopes:
`data:read:relationship`, `data:write:relationship`,
`data:write:group`, `data:read:domain:life_history`, and
`data:write:domain:life_history`. To recall records written by the four
business modules, grant read access to their `module.*` domains
(`module.finance`, `module.medical`, `module.market`,
`module.relationship`, and `module.terminal`) as appropriate. It should not
receive write access to another module's namespace unless that is explicitly
intended. Grant `data:read:private` as needed for owner-private memories. Do
not replace these with `data:read:all` or `data:write:all`.

The token may receive additional `data:read:domain:...` scopes for shared
library domains it is allowed to read, such as `life_history`, `project`,
`knowledge`, `world`, or `self`. Do not grant `data:read:all` or
`admin:*` to ordinary modules. Each module writes only to its own
`module.<name>` domain; the server enforces the token's domain scopes.

The `owner_entity_id` must already exist in the data platform's `entities`
table. It is not inferred from the plugin name or caller-supplied chat text.

## Production compatibility gate

The latest canonical deployment record in Module-database's workplan is
production commit `701c707`, migration **053**, verified on 2026-12-06. That
deployed source has the legacy `POST /v1/context/retrieve` route but does not
contain the new `memory_routes.py` / `POST /v1/memory/retrieve` engine from
current mainline. The clients therefore use an owner-anchored, domain-scoped
legacy fallback when the new route returns 404. This restores compatibility
with the recorded 053 deployment, but it is not equivalent to the current
hybrid evidence engine.

Full current behavior requires deploying the current Module-database mainline
(schema migration **066**) after a verified backup, applying migrations and
runtime grants, and checking `/health/ready` plus the OpenAPI route list.
Do not assume production has advanced beyond 053 without checking its live
migration ledger. The fallback still requires the old route, valid owner UUID,
domain scopes and visibility scopes.

For older context-route deployments, optional
`AMO_DATA_READ_DOMAINS_<MODULE>` values (comma-separated or JSON array) narrow
the requested domains; the default is only `module.<module>`. The server
continues to enforce token domain scopes.

## SDK installation

From the Terminal plugin directory, install the official SDK into the path
used by the gateway:

```bash
pip install --target /AstrBot/data/amo_sdk -r requirements-amo-data.txt
```

The requirement points to the `sdk/python` package in Module-database; the
SDK itself supports Python 3.10 or newer. The current Terminal plugin's wider
`amo_core.knowledge` package uses `enum.StrEnum`, so the AstrBot plugin runtime
must be Python 3.11 or newer. The pure `src/nucleus` package remains Python
3.10-compatible.

## Runtime API flow

- Health: `GET /health/ready`
- Write module memory: `POST /v1/memories`
- Retrieve canonical long-term memory: `POST /v1/memory/retrieve`
- Read platform memory diagnostics: `GET /v1/memory/health`

The retrieval request always includes `owner_entity_id` and
`scope_type=PRIVATE`. The server applies both the owner entity anchor and the
credential's domain scopes to full-text, vector, time and timeline retrieval.
The unscoped entity-discovery path is deliberately skipped for scoped plugin
tokens. Missing owner IDs, missing domain scopes, 401, 403 and network errors
are returned as explicit failures; the plugin does not silently claim that a
memory was saved or retrieved.

`POST /v1/context/retrieve` is a separate conversation-context engine. It is
not the canonical long-term memory endpoint used by this bridge.

## Single context-injection rule

Terminal is the only component that automatically assembles long-term memory
into the conversational prompt. Finance, Medical, Market and Relationship are
domain/tool modules: their shared `knowledge_link` shim provides scoped
`search()` and `remember()` operations for workflows that explicitly need
domain-local recall or persistence. They must not independently inject the
entire library into the same conversation; that would duplicate evidence,
consume context budget and weaken source attribution.

## Installation layout

The five plugin directories must remain siblings under
`plugins/DeepSeek_Harness_Amo/`, with `amo_terminal/amo_shared/` present.
The four other plugin shims locate that shared implementation at runtime. If
the Terminal plugin is absent or installed in another directory, the shim
logs a warning and returns a non-working fallback instead of crashing the
host. Install/update the five plugin folders together.

Regenerate and verify the shims from the Terminal plugin directory:

```bash
python3 tools/gen_knowledge_link.py
python3 tools/gen_knowledge_link.py check
```

Never commit API tokens, owner UUIDs tied to production accounts, database
passwords, live logs, or database backups.
