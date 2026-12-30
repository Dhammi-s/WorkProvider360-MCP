# WorkProvider360 MCP server

Python MCP server (SDK `mcp` 2.x) that reads the WorkProvider360 API for the assistant in the app (ADR-0015 in the API
repository). See README.md for deployment and settings.

- `wp360_mcp/auth.py`: checks the access token of the API (same rules as `Program.cs` there). No sign-in of its own.
- `app_api.py`: `POST /api/ask`. `groq.py`: runs the tools for Groq. `tools.py`: the tools. `api.py`: API client.
  `shape.py`: trims answers.

Rules:

- Agency, user and role come only from the checked token, never from the request.
- Tools only read (GET), with the user's own token, so the API enforces the permissions. Never add a shared account.
- Keep tool texts and results short: a free Groq key allows about 8000 tokens a minute.
- `StartUtc`/`EndUtc` of visits are the agency's local time despite the name; meetings and clock times are UTC.
- Never log arguments, answers or tokens, and never send a token to Groq.
- Tests use the fake API in `tests/conftest.py`. Never test against the production API.
