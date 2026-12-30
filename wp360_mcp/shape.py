"""Makes API answers small and clear for an assistant."""

from collections.abc import Iterable
from typing import Any

MAX_TEXT = 2000

# Pictures, map positions, door codes and internal fields: large, private, or not needed to answer a question.
_HIDDEN = {
    "avatarurl", "profileimage", "colortag", "salary", "accessinstructions", "latitude", "longitude",
    "clockinlatitude", "clockinlongitude", "clockoutlatitude", "clockoutlongitude",
    "createdbyuserid", "approvedbyuserid", "updatedon", "seriesslotid", "sortorder",
    "timezoneid", "rowversion",
}  # fmt: skip


def clean(value: Any) -> Any:
    """Drops empty and hidden fields, embedded files and very long texts."""
    if isinstance(value, dict):
        fields = ((k, clean(v)) for k, v in value.items() if k.lower() not in _HIDDEN)
        return {k: v for k, v in fields if v is not None and v != "" and v != [] and v != {}}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, str):
        if value.startswith("data:"):
            return None
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "… (shortened)"
    return value


def local_times(row: dict[str, Any]) -> dict[str, Any]:
    """Visit times are the agency's own clock although the API calls them Utc; say so in the name."""
    names = {"startUtc": "startLocal", "endUtc": "endLocal"}
    return {names.get(k, k): v[:16].replace("T", " ") if k in names and v else v for k, v in row.items()}


def only(row: dict[str, Any], names: Iterable[str]) -> dict[str, Any]:
    return {n: row[n] for n in names if n in row}


def page_of(rows: list[Any], page: int, page_size: int) -> dict[str, Any]:
    """Pages a list that the API returns as a whole."""
    start = (page - 1) * page_size
    return paged(rows[start : start + page_size], len(rows), page, page_size)


def paged(rows: list[Any], total: int, page: int, page_size: int) -> dict[str, Any]:
    more = page * page_size < total
    return {"total": total, "page": page, **({"nextPage": page + 1} if more else {}), "items": clean(rows)}
