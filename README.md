# WorkProvider360 MCP server

Lets Claude (and other AI assistants that support MCP) answer questions with live WorkProvider360 data, for example:

- "Which shifts have no caregiver next week?"
- "Who missed a clock-in yesterday?"
- "Which authorizations expire this month?"
- "How much do payers owe us, by age?"

It calls the WorkProvider360 API and **only reads**. Each person signs in with their own WorkProvider360 login, so they
see exactly what their role and office allow. There is no shared account and no database.

## Deploy

You do not need Python on your PC. The hosting service builds the server from the `Dockerfile`.

### What you need

1. This repository on GitHub.
2. A hosting account. The steps below use [Render](https://render.com); any host that runs a Dockerfile with HTTPS works.
3. The WorkProvider360 API online. Nothing in the API, database, web or Android project has to change.

### Steps on Render

1. Sign in to Render with GitHub and allow it to read this repository.
2. Choose **New > Blueprint**, pick this repository and choose **Apply**. `render.yaml` fills in all settings,
   and Render creates `TOKEN_SECRET` itself.
3. Wait until the service is **Live**, then open `https://<your-service>.onrender.com/health`. It must show `"status":"ok"`.

A push to `master` deploys again after the tests pass.

The free plan sleeps after 15 quiet minutes and then needs about a minute to wake up, so the first question can fail.
Change `plan: free` to `plan: starter` in `render.yaml` for daily use.

### Connect Claude

- **claude.ai or Claude Desktop**: Settings > Connectors > Add custom connector, and enter
  `https://<your-service>.onrender.com/mcp`. On a Team or Enterprise plan an owner adds it for the organization first.
- **Claude Code**: `claude mcp add --transport http workprovider360 https://<your-service>.onrender.com/mcp`, then `/mcp`.

A WorkProvider360 page opens. Enter the Agency ID (or web address), email and password. Client accounts cannot connect.

### Settings

| Name | Needed | Meaning |
| --- | --- | --- |
| `WP360_API_URL` | yes | Address of the API, including `/api`. Set in `render.yaml`. |
| `TOKEN_SECRET` | yes | Random text, at least 32 characters. Encrypts the sign-ins. Changing it disconnects everybody. |
| `PUBLIC_URL` | not on Render | Address of this server, without `/mcp`. Set it when you use your own domain. |
| `ALLOWED_REDIRECT_HOSTS` | no | Assistants that may connect. Default: `claude.ai,claude.com,localhost,127.0.0.1`. |

## Before you use it with real clients

The answers contain health data (care notes, allergies, addresses), and they go through the host and the AI provider.
For US agencies that normally means a HIPAA agreement (BAA) with both. Free plans usually do not include one. Until that
is settled, use a test agency.

## Tools

| Subject | Tools |
| --- | --- |
| People | `who_am_i`, `list_offices`, `find_staff`, `get_staff_member`, `search_clients`, `get_client`, `list_service_types` |
| Visits | `list_visits`, `get_visit`, `list_open_shifts`, `list_missed_clocks`, `hours_report`, `list_meetings` |
| Authorizations | `search_payers`, `list_authorizations`, `authorization_summary`, `get_authorization` |
| Billing | `list_invoices`, `aging_report`, `payments_report` |

## Security

- Passwords go straight to the WorkProvider360 login and are never stored or logged.
- The assistant gets encrypted tokens that only this server can read. A connection ends after 7 days without use, or
  when the user signs out of WorkProvider360 or changes their password.
- Sign-in only returns to the assistants in `ALLOWED_REDIRECT_HOSTS`.
- The log shows which tool a user id used, never the question or the data.
- Run **one** instance: sign-in codes live in memory for two minutes.

## Develop

```
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a fake API and never contact WorkProvider360. GitHub runs them on every push and also builds the image.
