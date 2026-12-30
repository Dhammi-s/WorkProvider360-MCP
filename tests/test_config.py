import pytest

from wp360_mcp.config import ConfigError, load
from wp360_mcp.shape import MAX_TEXT, clean

GOOD = {
    "TOKEN_SECRET": "s" * 32,
    "WP360_API_URL": "https://api.example.com/api/",
    "RENDER_EXTERNAL_URL": "https://wp.onrender.com",
}


def test_address_of_render_is_used():
    settings = load(GOOD)
    assert settings.mcp_url == "https://wp.onrender.com/mcp"
    assert settings.api_url == "https://api.example.com/api"
    assert "claude.ai" in settings.redirect_hosts
    assert load({**GOOD, "PUBLIC_URL": "https://mcp.example.com/"}).host == "mcp.example.com"


@pytest.mark.parametrize(
    ("name", "value"),
    [("TOKEN_SECRET", "short"), ("WP360_API_URL", ""), ("WP360_API_URL", "http://api.example.com"), ("PUBLIC_URL", "x")],
)
def test_wrong_settings_are_named(name, value):
    with pytest.raises(ConfigError, match=name):
        load({**GOOD, name: value})


def test_clean():
    assert clean({"a": None, "b": "", "c": 0, "d": False, "Salary": 5, "e": ["data:image/png;base64,AA"]}) == {
        "c": 0, "d": False, "e": [None],
    }  # fmt: skip
    assert len(clean("x" * 5000)) < MAX_TEXT + 20


def test_app_settings():
    with pytest.raises(ConfigError, match="APP_KEY"):
        load({**GOOD, "APP_KEY": "short"})
    settings = load({**GOOD, "GROQ_API_KEY": " key ", "CHAT_AGENCY_IDS": "7, 12,"})
    assert (settings.groq_api_key, settings.chat_agencies) == ("key", {7, 12})
    assert load(GOOD).groq_api_key == ""
    with pytest.raises(ConfigError, match="CHAT_AGENCY_IDS"):
        load({**GOOD, "CHAT_AGENCY_IDS": "seven"})
