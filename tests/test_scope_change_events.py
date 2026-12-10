"""[REGRESSION_GUARD] Account/scope mutations must publish SCOPE_CHANGED.

Bug class (2026-06-24 stale-UI campaign): the account-backed scopes
(email/gcal/bitcoin/github/telegram/discord) build their chat-sidebar scope
dropdown options from each plugin's account list. Their CRUD routes never
published SCOPE_CHANGED, so a newly added/removed account didn't show in the
sidebar dropdown until a full page reload. Fix: publish SCOPE_CHANGED on every
account mutation; chat.js already listens (`scope_changed` -> loadSidebar()).

These guard the core-route publishes directly (they're mounted on the app).
The three signed-plugin routes (telegram/discord/gcal-OAuth) aren't loaded in
the TestClient app, so they get a static guard at the bottom.
"""
import pathlib

import pytest


def _scope_events(capture):
    return [d for ev, d in capture.events if ev == "scope_changed"]


# ── email ────────────────────────────────────────────────────────────
def test_set_email_account_publishes_scope_changed(client, event_bus_capture, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "get_email_account", lambda scope: {}, raising=False)
    monkeypatch.setattr(credentials, "set_email_account", lambda *a, **k: True, raising=False)

    r = c.put("/api/email/accounts/work", headers={"X-CSRF-Token": csrf},
              json={"address": "a@b.com", "app_password": "x"})
    assert r.status_code == 200, r.text
    assert _scope_events(event_bus_capture), \
        f"no scope_changed; saw {[ev for ev, _ in event_bus_capture.events]}"


def test_delete_email_account_publishes_scope_changed(client, event_bus_capture, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_email_account", lambda scope: True, raising=False)

    r = c.delete("/api/email/accounts/work", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    assert _scope_events(event_bus_capture)


# ── github ───────────────────────────────────────────────────────────
def test_set_github_account_publishes_scope_changed(client, event_bus_capture, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "get_github_account", lambda scope: {}, raising=False)
    monkeypatch.setattr(credentials, "set_github_account", lambda *a, **k: True, raising=False)

    r = c.put("/api/github/accounts/work", headers={"X-CSRF-Token": csrf},
              json={"username": "octocat", "pat": "ghp_x"})
    assert r.status_code == 200, r.text
    assert _scope_events(event_bus_capture)


def test_delete_github_account_publishes_scope_changed(client, event_bus_capture, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_github_account", lambda scope: True, raising=False)

    r = c.delete("/api/github/accounts/work", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    assert _scope_events(event_bus_capture)


# ── bitcoin / gcal (delete paths — set paths need WIF/decrypt machinery) ──
def test_delete_bitcoin_wallet_publishes_scope_changed(client, event_bus_capture, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_bitcoin_wallet", lambda scope: True, raising=False)

    r = c.delete("/api/bitcoin/wallets/work", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    assert _scope_events(event_bus_capture)


def test_delete_gcal_account_publishes_scope_changed(client, event_bus_capture, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_gcal_account", lambda scope: True, raising=False)

    r = c.delete("/api/gcal/accounts/work", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    assert _scope_events(event_bus_capture)


# ── static guard for the signed-plugin routes (not loaded in TestClient) ──
@pytest.mark.parametrize("rel_path", [
    "core/plugins/calendar/routes/oauth.py",
    "core/plugins/telegram/routes/auth.py",
    "core/plugins/discord/api/accounts.py",
])
def test_signed_plugin_account_routes_publish_scope_changed(rel_path):
    """These plugin routes add/remove account-backed scopes but aren't mounted
    on the core TestClient app, so guard the publish statically — catches a
    regression where someone removes the SCOPE_CHANGED publish."""
    root = pathlib.Path(__file__).resolve().parent.parent
    # All three ship with Sapphire: a missing file is a moved band or a renamed
    # route, never "not installed" — a skip here hid exactly that for a day.
    assert (root / rel_path).exists(), f"{rel_path} is a shipped plugin route and is missing"
    text = (root / rel_path).read_text(encoding="utf-8")
    assert "Events.SCOPE_CHANGED" in text, \
        f"{rel_path} no longer publishes SCOPE_CHANGED — sidebar scope dropdowns will go stale"


# ── a deleted account's users let go of its name (2026-12-10) ─────────
def _sweeps(monkeypatch):
    seen = []
    monkeypatch.setattr("core.chat.scope_cleanup.sweep_orphaned_scope_ref",
                        lambda key, name, reset_to='none': seen.append((key, name)) or [])
    return seen


def test_deleting_an_email_account_releases_the_chats_that_named_it(client, monkeypatch):
    """Left pointing at the name, a chat that had the old "work" mailbox was
    handed the NEXT account saved under that name."""
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_email_account", lambda scope: scope == "work", raising=False)
    seen = _sweeps(monkeypatch)
    assert c.delete("/api/email/accounts/work", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert seen == [("email_scope", "work")]
    assert c.delete("/api/email/accounts/nope", headers={"X-CSRF-Token": csrf}).status_code == 404
    assert seen == [("email_scope", "work")]                    # nothing was deleted: nobody is released


def test_deleting_a_wallet_through_cores_route_releases_its_users_too(client, monkeypatch):
    """The plugin's own delete always did; core's route to the same store did
    not: a chat left on the name would spend from the next wallet given it."""
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_bitcoin_wallet", lambda scope: True, raising=False)
    seen = _sweeps(monkeypatch)
    assert c.delete("/api/bitcoin/wallets/savings", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert seen == [("bitcoin_scope", "savings")]


def test_a_sweep_that_fails_does_not_undo_the_delete(client, monkeypatch):
    c, csrf = client
    from core.credentials_manager import credentials
    monkeypatch.setattr(credentials, "delete_email_account", lambda scope: True, raising=False)
    monkeypatch.setattr("core.chat.scope_cleanup.sweep_orphaned_scope_ref", lambda *a, **k: 1 / 0)
    assert c.delete("/api/email/accounts/work", headers={"X-CSRF-Token": csrf}).status_code == 200
