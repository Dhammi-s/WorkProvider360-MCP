# WorkProvider360 MCP server

Lets the assistant in WorkProvider360 answer questions with live agency data, for example "Which shifts have no
caregiver next week?" or "How much do payers owe us, by age?". It uses [Groq](https://console.groq.com) and **only
reads** data.

There is no sign-in for users here. The WorkProvider360 API sends the access token (JWT) of the
signed-in user. This server checks it with the same key as the API, takes the agency, user and role from it, and reads
the data through the API with that same token. So people see exactly what their role and office allow.

```
chat box (Live data) -> WorkProvider360 API -> this server -> Groq
                                                    |-> WorkProvider360 API (data, with the user's token)
```

## Deploy on Render

You do not need Python on your PC. Render builds the server from the `Dockerfile`.

1. **New > Blueprint**, pick this repository, fill in the settings below and choose **Apply**. For a service that
   already exists, use its **Environment** page and then **Manual Deploy > Deploy latest commit**.
2. Open `https://<your-service>.onrender.com/health`. It must show `"status":"ok"`. The only other page is the
   log (see "See the log").
3. In the WorkProvider360 API, `DataAssistant:BaseUrl` in `appsettings.json` must be the address of this service.

The free plan sleeps after 15 quiet minutes and then needs about a minute to wake up. Use `plan: starter` in
`render.yaml` for daily use.

### Settings

| Name | Needed | Meaning |
| --- | --- | --- |
| `WP360_API_URL` | yes | Address of the API, including `/api`. |
| `JWT_SECRET` | yes | The same value as `Jwt:SigningKey` of the API. |
| `GROQ_API_KEY` | yes | Your Groq key. |
| `CHAT_AGENCY_IDS` | no | Agencies that may use it, for example `7,12`. Empty: every agency. |
| `ISLOGENABLED` | no | `1`: save the request log in the monitoring database. `0` or empty: do not save it. |
| `MONITORING_DB` | for the log | The same value as `MonitoringDb:ConnectionString` of the API. |
| `LOGS_PASSWORD` | for the log page | Your own password for the log page, at least 16 characters. Empty: no page. |
| `JWT_ISSUER`, `JWT_AUDIENCE` | no | Only when they differ from `SaaS.Api` and `SaaS.Client`. |
| `GROQ_MODEL` | no | Default: `openai/gpt-oss-120b`. The model must support tools. |
| `PUBLIC_URL` | not on Render | Address of this server. Set it when you use your own domain. |

**Protect `JWT_SECRET`.** Whoever has it can make a token for any user of any agency. Keep it only in the settings of
the two servers, and limit who can open the Render account. If it leaks, change it in both places; everybody then has
to sign in again.

A free Groq key allows about 8,000 tokens a minute and 100 requests a day for everybody together. One question takes
two or more requests. Turn on **Zero Data Retention** in the Data Controls of Groq.

## See the log

1. Run `sql/monitoring_db.sql` once in the monitoring database (never in an agency database).
2. Set `ISLOGENABLED` to `1`, and fill in `MONITORING_DB` and `LOGS_PASSWORD`.
3. Open `https://<your-service>.onrender.com/`. Give any user name, and `LOGS_PASSWORD` as the password.

The top of the page shows if this server, the API, Groq and the monitoring database work. Below it, every request has
one line, with a line for each step under it (`Tool`, `API`, `Groq`): time, full address, agency, user, where it came
from, status, duration, input and output. A failure also has the error and the file and line of the code, for example
`wp360_mcp/api.py:42 in get`. You can filter by agency, user and failures.

- With `ISLOGENABLED=0` nothing is saved in the monitoring database. Everything else keeps working, and the page shows
  only the last lines in the memory of this server. They are gone after a restart.
- When the monitoring database is away, answers go on as usual. Lines wait for about ten minutes and are then dropped.
- Lines older than 30 days are removed. Inputs and outputs are cut after 8,000 characters.
- Health checks and views of the log page are only logged when they fail.
- **Inputs and outputs contain health data.** Give the password only to people who may see the data of every agency.

## Before you use it with real clients

The answers contain health data, and they go through Render and Groq. For US agencies that normally means a HIPAA
agreement (BAA) with both. Until that is settled, set `CHAT_AGENCY_IDS` to a test agency.

## Calls

Both need the header `Authorization: Bearer <WorkProvider360 access token>`. Tokens of clients are refused.

- `POST /api/ask` with `{"messages": [{"role": "user", "content": "..."}], "today": "2026-12-30"}` gives
  `{"answer": "..."}`, or `{"error": "..."}` with 400, 401, 403 or 424 (Groq refused).
- `/mcp`: the same tools for other programs that support MCP.

| Subject | Tools |
| --- | --- |
| People | `who_am_i`, `list_offices`, `find_staff`, `get_staff_member`, `search_clients`, `get_client`, `list_service_types` |
| Visits | `list_visits`, `get_visit`, `list_open_shifts`, `list_missed_clocks`, `hours_report`, `list_meetings` |
| Authorizations | `search_payers`, `list_authorizations`, `authorization_summary`, `get_authorization` |
| Billing | `list_invoices`, `aging_report`, `payments_report` |

Groq gets the question and the results, never the token. The output that Render
shows has no questions and no data; those are only in the request log.

## Develop

```
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a fake API and never contact WorkProvider360. GitHub runs them on every push and also builds the image.
