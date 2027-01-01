# Architecture

How `fpl-context-mcp` is built, why it is built that way, and what each choice costs.
For setup see the [README](../README.md); for running a public endpoint see
[hosting.md](hosting.md); for contributor conventions see [CLAUDE.md](../CLAUDE.md).

## 1. What it is

A stateless [Model Context Protocol](https://modelcontextprotocol.io) server that gives an AI
assistant live Fantasy Premier League data. It is a read-only adapter over the public,
unauthenticated FPL API (`https://fantasy.premierleague.com/api/`):

- **15 tools** (gameweek, fixtures, fixture run, player search, player history, gameweek stats,
  xPts, manager squad, mini-league standings, set pieces, price changes, live availability, transfer
  planner, chip planner, rival analysis),
  all annotated read-only.
- **3 prompts** (`captain_pick`, `transfer_plan`, `chip_timing`) and **1 resource**
  (`fpl://glossary`).
- **2 transports**: stdio (default, launched by a local client) and streamable HTTP at `/mcp`
  (for URL-only clients such as ChatGPT on the web).
- **No database, no required configuration.** `uvx fpl-context-mcp` works out of the box.

### Goals
1. Zero-setup install and run.
2. Always-live data, with graceful degradation when FPL is down.
3. Safe to host publicly (auth, rate limiting, non-root container, health check).
4. Output a language model reads well and cannot misuse (plain text, validated inputs, caveats
   included in the output).

### Non-goals
- Historical analytics or a data warehouse (see [Decision 1](#decision-1-no-database)).
- Write actions against FPL (transfers, team changes): no login is supported or wanted.
- Serving data from sources whose terms do not allow use through an AI tool (the licensing
  guardrail in CLAUDE.md).

## 2. System context

```mermaid
flowchart LR
    subgraph Hosts["MCP hosts"]
        A["Local clients<br/>Claude Desktop/Code, Cursor,<br/>VS Code, Gemini CLI, Codex,<br/>ChatGPT desktop"]
        B["URL-only clients<br/>ChatGPT web / claude.ai connectors,<br/>Agents SDK"]
    end
    A -- "stdio (JSON-RPC)" --> S
    B -- "HTTPS → streamable HTTP /mcp" --> P["TLS-terminating proxy<br/>(hosted only)"] --> S
    S["fpl-context-mcp<br/>(one Python process)"] -- "HTTPS GET, cached" --> F["FPL public API<br/>fantasy.premierleague.com"]
    C["canary workflow<br/>(every 15 min)"] -. "/mcp tool calls" .-> P
```

The server is a single process with no persistent state. Every external dependency other than
the FPL API (PyPI, MCP Registry, GitHub Actions) is build/release-time only.

## 3. Layers

```mermaid
flowchart TB
    subgraph Transport["Transport layer (server.py)"]
        T1["stdio_server"]
        T2["Starlette app: /mcp, /health<br/>bearer auth → rate limit → session manager"]
    end
    subgraph Protocol["MCP protocol layer (server.py)"]
        R["_TOOLS registry: name → (Tool descriptor, handler)<br/>list_tools / call_tool / prompts / resources"]
    end
    subgraph Tools["Tool layer (tools/*.py, one per tool)"]
        H["validate inputs → fetch via client → compute → format text"]
    end
    subgraph Content["Static content"]
        PR["prompts.py"]
        RS["resources.py"]
    end
    subgraph Client["Data access (tools/fpl_client.py)"]
        K["TTL cache · stale fallback · lookup helpers"]
        Q["requests.get in asyncio.to_thread"]
    end
    T1 --> R
    T2 --> R
    R --> H
    R --> PR
    R --> RS
    H --> K --> Q --> FPL[("FPL API")]
```

| Layer | Files | Responsibility |
|---|---|---|
| Entry / transport | `server.py` (`main`, `_serve`, `build_http_app`, `_serve_http`) | CLI flags, stdio loop, HTTP app, auth, rate limiting |
| Protocol | `server.py` (`_TOOLS`, `list_tools`, `call_tool`, prompt/resource handlers) | Tool descriptors and JSON Schemas, dispatch, annotations |
| Tools | `tools/get_*.py`, `plan_*.py`, `search_players.py`, `analyse_rivals.py` (shared logic in `manager.py`) | One module per tool; input validation, domain logic, text formatting |
| Content | `tools/prompts.py`, `tools/resources.py` | Instruction-only prompts and the glossary resource |
| Data access | `tools/fpl_client.py` | The only HTTP client; cache; name resolution; shared formatting |
| Support | `tools/ratelimit.py`, `config.py` | Fixed-window limiter; lazy env-var config |
| Ops | `Dockerfile`, `scripts/canary.py`, `.github/workflows/*`, `server.json` | Packaging, monitoring, release |

**Dependency rule:** tools depend on `fpl_client`, never on each other's internals, with one
exception: `get_xpts` reuses `search_players.player_row` for row formatting. Squad loading, selling
prices, chip windows and fixture ease are shared through `tools/manager.py`. `server.py` depends
on everything; nothing depends on `server.py`.

## 4. Request lifecycle

A tool call, end to end (HTTP transport; stdio skips the auth/limit steps):

```mermaid
sequenceDiagram
    participant C as MCP client
    participant E as _MCPEndpoint
    participant M as SessionManager (stateless)
    participant T as call_tool → handler
    participant K as fpl_client.get
    participant F as FPL API
    C->>E: POST /mcp (tools/call)
    E->>E: bearer check (hmac.compare_digest, all tokens)
    E->>E: rate limit (token or IP key) → 429 + Retry-After
    E->>M: handle_request
    M->>T: dispatch by tool name
    T->>T: validate args (errors returned as text)
    T->>K: bootstrap() / fixtures() / get(path, ttl)
    alt cache fresh
        K-->>T: (data, stale=False)
    else cache miss or expired
        K->>F: GET (thread, 15s timeout)
        alt success
            F-->>K: JSON → cache
            K-->>T: (data, False)
        else failure, cached copy under 6 h old
            K-->>T: (old data, stale=True)
        else failure, no recent copy
            K-->>T: raises → tool returns "Error: could not reach the FPL API"
        end
    end
    T-->>C: one TextContent table (+ stale note / caveats)
```

Typical bootstrap-backed tools make zero FPL calls on a warm cache. `get_manager_squad` makes up
to four cached calls (bootstrap, `entry/{id}/`, `picks`, `history`), and `get_league_standings` makes
one (a page of the table, or `entry/{id}/` to list a manager's leagues). The planners make up to seven
(bootstrap, fixtures, entry, history, transfers and one or two gameweeks of picks), and
`analyse_rivals` up to thirteen (bootstrap, entry, one or two table pages, and picks for the manager
and at most eight rivals).

## 5. Key components

### 5.1 Tool registry (`server.py`)
Each tool is registered once with `_register(types.Tool(...), handler)` into the ordered dict
`_TOOLS`. `list_tools` returns the descriptors; `call_tool` looks up the handler and wraps its
string result in a single `TextContent`. Every descriptor carries `readOnlyHint=True`,
`destructiveHint=False`, `idempotentHint=True`, so clients can skip approval prompts. Enumerated
parameters (positions, `sort_by`) come from the same constants the handlers validate against, so
schema and validation cannot drift.

### 5.2 FPL client and cache (`tools/fpl_client.py`)
- One sync `requests.get` run through `asyncio.to_thread`; fixed `User-Agent`, 15 s timeout.
- **Cache:** module-level dict `path → (monotonic fetch time, data)`.
- **TTLs:** bootstrap 300 s, fixtures 300 s, manager entry/picks/history/transfers and league tables
  120 s, per-player history 300 s, finished-gameweek live stats 3600 s, in-progress gameweek 120 s.
- **Request coalescing:** concurrent callers that miss the cache share one in-flight fetch per
  path (`_inflight`), so a cold start or expiry under load costs FPL one request. The fetch is
  shielded, so one caller being cancelled does not cancel it for the rest.
- **Stale fallback:** if a refresh fails and a cached copy younger than `MAX_STALE_SECONDS`
  (6 h) exists, return it with `is_stale=True`; tools append `STALE_NOTE` so the model can tell
  the user. Older copies are not served and the failure surfaces as an error. A 404 raises
  `FPLNotFound` and is never masked by the cache (an unknown manager ID must not appear valid).
- **Bound:** 256 entries; on overflow the entry with the oldest fetch time is dropped.
- **Shared helpers:** `resolve_team` / `find_player` (exact match, then unique substring, else an
  error listing candidates), `current_gameweek` (in-progress, else next, skipping a finished
  "current"), `to_int`, `format_table`.

### 5.3 Tools
Every tool follows one shape: coerce and validate arguments → fetch via the client → filter,
rank or compute → render a plain-text table plus any caveats. Failures are returned as
`"Error: …"` strings, not raised, so the model sees an actionable message instead of a protocol
error. Notable computation:

- **`get_xpts`** is a deliberately transparent baseline: per-90 xG/xA/clean-sheet/saves/bonus
  rates × scoring weights per position, less half a point per expected goal conceded (GKP/DEF), × expected minutes (share of available minutes, capped at
  90) × availability (`chance_of_playing_next_round`, zeroed for `s`/`u`/`n`) × a ±10 % per FDR
  point adjustment around FDR 3, summed over the gameweek's fixtures (so doubles work and
  blanks give 0). Shown next to FPL's own `ep_next`.
- **`get_fixture_run`** derives average FDR, home/away split and blank/double gameweeks from
  `fixtures/`; with no team it ranks all 20.
- **`get_manager_squad`** works out chips left from `chips` in bootstrap-static (each chip's valid
  gameweek window) minus the chips played inside that window, from the next deadline on.
- **`get_league_standings`** shows one 50-manager page of a classic league. Because people rarely know
  their league ID, a team ID alone lists that manager's leagues, hiding FPL's own global ones
  (`league_type` `"s"`).
- **`get_set_pieces`** sorts each squad by FPL's `*_order` fields: no inference, and the output says
  the order can lag reality.
- **`get_price_changes`** reports FPL's own predictor fields (`price_change_percent`,
  `price_change_projections`); it makes no prediction itself, and falls back to past moves if FPL
  stops publishing them.
- **`plan_transfers`** projects each player per gameweek as (points per game + form) / 2 × fixture ease
  × availability, lists every affordable like-for-like swap, keeps the best five that fit together
  (budget, three per club), then tries every subset of them before each deadline, tracking banked free
  transfers. A hit must beat its 4 points by 2. Selling prices are rebuilt from the public transfer
  history.
- **`plan_chips`** scores the current squad in every gameweek of each unspent chip's window: bench total
  for Bench Boost, best player for Triple Captain, blank starters for Free Hit.
- **`analyse_rivals`** finds the manager's table page from their rank, takes the nearest rivals and
  compares gameweek squads. A rival that fails to load is listed, not fatal.
- **`get_gameweek_stats`** reads `event/{gw}/live/` and labels in-progress gameweeks.

### 5.4 Prompts and resources
`prompts.py` returns instruction text only (which tools to call, in what order, how to present
the answer). Arguments are optional and validated (numeric IDs, chip whitelist). `resources.py`
serves `fpl://glossary`. Neither holds data, so neither can go stale; both must be updated when a
tool is renamed or changed.

### 5.5 HTTP transport (`build_http_app`)
A Starlette app with `/mcp` (GET/POST/DELETE) and `/health`. `/mcp` is a `Route` whose endpoint
is an ASGI class instance (a `Mount` would 307-redirect `/mcp` → `/mcp/`, which some clients do
not follow). The pipeline is: optional bearer auth → per-caller rate limit →
`StreamableHTTPSessionManager(stateless=True)`. `/health` is unauthenticated and unlimited so
platform probes and the container `HEALTHCHECK` never consume quota.

### 5.6 Rate limiter (`tools/ratelimit.py`)
Fixed-window counter per key; key is the bearer token if auth is configured and sent, else the
client IP (the socket peer, or the first value of `MCP_CLIENT_IP_HEADER` behind a trusted proxy).
Capped at 10 000 keys; expired windows are evicted first, then the oldest window.

### 5.7 Configuration (`config.py`)
A `_Config` singleton whose properties read `os.environ` lazily (tests can set env before
use). `.env` is loaded only if `python-dotenv` is installed. Only the HTTP transport has
settings; stdio needs none. CLI flags default from the same env vars.

## 6. Deployment and release

- **Local:** `uvx fpl-context-mcp` / `pip install` → stdio.
- **Hosted:** `Dockerfile` (python:3.12-slim, non-root uid 10001, `MCP_TRANSPORT=http`,
  `MCP_HOST=0.0.0.0`, default `MCP_RATE_LIMIT_PER_MIN=120`, `/health` check). TLS is terminated by
  the platform. See [hosting.md](hosting.md).
- **CI:** `ci.yml` runs ruff + pytest on Python 3.11–3.13.
- **Monitoring:** `canary.yml` runs `scripts/canary.py` every 15 min against `MCP_CANARY_URL`
  (initialise, list tools, `get_current_gameweek`, `search_players`).
- **Release:** pushing a `v*.*.*` tag runs `publish.yml`: build → PyPI (Trusted Publishing /
  OIDC) → GitHub Release (notes sliced from `CHANGELOG.md`, or the built files
  attached to the release if it was published by hand) and MCP Registry (GitHub OIDC,
  `server.json` version rewritten from the tag). No long-lived secrets.

## 7. Design decisions and trade-offs

### Decision 1: No database
**Context.** Versions ≤ 0.10 had optional PostgreSQL ingestion and a SQL tool.
**Decision.** Removed in 0.11.0; serve everything live from the FPL API.
**Why.** FPL exposes match-level data for the current season only and past seasons as totals, so
the database mostly copied what the API already serves, while adding install friction,
ingestion jobs, a schema to maintain and a SQL-injection surface.
**Cost.** No cross-season match-level queries, no custom aggregations beyond what one API response
supports, and every answer depends on FPL being reachable (mitigated by stale fallback).
**Revisit if** a source adds data the API does not have.

### Decision 2: Public FPL API only, with a licensing guardrail
**Why.** Terms of the source decide what may be exposed through an AI tool; the FPL API is the one
currently cleared. Publisher content is excluded unless licensed for AI use.
**Cost.** No news, expert commentary or third-party projections (e.g. no xG models better than
the baseline). The FPL API is unofficial and undocumented, so fields can change without notice;
only unauthenticated endpoints are used, so the tools show only what FPL shows anyone with the
team or league ID (mini-league tables include manager names).

### Decision 3: In-memory TTL cache with stale fallback
**Why.** One `bootstrap-static` download is shared by almost every tool; TTLs of 2 min to 1 h
keep FPL traffic to a handful of requests a minute regardless of callers, and serving stale data
beats failing when FPL has an outage or rate-limits.
**Costs and known limits.**
- Per-process: replicas each warm their own cache and do not share it.
- Data can lag up to the TTL (5 min for bootstrap), which matters around deadlines and price
  changes.
- Coalescing is per process; replicas still each fetch once per expiry.
- Stale data is served for at most 6 h after a failed refresh. After that a tool returns an
  error, which trades availability during a long FPL outage for never presenting day-old
  injury or squad data as current.
- Eviction drops the oldest fetch, not the least recently used.
**Alternatives rejected.** Redis (adds infrastructure to a zero-config tool; listed as an
optional future for multi-instance hosting), disk cache (state on disk, permissions, invalidation).

### Decision 4: Sync `requests` in `asyncio.to_thread`
**Why.** Simple, well understood, one dependency; the workload is small (a few cached requests per
tool call) so thread-per-fetch is cheap and keeps the event loop free.
**Cost.** Not truly async (default thread pool is the concurrency cap); `httpx`/`aiohttp` would
give native async, connection reuse via a shared session and easier request coalescing. `requests.get`
opens a new connection each call instead of using a `Session`.

### Decision 5: Tools return plain-text tables
**Why.** Models read compact tables well, token cost is low, output needs no client-side
rendering, and caveats (stale note, "xPts is noisy early season", "current-season match data only")
travel with the data where the model cannot ignore them.
**Cost.** Not machine-parseable by programmatic callers; no structured output schema. Revisit if
clients broadly adopt MCP structured tool results.

### Decision 6: Errors as text, validation inside the tool
**Why.** A message like "`'Son' matches several players: …. Be more specific.`" lets the model
self-correct in the next call, which a protocol-level error often does not. Name resolution
returns candidates instead of guessing.
**Cost.** The MCP `isError` flag is not set, so a client cannot distinguish failures from
results without reading the text. Validation is duplicated between JSON Schema and handler
code (kept in sync via shared constants where possible).

### Decision 7: Low-level `Server` with a hand-rolled registry
**Why.** Explicit control of descriptors, annotations, and the tool/prompt/resource handlers;
one `_register` call per tool keeps the list and dispatch in one place.
**Cost.** More boilerplate than the SDK's higher-level decorator API, and a ~870-line
`server.py` that mixes tool descriptors with transport code. Splitting descriptors next to their
tool modules would shrink it.

### Decision 8: Stateless streamable HTTP
**Why.** Any replica can serve any request, there is no session store, and it matches what
connector-style clients need.
**Cost.** No server-initiated notifications or streaming progress tied to a session; each request
stands alone.

### Decision 9: Auth and abuse controls proportionate to a read-only public API
- **Bearer keys** (comma-separated, constant-time compared across all tokens): per-user keys,
  individually revocable by redeploy. **Trade-off:** static keys only; claude.ai connectors
  can send one as a request header, but ChatGPT on the web supports OAuth or nothing, so an endpoint for it must
  run **open**, with the rate limit as its only protection. Users of a cloud client can share an IP,
  and so a rate-limit bucket.
- **In-memory fixed-window limiter:** tiny and dependency-free. **Trade-offs:** per-process (N
  replicas ⇒ N× the limit), up to 2× burst at window boundaries, resets on restart.
- **`MCP_CLIENT_IP_HEADER`** is opt-in because trusting a forwarded header without a proxy that
  overwrites it lets callers spoof their IP and dodge the limit.
- **Startup warnings** (not errors) when bound to a non-loopback host with no token or limit:
  keep the happy path frictionless while flagging risky configurations.

### Decision 10: Baseline xPts rather than a forecast model
**Why.** A transparent formula the model and user can reason about, labelled as a baseline and
shown beside FPL's `ep_next`, is more honest than an opaque model with no training data or backtest.
**Cost.** Season-to-date rates are noisy early on, rotation, tactics and set-piece changes are
ignored, and the FDR multiplier (±10 % per point) is a heuristic, not fitted. Output says so.

### Decision 11: Prompts carry instructions, not data
**Why.** Never stale; the model fetches live data through tools when the prompt runs, and clients
surface them as slash commands.
**Cost.** Hard-coded tool names: renaming a tool silently breaks prompts unless they are updated
(tests in `tests/test_prompts_resources.py` guard the structure).

### Decision 12: Bounded fan-out
**Why.** `element-summary/{id}/` and `event/{gw}/live/` are per-player / per-gameweek fetches.
Tools never loop over all players, a league table is one page per call, and `analyse_rivals` reads at
most eight rivals' squads, never the whole league; limits cap results (≤ 50 rows, availability ≤ 100).
**Cost.** No "analyse every player's history" tool is possible without adding FPL load; such
features would need to compose bootstrap data instead.

### Decision 13: Single-module deployment with top-level `server.py` / `config.py`
**Why.** Simple entry point and the `fpl-context-mcp` script.
**Cost.** The wheel installs top-level `server` and `config` modules into site-packages, which a
host application with its own `server/` package will shadow. Namespacing under a package would
fix this at the price of a breaking import change.

### Decision 14: Tag-driven, secretless release
**Why.** Trusted Publishing and GitHub OIDC remove stored credentials; the registry step waits for
PyPI to serve the release because the registry validates it.
**Cost.** A tag cannot be undone: a failed registry step (e.g. description > 100 chars, a 422)
needs a new version, not a re-run, which is why `tests/test_server_json.py` enforces the limit.

### Decision 15: Report FPL's estimates, never invent exact-looking ones
**Why.** FPL publishes its own price predictor, chip windows and set-piece order, so the tools pass
those on with a caveat instead of guessing. Where FPL publishes nothing exact, the tool leaves it
out: a manager's free-transfer count is not in the public API (transfers already made for the next
deadline are hidden), so `get_manager_squad` does not show one.
**Cost.** These fields are undocumented and can disappear. Chips left then reads "unknown" and price
changes fall back to past moves. Users must supply their own free-transfer count, and `plan_transfers` refuses to run without it.

### Decision 16: Planners do the maths in code
**Why.** Left to the raw data, a model works out a different plan each time and can break the budget or
the three-per-club rule. Code gives the same answer for the same data and keeps the squad legal.
**Cost.** The projection is a simple heuristic, not fitted or backtested. It puts no value on waiting for
news, tends to use transfers early, and ignores Wildcard timing. The output says so, and the prompts
tell the model to test the plan with the other tools.

## 8. Quality attributes

| Attribute | How it is addressed | Residual risk |
|---|---|---|
| Availability | Stale-cache fallback (≤ 6 h); `/health`; canary every 15 min | Cold start, or an outage longer than 6 h, has nothing to serve |
| Performance | Shared bootstrap cache; thread offload; bounded results | Cache misses cost an FPL round trip (≤ 15 s timeout) |
| Security | Read-only tools; constant-time token check; non-root container; no secrets in the repo; no DB, so no SQL surface | Open mode relies solely on rate limiting; the limiter keys on the raw `Authorization` header and is in-memory only |
| Testability | All tests mock `fpl_client._fetch`; no network | Live API schema drift is only caught by the canary |
| Observability | Logs for tool calls and fetch failures | No metrics endpoint (`/metrics` is a listed idea) |
| Upstream dependency | Single client, single cache, polite User-Agent | FPL terms are informal and the API is unofficial |

## 9. Extending the system

1. Add `tools/<verb>_<thing>.py` with an async handler returning a string; use `fpl_client.get` (or
   `bootstrap()` / `fixtures()`), `resolve_team` / `find_player`, `to_int` and `format_table`.
   Do not add another HTTP client.
2. Register it in `server.py` with `_register(types.Tool(...), handler)` and `_ro(...)`
   annotations; keep enums and limits in constants shared with the handler.
3. Add a per-path TTL constant if it hits a new endpoint, and avoid per-player fan-out.
4. Update the prompts and `fpl://glossary` tool guide if the tool belongs in a workflow.
5. Add mocked tests, then update `README.md`, `CLAUDE.md`, `CHANGELOG.md` and the version in
   `pyproject.toml` and `server.json`.

## 10. Known gaps and future work

Candidate improvements that follow from the trade-offs above (none committed):
- A shared `requests.Session` (or `httpx.AsyncClient`) for connection reuse.
- Optional Redis cache and limiter for multi-instance hosting; a `/metrics` endpoint.
- Moving tool descriptors beside their handlers to slim `server.py`.
- Namespacing the top-level modules to remove the `server` / `config` collision.
- OAuth support so ChatGPT on the web can authenticate rather than need an open endpoint.
- New read-only tools listed in CLAUDE.md (team strength, dream team, manager transfers, compare
  players).
