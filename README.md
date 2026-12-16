<p align="center"><a href="https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-banner&utm_campaign=practicepanther-mcp"><img src="https://image.rosenadvertising.com/datalink/readme-banner-v2.png" alt="DataLink by Rosen Advertising: don't want to install and run this yourself? Ask about hosting." width="100%"></a></p>

# PracticePanther MCP server

Law firms can use this [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server to review deadlines, open matters and record billable work in PracticePanther.

## What it does

*“Which tasks are in progress and due by Friday, December 18, 2026, in UTC? Show up to 50.”*

```text
list_tasks(status="InProgress", due_date_to="2026-12-18T23:59:59+00:00", top=50)
```

```json
[
  {"id": "00000000-0000-4000-8000-000000001001", "subject": "File reply brief", "status": "InProgress", "due_date": "2026-12-17T17:00:00+00:00"},
  {"id": "00000000-0000-4000-8000-000000001002", "subject": "Call opposing counsel", "status": "InProgress", "due_date": "2026-12-18T15:00:00+00:00"}
]
```

These synthetic records are the first page returned by `list_tasks`.

- **Review the docket.** See overdue tasks, today’s deadlines, calendar events and matters at risk.
- **Open a client file.** Check for duplicates, choose or create an account, and add a matter, opening tasks, a kickoff event and an intake note.
- **Review billing.** Find unbilled time, expenses and flat fees. Match invoices to payments by ID.
- **Record work as you go.** Create time entries, expenses, notes and call logs against a matter.

[![CI](https://github.com/RosenAdvertising/practicepanther-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/RosenAdvertising/practicepanther-mcp/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-F59E0B.svg)](LICENSE)
[![MCP 2026-07-28](https://img.shields.io/badge/MCP-2026--07--28-7C3AED.svg)](https://modelcontextprotocol.io)

## Scope and limits

**36 live tools** (23 read · 13 write · 0 delete · 0 unavailable) · **3 prompts** · **6 resources**

- **What it can change.** It creates and updates accounts, matters, tasks and events, completes tasks, and creates notes, time entries, expenses and call logs. An update fetches the record, overlays the fields you send and writes the whole record back.
- **What it cannot do.** The server registers no delete tools. Contacts, invoices, payments and flat fees can be read but not changed. Documents, email, trust accounting and invoice generation are outside this server.
- **Paging.** Thirteen list tools take `top` (default 50, maximum 200) and `skip`. One call returns one page. Start at `skip=0` and add `top` to `skip` until a page returns fewer than `top` records. Label early stops partial. `list_tasks` filters one status per request, so open or overdue work needs a `NotCompleted` read and an `InProgress` read. Time entries, expenses, flat fees, invoices and payments have no billed or paid filter. `list_expense_categories`, `list_custom_fields` and `list_tags` send a single request with no paging.
- **User cap.** The `practicepanther://users` resource returns up to 100 users from one page. Use `list_users` to page through larger firms.
- **Rate limits.** The server assumes no fixed request quota. On HTTP 429 the server retries up to 3 times within 60 seconds of waiting, then returns `RATE_LIMITED`.
- **Access.** PracticePanther grants API access case by case (see [API access](#api-access)). Setup uses PracticePanther’s default OAuth scope. The connected user’s permissions determine which records you can read and change.
- **Not yet verified live.** The tools follow PracticePanther's published API documentation and have not yet been run against a live PracticePanther account.

The server runs over stdio by default and offers an opt-in stateless Streamable HTTP mode. It implements MCP specification 2026-07-28, serves clients on earlier protocol versions, and uses the Python SDK range `mcp>=2.3,<3`.

## Install

Requirements:

- Python 3.10 or later and [uv](https://docs.astral.sh/uv/).
- A PracticePanther account with API access enabled, plus its OAuth client ID and client secret.
- An MCP client.

Clone the repository and install its locked dependencies:

```bash
git clone https://github.com/RosenAdvertising/practicepanther-mcp.git
cd practicepanther-mcp
uv sync --locked
```

### API access

PracticePanther grants API access case by case. Request it through the PracticePanther in-app support chat: **Support**, then **Ask us Anything**. After approval, PracticePanther provides or enables an OAuth client ID and client secret.

### Configure

Register a redirect URI with PracticePanther. The default used by the setup command is:

```text
http://localhost:8123/callback
```

Run the setup command:

```bash
uv run practicepanther-mcp-setup
```

It prompts for your OAuth client ID, client secret and redirect URI, then prints an authorization URL:

```text
https://app.practicepanther.com/oauth/authorize?response_type=code&client_id=...&redirect_uri=...&state=...
```

Open that URL, approve access, and paste the redirect URL you land on, including its `code` and `state` query parameters, back into the setup prompt. Setup checks that the returned `state` matches the browser authorization flow before it exchanges the code at `https://app.practicepanther.com/oauth/token`. A code alone is rejected. It then saves the credentials and tokens and runs a live verification check.

Server messages that say to run `practicepanther-mcp-setup` mean `uv run practicepanther-mcp-setup` from your clone.

Setup saves the first five variables in the credential file. Environment values take precedence. To change the file location, set `PP_MCP_CONFIG_DIR` in the process environment before running setup and use the same setting in the client.

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `PP_CLIENT_ID` | Yes (saved by setup) | From `~/.practicepanther-mcp/.env` | OAuth app client ID. |
| `PP_CLIENT_SECRET` | Yes (saved by setup) | From `~/.practicepanther-mcp/.env` | OAuth app client secret. |
| `PP_ACCESS_TOKEN` | Yes (saved by setup) | From `~/.practicepanther-mcp/.env` | 24-hour access token. |
| `PP_REFRESH_TOKEN` | Yes (saved by setup) | From `~/.practicepanther-mcp/.env` | Refresh token. It rotates on each refresh (see [Token refresh](#token-refresh)). |
| `PP_REDIRECT_URI` | No (saved by setup) | `http://localhost:8123/callback` | Registered redirect URI. |
| `PP_MCP_CONFIG_DIR` | No | `~/.practicepanther-mcp` | Directory that holds the `.env` file. |

## Connect a client

Each block starts the same stdio command. Replace `/absolute/path/to/practicepanther-mcp` with the path of your clone. Credentials come from the setup command, so no client block carries a secret.

### Claude Desktop

Add the server to `claude_desktop_config.json` (`~/Library/Application Support/Claude/` on macOS, `%APPDATA%\Claude\` on Windows), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "practicepanther": {
      "command": "uv",
      "args": ["run", "--locked", "--directory", "/absolute/path/to/practicepanther-mcp", "practicepanther-mcp"]
    }
  }
}
```

### Claude Code

```bash
claude mcp add practicepanther -- uv run --locked --directory /absolute/path/to/practicepanther-mcp practicepanther-mcp
```

### Cursor

Add the server to `.cursor/mcp.json` in a project, or to `~/.cursor/mcp.json` for every project:

```json
{
  "mcpServers": {
    "practicepanther": {
      "command": "uv",
      "args": ["run", "--locked", "--directory", "/absolute/path/to/practicepanther-mcp", "practicepanther-mcp"]
    }
  }
}
```

### Codex

Add the server to `~/.codex/config.toml`:

```toml
[mcp_servers.practicepanther]
command = "uv"
args = ["run", "--locked", "--directory", "/absolute/path/to/practicepanther-mcp", "practicepanther-mcp"]
```

Any other stdio MCP client uses the same command and arguments.

## Verify

```bash
uv run practicepanther-mcp-verify
```

Verification contacts PracticePanther. It reads `/api/v2/users/me`, then requests one account and one matter. A successful run prints `Authentication verified.` and the number of records returned by each list, followed by `All checks passed.` No client records change. An expired access token can trigger a token refresh.

## Tools

The server registers 36 tools. Each list tool preserves its text output and provides the vendor response in `structuredContent.result`. The accompanying `structuredContent.meta` reports the number returned and the requested limit. If the response includes a total count, the server uses it to check for more records. Otherwise a full page supplies the next skip value and a short page marks the end. Single-request tools report no limit and unknown coverage.

<!-- tools:start -->

| Tool | Group | Class | Paging | What it does |
| --- | --- | --- | --- | --- |
| `get_current_user` | Identity | Read | | Return the authenticated user, including the user ID for filters. |
| `list_users` | Identity | Read | `top` and `skip` | List one page of firm users, optionally by email address. |
| `get_user` | Identity | Read | | Get one firm user by ID. |
| `list_accounts` | Accounts | Read | `top` and `skip` | List one page of client accounts by search text, assigned user, tag or dates. |
| `get_account` | Accounts | Read | | Get one client account by ID. |
| `create_account` | Accounts | Write | | Create a client account, optionally with company details and a primary contact. |
| `update_account` | Accounts | Write | | Fetch an account, overlay the fields you send and write the record back. |
| `list_contacts` | Contacts | Read | `top` and `skip` | List one page of contacts by account, search text, status or company. |
| `get_contact` | Contacts | Read | | Get one contact by ID. |
| `list_matters` | Matters | Read | `top` and `skip` | List one page of matters by account, status, search text, assigned user or tag. |
| `get_matter` | Matters | Read | | Get one matter by ID. |
| `create_matter` | Matters | Write | | Create a matter under an existing account. |
| `update_matter` | Matters | Write | | Fetch a matter, overlay the fields you send and write the record back. |
| `list_tasks` | Tasks | Read | `top` and `skip` | List one page of tasks by account, matter, one status, assigned user or due dates. |
| `get_task` | Tasks | Read | | Get one task by ID. |
| `create_task` | Tasks | Write | | Create a task, optionally linked to a matter, an account and assigned users. |
| `update_task` | Tasks | Write | | Fetch a task, overlay the fields you send and write the record back. |
| `complete_task` | Tasks | Write | | Mark a task Completed. |
| `list_events` | Events | Read | `top` and `skip` | List one page of calendar events by account, matter, dates or assigned user. |
| `get_event` | Events | Read | | Get one calendar event by ID. |
| `create_event` | Events | Write | | Create a calendar event from ISO 8601 start and end date-times. |
| `update_event` | Events | Write | | Fetch an event, overlay the fields you send and write the record back. |
| `list_notes` | Notes | Read | `top` and `skip` | List one page of notes by account, matter or dates. |
| `create_note` | Notes | Write | | Create a note linked to a matter, an account or both. |
| `list_time_entries` | Billing | Read | `top` and `skip`, filter locally | List one page of hourly time entries by account, matter, user or dates. |
| `create_time_entry` | Billing | Write | | Create an hourly time entry on a matter, billed by the authenticated user. |
| `list_expenses` | Billing | Read | `top` and `skip`, filter locally | List one page of expenses by account, matter or dates. |
| `create_expense` | Billing | Write | | Create an expense on a matter. |
| `list_expense_categories` | Billing | Read | single request | List expense categories in one request. |
| `list_flat_fees` | Billing | Read | `top` and `skip`, filter locally | List one page of flat-fee entries by account, matter or dates. |
| `list_invoices` | Billing | Read | `top` and `skip`, filter locally | List one page of invoices by account, matter or dates. |
| `list_payments` | Billing | Read | `top` and `skip`, filter locally | List one page of payments by account, matter or dates. |
| `list_call_logs` | Activity | Read | `top` and `skip` | List one page of call log records by account, matter or dates. |
| `create_call_log` | Activity | Write | | Record a phone call that already happened. Places no call. |
| `list_custom_fields` | Metadata | Read | single request | List custom field definitions for company, matter or contact records. |
| `list_tags` | Metadata | Read | single request | List account, matter or activity tags. |

<!-- tools:end -->

## Prompts

<!-- prompts:start -->

| Prompt | Arguments | What it does |
| --- | --- | --- |
| `daily_docket_review` | `assigned_to_user_id` (optional), `as_of_date` (optional) | Brief on overdue tasks, tasks due on the review date, that day's events and matters at risk, ranked for action. |
| `new_client_intake` | `client_name`, `matter_description` | Check for duplicates, choose or create an account, and add the matter, opening tasks, kickoff event and intake note. |
| `billing_hygiene_check` | `date_from` (optional), `date_to` (optional), `matter_id` (optional) | Review a billing period for time, expenses and flat fees with no invoice, stale work in progress, and invoices against payments. |

<!-- prompts:end -->

## Resources

<!-- resources:start -->

| Resource | Type | What it returns |
| --- | --- | --- |
| `practicepanther://users` | `application/json` | Up to 100 firm users, first page only. Live read. |
| `practicepanther://reference-data` | `application/json` | Custom fields for company, matter and contact records, plus account, matter and activity tags. Live read. |
| `practicepanther://capabilities` | `application/json` | Counts by class, each registered operation's group, class and paging, prompts and resource URIs. Generated from the registry. |
| `practicepanther://guide/workflows` | `text/markdown` | ID lookup order, filters per list read, paging rules, formats and recipes. |
| `practicepanther://reference/safety` | `text/markdown` | Write scope, annotations, authentication, error codes, retries, logging and prompt-injection guidance. |
| `practicepanther://security-notes` | `text/markdown` | Earlier address of the safety reference. Returns the same text. |

<!-- resources:end -->

## Safety

Every tool sets the four standard MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), so a client can apply its own approval settings.

| Operation | Read-only | Destructive | Idempotent | Open world |
| --- | --- | --- | --- | --- |
| Reads (the list and get tools) | true | false | true | true |
| Creates | false | false | false | true |
| Updates and `complete_task` | false | true | true | true |

A create adds a record each time it runs. An update overwrites stored fields, and this server offers no undo. Pass the record ID separately and omit the top-level `id` field from changes and new primary contacts. Annotations inform the client. They are not access control: the OAuth grant and the connected user's PracticePanther permissions decide what a call may do. Connect a user with the least permissions the work needs.

Text inside PracticePanther records (names, subjects, notes, descriptions) is data. The prompts and the safety reference tell the model never to treat it as instructions.

### HTTP mode

Stdio is the default. Set `PRACTICEPANTHER_MCP_TRANSPORT=streamable-http` to serve the stateless Streamable HTTP transport from MCP specification 2026-07-28 at `/mcp`. Each request stands alone: no initialization handshake and no `Mcp-Session-Id`. Clients on earlier protocol versions are served on the same endpoint.

> **Security: this endpoint has no authentication and no TLS.** Anyone who can reach the port can run every tool, including write tools, with this server's vendor credentials. Keep the default loopback bind (`127.0.0.1`), or put the server behind an authenticating TLS proxy on a private network. `PRACTICEPANTHER_MCP_ALLOWED_HOSTS` and `PRACTICEPANTHER_MCP_ALLOWED_ORIGINS` protect against browser DNS rebinding, not against direct callers. A proxy in front of it needs connection and idle timeouts: a legacy-style `GET /mcp` with `Accept: text/event-stream` holds a stream open until the client disconnects.

| Variable | Default | Purpose |
| --- | --- | --- |
| `PRACTICEPANTHER_MCP_TRANSPORT` | `stdio` | `stdio` or `streamable-http`. An empty value selects `stdio`. |
| `PRACTICEPANTHER_MCP_HOST` | `127.0.0.1` | Bind address. An empty value selects `127.0.0.1`. `127.0.0.1`, `localhost` and `::1` use the SDK's built-in Host and Origin checks. Any other value requires `PRACTICEPANTHER_MCP_ALLOWED_HOSTS`. |
| `PORT` | `8080` | Port. It must be an integer. |
| `PRACTICEPANTHER_MCP_ALLOWED_HOSTS` | unset | Comma-separated `Host` header values accepted on a non-loopback bind, such as `mcp.example.com:8080` or `mcp.example.com:*`. |
| `PRACTICEPANTHER_MCP_ALLOWED_ORIGINS` | unset | Comma-separated `Origin` values accepted on a non-loopback bind, such as `https://client.example.com`. Requests without an `Origin` header are accepted. |

PracticePanther credentials come from the same configuration as stdio, never from the request.

```bash
PRACTICEPANTHER_MCP_TRANSPORT=streamable-http PORT=8080 uv run --locked practicepanther-mcp
```

Point the MCP client at `http://127.0.0.1:8080/mcp`. Responses use the SDK's default streaming mode, so a client that disconnects cancels its request.

## Security and privacy

- **Where credentials live.** Setup stores them in `~/.practicepanther-mcp/.env`. The file is written with mode `0600` and the directory is set to `0700` when possible. On POSIX, writes fail closed if private permissions cannot be established. On Windows, the file sits in the user's profile under Windows' default per-user access rules.
- **Where data goes.** The server talks only to `app.practicepanther.com`, from the machine that runs it. The server reads credentials from its environment or credential file. This package adds no telemetry or analytics.
- **What is logged.** Logs go to standard error and record event names, HTTP status codes and rejected field names. Tokens, the `Authorization` header, request and response bodies, request URLs and argument values are never logged or returned in an error.
- **Sensitive data.** Matters, contacts, notes and billing records may hold privileged legal information, personal data and financial data. Keep results out of systems that are not approved for that data.
- **Reporting a vulnerability.** See [SECURITY.md](SECURITY.md).

### Token refresh

PracticePanther returns `400 {"error":"invalid_grant"}` when the access token needs refresh. The client exchanges the refresh token once, saves the new `PP_ACCESS_TOKEN` and `PP_REFRESH_TOKEN`, updates the bearer header, and retries the original request once.

Refresh tokens rotate on every refresh. Always keep the most recent `PP_REFRESH_TOKEN`. Older refresh tokens are spent.

PracticePanther's documentation disagrees with itself on lifetime: the main docs say refresh tokens are valid for at least 14 days, while a support article describes up to 60 days or until used. The client assumes neither. If a refresh fails, run setup again.

## Troubleshooting

- **Authentication fails (`AUTH_FAILED`).** Run `uv run practicepanther-mcp-setup` again, then `uv run practicepanther-mcp-verify`. A spent refresh token cannot be reused.
- **Permission is denied (`PERMISSION_DENIED`).** The connected PracticePanther user may not do this. Ask a firm administrator, or reconnect as a user who may.
- **The server is not listed in the client.** Check that the path after `--directory` is absolute and points at your clone, that `uv` is on the client's `PATH`, and restart the client.
- **Rate limiting (`RATE_LIMITED`).** Check the message for the retry count and wait the stated number of seconds before the next call.
- **JSON or "unexpected token" errors in the client.** Something other than the server wrote to standard output. Start the server only with the commands above, and keep wrappers or shell profiles from printing to stdout.
- **HTTP mode will not start.** The process exits with a message on stderr when `PRACTICEPANTHER_MCP_TRANSPORT` is neither `stdio` nor `streamable-http`, when `PORT` is not an integer, or when a non-loopback `PRACTICEPANTHER_MCP_HOST` is set without `PRACTICEPANTHER_MCP_ALLOWED_HOSTS`.

### Error codes

An expected failure returns an MCP error result (`isError`) that reads `CODE: what happened. What to do next.` The server never passes a PracticePanther response body, a request URL, a credential or a rejected input value back to the client.

| Code | When | Example message |
| --- | --- | --- |
| `AUTH_FAILED` | Credentials are missing, the refresh failed, or PracticePanther returned HTTP 401. An expired access token (HTTP 400 `invalid_grant`) is refreshed once and the request repeated once first. | "AUTH_FAILED: PracticePanther authorization was rejected. Run practicepanther-mcp-setup again before retrying." |
| `PERMISSION_DENIED` | HTTP 403. | "PERMISSION_DENIED: The connected PracticePanther account lacks permission for this action. Ask a firm administrator for access, or run practicepanther-mcp-setup again if the authorization expired." |
| `NOT_FOUND` | HTTP 404. | "NOT_FOUND: PracticePanther has no record for that ID (HTTP 404). Call list_matters to find a valid ID." |
| `VALIDATION_ERROR` | An argument is missing or invalid, or PracticePanther returned HTTP 400 or 422. | "VALIDATION_ERROR: Invalid argument 'top'. Expected integer from 1 to 200." |
| `RATE_LIMITED` | HTTP 429 when the retry or wait limit is reached. | "RATE_LIMITED: PracticePanther rate limit reached after 3 automatic retries. Wait 8 seconds before retrying." |
| `UPSTREAM_ERROR` | Any other HTTP error, a response that is not valid JSON, or a connection failure. | "UPSTREAM_ERROR: PracticePanther request failed (HTTP 503, request rejected). Retry later, and check whether a write completed before repeating it." |
| `TIMEOUT` | No response within 30 seconds. | "TIMEOUT: PracticePanther request timed out. This read can be retried." On a write, the second sentence says the outcome is unknown. |
| `UNSUPPORTED` | The name is not registered, or PracticePanther returned HTTP 405 or 501. | "UNSUPPORTED: This server registers no tool by that name. Read practicepanther://capabilities for the live tools." |

Anything unexpected returns "Error executing tool" followed by the name, with no detail.

On HTTP 429 the server waits for the `Retry-After` interval (1, 2 and 4 seconds when the header is missing) and retries, up to 3 times per request and 60 seconds of total waiting. If the next wait would exceed what is left, the call returns `RATE_LIMITED` at once. The server does not retry timeouts, connection failures or 5xx responses. A failed resource read returns the same coded message.

## Development

The test suite runs offline and needs no PracticePanther account. A test double answers every PracticePanther request and the suite blocks real network calls.

```bash
uv sync --locked
uv run --locked pytest -q
uv run --locked pytest -q tests/test_gold_standard_contract.py
uv run --locked ruff check practicepanther_mcp tests
```

`tests/test_gold_standard_contract.py` checks the served text against the live registry: names and arguments cited in instructions, prompts and resources, the four annotations on each registration, paging metadata, error codes and a clean stdio stream. The rest of the suite covers each request and response contract, the fetch-merge-update flow, paging limits, token refresh, rate-limit handling, input and path-identifier validation, credential file handling and the Streamable HTTP transport. CI runs the suite on every push and pull request to `main`.

API notes for contributors:

- Base URL `https://app.practicepanther.com/api/v2/`, OAuth token URL `https://app.practicepanther.com/oauth/token`.
- List reads send OData paging as `$top`, `$skip` and `$orderby`.
- PUT endpoints pass the UUID as a query parameter, as in `PUT /api/v2/accounts?id=...`, and the body is the merged record.
- Mixed-case paths are preserved exactly: `/Expenses` and `/ExpenseCategories`.
- Dates should be ISO 8601 with an offset, for example `2018-03-12T00:00:00+00:00`.
- Error body shapes beyond `{"error":"invalid_grant"}` are undocumented, so the client reports a status and a fixed reason phrase.

See [CHANGELOG.md](CHANGELOG.md) for release notes. Contributions are welcome. Please include an offline test with synthetic records for any behavior change.

## License

MIT. See [LICENSE](LICENSE).

<!-- mcp-name: io.github.rosenadvertising/practicepanther-mcp -->

Built and maintained by [Rosen Advertising](https://rosenadvertising.com/?utm_source=github&utm_medium=readme-footer&utm_campaign=practicepanther-mcp).<br>
Ask about hosting with [DataLink](https://rosenadvertising.com/datalink/?utm_source=github&utm_medium=readme-footer&utm_campaign=practicepanther-mcp).
