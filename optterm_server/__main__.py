"""python -m optterm_server <command>

  start                       first run: asks for the owner account if there isn't one, then serves
  serve                       serve only (what a container or service manager runs)
  create-owner                create the owner account ("dev" by default); asks for the password
  set-password USERNAME       set anyone's password from the host and sign them out everywhere
  seed                        add test accounts and support messages (local testing only)
  check-config                show which settings are present (never prints secret values)

HOST and PORT come from the environment (default 127.0.0.1:8000). A .env file in the project folder is read first.
"""
from __future__ import annotations

import argparse
import getpass
import logging
import os
import sqlite3
import sys

from . import db
from .config import Settings, load_dotenv
from .security import EMAIL_RE, USER_RE, hash_password, password_problem

SEED_PASSWORD = "test-pass-2026"


def ask_password(username: str, from_stdin: bool) -> str:
    if from_stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass(f"Password for {username} (at least 10 characters): ")
        if getpass.getpass("Type it again: ") != pw:
            sys.exit("The passwords don't match.")
    if problem := password_problem(pw, username):
        sys.exit(problem)
    return pw


def has_owner(c: sqlite3.Connection) -> bool:
    return c.execute("SELECT 1 FROM users WHERE role = 'owner'").fetchone() is not None


def create_owner(c: sqlite3.Connection, s: Settings, username: str, email: str, from_stdin: bool) -> None:
    if not USER_RE.fullmatch(username):
        sys.exit("Usernames are 3-32 letters, numbers, dots, dashes or underscores.")
    if has_owner(c):
        sys.exit("An owner already exists. Use set-password to change its password.")
    email = email or input("Owner email: ").strip()
    if not EMAIL_RE.fullmatch(email):
        sys.exit("That isn't a valid email address.")
    pw = hash_password(ask_password(username, from_stdin))
    try:
        c.execute("INSERT INTO users (username, email, pw_hash, plan, role, onboarded, created) VALUES (?,?,?,'advanced','owner',1,?)",
                  (username, email, pw, db.now()))
    except sqlite3.IntegrityError:
        sys.exit("That username or email is already used by another account.")
    print(f"Owner '{username}' created.")


def seed(c: sqlite3.Connection) -> None:
    pw = hash_password(SEED_PASSWORD)
    t = db.now()
    people = [("tester_free", "free", 1, 2), ("tester_adv", "advanced", 1, 20), ("tester_new", "free", 0, 0.01),
              ("putwall", "free", 1, 9), ("gammaflip", "advanced", 1, 31), ("nqmike", "free", 1, 4)]
    made = []
    for name, plan, onboarded, days in people:
        try:
            c.execute("INSERT INTO users (username, email, pw_hash, plan, onboarded, created, last_seen) VALUES (?,?,?,?,?,?,?)",
                      (name, f"{name}@example.com", pw, plan, onboarded, t - days * 86400, t - days * 43200))
            made.append(name)
        except sqlite3.IntegrityError:
            pass
    tickets = [("putwall", "Data looks wrong", "The NQ put wall is one strike lower than my broker's chain. Delay or a different expiry?", "open", 0.2),
               ("tester_adv", "Advanced access or billing", "When live data launches, does my price stay the same?", "open", 1.1),
               ("nqmike", "Feature request", "Could you add a 0DTE-only view? Longer expiries crowd the gamma profile.", "resolved", 3.5)]
    if made:
        for user, topic, msg, status, days in tickets:
            c.execute("INSERT INTO tickets (user_id, username, email, topic, message, status, created) "
                      "SELECT id, username, email, ?, ?, ?, ? FROM users WHERE username = ?", (topic, msg, status, t - days * 86400, user))
    print(f"Added {len(made)} test account(s)" + (f": {', '.join(made)}" if made else " (they already exist)") + f". Password for all: {SEED_PASSWORD}")
    print("tester_new hasn't seen the Advanced offer yet; tester_free and tester_new are Free, tester_adv is Advanced.")


def serve(s: Settings) -> None:
    import uvicorn
    from .app import create_app
    host, port = os.environ.get("HOST") or "127.0.0.1", int(os.environ.get("PORT") or 8000)
    print(f"\n  optterm is running at {s.public_url}/   (Ctrl+C to stop)\n")
    uvicorn.run(create_app(s), host=host, port=port, proxy_headers=s.trust_proxy,
                forwarded_allow_ips="*" if s.trust_proxy else None, server_header=False, log_level="info")


def main(argv: list[str] | None = None) -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(prog="python -m optterm_server", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start"); sub.add_parser("serve"); sub.add_parser("check-config")
    co = sub.add_parser("create-owner"); co.add_argument("--username", default="dev"); co.add_argument("--email", default="")
    co.add_argument("--password-stdin", action="store_true", help="read the password from standard input instead of prompting")
    sp = sub.add_parser("set-password"); sp.add_argument("username"); sp.add_argument("--password-stdin", action="store_true")
    sd = sub.add_parser("seed"); sd.add_argument("--force", action="store_true", help="allow on an https (production) address")
    a = ap.parse_args(argv)
    s = Settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if a.cmd == "check-config":
        for k, v in s.report():
            print(f"{k:26} {v}")
        return
    if a.cmd == "serve":
        return serve(s)

    db.init(s.db_path)
    with db.opened(s.db_path) as c:
        if a.cmd == "start":
            if not has_owner(c):
                if sys.stdin.isatty():
                    print("First run: create the owner account (it gets the dev panel).")
                    create_owner(c, s, input("Owner username [dev]: ").strip() or "dev", "", False)
                else:
                    print("No owner account yet. Run: python -m optterm_server create-owner")
        elif a.cmd == "create-owner":
            create_owner(c, s, a.username, a.email, a.password_stdin)
            return
        elif a.cmd == "set-password":
            u = c.execute("SELECT id, username FROM users WHERE username = ?", (a.username,)).fetchone()
            if not u:
                sys.exit("No such user.")
            pw = hash_password(ask_password(u["username"], a.password_stdin))
            with db.tx(c):
                c.execute("UPDATE users SET pw_hash = ? WHERE id = ?", (pw, u["id"]))
                c.execute("DELETE FROM sessions WHERE user_id = ?", (u["id"],))
            print(f"Password updated for {u['username']}; their sessions were signed out.")
            return
        elif a.cmd == "seed":
            if s.public_url.startswith("https://") and not a.force:
                sys.exit("This looks like a production address (https). Test accounts weren't added. Use --force if you mean it.")
            seed(c)
            return
    serve(s)


if __name__ == "__main__":
    main()
