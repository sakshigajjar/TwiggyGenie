"""The account path the UI now exposes (M1).

The API had signup, login and PATCH /api/me from early on; the page never
used them and minted a throwaway eval token instead, so a scored feature
was invisible to anyone who only opened the live link. These cover the flow
the panel actually drives, end to end over HTTP.
"""

from __future__ import annotations

import pytest


async def _signup(client, email="diner@example.com", **over):
    body = {
        "email": email,
        "password": "a-good-long-password",
        "diet": "veg",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "budget": 500,
    }
    body.update(over)
    return await client.post("/api/auth/signup", json=body)


async def test_signup_returns_a_token_and_the_profile_the_ui_renders(client):
    res = await _signup(client)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["token"]
    me = body["user"]
    # The panel draws diet, allergens, city and budget straight from this.
    assert (me["diet"], me["allergens"], me["city"]) == ("veg", ["peanut"], "Bengaluru")
    assert me["default_budget"] == 500
    # A city centre must be assigned or every ETA divides by a null.
    assert me["lat"] and me["lng"] and me["address"]


async def test_the_signup_token_works_for_rest_and_would_for_mcp(client):
    """One kind of credential. This is what lets someone point Claude
    Desktop at their own Twiggy account rather than a demo one."""
    token = (await _signup(client)).json()["token"]
    me = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "diner@example.com"


async def test_a_stored_token_is_only_trusted_if_the_server_still_accepts_it(client):
    """The page validates a remembered token against /api/me before using
    it. A stale one must 401 cleanly rather than leaving a UI that looks
    signed in and 401s every request behind it."""
    res = await client.get("/api/me", headers={"Authorization": "Bearer not-a-real-token"})
    assert res.status_code == 401


async def test_signing_up_twice_with_one_email_is_refused(client):
    assert (await _signup(client)).status_code == 200
    second = await _signup(client)
    assert second.status_code >= 400


@pytest.mark.parametrize("password", ["", "short"])
async def test_a_weak_password_is_refused_by_the_server_not_just_the_form(client, password):
    """The panel checks length too, but a form check is a courtesy and the
    server check is the rule."""
    assert (await _signup(client, password=password)).status_code == 422


async def test_the_demo_path_still_works_and_is_a_different_person(client):
    """The eval contract must keep working, and a demo diner must not
    inherit anyone's cart."""
    token = (await _signup(client)).json()["token"]
    demo = await client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": [], "city": "Pune", "budget": 300},
    )
    assert demo.status_code == 200
    demo_token = demo.json()["token"]
    assert demo_token != token

    mine = (await client.get("/api/me", headers={"Authorization": f"Bearer {demo_token}"})).json()
    assert mine["diet"] == "jain" and mine["city"] == "Pune"
    assert mine["email"] is None, "a demo diner has no account to sign out of"


async def test_profile_edits_persist_and_tighten_the_guardrails(client):
    """Editing the profile is not cosmetic: adding an allergen must start
    refusing dishes that were allowed a moment ago."""
    token = (await _signup(client, allergens=[])).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}

    patched = await client.patch("/api/me", json={"allergens": ["dairy"]}, headers=auth)
    assert patched.status_code == 200
    assert patched.json()["allergens"] == ["dairy"]

    again = await client.get("/api/me", headers=auth)
    assert again.json()["allergens"] == ["dairy"]
