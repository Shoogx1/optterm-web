"""The optterm web server: serves the page and the /api endpoints it calls.

Every check that matters happens here. The page hiding a button protects nothing;
these handlers decide who can read or change what."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from typing import Any

from fastapi import Body, Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.background import BackgroundTask

from . import billing, db, mail
from .config import Settings
from .security import (DUMMY_HASH, EMAIL_RE, RESERVED, USER_RE, RateLimiter, hash_password, new_token,
                       password_problem, token_hash, verify_password)

log = logging.getLogger("optterm_server")
COOKIE = "optterm_session"
TOPICS = {"Data looks wrong", "Account or sign-in", "Advanced access or billing", "Feature request", "Something else"}
SYMBOLS = {"ES", "NQ"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
       "base-uri 'none'; form-action 'self'; object-src 'none'")


class ApiError(Exception):
    def __init__(self, status: int, message: str | None = None, **extra: Any):
        self.status, self.body = status, {k: v for k, v in {"message": message, **extra}.items() if v is not None}


def public_user(u: sqlite3.Row) -> dict:
    return {"name": u["username"], "email": u["email"], "plan": u["plan"], "role": u["role"],
            "created": db.iso(u["created"]), "first_login": not u["onboarded"]}


def admin_user(u: sqlite3.Row) -> dict:
    return {**public_user(u), "last_seen": db.iso(u["last_seen"])}


def ticket_json(t: sqlite3.Row) -> dict:
    return {"id": f"S-{t['id']}", "user": t["username"], "email": t["email"], "topic": t["topic"], "message": t["message"],
            "diagnostics": json.loads(t["diagnostics"]) if t["diagnostics"] else None, "status": t["status"], "created": db.iso(t["created"])}


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings()
    db.init(s.db_path)
    with db.opened(s.db_path) as con:
        db.purge_expired(con)

    app = FastAPI(title="optterm server", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = s
    limits = {
        "login_ip": RateLimiter(20, 900), "login_user": RateLimiter(8, 900),
        "register_ip": RateLimiter(5, 3600),
        "forgot_ip": RateLimiter(5, 900), "forgot_email": RateLimiter(3, 3600),
        "reset_ip": RateLimiter(10, 900),
        "pw_user": RateLimiter(10, 900),
        "support_user": RateLimiter(10, 3600),
    }

    # ───── plumbing ─────
    def client_ip(req: Request) -> str:
        if s.trust_proxy and (xff := req.headers.get("x-forwarded-for")):
            return xff.split(",")[0].strip()
        return req.client.host if req.client else "?"

    def limit(name: str, key: str) -> None:
        if not limits[name].hit(key.lower()):
            raise ApiError(429, "Too many attempts. Wait a minute and try again.")

    def set_session(resp: Response, c: sqlite3.Connection, user_id: int, remember: bool) -> None:
        tok = new_token()
        life = s.remember_days * 86400 if remember else s.session_hours * 3600
        c.execute("INSERT INTO sessions (token_hash, user_id, created, expires) VALUES (?,?,?,?)",
                  (token_hash(tok), user_id, db.now(), db.now() + life))
        resp.set_cookie(COOKIE, tok, max_age=life if remember else None, httponly=True, secure=s.cookie_secure, samesite="lax", path="/")

    def clear_cookie(resp: Response) -> None:
        resp.delete_cookie(COOKIE, path="/", httponly=True, secure=s.cookie_secure, samesite="lax")

    def current(req: Request) -> tuple[sqlite3.Row, str]:
        tok = req.cookies.get(COOKIE)
        if not tok:
            raise ApiError(401)
        th = token_hash(tok)
        with db.opened(s.db_path) as c:
            u = c.execute("SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ? AND s.expires > ?",
                          (th, db.now())).fetchone()
            if not u:
                raise ApiError(401)
            if not u["last_seen"] or db.now() - u["last_seen"] > 300:
                c.execute("UPDATE users SET last_seen = ? WHERE id = ?", (db.now(), u["id"]))
        return u, th

    def owner(ctx: tuple[sqlite3.Row, str] = Depends(current)) -> sqlite3.Row:
        if ctx[0]["role"] != "owner":
            raise ApiError(403)
        return ctx[0]

    def fields(payload: Any, *names: str) -> list[Any]:
        if not isinstance(payload, dict):
            raise ApiError(400, "Send a JSON object.")
        return [payload.get(n) for n in names]

    def text(v: Any) -> str:
        return v.strip() if isinstance(v, str) else ""

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError) -> JSONResponse:
        return JSONResponse(e.body, status_code=e.status, headers={"Cache-Control": "no-store"})

    @app.exception_handler(RequestValidationError)
    async def _bad_json(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse({"message": "Send a JSON object."}, status_code=400)

    @app.middleware("http")
    async def guard(req: Request, call_next):
        path = req.url.path
        if path.startswith("/api/") and req.method in UNSAFE and path != "/api/billing/webhook":
            # Cross-site requests can't send JSON without a CORS preflight we never allow,
            # and browsers always send Origin on them. Together with SameSite cookies that blocks CSRF.
            if path != "/api/logout" and not req.headers.get("content-type", "").startswith("application/json"):
                return JSONResponse({"message": "Send JSON."}, status_code=415)
            origin = req.headers.get("origin")
            scheme = (req.headers.get("x-forwarded-proto") if s.trust_proxy else None) or req.url.scheme
            if origin and origin not in {s.public_origin, f"{scheme}://{req.headers.get('host', '')}"}:
                return JSONResponse({"message": "Cross-site request refused."}, status_code=403)
        resp = await call_next(req)
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        h.setdefault("Content-Security-Policy", CSP)
        if s.cookie_secure:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return resp

    # ───── the page ─────
    @app.get("/", include_in_schema=False)
    def index() -> Response:
        f = s.ui_dir / "index.html"
        if not f.is_file():
            return HTMLResponse(f"<p>optterm UI not found at {f}. Set UI_DIR.</p>", status_code=500)
        # With a server present, preview mode (demo account, sample data) must never switch on.
        html = f.read_text(encoding="utf-8").replace("const ALLOW_PREVIEW = true;", "const ALLOW_PREVIEW = false;", 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict:
        with db.opened(s.db_path) as c:
            c.execute("SELECT 1")
        return {"ok": True}

    # ───── sessions ─────
    @app.get("/api/session")
    def session(ctx=Depends(current)) -> dict:
        return {"user": public_user(ctx[0])}

    @app.post("/api/login")
    def login(req: Request, payload: Any = Body(None)) -> Response:
        username, password, remember = fields(payload, "username", "password", "remember")
        username, password = text(username), password if isinstance(password, str) else ""
        if not username or not password:
            raise ApiError(400, "Enter your username and password.")
        limit("login_ip", client_ip(req)); limit("login_user", username)
        with db.opened(s.db_path) as c:
            u = c.execute("SELECT * FROM users WHERE username = ? OR email = ?", (username, username)).fetchone()
            ok = verify_password(password[:1024], u["pw_hash"] if u else DUMMY_HASH)
            if not (u and ok):
                raise ApiError(401, "Incorrect username or password.")
            resp = JSONResponse({"user": public_user(u)})
            set_session(resp, c, u["id"], remember is True)
            c.execute("UPDATE users SET last_seen = ? WHERE id = ?", (db.now(), u["id"]))
        log.info("sign-in: %s", u["username"])
        return resp

    @app.post("/api/logout")
    def logout(req: Request) -> Response:
        if tok := req.cookies.get(COOKIE):
            with db.opened(s.db_path) as c:
                c.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(tok),))
        resp = JSONResponse({"ok": True})
        clear_cookie(resp)
        return resp

    @app.post("/api/register", status_code=201)
    def register(req: Request, payload: Any = Body(None)) -> Response:
        username, email, password = fields(payload, "username", "email", "password")
        username, email = text(username), text(email)
        if not USER_RE.fullmatch(username):
            raise ApiError(400, "Usernames are 3–32 letters, numbers, dots, dashes or underscores.", field="username")
        if username.lower() in RESERVED:
            raise ApiError(409, "That username is taken. Try another.", field="username")
        if not EMAIL_RE.fullmatch(email) or len(email) > 254:
            raise ApiError(400, "Enter a valid email address.", field="email")
        if problem := password_problem(password, username):
            raise ApiError(400, problem, field="password")
        limit("register_ip", client_ip(req))
        pw = hash_password(password)
        with db.opened(s.db_path) as c:
            try:
                cur = c.execute("INSERT INTO users (username, email, pw_hash, created) VALUES (?,?,?,?)", (username, email, pw, db.now()))
            except sqlite3.IntegrityError:
                taken = c.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
                raise ApiError(409, field="username" if taken else "email")
            u = c.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
            resp = JSONResponse({"user": public_user(u)}, status_code=201)
            set_session(resp, c, u["id"], False)  # signed straight in, so the one-time Advanced offer shows next
        log.info("new free account: %s", username)
        return resp

    # ───── password reset ─────
    @app.post("/api/password/forgot")
    def forgot(req: Request, payload: Any = Body(None)) -> Response:
        (email,) = fields(payload, "email")
        email = text(email)
        if not EMAIL_RE.fullmatch(email):
            raise ApiError(400, "Enter a valid email address.")
        limit("forgot_ip", client_ip(req)); limit("forgot_email", email)
        task = None
        with db.opened(s.db_path) as c:
            u = c.execute("SELECT id, username, email FROM users WHERE email = ?", (email,)).fetchone()
            if u:
                tok = new_token()
                c.execute("INSERT INTO resets (token_hash, user_id, expires) VALUES (?,?,?)",
                          (token_hash(tok), u["id"], db.now() + s.reset_minutes * 60))
                subject, body = mail.reset_email(s, u["username"], f"{s.public_url}/?reset={tok}")
                task = BackgroundTask(mail.send, s, u["email"], subject, body)
        # Same answer, same timing, whether or not the address has an account: the email goes out after the response.
        return JSONResponse({"ok": True}, background=task)

    @app.post("/api/password/reset")
    def reset(req: Request, payload: Any = Body(None)) -> dict:
        token, password = fields(payload, "token", "password")
        limit("reset_ip", client_ip(req))
        if not isinstance(token, str) or not token:
            raise ApiError(410, "This reset link has expired or was already used.")
        with db.opened(s.db_path) as c:
            r = c.execute("SELECT r.user_id, u.username FROM resets r JOIN users u ON u.id = r.user_id "
                          "WHERE r.token_hash = ? AND r.used = 0 AND r.expires > ?", (token_hash(token), db.now())).fetchone()
            if not r:
                raise ApiError(410, "This reset link has expired or was already used.")
            if problem := password_problem(password, r["username"]):
                raise ApiError(400, problem)
            pw = hash_password(password)
            with db.tx(c):
                c.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (pw, r["user_id"]))
                c.execute("UPDATE resets SET used = 1 WHERE user_id = ?", (r["user_id"],))
                c.execute("DELETE FROM sessions WHERE user_id = ?", (r["user_id"],))
        log.info("password reset: %s", r["username"])
        return {"ok": True}

    # ───── data ─────
    @app.get("/api/snapshot")
    def snapshot(symbol: str = "", ctx=Depends(current)) -> Response:
        sym = symbol.upper()
        if sym not in SYMBOLS:
            raise ApiError(400, "symbol must be ES or NQ")
        f = s.snapshot_dir / f"{sym}.json"
        if not f.is_file():
            raise ApiError(404, f"No snapshot for {sym} yet.")
        return FileResponse(f, media_type="application/json", headers={"Cache-Control": "no-store"})

    # ───── your account ─────
    @app.patch("/api/account")
    def change_email(payload: Any = Body(None), ctx=Depends(current)) -> dict:
        (email,) = fields(payload, "email")
        email = text(email)
        if not EMAIL_RE.fullmatch(email) or len(email) > 254:
            raise ApiError(400, "Enter a valid email address.")
        with db.opened(s.db_path) as c:
            try:
                c.execute("UPDATE users SET email = ? WHERE id = ?", (email, ctx[0]["id"]))
            except sqlite3.IntegrityError:
                raise ApiError(409, "Another account already uses that email.", field="email")
        return {"ok": True}

    @app.post("/api/account/password")
    def change_password(payload: Any = Body(None), ctx=Depends(current)) -> dict:
        u, th = ctx
        current_pw, new_pw = fields(payload, "current", "password")
        limit("pw_user", str(u["id"]))
        if not isinstance(current_pw, str) or not verify_password(current_pw[:1024], u["pw_hash"]):
            raise ApiError(401, "Your current password is incorrect.")
        if problem := password_problem(new_pw, u["username"]):
            raise ApiError(400, problem)
        pw = hash_password(new_pw)
        with db.opened(s.db_path) as c, db.tx(c):
            c.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (pw, u["id"]))
            c.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (u["id"], th))  # other devices signed out
        return {"ok": True}

    @app.post("/api/account/onboarded")
    def onboarded(ctx=Depends(current)) -> dict:
        with db.opened(s.db_path) as c:
            c.execute("UPDATE users SET onboarded = 1 WHERE id = ?", (ctx[0]["id"],))
        return {"ok": True}

    @app.delete("/api/account")
    def delete_account(payload: Any = Body(None), ctx=Depends(current)) -> Response:
        u = ctx[0]
        (confirm,) = fields(payload, "confirm")
        if confirm != u["username"]:
            raise ApiError(400, "Type your username exactly to confirm.")
        if u["role"] == "owner":
            raise ApiError(400, "The owner account can't be deleted from the page.")
        if u["stripe_subscription"] and u["plan"] == "advanced":
            if not s.billing_ready:
                raise ApiError(409, "This account has a subscription. Cancel it under Manage billing first.")
            try:
                billing.cancel_subscription(s, u["stripe_subscription"])
            except Exception as e:  # noqa: BLE001
                log.error("cancel before delete failed for %s: %s", u["username"], e)
                raise ApiError(502, "Couldn't cancel your subscription, so the account wasn't deleted. Try again.")
        with db.opened(s.db_path) as c:
            c.execute("DELETE FROM users WHERE id = ?", (u["id"],))
        log.info("account deleted: %s", u["username"])
        resp = JSONResponse({"ok": True})
        clear_cookie(resp)
        return resp

    # ───── billing ─────
    def billing_user(ctx) -> sqlite3.Row:
        if not s.billing_ready:
            raise ApiError(503, "Billing isn't set up on this server yet.")
        return ctx[0]

    @app.post("/api/billing/checkout")
    def checkout(ctx=Depends(current)) -> dict:
        u = billing_user(ctx)
        if u["plan"] == "advanced" or u["role"] == "owner":
            raise ApiError(409, "You already have Advanced.")
        try:
            return {"url": billing.checkout_url(s, u)}
        except Exception as e:  # noqa: BLE001
            log.error("checkout failed: %s", e)
            raise ApiError(502, "Checkout isn't available right now. Try again shortly.")

    @app.post("/api/billing/portal")
    def portal(ctx=Depends(current)) -> dict:
        u = billing_user(ctx)
        if not u["stripe_customer"]:
            raise ApiError(409, "There's no billing account for you yet.")
        try:
            return {"url": billing.portal_url(s, u["stripe_customer"])}
        except Exception as e:  # noqa: BLE001
            log.error("portal failed: %s", e)
            raise ApiError(502, "Billing isn't available right now. Try again shortly.")

    @app.post("/api/billing/webhook")
    async def webhook(req: Request) -> dict:
        if not s.billing_ready:
            raise ApiError(503)
        raw = await req.body()
        if not billing.verify_signature(raw, req.headers.get("stripe-signature", ""), s.stripe_webhook_secret):
            raise ApiError(400, "bad signature")
        try:
            event = json.loads(raw)
        except ValueError:
            raise ApiError(400, "bad json")
        return await run_in_threadpool(apply_event, event)

    def apply_event(event: dict) -> dict:
        change = billing.plan_change(event)
        with db.opened(s.db_path) as c, db.tx(c):
            if c.execute("INSERT OR IGNORE INTO stripe_events (id, received) VALUES (?,?)", (str(event.get("id")), db.now())).rowcount == 0:
                return {"ok": True, "duplicate": True}
            if not change:
                return {"ok": True, "ignored": True}
            plan, ids = change
            u = None
            if ids.get("user_id") and str(ids["user_id"]).isdigit():
                u = c.execute("SELECT * FROM users WHERE id = ?", (int(ids["user_id"]),)).fetchone()
            if not u and ids.get("customer"):
                u = c.execute("SELECT * FROM users WHERE stripe_customer = ?", (ids["customer"],)).fetchone()
            if not u:
                log.warning("stripe %s: no matching user", event.get("type"))
                return {"ok": True, "unmatched": True}
            if u["role"] == "owner":
                return {"ok": True, "ignored": True}
            if plan == "free" and u["stripe_subscription"] and ids.get("subscription") and u["stripe_subscription"] != ids["subscription"]:
                return {"ok": True, "stale": True}  # an old subscription ending doesn't touch a newer one
            c.execute("UPDATE users SET plan = ?, stripe_customer = COALESCE(?, stripe_customer), stripe_subscription = COALESCE(?, stripe_subscription) WHERE id = ?",
                      (plan, ids.get("customer"), ids.get("subscription"), u["id"]))
        log.info("stripe %s: %s is now %s", event.get("type"), u["username"], plan)
        return {"ok": True}

    # ───── support ─────
    @app.post("/api/support")
    def support(payload: Any = Body(None), ctx=Depends(current)) -> Response:
        u = ctx[0]
        topic, message, diag = fields(payload, "topic", "message", "diagnostics")
        topic, message = text(topic), text(message)
        if topic not in TOPICS:
            raise ApiError(400, "Pick a topic.")
        if not 10 <= len(message) <= 5000:
            raise ApiError(400, "Messages are 10 to 5,000 characters.")
        diag_json = None
        if diag is not None:
            if not isinstance(diag, dict) or len(diag_json := json.dumps(diag)) > 4000:
                raise ApiError(400, "Diagnostics are too large.")
        limit("support_user", str(u["id"]))
        with db.opened(s.db_path) as c:
            cur = c.execute("INSERT INTO tickets (user_id, username, email, topic, message, diagnostics, created) VALUES (?,?,?,?,?,?,?)",
                            (u["id"], u["username"], u["email"], topic, message, diag_json, db.now()))
        task = None
        if s.support_notify:
            task = BackgroundTask(mail.send, s, s.support_notify, f"[optterm support S-{cur.lastrowid}] {topic}",
                                  f"From {u['username']} <{u['email']}> ({u['plan']})\n\n{message}\n", u["email"])
        return JSONResponse({"ok": True, "id": f"S-{cur.lastrowid}"}, background=task)

    # ───── owner only ─────
    @app.get("/api/admin/users")
    def admin_users(o=Depends(owner)) -> dict:
        with db.opened(s.db_path) as c:
            return {"users": [admin_user(u) for u in c.execute("SELECT * FROM users ORDER BY created DESC")]}

    @app.patch("/api/admin/users/{name}")
    def admin_set_plan(name: str, payload: Any = Body(None), o=Depends(owner)) -> dict:
        (plan,) = fields(payload, "plan")
        if plan not in {"free", "advanced"}:
            raise ApiError(400, "plan must be free or advanced")
        with db.opened(s.db_path) as c:
            u = c.execute("SELECT * FROM users WHERE username = ?", (name,)).fetchone()
            if not u:
                raise ApiError(404, "No such user.")
            if u["role"] == "owner":
                raise ApiError(400, "The owner's plan doesn't change.")
            c.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, u["id"]))
        log.info("owner set %s to %s", name, plan)
        return {"ok": True}

    @app.get("/api/admin/support")
    def admin_tickets(o=Depends(owner)) -> dict:
        with db.opened(s.db_path) as c:
            return {"tickets": [ticket_json(t) for t in c.execute("SELECT * FROM tickets ORDER BY created DESC LIMIT 2000")]}

    @app.patch("/api/admin/support/{tid}")
    def admin_ticket_status(tid: str, payload: Any = Body(None), o=Depends(owner)) -> dict:
        (status,) = fields(payload, "status")
        if status not in {"open", "resolved"}:
            raise ApiError(400, "status must be open or resolved")
        m = re.fullmatch(r"S-(\d+)", tid)
        with db.opened(s.db_path) as c:
            if not m or c.execute("UPDATE tickets SET status = ? WHERE id = ?", (status, int(m.group(1)))).rowcount == 0:
                raise ApiError(404, "No such message.")
        return {"ok": True}

    @app.get("/api/admin/stats")
    def admin_stats(o=Depends(owner)) -> dict:
        with db.opened(s.db_path) as c:
            one = lambda q, *a: c.execute(q, a).fetchone()[0]
            return {"accounts": one("SELECT COUNT(*) FROM users"),
                    "free": one("SELECT COUNT(*) FROM users WHERE plan = 'free' AND role != 'owner'"),
                    "advanced": one("SELECT COUNT(*) FROM users WHERE plan = 'advanced' AND role != 'owner'"),
                    "new_7d": one("SELECT COUNT(*) FROM users WHERE created > ?", db.now() - 7 * 86400),
                    "open_support": one("SELECT COUNT(*) FROM tickets WHERE status = 'open'"),
                    "active_sessions": one("SELECT COUNT(*) FROM sessions WHERE expires > ?", db.now())}

    return app
