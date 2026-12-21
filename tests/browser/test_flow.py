"""Real-browser tests: the actual page against the actual server.

    pip install -r requirements-browser.txt && python -m playwright install chromium
    python -m pytest tests/browser

Set CHROMIUM_PATH to use a Chromium that's already installed."""
from __future__ import annotations

import copy
import email
import json
import os
import re
import socket
import threading
import time
import urllib.request
from email import policy
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
import uvicorn  # noqa: E402

from optterm_server import db  # noqa: E402
from optterm_server.app import create_app  # noqa: E402
from optterm_server.config import Settings  # noqa: E402
from optterm_server.security import hash_password  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OWNER_PW = "owner-browser-pass-1"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    s = Settings(data_dir=data, ui_dir=ROOT / "ui", public_url=f"http://127.0.0.1:{port}")
    app = create_app(s)
    with db.opened(s.db_path) as c:
        c.execute("INSERT INTO users (username, email, pw_hash, plan, role, onboarded, created) VALUES ('dev','owner@example.com',?,'advanced','owner',1,?)",
                  (hash_password(OWNER_PW), db.now()))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        try:
            urllib.request.urlopen(f"{s.public_url}/healthz")
            break
        except OSError:
            time.sleep(0.05)
    yield s
    server.should_exit = True


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
        yield b
        b.close()


@pytest.fixture
def page(browser, site):
    ctx = browser.new_context(viewport={"width": 1440, "height": 960})
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(site.public_url + "/")
    pg.wait_for_selector("#login:not([hidden])")
    yield pg
    assert pg.errors == []
    ctx.close()


def has_text(pg, sel: str, text: str) -> None:
    pw.expect(pg.locator(sel)).to_contain_text(text)


def shown(pg, sel: str) -> bool:
    return not pg.eval_on_selector(sel, "e => e.hidden")


def sign_up(pg, name: str, pw_: str = "Long-enough-pw-9") -> None:
    pg.click("[data-go=create]")
    pg.fill("#cUser", name); pg.fill("#cEmail", f"{name}@example.com"); pg.fill("#cPass", pw_); pg.fill("#cPass2", pw_)
    pg.click("#cForm .lbtn")
    pg.wait_for_selector("#app:not([hidden])")


def sign_in(pg, name: str, pw_: str) -> None:
    pg.fill("#lUser", name); pg.fill("#lPass", pw_); pg.click("#lForm .lbtn")
    pg.wait_for_selector("#app:not([hidden])")
    if shown(pg, "#ov"):
        pg.click("#welGo")


def test_preview_is_off_behind_the_server(page):
    assert not shown(page, "#lNote")
    page.fill("#lUser", "demo"); page.fill("#lPass", "demo"); page.click("#lForm .lbtn")
    has_text(page, "#lForm .lerr", "Incorrect")


def test_new_account_sees_offer_once_then_welcome(page):
    sign_up(page, "newtrader")
    page.wait_for_selector("#up:not([hidden])")
    assert page.text_content("#hPlan") == "FREE"
    assert "$59" in page.text_content("#up .pc.adv .price") and "70% off" in page.text_content("#up .pc.adv .sale")
    page.click("#up [data-upgrade]")
    has_text(page, "#up [data-msg]", "Billing isn't set up")
    page.click("#up [data-close-up]")
    page.wait_for_selector("#ov:not([hidden])")
    page.click("#welGo")
    page.reload(); page.wait_for_selector("#app:not([hidden])")
    assert not shown(page, "#up")


def test_account_menu_and_support(page):
    sign_up(page, "supporter"); page.click("#up [data-close-up]"); page.click("#welGo")
    page.click("#acctBtn")
    page.fill("#emNew", "supporter.new@example.com"); page.click("#emForm .b1")
    has_text(page, "#emForm [data-msg]", "Email saved.")
    page.click("[data-tab=support]")
    page.fill("#supMsg", "The NQ gamma flip looks stale since the open.")
    page.click("#supForm .b1")
    has_text(page, "#supForm [data-msg]", "Thanks")
    assert page.evaluate("fetch('./api/admin/users').then(r => r.status)") == 403
    assert not shown(page, "#devBtn")


def test_forgot_password_link(page, site):
    sign_up(page, "forgetful"); page.click("#up [data-close-up]"); page.click("#welGo")
    page.click("#outBtn")
    page.click("[data-go=forgot]"); page.fill("#fEmail", "forgetful@example.com"); page.click("#fForm .lbtn")
    page.wait_for_selector("[data-view=sent]:not([hidden])")
    for _ in range(50):
        mails = [m for m in sorted((site.data_dir / "outbox").glob("*.eml"))
                 if "forgetful" in email.message_from_bytes(m.read_bytes(), policy=policy.default).get_content()]
        if mails:
            break
        time.sleep(0.05)
    body = email.message_from_bytes(mails[-1].read_bytes(), policy=policy.default).get_content()
    link = re.search(r"http://127\.0\.0\.1:\d+/\?reset=[\w-]+", body).group(0)
    page.goto(link)
    page.wait_for_selector("[data-view=reset]:not([hidden])")
    page.fill("#rPass", "Brand-new-pass-77"); page.fill("#rPass2", "Brand-new-pass-77"); page.click("#rForm .lbtn")
    has_text(page, "#lOk", "Password updated")
    assert "reset=" not in page.url
    sign_in(page, "forgetful", "Brand-new-pass-77")


