"""An explicitly selected profile must never silently use another account."""

import json
import sqlite3
from pathlib import Path

import pytest

from scrolls import browser_cookies as cookies
from scrolls.cli import main

SPEC = cookies.CookieSpec(service="Example", hosts=(".example.com",),
                          required=("session",), login_url="https://example.com/login")


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    chrome = cookies.ChromiumBrowser("chrome", str(tmp_path / "chrome"), "Test", "Test")
    for name in ("Default", "Chosen"):
        db = chrome.profile_root / name / "Network" / "Cookies"
        db.parent.mkdir(parents=True)
        db.touch()
    monkeypatch.setattr(cookies, "CHROMIUM_BROWSERS", {"chrome": chrome})
    monkeypatch.setattr(cookies, "keychain_password", lambda *_: "fixture-password")
    monkeypatch.setattr(cookies, "cookies_from_env", lambda _: None)
    monkeypatch.setattr(
        cookies, "read_chromium_cookies",
        lambda path, **kw: cookies.BrowserCookies({"session": path.parent.parent.name}, "chrome"),
    )
    firefox = tmp_path / "firefox"
    for name in ("default-release", "Chosen"):
        db = firefox / name / "cookies.sqlite"
        db.parent.mkdir(parents=True)
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT)")
            conn.execute("INSERT INTO moz_cookies VALUES (?, ?, ?)",
                         (".example.com", "session", name))
    monkeypatch.setattr(cookies, "_FIREFOX_PROFILE_ROOT", firefox)


@pytest.mark.parametrize("browser", ["auto", "chrome", "firefox"])
def test_requested_profile_is_the_only_account_used(profiles, browser):
    result = cookies.load_cookies(SPEC, browser, profile="Chosen")
    assert result.values == {"session": "Chosen"}


@pytest.mark.parametrize("browser", ["auto", "chrome", "firefox"])
def test_missing_profile_never_falls_back_to_another_account(profiles, browser):
    with pytest.raises(cookies.BrowserCookieError, match="Missing"):
        cookies.load_cookies(SPEC, browser, profile="Missing")


def test_profile_pin_does_not_get_overridden_by_environment(profiles, monkeypatch):
    monkeypatch.setattr(cookies, "cookies_from_env",
                        lambda _: cookies.BrowserCookies({"session": "environment"}, "env"))
    assert cookies.load_cookies(SPEC, profile="Chosen").values == {"session": "Chosen"}


def test_explicit_env_and_profile_are_incompatible(profiles, monkeypatch):
    monkeypatch.setattr(cookies, "cookies_from_env",
                        lambda _: cookies.BrowserCookies({"session": "environment"}, "env"))
    with pytest.raises(cookies.BrowserCookieError, match="profile"):
        cookies.load_cookies(SPEC, "env", profile="Chosen")


@pytest.fixture
def locked_chrome(profiles):
    """Chrome's profile root exists but this user may not list it."""
    root = cookies.CHROMIUM_BROWSERS["chrome"].profile_root
    root.chmod(0)
    yield root
    root.chmod(0o755)


def test_unreadable_profile_root_is_a_typed_session_failure(locked_chrome):
    with pytest.raises(cookies.BrowserCookieError, match="cannot read profiles"):
        cookies.chromium_cookie_dbs(locked_chrome)
    with pytest.raises(cookies.BrowserCookieError, match="cannot read profiles"):
        cookies.load_cookies(SPEC, "chrome")


def test_auto_falls_back_past_an_unreadable_profile_root(locked_chrome):
    assert cookies.load_cookies(SPEC, "auto").values == {"session": "default-release"}


@pytest.fixture
def denied_database(profiles, monkeypatch):
    original = Path.stat

    def deny_chosen(path, *args, **kwargs):
        if "Chosen" in path.parts and path.name in {"Cookies", "cookies.sqlite"}:
            raise PermissionError("denied by fixture")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny_chosen)


@pytest.mark.parametrize("source,collection", [("x", "bookmarks"), ("wikipedia", "reading-lists")])
@pytest.mark.parametrize("browser", ["chrome", "firefox", "auto"])
def test_unreadable_pinned_database_is_a_session_error(
    denied_database, source, collection, browser, capsys
):
    """A failure probing a pin must survive the CLI, without trying another account."""
    assert main([
        "sync", source, "--collection", collection, "--browser", browser, "--profile", "Chosen"
    ]) == 1
    output = capsys.readouterr()
    assert not output.out
    error = json.loads(output.err)["error"]
    assert "denied by fixture" in error and "Chosen" in error


@pytest.mark.parametrize("browser,expected", [("chrome", "Default"), ("firefox", "default-release")])
def test_unpinned_search_can_skip_an_unreadable_database(denied_database, browser, expected):
    assert cookies.load_cookies(SPEC, browser).values == {"session": expected}


def test_unreadable_firefox_root_is_distinct_from_an_absent_browser(tmp_path, monkeypatch):
    root = tmp_path / "firefox"
    root.mkdir()
    monkeypatch.setattr(cookies, "_FIREFOX_PROFILE_ROOT", root)
    original = Path.iterdir

    def deny_root(path):
        if path == root:
            raise PermissionError("denied by fixture")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", deny_root)
    with pytest.raises(cookies.BrowserCookieError, match="cannot read profiles"):
        cookies.load_cookies(SPEC, "firefox")


@pytest.fixture
def denied_directory(profiles, monkeypatch):
    """Metadata for one profile and everything under it is inaccessible."""
    original = Path.stat

    def deny_profile(path, *args, **kwargs):
        if "Chosen" in path.parts:
            raise PermissionError("blocked profile directory")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny_profile)


@pytest.mark.parametrize("browser,expected", [("chrome", "Default"), ("firefox", "default-release")])
def test_denied_directory_does_not_hide_readable_profiles(denied_directory, browser, expected):
    assert cookies.load_cookies(SPEC, browser).values == {"session": expected}


def test_firefox_denied_directory_reports_the_requested_pin(denied_directory):
    with pytest.raises(cookies.BrowserCookieError, match="Chosen.*blocked profile directory"):
        cookies.load_cookies(SPEC, "firefox", profile="Chosen")
