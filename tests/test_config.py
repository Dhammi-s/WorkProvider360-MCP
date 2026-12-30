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


def test_the_log_is_only_saved_with_1():
    assert not load(GOOD).log_enabled and not load({**GOOD, "ISLOGENABLED": "0"}).log_enabled
    assert load({**GOOD, "ISLOGENABLED": "1"}).log_enabled and load({**GOOD, "islogenabled": " 1 "}).log_enabled


def test_monitoring_database():
    assert load(GOOD).monitoring_db is None and load(GOOD).logs_password == ""
    text = "Data Source=1.2.3.4,1533;Initial Catalog=mon;Persist Security Info=True;User ID=u;Password='a;b=''c';Encrypt=False"
    settings = load({**GOOD, "MONITORING_DB": text})
    assert settings.monitoring_db == {
        "server": "1.2.3.4", "port": "1533", "database": "mon", "user": "u", "password": "a;b='c",
    }  # fmt: skip
    assert "a;b" not in repr(settings)
    plain = load({**GOOD, "MONITORING_DB": "Server=tcp:db.example.com;Database=mon;Uid=u;Pwd=p=x"}).monitoring_db
    assert plain == {"server": "db.example.com", "database": "mon", "user": "u", "password": "p=x"}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("JWT_SECRET", "s" * 63),
        ("WP360_API_URL", ""),
        ("WP360_API_URL", "http://api.example.com"),
        ("PUBLIC_URL", "x"),
        ("CHAT_AGENCY_IDS", "seven"),
        ("ISLOGENABLED", "yes"),
        ("LOGS_PASSWORD", "too-short"),
        ("MONITORING_DB", "Data Source=db;Initial Catalog=mon;User ID=u"),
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