def test_owner_dev_panel_with_real_data(page, browser, site):
    # a customer writes in
    other = browser.new_context().new_page()
    other.goto(site.public_url + "/"); other.wait_for_selector("#login:not([hidden])")
    sign_up(other, "customer1"); other.click("#up [data-close-up]"); other.click("#welGo")
    other.evaluate("""fetch('./api/support', {method:'POST', headers:{'Content-Type':'application/json'},
                      body: JSON.stringify({topic:'Feature request', message:'Please add a 0DTE-only view.'})})""")
    sign_in(page, "dev", OWNER_PW)
    assert page.text_content("#hPlan") == "OWNER" and not shown(page, "#up")
    page.click("#devBtn")
    has_text(page, "#dTiles", "Accounts")
    assert not shown(page, "[data-dpanel=overview] [data-sample]")
    page.click("[data-dtab=support]")
    page.click("#dTickets [data-ticket]:has-text('0DTE')")
    assert "0DTE-only" in page.text_content("#dTicketOne .dmsg")
    page.click("[data-tstatus]")
    has_text(page, "#dTicketOne [data-msg]", "Marked resolved")
    page.click("[data-dtab=users]")
    page.click('#dUsers [data-user="customer1"]')
    page.select_option("#dUSetPlan", "advanced"); page.click("#dUPlanForm .b1")
    has_text(page, "#dUserOne [data-msg]", "now on Advanced")
    other.reload(); other.wait_for_selector("#app:not([hidden])")
    assert other.text_content("#hPlan") == "ADVANCED"


def board_text_ok(pg) -> list[str]:
    """Every widget in both views, futures and index prices: lines that show NaN, undefined or Infinity."""
    bad = []
    for mode in ("grp", "ind"):
        pg.click(f'#modeSeg [data-v="{mode}"]')
        while pg.locator("#lib .add").count():
            pg.locator("#lib .add").first.click()
        for px in ("fut", "idx"):
            pg.click(f'#pxSeg [data-v="{px}"]')
            bad += [ln for ln in pg.inner_text("#app").splitlines() if re.search(r"NaN|undefined|Infinity", ln)]
    return bad


def test_board_on_optterm_snapshots(page, site):
    """ES: a file written by optterm's exporter. NQ: the same file with everything optterm can leave out
    (no flip in range, no walls, no expiry left today, no skew, no flow yet, no previous close)."""
    full = json.loads((ROOT / "tests" / "fixtures" / "optterm_ES.json").read_text())
    sparse = copy.deepcopy(full)
    sparse.update(symbol="NQ", fut="NQH7", index="NDX", kind="premarket", prev=None)
    sparse["gex"].update(flip=None, call_wall=None, put_wall=None, max_gamma=None, net_prev=None)
    sparse["oi"] = {"call_wall": None, "call_oi": None, "put_wall": None, "put_oi": None}
    sparse["iv"].update(atm=None, atm_chg=None, em_day=None, walls=None, rr25=None, rr25_chg=None, put25=None,
                        call25=None, rr_series=[], term=sparse["iv"]["term"][:1])
    sparse["flow"] = {"t": [], "call": [], "put": [], "drift": []}
    for c in sparse["read"]["components"]:
        c.update(value=None, weight=0.0)
    sparse["read"].update(score=0.0, bias="Neutral", side="neutral", confidence="low", favored=None)
    site.snapshot_dir.mkdir(parents=True, exist_ok=True)
    (site.snapshot_dir / "ES.json").write_text(json.dumps(full))
    (site.snapshot_dir / "NQ.json").write_text(json.dumps(sparse))
    try:
        sign_in(page, "dev", OWNER_PW)                           # sign-ups are rate-limited per address
        has_text(page, "#hTk", "ESH7")                           # top line: contract, price, quote time
        has_text(page, "#hTk", "6,011.00")                       # optterm's futures price, not the page's demo
        has_text(page, "#hTk", "16:00")
        assert "ESH7 6,011.00" in page.title()
        assert page.text_content("#hAsof") == full["asof"]
        assert board_text_ok(page) == []
        page.click('#inst [data-sym="NQ"]')
        if shown(page, "#ov"):
            page.click("#welGo")
        assert board_text_ok(page) == []                          # ends in the individual view
        has_text(page, "#board", "No data yet this session")
        has_text(page, "#board", "No IV walls")
        has_text(page, "#board", "Low")                          # optterm's confidence word
    finally:
        for f in ("ES.json", "NQ.json"):
            (site.snapshot_dir / f).unlink(missing_ok=True)


def test_phone_layout(browser, site):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    pg = ctx.new_page()
    pg.goto(site.public_url + "/"); pg.wait_for_selector("#login:not([hidden])")
    sign_up(pg, "phoneuser"); pg.click("#up [data-close-up]"); pg.click("#welGo")
    pg.click("#acctBtn")
    assert pg.evaluate("document.documentElement.scrollWidth") <= 390
    ctx.close()
