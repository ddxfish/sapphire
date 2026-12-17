# MCP Client

Connect Sapphire to external tools via the [Model Context Protocol](https://modelcontextprotocol.io). MCP servers expose tools that Sapphire's AI can use — file systems, databases, APIs, and thousands of community-built integrations.

## Quick Start

1. Enable the MCP Client plugin in **Settings**
2. Go to **Settings > Plugins > MCP Client**
3. Click **+ Add Local** or **+ Add Remote**
4. Once connected, MCP tools appear in your **Toolsets** view
5. Enable the tools you want in your active toolset

## Test It First

A built-in test server is included so you can verify MCP works before connecting real servers. No Node.js or external dependencies needed.

1. In MCP Client settings, click **+ Add Local (stdio)**
2. Enter:
   - **Name**: `test`
   - **Command**: `python`
   - **Args**: `core/plugins/mcp_client/test_server.py`
3. Click **Connect**

You should see "3 tools" — `add`, `mcp_clock`, and `reverse_text`. Go to **Toolsets**, find the `mcp:test` module, enable the tools, then try:

- "What time is it?" (uses `mcp_clock`)
- "Add 42 and 58" (uses `add`)
- "Reverse the word sapphire" (uses `reverse_text`)

Remove the test server when you're done — it's just for verification.

## Local Servers (stdio)

Local MCP servers run as subprocesses on your machine. Sapphire spawns the process, talks to it over stdin/stdout — you don't run it yourself.

### Example: Filesystem Server

```
Command: npx
Args: -y @modelcontextprotocol/server-filesystem /home/user/documents
```

This gives the AI tools to read, write, and search files in the specified directory.

### Example: GitHub Server

The [official GitHub MCP server](https://github.com/github/github-mcp-server) gives the AI access to issues, PRs, repos, code search, and more. Requires Docker:

```
Command: docker
Args: run -i --rm -e GITHUB_PERSONAL_ACCESS_TOKEN ghcr.io/github/github-mcp-server
Env: GITHUB_PERSONAL_ACCESS_TOKEN=ghp_your_token_here
```

Get a token at [github.com/settings/tokens](https://github.com/settings/tokens) — enable the `repo` scope for full access, or `public_repo` for public repos only.

### Requirements

Local servers that use `npx` require [Node.js](https://nodejs.org) to be installed. Python-based MCP servers work with your existing Python environment.

## Remote Servers (HTTP)

Choose **+ Add Remote**, give the connection a unique name and enter the final Streamable HTTP endpoint. Select one of the following authentication methods.

| Method | Setup |
|---|---|
| None or fixed bearer token | Leave the API key empty for an open server or enter the fixed token. Replace expired keys manually. |
| OAuth · Browser sign-in | Choose **Sign in** and approve access in the new tab. Return to Sapphire and enable the desired tools in the active toolset. |
| OAuth · Service account | Enter a registered client ID, secret and exact trusted issuer, then choose **Connect**. The issuer must allow the client credentials grant. This uses the service account's permissions. |

### Browser setup

Use HTTPS for the MCP endpoint and Sapphire. Plain HTTP is allowed only on loopback. Use a trusted server without credentials, query strings or fragments in its URL. Discovery follows the [MCP authorization specification](https://modelcontextprotocol.io/specification/latest/basic/authorization). The server needs protected resource metadata and a matching authorization server. Browser sign-in uses an authorization code with PKCE S256.

Sapphire tries dynamic registration when the client ID is blank. If the provider requires manual registration, copy the callback shown in the wizard into the provider's application settings. Enter the resulting ID under **Client registration and scopes**. Public clients need no secret. Confidential clients and service accounts require the provider's exact issuer URL and a token endpoint on that host. Sapphire supports HTTP Basic or form-based client secrets. Enter space-separated scopes to override the server's suggestions. Some providers require a specific scope for offline access.

The callback uses the address you opened in the browser, for example `https://sapphire.example.org/api/plugin/mcp_client/oauth/callback`. The browser can run on a different machine. It must trust the certificate, reach that address and return in the same signed-in browser session within ten minutes. A reverse proxy must preserve the public scheme and host. If the provider rejects LAN addresses, use a provider-approved HTTPS address. Avoid logging callback query strings at the proxy.

### Renewal and recovery

- OAuth tools use a connection prefix such as `work__search`. Two accounts on one service can have separate toolsets. Treat each connection as shared with everyone allowed to use its tools.
- Sapphire stores each grant, issuer, resource and any client secret in its encrypted credential store, scoped to the Sapphire data folder and connection. The connection settings carry a random reference. Under Sapphire’s data folder rules, copying a folder on the same host can also copy its grants on first use. Sign out in the copy if it should not have access. Subsequent sign-outs and resets affect only that folder. The daemon refreshes before known expiry, checks on startup and before requests, saves rotated refresh tokens and retries a rejected request once. Service accounts obtain fresh access tokens directly.
- **Reconnect** keeps the grant and rediscovers tools. A temporary token service outage is retried after 30 seconds. A revoked grant or an expired token without a refresh token requires sign-in. Check the URL, registration, issuer and scopes before retrying. Declined, expired or interrupted consent can be restarted from the saved connection.
- **Sign out** clears this connection's local grant and unregisters its tools. **Remove** also deletes the connection and clears its known tools from saved toolsets. Resetting MCP Client settings removes all connections and their local OAuth grants for this data folder. To revoke the provider's authorization, use its account settings.

### Upgrades and tests

Existing stdio, open HTTP and bearer configurations keep their settings, tool names and permissions. No database migration is required. To change a bearer connection to OAuth, add a new connection and select its tools before retiring the old one. Sign out and remove OAuth connections before rolling back to a version without OAuth. A release build needs a fresh plugin signature.

If you ran an early OAuth development build that stored grants without a data folder identifier, sign in again. Sapphire cannot safely assign those encrypted records to an installation, so it leaves them untouched. Revoke any obsolete authorization at the provider.

Run `python -m pytest tests/test_mcp_client_transports.py tests/test_mcp_client_oauth.py` from the project root. The tests use the bundled stdio server and temporary loopback HTTP servers without external accounts.

The optional `tests/test_mcp_client_browser.py` runs against an already running development instance with MCP Client enabled. Run it on the Sapphire host with Playwright and Chromium installed. Set `MCP_TEST_ORIGIN` to its HTTPS origin and supply the test password through `MCP_TEST_PASSWORD`. Use `MCP_TEST_CHROMIUM` for a custom browser executable and `MCP_TEST_SELF_SIGNED=1` only with a trusted development instance using a self-signed certificate. The test creates and removes temporary connections and toolsets. It checks idle renewal, live updates in the editor, offline selections and cleanup after removal.

## How It Works

MCP tools register alongside native Sapphire tools. The AI doesn't know or care whether a tool is local or from an MCP server — it just uses them.

```
MCP Server advertises tools
  > Sapphire discovers and registers them
  > AI sees them in its tool list
  > AI calls a tool
  > Sapphire proxies the call to the MCP server
  > Result returned to AI
```

## Managing Tools

Each server has a collapsible heading such as `mcp:work` in **Toolsets**. The editor refreshes when servers connect or disconnect. The headings preserve existing tool names, permission categories and saved selections.

Once Sapphire has discovered a server’s tools, it keeps their names for the editor. If the server goes offline, is disabled or is signed out, the names appear in grey with an **Offline** label. You can still edit the checkboxes in custom toolsets. These tools cannot run until the server reconnects. Editing other tools preserves those selections. **Uncheck All** clears the entire selection, including unavailable tools.

Removing a connection clears its cached list and its known selections from saved toolsets. A tool name now supplied by another active provider stays selected. A server that has never been discovered on this version may have no list to show or clean up.

- Toggle individual tools on/off
- Module header shows server name and tool count
- Works with custom toolsets — include only the MCP tools you want
- Tools with names that conflict with existing Sapphire tools are skipped (warning logged)

## Server Management

Each server in the settings shows its status:

- Green dot — connected and working
- Red dot — error or disconnected

Use the **reconnect button** to re-discover tools after a server update, or if a connection drops. Use the **remove button** to disconnect and delete a server config.

## Troubleshooting

- **"Command not found"** — Install Node.js for npx-based servers, or check the command path
- **Server shows red/error** — Click the reconnect button to retry. Check the Sapphire logs for details
- **Tools not appearing in chat** — Go to Toolsets, find the `mcp:servername` module, and enable the tools
- **Fewer tools than expected** — A tool name may conflict with an existing Sapphire tool. Check logs for "conflicts with" (a clash with one of Sapphire's own tools) or "already provides" (two MCP servers offering the same name; the second is skipped). In a private chat MCP tools are refused unless Settings > Privacy allows tools with no locality flag
- **Slow tool calls** — MCP calls have a 30-second timeout. Some servers need warmup time on first call
- **High CPU** — If a server subprocess misbehaves, remove it in settings. The subprocess will be cleaned up

## Popular MCP Servers

Browse available servers at [mcp.so](https://mcp.so) or [smithery.ai](https://smithery.ai). Thousands of community-built servers available for databases, APIs, cloud services, and more.

### Common Servers

| Server | Type | What it does |
|--------|------|-------------|
| Filesystem | stdio (npx) | Read, write, search files in a directory |
| GitHub | stdio (docker) | Issues, PRs, repos, code search |
| PostgreSQL | stdio (npx) | Query databases, inspect schemas |
| Brave Search | stdio (npx) | Web search |
| Fetch | stdio (npx) | HTTP requests, web scraping |
| Canva | HTTP (remote) | Design creation and management |
| Slack | HTTP (remote) | Channel messaging, search |
| Notion | Both | Page and database operations |
