import pytest

from wp360_mcp.config import ConfigError, load
from wp360_mcp.shape import MAX_TEXT, clean

GOOD = {
    "JWT_SECRET": "s" * 64,
    "WP360_API_URL": "https://api.example.com/api/",
    "RENDER_EXTERNAL_URL": "https://wp.onrender.com",
}


def test_settings():
    settings = load(GOOD)
    assert settings.api_url == "https://api.example.com/api"
    assert (settings.host, settings.jwt_issuer, settings.jwt_audience) == ("wp.onrender.com", "SaaS.Api", "SaaS.Client")
    assert settings.agencies == frozenset() and settings.groq_api_key == ""
    changed = load({**GOOD, "PUBLIC_URL": "https://mcp.example.com/", "JWT_ISSUER": "X", "CHAT_AGENCY_IDS": "7, 12,"})
    assert (changed.host, changed.jwt_issuer, changed.agencies) == ("mcp.example.com", "X", {7, 12})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("JWT_SECRET", "s" * 63),
        ("WP360_API_URL", ""),
        ("WP360_API_URL", "http://api.example.com"),
        ("PUBLIC_URL", "x"),
        ("CHAT_AGENCY_IDS", "seven"),
    ],
)
def test_wrong_settings_are_named(name, value):
    with pytest.raises(ConfigError, match=name):
        load({**GOOD, name: value})


def test_clean():
    assert clean({"a": None, "b": "", "c": 0, "d": False, "Salary": 5, "e": ["data:image/png;base64,AA"]}) == {
        "c": 0, "d": False, "e": [None],
    }  # fmt: skip
    assert len(clean("x" * 5000)) < MAX_TEXT + 20
