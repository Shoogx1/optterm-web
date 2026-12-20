import hashlib
import hmac
import io
import json
import re
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from optterm_server import __main__ as cli
from optterm_server import billing
from optterm_server.app import create_app
from optterm_server.config import Settings

PW = "correct-horse-42"


@pytest.fixture
def env(tmp_path, monkeypatch):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!DOCTYPE html><script>const ALLOW_PREVIEW = true;</script>")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("UI_DIR", str(ui))
    for k in ("STRIPE_SECRET_KEY", "STRIPE_PRICE_ID", "STRIPE_WEBHOOK_SECRET", "EMAIL_LIVE", "PUBLIC_URL", "SUPPORT_NOTIFY_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def make(env, **kw):
    s = Settings(**kw)
    return s, TestClient(create_app(s))


@pytest.fixture
def client(env):
    return make(env)[1]


def register(c, name="alice", email=None, pw=PW):
    return c.post("/api/register", json={"username": name, "email": email or f"{name}@example.com", "password": pw})


def owner(env, monkeypatch, c, name="dev", pw="owner-password-123"):
    monkeypatch.setattr(sys, "stdin", io.StringIO(pw + "\n"))
    cli.main(["create-owner", "--username", name, "--email", "owner@example.com", "--password-stdin"])
    assert c.post("/api/login", json={"username": name, "password": pw}).status_code == 200


def outbox(env):
    return sorted((env / "data" / "outbox").glob("*.eml"))


def reset_token(eml):
    import email
    from email import policy
    body = email.message_from_bytes(eml.read_bytes(), policy=policy.default).get_content()
    return re.search(r"\?reset=([\w-]+)", body).group(1)


# ───── page & headers ─────
def test_index_turns_preview_off_and_sets_headers(client):
    r = client.get("/")
    assert r.status_code == 200 and "const ALLOW_PREVIEW = false;" in r.text and "= true;" not in r.text
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert client.get("/healthz").json() == {"ok": True}


# ───── accounts ─────
def test_register_signs_in_as_free_first_login(client):
    r = register(client)
    assert r.status_code == 201
    u = r.json()["user"]
    assert u["name"] == "alice" and u["plan"] == "free" and u["role"] == "user" and u["first_login"] is True
    assert "optterm_session" in r.cookies and "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()
    assert client.get("/api/session").json()["user"]["name"] == "alice"
    assert client.post("/api/account/onboarded", json={}).status_code == 200
    assert client.get("/api/session").json()["user"]["first_login"] is False


def test_register_validation_and_conflicts(client):
    assert register(client, "x").status_code == 400
    assert register(client, "bob", email="nope").json()["field"] == "email"
    assert register(client, "bob", pw="short").status_code == 400
    assert register(client, "bob", pw="bob-is-my-password").json()["message"].startswith("Your password can't contain")
    assert register(client, "dev").status_code == 409  # reserved for the owner
    assert register(client, "bob").status_code == 201
    r = register(client, "BOB", email="other@example.com")
    assert r.status_code == 409 and r.json()["field"] == "username"
    r = register(client, "carol", email="Bob@Example.com")
    assert r.status_code == 409 and r.json()["field"] == "email"


def test_login_logout_remember(client):
    register(client)
    client.post("/api/logout")
    assert client.get("/api/session").status_code == 401
    assert client.post("/api/login", json={"username": "alice", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/login", json={"username": "nobody", "password": PW}).status_code == 401
    r = client.post("/api/login", json={"username": "ALICE@example.com", "password": PW, "remember": True})
    assert r.status_code == 200 and "max-age=2592000" in r.headers["set-cookie"].lower()
    assert client.get("/api/session").status_code == 200
    client.post("/api/logout")
    assert client.get("/api/session").status_code == 401


def test_login_rate_limited(client):
    register(client)
    codes = [client.post("/api/login", json={"username": "alice", "password": "wrong-password"}).status_code for _ in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429


def test_session_expires(env):
    s, c = make(env)
    register(c)
    import sqlite3
    con = sqlite3.connect(s.db_path)
    con.execute("UPDATE sessions SET expires = ?", (time.time() - 1,))
    con.commit()
    assert c.get("/api/session").status_code == 401


# ───── password reset ─────
def test_forgot_and_reset(env, client):
    register(client)
    client.post("/api/logout")
    assert client.post("/api/password/forgot", json={"email": "nobody@example.com"}).status_code == 200
    assert outbox(env) == []
    assert client.post("/api/password/forgot", json={"email": "alice@example.com"}).status_code == 200
    (eml,) = outbox(env)
    token = reset_token(eml)
    other = TestClient(client.app)
    other.post("/api/login", json={"username": "alice", "password": PW})
    assert client.post("/api/password/reset", json={"token": "made-up", "password": "brand-new-pass-1"}).status_code == 410
    assert client.post("/api/password/reset", json={"token": token, "password": "short"}).status_code == 400
    assert client.post("/api/password/reset", json={"token": token, "password": "brand-new-pass-1"}).status_code == 200
    assert other.get("/api/session").status_code == 401  # every session signed out
    assert client.post("/api/password/reset", json={"token": token, "password": "another-pass-12"}).status_code == 410  # single use
    assert client.post("/api/login", json={"username": "alice", "password": PW}).status_code == 401
    assert client.post("/api/login", json={"username": "alice", "password": "brand-new-pass-1"}).status_code == 200


def test_reset_link_expires(env, client):
    register(client)
    client.post("/api/password/forgot", json={"email": "alice@example.com"})
    token = reset_token(outbox(env)[0])
    import sqlite3
    con = sqlite3.connect(env / "data" / "optterm.db")
    con.execute("UPDATE resets SET expires = ?", (time.time() - 1,))
    con.commit()
    assert client.post("/api/password/reset", json={"token": token, "password": "brand-new-pass-1"}).status_code == 410


# ───── your account ─────
def test_change_email_and_password(client):
    register(client)
    register(TestClient(client.app), "bob")
    assert client.patch("/api/account", json={"email": "bad"}).status_code == 400
    assert client.patch("/api/account", json={"email": "BOB@example.com"}).status_code == 409
    assert client.patch("/api/account", json={"email": "alice2@example.com"}).status_code == 200
    assert client.get("/api/session").json()["user"]["email"] == "alice2@example.com"
    phone = TestClient(client.app)
    phone.post("/api/login", json={"username": "alice", "password": PW})
    assert client.post("/api/account/password", json={"current": "nope-nope-nope", "password": "new-password-77"}).status_code == 401
    assert client.post("/api/account/password", json={"current": PW, "password": "new-password-77"}).status_code == 200
    assert client.get("/api/session").status_code == 200   # this device stays signed in
    assert phone.get("/api/session").status_code == 401    # other devices signed out


def test_delete_account(client):
    register(client)
    assert client.request("DELETE", "/api/account", json={"confirm": "bob"}).status_code == 400
    assert client.request("DELETE", "/api/account", json={"confirm": "alice"}).status_code == 200
    assert client.get("/api/session").status_code == 401
    assert client.post("/api/login", json={"username": "alice", "password": PW}).status_code == 401


# ───── data ─────
def test_snapshot(env, client):
    assert client.get("/api/snapshot?symbol=ES").status_code == 401
    register(client)
    assert client.get("/api/snapshot?symbol=XX").status_code == 400
    assert client.get("/api/snapshot?symbol=ES").status_code == 404
    d = env / "data" / "snapshots"
    d.mkdir(parents=True)
    (d / "ES.json").write_text(json.dumps({"asof": "14:45 ET", "gex": {}}))
    r = client.get("/api/snapshot?symbol=es")
    assert r.status_code == 200 and r.json()["asof"] == "14:45 ET" and r.headers["cache-control"] == "no-store"


# ───── CSRF ─────
def test_cross_site_and_form_posts_refused(client):
    register(client)
    assert client.post("/api/support", data={"topic": "x"}).status_code == 415
    r = client.post("/api/support", json={"topic": "Feature request", "message": "a dark theme please"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/support", json={"topic": "Feature request", "message": "a dark theme please"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 200


# ───── support & owner ─────
def test_support_and_admin(env, client, monkeypatch):
    register(client)
    assert client.post("/api/support", json={"topic": "Nope", "message": "long enough message"}).status_code == 400
    assert client.post("/api/support", json={"topic": "Feature request", "message": "short"}).status_code == 400
    assert client.post("/api/support", json={"topic": "Feature request", "message": "x" * 20, "diagnostics": {"a": "b" * 5000}}).status_code == 400
    r = client.post("/api/support", json={"topic": "Data looks wrong", "message": "NQ put wall looks one strike off", "diagnostics": {"instrument": "NQ"}})
    assert r.status_code == 200 and r.json()["id"] == "S-1"
    for path in ("/api/admin/users", "/api/admin/support", "/api/admin/stats"):
        assert client.get(path).status_code == 403            # signed in, not the owner
        assert TestClient(client.app).get(path).status_code == 401  # not signed in
    assert client.patch("/api/admin/users/alice", json={"plan": "advanced"}).status_code == 403

    boss = TestClient(client.app)
    owner(env, monkeypatch, boss)
    me = boss.get("/api/session").json()["user"]
    assert me["role"] == "owner" and me["first_login"] is False
    users = {u["name"]: u for u in boss.get("/api/admin/users").json()["users"]}
    assert set(users) == {"alice", "dev"} and users["alice"]["plan"] == "free" and users["alice"]["last_seen"]
    (t,) = boss.get("/api/admin/support").json()["tickets"]
    assert t["id"] == "S-1" and t["user"] == "alice" and t["status"] == "open" and t["diagnostics"] == {"instrument": "NQ"}
    assert boss.patch("/api/admin/support/S-1", json={"status": "resolved"}).status_code == 200
    assert boss.patch("/api/admin/support/S-99", json={"status": "resolved"}).status_code == 404
    assert boss.patch("/api/admin/users/alice", json={"plan": "advanced"}).status_code == 200
    assert boss.patch("/api/admin/users/dev", json={"plan": "free"}).status_code == 400
    assert boss.patch("/api/admin/users/ghost", json={"plan": "free"}).status_code == 404
    assert client.get("/api/session").json()["user"]["plan"] == "advanced"
    st = boss.get("/api/admin/stats").json()
    assert st["accounts"] == 2 and st["advanced"] == 1 and st["open_support"] == 0
    assert boss.request("DELETE", "/api/account", json={"confirm": "dev"}).status_code == 400  # owner can't delete itself


def test_create_owner_only_once(env, client, monkeypatch):
    owner(env, monkeypatch, client)
    monkeypatch.setattr(sys, "stdin", io.StringIO("another-password-1\n"))
    with pytest.raises(SystemExit):
        cli.main(["create-owner", "--username", "boss", "--email", "b@example.com", "--password-stdin"])


# ───── billing ─────
SECRET = "whsec_test"


def stripe_env(monkeypatch, calls):
    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, dict(httpx.QueryParams(req.content.decode()))))
        if req.url.path == "/v1/checkout/sessions":
            return httpx.Response(200, json={"url": "https://checkout.stripe.com/c/pay/cs_test_1"})
        if req.url.path == "/v1/billing_portal/sessions":
            return httpx.Response(200, json={"url": "https://billing.stripe.com/p/session/1"})
        if req.url.path.startswith("/v1/subscriptions/"):
            return httpx.Response(200, json={"status": "canceled"})
        return httpx.Response(404, json={"error": {"message": "nope"}})
    monkeypatch.setattr(billing, "client_factory", lambda: httpx.Client(transport=httpx.MockTransport(handler)))


def signed(c, event, secret=SECRET, ts=None):
    body = json.dumps(event).encode()
    ts = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return c.post("/api/billing/webhook", content=body, headers={"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"})


def test_billing_off_until_configured(client):
    register(client)
    assert client.post("/api/billing/checkout", json={"plan": "advanced"}).status_code == 503


def test_checkout_webhook_portal_and_cancel(env, monkeypatch):
    calls = []
    stripe_env(monkeypatch, calls)
    s, c = make(env, stripe_secret_key="sk_test_x", stripe_price_id="price_123", stripe_webhook_secret=SECRET, public_url="https://optterm.example")
    c = TestClient(c.app, base_url="https://optterm.example")
    r = register(c)
    assert "secure" in r.headers["set-cookie"].lower()
    uid = 1
    r = c.post("/api/billing/checkout", json={"plan": "advanced"})
    assert r.json()["url"].startswith("https://checkout.stripe.com/")
    _, path, form = calls[-1]
    assert path == "/v1/checkout/sessions" and form["client_reference_id"] == "1" and form["line_items[0][price]"] == "price_123"
    assert form["success_url"] == "https://optterm.example/?upgraded=1" and form["customer_email"] == "alice@example.com"
    assert c.post("/api/billing/portal", json={}).status_code == 409  # no customer yet

    done = {"id": "evt_1", "type": "checkout.session.completed",
            "data": {"object": {"mode": "subscription", "client_reference_id": str(uid), "customer": "cus_1", "subscription": "sub_1"}}}
    assert signed(c, done, secret="whsec_wrong").status_code == 400
    assert signed(c, done, ts=int(time.time()) - 3600).status_code == 400  # replayed old event
    assert signed(c, done).json() == {"ok": True}
    assert signed(c, done).json()["duplicate"] is True
    assert c.get("/api/session").json()["user"]["plan"] == "advanced"
    assert c.post("/api/billing/checkout", json={"plan": "advanced"}).status_code == 409
    assert c.post("/api/billing/portal", json={}).json()["url"].startswith("https://billing.stripe.com/")

    stale = {"id": "evt_2", "type": "customer.subscription.deleted", "data": {"object": {"id": "sub_OLD", "customer": "cus_1", "status": "canceled"}}}
    assert signed(c, stale).json()["stale"] is True
    assert c.get("/api/session").json()["user"]["plan"] == "advanced"
    lapsed = {"id": "evt_3", "type": "customer.subscription.updated", "data": {"object": {"id": "sub_1", "customer": "cus_1", "status": "unpaid"}}}
    signed(c, lapsed)
    assert c.get("/api/session").json()["user"]["plan"] == "free"
    back = {"id": "evt_4", "type": "customer.subscription.updated", "data": {"object": {"id": "sub_1", "customer": "cus_1", "status": "active"}}}
    signed(c, back)
    assert c.get("/api/session").json()["user"]["plan"] == "advanced"

    assert c.request("DELETE", "/api/account", json={"confirm": "alice"}).status_code == 200
    assert calls[-1][:2] == ("DELETE", "/v1/subscriptions/sub_1")  # subscription cancelled before the account went
