# OAuth clients, redirect URIs and the consent page

With `MINDYARD_AUTH=google`, mindyard runs FastMCP's OAuth proxy: an AI
registers itself (dynamic client registration, or a Client ID Metadata
Document), the user signs in with Google, and the proxy hands the AI an
authorization code at the redirect URI the AI declared. This page says which
redirect URIs are accepted and what protects the user when any AI may register.

## Which redirect URIs are accepted

By default (`MINDYARD_ALLOWED_REDIRECT_URIS` unset, equivalent to
`https://*,http://localhost:*,http://127.0.0.1:*`):

- **any https URI on a public host**: a domain name with at least one dot, on
  any port and path. An IP literal, `localhost` or a `.localhost` name over https
  is refused;
- **loopback in clear http**, `localhost` or `127.0.0.1`, on any port: Claude
  Code, Gemini CLI and desktop clients receive the code on the user's machine.

Always refused: http off loopback, schemes other than these two (`javascript:`,
`data:`, `file:`, native app schemes such as `cursor://`), userinfo
(`https://user@host/`), a fragment, a backslash in the authority, dot segments in
the path.

The rule is checked at registration and again at authorization, so it also
covers clients that never register (Client ID Metadata Documents) and client
records stored under an earlier configuration.

## The consent page

Before the user signs in with Google, the server shows its own consent page. It
names the client (its declared name, or its identifier) and prints, under
"Credentials will be sent to:", the full redirect URI, host included. For a
client identified by a Client ID Metadata Document, it also shows the domain
the document was fetched from, marked as verified. The user approves or denies;
a denial sends no code.

This page is what makes the open default safe. An OAuth proxy that accepts
dynamic registration is a "confused deputy" target: a rogue client could
register its own redirect URI, send a user a sign-in link, and collect the code
once the user signs in with Google, who knows only the proxy. The MCP
specification's security best practices require per-client consent from such a
proxy, and the consent page is that consent: the user sees where the code goes
before anything is sent. mindyard keeps it always on
(`require_authorization_consent=True`), and its tests check that it appears for
an unknown client and shows the callback address.

Authorization codes are bound to PKCE, and the access policy
(`MINDYARD_ALLOWED_EMAILS`, or the tenant table) still decides who may come in
once the identity is known.

## Restricting

An operator who wants fewer clients sets `MINDYARD_ALLOWED_REDIRECT_URIS` to a
comma-separated list of patterns. A list always restricts: only the URIs it
matches are accepted. In a pattern, `*` stands for a port, a subdomain or a
path (FastMCP's syntax), and `https://*` alone means any public https host as
above. For example, Claude and loopback clients only:

```text
MINDYARD_ALLOWED_REDIRECT_URIS=https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback,http://localhost:*,http://127.0.0.1:*
```

Or the default plus a native app scheme:

```text
MINDYARD_ALLOWED_REDIRECT_URIS=https://*,http://localhost:*,http://127.0.0.1:*,cursor://anysphere.cursor-retrieval/*
```

`*` alone accepts any redirect URI FastMCP does not refuse outright (it still
refuses unsafe schemes, and http off loopback). The consent page stays on in
every case. A pattern in clear http off loopback stops the server at startup.
