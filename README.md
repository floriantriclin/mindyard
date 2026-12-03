# mindyard

<!-- mcp-name: io.github.floriantriclin/mindyard -->

Your personal LLM wiki: a git-versioned Markdown vault, served over MCP to
Claude.ai, Claude Desktop, Claude Code or any MCP client.

The model reads, searches and edits your wiki through six tools. The server does
the bookkeeping that keeps the wiki trustworthy, and no model runs on it:

- **every write is a git commit**, applied atomically: a batch of edits lands
  whole or not at all;
- **no lost updates**: editing a page requires the version you read, and a stale
  one is rejected (optimistic concurrency);
- **write zones**: sources in `raw/` are create-only, the index, log and schema
  cannot be deleted, and `wiki.yaml` (the rules) is read-only for the model,
  except to define a new vault once, with your agreement;
- **the protocol travels with the server**: clients without any skill still get
  the method through the MCP instructions and tool descriptions;
- **a deterministic linter** checks links, orphans, frontmatter and the rules
  your `wiki.yaml` declares (required fields, closed status lists, statuses
  implied by dates).

Status: early release (0.3). Website: [mindyard.dev](https://mindyard.dev).

## Quickstart

You need [uv](https://docs.astral.sh/uv/) (it fetches Python 3.12 if needed) and
**git**: every write is a commit. On Windows, install Git for Windows from
[git-scm.com](https://git-scm.com/download/win) first; macOS and Linux usually ship it.
Optional, **ripgrep** (`rg`): searches run faster with it, and a search by regular
expression needs it; without it, search matches text literally.

```bash
uv tool install mindyard        # or prefix each command with `uvx`, or `pip install mindyard`
mindyard init ./data/vaults/garden --demo
mindyard lint ./data/vaults/garden
claude mcp add mindyard -e MINDYARD_DATA_ROOT=$PWD/data -- mindyard serve --stdio
```

`--stdio` lets a local client launch the server itself: no port, no token, the
vaults of the user who runs it. Claude Desktop takes the same command in
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mindyard": {
      "command": "uvx",
      "args": ["mindyard", "serve", "--stdio"],
      "env": { "MINDYARD_DATA_ROOT": "/home/you/data" }
    }
  }
}
```

If the same account also has a remote mindyard connector, give the two servers
distinct names (here `mindyard` and, say, `mindyard-cloud`) and keep one of them off
while testing the other: they expose the same tools, and the model may pick either.

Over HTTP instead, `MINDYARD_DATA_ROOT=./data mindyard serve` listens on
`http://127.0.0.1:8787/mcp`, without auth and on loopback only; authentication
below opens it to Claude.ai and remote clients.

To reach your wiki from Claude.ai on the web and on your phone, deploy it on a
server: [step-by-step guide for a VPS](docs/deploy-vps.md) (Google sign-in, systemd,
Caddy or nginx).

`mindyard init DIR` without `--demo` creates an empty vault. Every directory under
`<data root>/vaults/` holding a `wiki.yaml` is served as one wiki.

## A vault

```text
garden/
  wiki.yaml    # enforced: layout, entity kinds, lint rules (read-only for the model)
  schema.md    # advisory: what the wiki is about, conventions, for the model
  index.md     # one line per page
  log.md       # one entry per operation
  raw/         # sources, verbatim, create-only
  wiki/        # distilled pages, linked with [[wikilinks]] (Obsidian-compatible)
```

A vault is a git repository: every write is a commit. `mindyard export garden
garden.bundle` writes it with its whole history to one file, and `git clone
garden.bundle garden` restores it anywhere.

## Authentication

Set `MINDYARD_AUTH`:

| Value | For | Notes |
|---|---|---|
| `none` | local use | refuses to listen beyond loopback |
| `bearer` | remote Claude Code or Desktop, scripts | `mindyard token new laptop` prints a token once; only its SHA-256 is stored |
| `google` | Claude.ai (OAuth) | needs `MINDYARD_BASE_URL`, `MINDYARD_GOOGLE_CLIENT_ID`, `MINDYARD_GOOGLE_CLIENT_SECRET`, `MINDYARD_ALLOWED_EMAILS`; an account off the list is refused at sign-in |

