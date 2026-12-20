# llm-functions standalone MCP server

An HTTP/SSE MCP server for local utility tools and provider-backed integrations. The server is intentionally **fail-closed**: all tool endpoints require a bearer token unless unauthenticated loopback access is explicitly enabled. Filesystem access is sandboxed, public URL fetches block private-network targets, and shell/process-control tools are disabled by default.

## Requirements and quick start

- Node.js 18 or later
- A unique MCP bearer token (at least 32 characters)

```sh
cd des-mcp-server-full
npm ci
cp .env.example .env
# Edit .env and set MCP_AUTH_TOKEN to a unique value, for example:
# openssl rand -hex 32
npm start
```

The server reads `.env` from this directory at startup; existing process environment variables take precedence. `.env` is ignored by Git. The health endpoint is `http://127.0.0.1:3000/health`; the authenticated SSE endpoint is `http://127.0.0.1:3000/sse`.

Example client configuration (use your actual token locally; do not commit it):

```json
{
  "mcpServers": {
    "llm-functions": {
      "url": "http://127.0.0.1:3000/sse",
      "headers": { "Authorization": "Bearer <your-token>" }
    }
  }
}
```

### Binding and authentication

- Defaults: `HOST=127.0.0.1`, `PORT=3000`.
- Every MCP/SSE/message request must carry `Authorization: Bearer <MCP_AUTH_TOKEN>`.
- If the token is missing, tool requests return HTTP 503. The only unauthenticated route is `/health`.
- Binding to a non-loopback host requires a token. For remote browser clients, set `MCP_ALLOWED_ORIGINS` to a comma-separated list of exact origins; wildcard origins and credentialed CORS are not supported. Use TLS or a trusted reverse proxy and network firewall for remote access.
- `MCP_ALLOW_UNAUTHENTICATED_LOOPBACK=true` disables token checks **only** for connections whose socket peer is loopback. Do not use it behind a proxy that makes remote requests appear local.

### Sandbox and dangerous capabilities

`MCP_SANDBOX_ROOT` limits file operations to one root (default: the server's current working directory). Traversal and symlinks resolving outside that root are rejected. Individual file operations and fetched responses have size limits; adjust `MCP_MAX_FILE_BYTES` only if needed.

The `bash` and `execute_command` tools return an error unless `MCP_ENABLE_SHELL_TOOLS=true`. Enabling this grants connected MCP clients arbitrary command execution as the server user. `kill_process` is separately disabled unless `MCP_ENABLE_PROCESS_CONTROL=true`; PID 1, the server, and its parent are protected. Leave both flags false for normal use. `port_check` is limited to loopback.

Public URL fetch tools accept only HTTP(S), pin the resolved public address for each request, reject local/private/reserved addresses, validate redirects, limit redirects, and reject cross-origin redirects for authenticated requests. Configured provider/proxy endpoints may use loopback HTTP only when explicitly configured in the local environment.

## Provider-backed tools

The server registers 62 tools in total (36 core tools and 26 additional tools). Provider tools return live provider results or a clear configuration/provider error; they do not return success-shaped placeholder data.

| Tool | Backend / configuration |
| --- | --- |
| `open_page_with_find` | Fetches a public page and returns regex matches with context. |
| `view_image` | OpenAI Chat Completions vision (`gpt-4o-mini`); requires `OPENAI_API_KEY`. |
| `x_keyword_search` | X API v2 recent post search; requires `X_BEARER_TOKEN` and suitable API access. |
| `x_semantic_search` | Exa neural search restricted to `x.com` and `twitter.com`; requires `EXA_API_KEY`. |
| `x_user_search` | X API v2 user search; requires `X_BEARER_TOKEN`. |
| `x_thread_fetch` | X API v2 recent conversation search; requires `X_BEARER_TOKEN`. |
| `view_x_video` | X API v2 post/media metadata; returns only variants available to the API tier. |
| `generate_image` | OpenAI Images API (`gpt-image-1`); saves returned PNG bytes in the sandbox; requires `OPENAI_API_KEY`. |
| `generate_video` | Replicate predictions API; requires `REPLICATE_API_TOKEN` and `REPLICATE_VIDEO_MODEL=owner/model`. Model input schemas vary; the selected model must accept `prompt`, `duration`, and, for image-to-video, an `image` data URL. Set `REPLICATE_VIDEO_VERSION` to use a version endpoint. A queued prediction is reported as queued, not as a completed file. |
| `edit_memory` | Exact append/replace/delete operations against a sandboxed memory file. |
| `search_connected_tools` | Host connector proxy; configure `CONNECTOR_SEARCH_URL` and optionally `CONNECTOR_PROXY_TOKEN`. |
| `call_connected_tool` | Host connector proxy; configure `CONNECTOR_CALL_URL` and optionally `CONNECTOR_PROXY_TOKEN`. |
| `list_available_connectors` | Host connector proxy; configure `CONNECTOR_LIST_URL` and optionally `CONNECTOR_PROXY_TOKEN`. |
| `request_connector_auth` | Host connector control plane; configure `CONNECTOR_AUTH_URL`. The tool never collects user passwords or tokens. |
| `weather_forecast` | Open-Meteo geocoding and forecast APIs; no API key required. |
| `sports_search` | ESPN public sports API for team, roster, event, schedule, standings, and leader data. |
| `edit_file` | Exact, unique snippet replacement in a sandboxed file. |
| `browser_tab` | Browser automation proxy; configure `BROWSER_TAB_URL` and optionally `BROWSER_PROXY_TOKEN`. |
| `browser_network_details` | Browser automation proxy; configure `BROWSER_NETWORK_URL`. |
| `get_device_location` | Termux:API `termux-location`; requires Termux:API and OS location permission. Fails outside Termux. |
| `ask_user_question` | Interactive host UI proxy; configure `USER_INTERACTION_URL` and optionally `USER_INTERACTION_TOKEN`. |
| `search_wikipedia` | Wikipedia MediaWiki API; no API key required. |
| `search_arxiv` | arXiv Atom API; no API key required. |
| `search_wolframalpha` | Wolfram|Alpha Simple API; requires `WOLFRAM_ALPHA_APPID`. |
| `get_crypto_price` | CoinGecko simple-price API; subject to provider rate limits. |
| `convert_currency` | Frankfurter reference exchange-rate API; no API key required. |

Connector, browser, and user-interaction tools require a trusted host-side proxy. Each proxy URL is an explicit local configuration; an unset endpoint fails clearly instead of simulating the requested action.

## Pagination and response behavior

`open_page` preserves paragraph/newline boundaries before applying `start_line` (1-based). File and network responses are capped. Search and provider results include source/provider errors where available; configure the relevant API plan/credentials before use.

## Tests

```sh
npm test
```

The package test suite uses Node's built-in test runner and does not contact external providers; provider calls are mocked with representative API responses. The safe `test_tools.sh` wrapper runs this suite. Python repository tests and their dependencies are documented in `../tests/requirements.txt`.
