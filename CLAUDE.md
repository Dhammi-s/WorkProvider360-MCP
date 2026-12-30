# WorkProvider360 MCP server

Python MCP server (SDK `mcp` 2.x) that reads the WorkProvider360 API. See README.md for deployment and settings.

- `wp360_mcp/auth.py`: OAuth for assistants. Tokens are encrypted and self-contained; there is no storage.
- `wp360_mcp/login.py`: sign-in page. `api.py`: API client. `tools.py`: the tools. `shape.py`: trims answers.
- `wp360_mcp/app_api.py`: `/api/token` and `/api/ask` for the assistant in the app. `groq.py`: runs the tools for Groq. Keep tool texts and results short: a free
  Groq key allows about 8000 tokens a minute.

Rules:

- Tools only read (GET). Permissions are enforced by the API with the user's own token; never add a shared account.
- Never call `POST /auth/logout`: it signs the user out of the web and the Android app too.
- `StartUtc`/`EndUtc` of visits are the agency's local time despite the name; meetings and clock times are UTC.
- Never log arguments, answers, tokens or sign-in addresses.
- Tests use the fake API in `tests/conftest.py`. Never test against the production API.
