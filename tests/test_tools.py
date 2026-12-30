import logging

import pytest
from conftest import token as make_token

pytestmark = pytest.mark.anyio

VISIT = {
    "scheduleId": 1, "title": "Morning", "status": "Scheduled", "clientName": "Mary", "rejectionReason": None,
    "startUtc": "2026-12-30T09:00:00", "endUtc": "2026-12-30T11:00:00", "colorTag": "#fff",
}  # fmt: skip


def user(user_id, name, role="User", **more):
    return {"userId": user_id, "fullName": name, "roleName": role, "email": f"{user_id}@x.com", "phone": None,
            "isActive": True, "officeId": "AB", "salary": 10, "avatarUrl": "data:image/png;base64,AAAA", **more}  # fmt: skip


@pytest.fixture
def token():
    return make_token()


async def call(web, token, method, params=None):
    return await web.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        },
    )


async def tool(web, token, name, **arguments):
    result = (await call(web, token, "tools/call", {"name": name, "arguments": arguments})).json()["result"]
    if result.get("isError"):
        return result["content"][0]["text"]
    return result["structuredContent"]


async def test_every_tool_is_read_only_and_described(web, token):
    tools = (await call(web, token, "tools/list")).json()["result"]["tools"]
    assert all(t["annotations"]["readOnlyHint"] is True for t in tools)
    assert all(t["description"] and t["title"] for t in tools)


async def test_calls_run_as_the_signed_in_user_and_only_read(web, token, api):
    api.answers = {"/users/me": user(42, "Ann"), "/agency/me": {"agencyId": 7, "agencyName": "Sunrise", "location": ""}}
    answer = await tool(web, token, "who_am_i")
    assert answer["agency"] == {"agencyId": 7, "agencyName": "Sunrise"}
    assert "salary" not in answer["user"] and "avatarUrl" not in answer["user"]
    assert {r.headers["authorization"] for r in api.requests} == {f"Bearer {token}"}
    assert {r.method for r in api.requests} == {"GET"}


async def test_find_staff(web, token, api):
    api.answers["/users"] = [
        user(1, "Zoe Hall"), user(2, "Adam Hall", officeId="cd"), user(3, "Hal Boss", "Manager"),
        user(4, "Old Hall", isActive=False), user(5, "Client Hall", "Client"),
    ]  # fmt: skip
    found = await tool(web, token, "find_staff", search="HALL", page_size=1)
    assert (found["total"], found["nextPage"], found["items"][0]["fullName"]) == (2, 2, "Adam Hall")
    assert (await tool(web, token, "find_staff", role="Manager"))["total"] == 1
    assert (await tool(web, token, "find_staff", office_id="CD"))["items"][0]["userId"] == 2


async def test_visits_period_filter_and_local_time(web, token, api):
    api.answers["/scheduling"] = [{**VISIT, "scheduleId": 2, "status": "Completed", "startUtc": "2026-12-31T08:00:00Z"}, VISIT]
    found = await tool(web, token, "list_visits", from_date="2026-12-30", to_date="2026-12-31", client_id=9)
    assert dict(api.requests[-1].url.params) == {
        "from": "2026-12-30T00:00:00", "to": "2027-01-01T00:00:00", "clientId": "9",
    }  # fmt: skip
    assert found["items"][0] == {
        "scheduleId": 1, "title": "Morning", "status": "Scheduled", "clientName": "Mary",
        "startLocal": "2026-12-30 09:00", "endLocal": "2026-12-30 11:00",
    }  # fmt: skip
    done = await tool(web, token, "list_visits", from_date="2026-12-30", to_date="2026-12-31", status="completed")
    assert [v["scheduleId"] for v in done["items"]] == [2]


async def test_periods_are_checked(web, token):
    assert "before from_date" in await tool(web, token, "list_visits", from_date="2026-12-30", to_date="2026-12-29")
    assert "at most 92 days" in await tool(web, token, "hours_report", from_date="2026-01-01", to_date="2026-12-31")


async def test_client_list_is_short_and_details_are_full(web, token, api):
    person = {"clientId": 3, "fullName": "Mary", "status": "Active", "allergies": "Nuts", "accessInstructions": "Key 1234"}
    api.answers = {"/clients": {"items": [person], "total": 30, "page": 1, "pageSize": 25}, "/clients/3": person}
    found = await tool(web, token, "search_clients", search="ma")
    assert found == {"total": 30, "page": 1, "nextPage": 2, "items": [{"clientId": 3, "fullName": "Mary", "status": "Active"}]}
    details = await tool(web, token, "get_client", client_id=3)
    assert details["allergies"] == "Nuts" and "accessInstructions" not in details


async def test_invoice_filters(web, token, api):
    api.answers["/billing/invoices"] = {"items": [], "total": 0, "page": 1, "pageSize": 25, "totalBalance": 12.5}
    found = await tool(web, token, "list_invoices", from_date="2026-12-01", only_open=True, status="Issued")
    assert found["totalBalance"] == 12.5
    sent = dict(api.requests[-1].url.params)
    assert (sent["fromDate"], sent["onlyOpen"], sent["status"]) == ("2026-12-01", "true", "Issued")


async def test_refusals_are_shown_without_details(web, token, api):
    api.answers = {"/clients/3": (403, "x"), "/clients/4": (404, "Client not found."), "/clients/5": (500, "SQL secret")}
    assert "role does not allow" in await tool(web, token, "get_client", client_id=3)
    assert "Client not found." in await tool(web, token, "get_client", client_id=4)
    assert "secret" not in await tool(web, token, "get_client", client_id=5)
    api.down = True
    assert "cannot be reached" in await tool(web, token, "list_offices")


async def test_the_output_of_the_server_has_no_data(web, token, api, caplog):
    api.answers["/users"] = [user(1, "Zoe Hall")]
    with caplog.at_level(logging.INFO, logger="wp360_mcp"):
        await tool(web, token, "find_staff", search="zoe")
    lines = [r.getMessage() for r in caplog.records if r.name == "wp360_mcp"]
    assert any("step=Tool target=find_staff agency=7 user=42" in line for line in lines)
    assert "zoe" not in " ".join(lines).lower()
