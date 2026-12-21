# optterm web

**An ES / NQ options-positioning terminal for the browser, with free and Advanced accounts.**

optterm reads delayed SPX and NDX option chains every 15 minutes and shows where dealers are likely hedged:
gamma exposure and the gamma flip, call and put walls, OI and IV walls, expected moves, 25-delta skew,
estimated net call and put premium and net drift, and a fixed-rule bullish / bearish read that explains itself.
This repository is the web app around it: a cream, glassy, Bloomberg-style board you arrange by drag and drop,
plus the server that runs sign-up, sign-in, plans, support and the owner's dev panel.

![The ES board, grouped view](docs/screenshots/05-board-grouped.png)

## Launch it

You need **Python 3.11 or newer** ([python.org](https://www.python.org/downloads/); on Windows tick "Add python.exe to PATH").

| | |
|---|---|
| **macOS / Linux** | `./start.sh` |
| **Windows** | double-click `start.bat` |
| **Docker** | `docker compose up --build`, then once: `docker compose exec optterm python -m optterm_server create-owner` |

The first run sets everything up (about a minute), asks you to create the **owner account** (username `dev`
by default; it gets the dev panel), then serves the app at **http://127.0.0.1:8000/**. After that, the same
command just starts it. Stop it with Ctrl+C. Your data stays in the `data/` folder.

To try it with test accounts, run `./start.sh seed` (Windows: `start.bat seed`) once:

| username | plan | notes |
|---|---|---|
| `tester_new` | Free | hasn't seen the one-time Advanced offer yet |
| `tester_free` | Free | |
| `tester_adv` | Advanced | |
| `putwall`, `gammaflip`, `nqmike` | mixed | have support messages for the dev panel |

All test accounts use the password `test-pass-2026`. Seed refuses to run on an `https://` (production) address.

**Testing tomorrow?** Follow [TESTING.md](TESTING.md).

## What's in it

- **Sign-in first.** Nothing shows until you're signed in. Create a free account, sign in, reset a forgotten password by email.
- **Free and Advanced.** Everyone starts on Free (delayed data, the full board). The first sign-in shows a one-time offer
  for Advanced at $59/month (on sale from $199, 70% off), which will carry live data once it launches.
- **The board.** ES · SPX and NQ · NDX from the side menu; a welcome screen on first open explains drag and drop.
  **Individual** view shows every data set raw; **Grouped** view combines related sets (e.g. net drift with call and put
  premium) and SPLIT breaks a group apart. Three preset layouts: Overview, Gamma desk, Flow tape.
- **Account menu.** Account info and settings, Advanced access, Support (sends a message), FAQ.
- **Dev panel** (owner only). Overview of accounts, plans, sign-ups and revenue; every user and plan, with plan changes;
  the support inbox with reply-by-email and resolve; tools for viewing the app as a Free or Advanced customer, previewing
  prices, and inspecting requests.

| | | |
|---|---|---|
| ![Sign in](docs/screenshots/01-sign-in.png) | ![Advanced offer](docs/screenshots/03-advanced-offer.png) | ![Welcome](docs/screenshots/04-welcome-drag-and-drop.png) |
| ![Account menu](docs/screenshots/07-account-menu.png) | ![Dev panel](docs/screenshots/09-dev-overview.png) | ![Support inbox](docs/screenshots/11-dev-support-message.png) |

## Commands

Run them as `./start.sh <command>` (Windows: `start.bat <command>`), or `python -m optterm_server <command>` inside `.venv`.

| command | what it does |
|---|---|
| `start` (default) | first run asks for the owner account, then serves |
| `serve` | serves only (for Docker or a service manager) |
| `create-owner` | creates the owner account. Only one owner can exist |
| `set-password USERNAME` | sets a password from the host and signs that user out everywhere (if you lose the owner password) |
| `seed` | adds the test accounts above |
| `check-config` | shows which settings are present, never their values |

`make start`, `make test`, `make test-browser`, `make seed` and `make docker` do the same on macOS / Linux.

## Settings

Copy `.env.example` to `.env` and fill in what you need; nothing is required to test locally.

- `PUBLIC_URL`: the address people open. Reset links and Stripe redirects use it; `https://` also makes cookies Secure.
- `EMAIL_LIVE=0` (default) saves each email to `data/outbox/` instead of sending it, so you can test password reset
  without a mail server. Set `1` and the `SMTP_` settings to send for real.
- `STRIPE_SECRET_KEY`, `STRIPE_PRICE_ID`, `STRIPE_WEBHOOK_SECRET`: billing stays off until all three are set
  (the Upgrade button says "Billing isn't set up on this server yet").
- `SNAPSHOT_DIR` (default `data/snapshots`): optterm writes `ES.json` and `NQ.json` here. Until it does, the board
  shows demo data with a "Demo data" pill, and the server log shows `GET /api/snapshot ... 404` (expected).

## Connecting optterm

optterm (the program that reads the Cboe chains every 15 minutes) writes the board's data. In optterm's `.env`, set
`WEB_SNAPSHOT_DIR` to this app's `SNAPSHOT_DIR`, for example `WEB_SNAPSHOT_DIR=../optterm-web/data/snapshots`.
After each snapshot it saves `ES.json` and `NQ.json` there, and signed-in users see them on their next refresh.
Run both on the same machine (or give both access to one folder). To try it without market data:

```
python -m optterm demo-day
python -m optterm export-web --demo --dir ../optterm-web/data/snapshots
```

Anything optterm can't compute (no gamma flip in range, no flow before the open, no expiry left after the close)
arrives as `null` and the board shows a dash or "No data yet" in that spot.

## Project layout

```
start.sh / start.bat     one-command launch
ui/index.html            the whole page (HTML, CSS, JS; no build step)
optterm_server/          the server: app.py (API), billing.py (Stripe), mail.py, security.py, db.py (SQLite), config.py
tests/                   API tests; tests/browser/ drives the real page in Chromium
docs/screenshots/        what each screen looks like
```

## Tests

```
make test            # or: .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest
make test-browser    # real-browser tests; installs Playwright and Chromium the first time
```

GitHub Actions runs both on every push.

## API

| | method and path | who |
|---|---|---|
| session | `GET /api/session` → `{user}` or 401 · `POST /api/login` `{username, password, remember}` · `POST /api/logout` | anyone |
| | `POST /api/register` `{username, email, password}` → 201 `{user}`, signed in on Free | anyone |
| reset | `POST /api/password/forgot` `{email}` → always 200; emails a 30-minute link · `POST /api/password/reset` `{token, password}` | anyone |
| data | `GET /api/snapshot?symbol=ES\|NQ` | signed in |
| account | `PATCH /api/account` `{email}` · `POST /api/account/password` · `POST /api/account/onboarded` · `DELETE /api/account` | signed in |
| billing | `POST /api/billing/checkout` → Stripe Checkout · `POST /api/billing/portal` → Stripe portal · `POST /api/billing/webhook` | signed in / Stripe |
| support | `POST /api/support` `{topic, message, diagnostics}` | signed in |
| owner | `GET /api/admin/users` · `PATCH /api/admin/users/:name` · `GET /api/admin/support` · `PATCH /api/admin/support/:id` · `GET /api/admin/stats` | owner |

## Going live

1. Run behind HTTPS (Caddy, nginx or your host's proxy) with `PUBLIC_URL=https://…`, `TRUST_PROXY=1`, one server
   process, and `data/` (or Docker's `/data` volume) backed up.
2. **Stripe:** make a product "optterm Advanced" with a monthly recurring price → `STRIPE_PRICE_ID`. Add a webhook to
   `https://<your address>/api/billing/webhook` for `checkout.session.completed`, `customer.subscription.updated` and
   `customer.subscription.deleted` → its signing secret is `STRIPE_WEBHOOK_SECRET`. Turn on the Customer Portal.
   Test in Stripe's test mode first. Plans change only when Stripe's signed webhook says so.
3. **Email:** `EMAIL_LIVE=1` with your SMTP provider's settings and `MAIL_FROM`.
4. The **price** shown on the page is set in `PLANS` in `ui/index.html`; keep it the same as the Stripe price.
   A "was $199" price must be one you really charged, or consumer-protection rules treat the sale as misleading.

## Security

- Passwords are hashed with scrypt; session and reset tokens are random and stored only as hashes.
- The session cookie is HttpOnly and SameSite=Lax, and Secure on https. Sessions last 12 hours, or 30 days with "Keep me signed in".
- Changes need a JSON body and a matching `Origin`, so other sites can't submit them. Content-Security-Policy, no framing, HSTS on https.
- Sign-in, sign-up, reset and support are rate limited (in memory, so run one process).
- Forgot-password answers the same whether or not the email has an account.
- Owner-only endpoints check the role on every request; hiding the dev panel isn't what protects them.

## Preview mode

Opening `ui/index.html` straight from disk (no server) runs a preview with made-up data: sign in with `demo` / `demo`.
The server turns preview mode off whenever it serves the page.

## Not done yet

- **Live data.** Advanced gets the same delayed data as Free for now. Selling live data needs a licence from the
  data vendor (Cboe / OPRA terms), and sharing derived Cboe data is governed by [Cboe's terms](https://www.cboe.com/use-of-content).
- **Email confirmation** on sign-up and email change.

Nothing here is financial advice. The read is a fixed-rule summary of positioning, not a validated forecast.
