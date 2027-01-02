# mindyard

<!-- mcp-name: io.github.floriantriclin/mindyard -->

Your personal LLM wiki: a git-versioned Markdown vault that your AI reads, searches
and edits over MCP, from Claude, ChatGPT, Mistral's Vibe, GitHub Copilot, Gemini CLI
and any MCP client, on the web, on the desktop and on your phone.

> **Don't want to run a server?** [mindyard.dev](https://mindyard.dev/?ref=github)
> hosts it for you: hosted in France, Google sign-in, nothing to install, works with
> ChatGPT (free plan included), Claude and Vibe. €3.99 a month for three vaults,
> 14-day free trial, no card required. [Try it](https://mindyard.dev/?ref=github) ·
> [Compatibility](https://mindyard.dev/compatibility.html?ref=github) ·
> [Pricing](https://mindyard.dev/pricing.html?ref=github)

The model reads, searches and edits your wiki through six tools. The server does
the bookkeeping that keeps the wiki trustworthy, and no model runs on it:

- **every write is a git commit**, applied atomically: a batch of edits lands
  whole or not at all;
- **no lost updates**: editing a page requires the version you read, and a stale
  one is rejected (optimistic concurrency);
- **write zones**: sources in `raw/` are create-only, the index, log and schema
  cannot be deleted, and `wiki.yaml` (the rules) is read-only for the model,
  except to define a new vault once, with your agreement;
- **the method travels with the server**: the editorial method is a skill, served
  through the MCP Skills extension to clients that support it, and carried by the
  MCP instructions and tool descriptions for the others; nothing to install on the
  client side;
- **a deterministic linter** checks links, orphans, frontmatter and the rules
  your `wiki.yaml` declares (required fields, closed status lists, statuses
  implied by dates);
- **one memory for every AI**: a vault filled from Claude is read and completed
  from ChatGPT, and the other way round. The vault is plain Markdown with
  `[[wikilinks]]`, so it also opens as-is in Obsidian.

Status: early release (0.3). Hosted offer and website: [mindyard.dev](https://mindyard.dev/?ref=github).

## Which AI can connect

Any AI that speaks MCP. mindyard is a standard MCP server: nothing in it is
specific to one assistant, and any AI that accepts a remote MCP connector (often
called a "custom connector", an "MCP server" or an "MCP tool") with the OAuth
sign-in MCP defines connects the same way, at the same address. Local clients
can also launch it over stdio or call it with a bearer token.

Before an AI receives its sign-in code, a consent page names it and prints the
address the code will be sent to; you approve, then sign in with Google. That
page is what stops a client posing as another one, since any client may
register itself ([docs/oauth-clients.md](docs/oauth-clients.md): accepted
redirect URIs, and how to restrict them). AIs that publish a Client ID Metadata Document also show the
domain it was fetched from, verified.

Step-by-step, for the most common ones:

| Client | How | Self-hosted | Notes |
|---|---|---|---|
| Claude (claude.ai, desktop, mobile) | custom connector, OAuth | `MINDYARD_AUTH=google` | every plan; Free allows one custom connector; then also on mobile |
| Claude Code, Claude Desktop | stdio or HTTP | `--stdio`, or a bearer token | see Quickstart |
| ChatGPT | custom MCP server, OAuth | `MINDYARD_AUTH=google` | added on the web, then also in the mobile app; free plan tested; Pro is read-only |
| Vibe by Mistral AI (formerly Le Chat) | custom connector, OAuth | `MINDYARD_AUTH=google` | Free, Pro and Student add it themselves; Team and Enterprise through an admin |
| GitHub Copilot in VS Code | `MCP: Add Server`, HTTP | OAuth or bearer | Business and Enterprise: per the organization's policy |
| Gemini CLI | `gemini mcp add --transport http` | OAuth (local browser) | |
| Microsoft Copilot Studio | Model Context Protocol tool | OAuth | |

Another AI: look in its settings for a connector, an MCP server or an MCP tool,
paste the server's address, and pick the HTTP transport and OAuth sign-in if
asked.

Known exceptions, where the limit comes from the AI rather than the protocol:

- **Gemini app**: Google opens custom apps only to adults in the United States,
  in English, with a personal Google account.
- **Gemini Enterprise, Microsoft 365 Copilot**: they accept only an OAuth client
  registered by hand by an administrator, which mindyard does not provide yet.
- **Consumer Copilot**: as far as we know, Microsoft does not let you add an MCP
  connector to it.

The hosted offer keeps an up-to-date
[compatibility page](https://mindyard.dev/compatibility.html?ref=github), plan by
plan.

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
below opens it to Claude.ai, ChatGPT, Vibe and other remote clients.

To reach your wiki from the web and from your phone, deploy it on a server:
[step-by-step guide for a VPS](https://github.com/floriantriclin/mindyard/blob/main/docs/deploy-vps.md)
(Google sign-in, systemd, Caddy or nginx). Or let
[mindyard.dev](https://mindyard.dev/?ref=github) run it for you.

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

A new vault starts blank. Your AI offers to define it with you first: what it is
for, then two to four kinds of pages with a few required fields and statuses. Once
you agree, it writes `schema.md` and `wiki.yaml` in one batch, and `wiki.yaml` is
then locked for the model.

## The skill

The editorial method (how to route between wikis, read before writing, present a
plan before every batch, ingest a source, answer from the wiki) lives in one file,
[`src/mindyard/skill/SKILL.md`](https://github.com/floriantriclin/mindyard/blob/main/src/mindyard/skill/SKILL.md).

- Clients that support the **MCP Skills extension** receive it from the server,
  along with the tools: nothing to install, and every client gets the same version.
- The others get the essentials through the server's MCP instructions and the tool
  descriptions; you can also install that folder as a skill in your client.

## Authentication

Set `MINDYARD_AUTH`:

| Value | For | Notes |
|---|---|---|
| `none` | local use | refuses to listen beyond loopback |
| `bearer` | remote Claude Code or Desktop, VS Code, scripts | `mindyard token new laptop` prints a token once; only its SHA-256 is stored |
| `google` | Claude.ai, ChatGPT, Vibe and other OAuth clients | needs `MINDYARD_BASE_URL`, `MINDYARD_GOOGLE_CLIENT_ID`, `MINDYARD_GOOGLE_CLIENT_SECRET`, `MINDYARD_ALLOWED_EMAILS`; an account off the list is refused at sign-in |

Claude Code against a remote server, with a bearer token:

```bash
claude mcp add --transport http mindyard https://wiki.example.org/mcp \
  --header "Authorization: Bearer $MINDYARD_TOKEN"
```

Custom connectors in chat apps accept static headers for some accounts only; OAuth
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
| `MINDYARD_ALLOWED_REDIRECT_URIS` | any public https host, loopback | comma-separated patterns a client may receive its sign-in code at, replacing the defaults (`https://*,http://localhost:*,http://127.0.0.1:*`). `https://*` means any https URI on a public host (a domain name, not an IP or loopback); elsewhere `*` stands for a port, a subdomain or a path (`https://claude.ai/api/mcp/auth_callback,http://localhost:*` admits Claude and loopback clients only). A list always restricts; `*` alone accepts any URI, native app schemes included. The consent page is shown in every case |
| `MINDYARD_COMMIT_AUTHOR` | `generic` in `registry` mode, `user` otherwise | who signs each commit: `user` is the caller's name and verified email, `generic` is `mindyard <mindyard@localhost>`. Commits already made keep their author |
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

In `registry` mode commits are signed with a generic identity, so the members'
names and addresses stay out of the git history and its exports. In `mapped` mode
they are signed with the caller's own; set `MINDYARD_COMMIT_AUTHOR=generic` to
avoid it. In both, the committer is the identity git is configured with on the
server, and the commit message is the one the client wrote.

A refused caller's issuer and subject are logged, for the operator to map. With
Google, an account that maps to no tenant is refused at sign-in, before it holds a
token; `MINDYARD_SIGNUP_URL` names where it can get access.

## Docker

```bash
cp compose.example.yaml compose.yaml   # adjust user, auth, volume
docker compose up -d
```

Put a TLS reverse proxy in front; the server itself enforces authentication.

## Self-hosted or hosted

| | Self-hosted (this repository) | Hosted ([mindyard.dev](https://mindyard.dev/?ref=github)) |
|---|---|---|
| Price | free, AGPL-3.0 | €3.99 a month for three vaults, 14-day trial without card |
| You run | a server, its TLS, its OAuth client, its backups | nothing |
| Sign-in | your Google OAuth client, or bearer tokens | Google |
| Data | wherever you put it | in France |
| Same server code | yes | yes: the hosted offer runs this server |

## Development

```bash
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest
```

Contributions are welcome: see [CONTRIBUTING.md](https://github.com/floriantriclin/mindyard/blob/main/CONTRIBUTING.md).
Contributors sign a license agreement ([CLA.md](https://github.com/floriantriclin/mindyard/blob/main/CLA.md)).
Security issues: [SECURITY.md](https://github.com/floriantriclin/mindyard/blob/main/SECURITY.md).

## License

AGPL-3.0-or-later. See [`LICENSE`](https://github.com/floriantriclin/mindyard/blob/main/LICENSE).