Claude Code against a remote server, with a bearer token:

```bash
claude mcp add --transport http mindyard https://wiki.example.org/mcp \
  --header "Authorization: Bearer $MINDYARD_TOKEN"
```

Claude.ai custom connectors accept static headers for some accounts only; OAuth
(`google`) is the route that works everywhere.

## Configuration

| Variable | Default | |
|---|---|---|
| `MINDYARD_DATA_ROOT` | (required) | holds `vaults/`, `tokens.yaml`, `state/` |
| `MINDYARD_AUTH` | `none` | `none`, `bearer`, `google` |
| `MINDYARD_TENANCY` | `single` | `mapped` or `registry`: several tenants, see below |
| `MINDYARD_HOST`, `MINDYARD_PORT`, `MINDYARD_PATH` | `127.0.0.1`, `8787`, `/mcp` | |
| `MINDYARD_BASE_URL` | | public URL, for OAuth |
| `MINDYARD_ALLOWED_EMAILS` | | comma-separated, verified emails only |
| `MINDYARD_SIGNUP_URL` | | https page a refused Google account is pointed to |
| `MINDYARD_ALLOWED_REDIRECT_URIS` | Claude, ChatGPT, Le Chat, VS Code, loopback | comma-separated patterns (`*` for a port, subdomain or path) a client may receive its sign-in code at, replacing the defaults (`mindyard.auth.backends.DEFAULT_REDIRECT_URIS`, to copy when adding one, e.g. Copilot Studio's `https://global.consent.azure-apim.net/redirect/*`); `*` alone accepts any, which lets a rogue client capture codes |
| `MINDYARD_TELEMETRY` | `1` | one log line per tool call; argument values are never logged |

`state/` holds the OAuth proxy's client registrations and tokens. It is not a
cache: deleting it signs every client out.

**Several tenants.** With `MINDYARD_TENANCY=mapped`, `tenants.yaml` maps identities
(issuer and subject, never the email) to tenants, whose vaults live under
`tenants/<tenant>/`. A caller only ever sees its own tenant's wikis; no tool
takes a tenant argument.

With `MINDYARD_TENANCY=registry`, the same mapping lives in `registry.sqlite`,
which can change while the server runs: no restart to add a tenant, a member or a
vault. The server only reads it; manage it with `mindyard tenant`:

```bash
mindyard tenant init
mindyard tenant add alice
mindyard tenant member-add alice https://accounts.google.com 1234567890
mindyard init "$MINDYARD_DATA_ROOT/tenants/alice/notes"
mindyard tenant touch alice    # reload alice's vaults in the running server
mindyard tenant state alice read_only   # suspend writes; reads go on
mindyard tenant quota alice --max-bytes 200M --max-file-bytes 2M
```

A storage cap counts every vault of the tenant with its git history. Every byte a
batch writes counts against it, since git keeps the previous versions; once the
cap is reached, only deletions pass.

A refused caller's issuer and subject are logged, for the operator to map. With
Google, an account that maps to no tenant is refused at sign-in, before it holds a
token; `MINDYARD_SIGNUP_URL` names where it can get access.

## Docker

```bash
cp compose.example.yaml compose.yaml   # adjust user, auth, volume
docker compose up -d
```

Put a TLS reverse proxy in front; the server itself enforces authentication.

## Development

```bash
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest
```

The editorial method is a skill, `src/mindyard/skill/SKILL.md`. Clients that
support the MCP Skills extension receive it from the server; for the others,
install that folder as a skill.

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Contributors
sign a license agreement ([CLA.md](CLA.md)). Security issues: [SECURITY.md](SECURITY.md).

## License

AGPL-3.0-or-later. See `LICENSE`.
