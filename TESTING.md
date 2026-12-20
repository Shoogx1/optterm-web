# Test plan

About 20 minutes. Everything runs on your computer; no email account, Stripe account or data feed is needed.

## Set up

1. `./start.sh` (Windows: double-click `start.bat`). On the first run, create the owner: username `dev`, your email, a password.
2. In a second terminal: `./start.sh seed` (Windows: `start.bat seed`). Test accounts use the password `test-pass-2026`.
3. Open **http://127.0.0.1:8000/**. Use a private window for a second user at the same time.

Tick each line when it behaves as described. If something doesn't, note what you did and what you saw.

## 1. Sign-in comes first

- [ ] The page opens on the sign-in card; nothing of the board shows behind it.
- [ ] `demo` / `demo` is refused ("Incorrect username or password").
- [ ] A wrong password for `tester_free` is refused; nine wrong tries in a row say "Too many attempts".

## 2. New free account and the one-time offer

- [ ] **Create a free account** with a new username. You're signed straight in with a **FREE** badge.
- [ ] The Advanced offer appears: **$59 / month**, ~~$199~~, **SALE · 70% OFF**, live data marked "Coming soon".
- [ ] **Upgrade to Advanced** says "Billing isn't set up on this server yet" (expected until Stripe keys are added).
- [ ] **Continue with Free** closes it, and the welcome screen explaining drag and drop appears.
- [ ] Reload the page, then sign out and back in: the offer doesn't come back.
- [ ] Taken username, taken email, short password, mismatched passwords each show their own message.

## 3. The board

- [ ] ES · SPX and NQ · NDX switch from the side menu; NQ shows its own welcome screen the first time.
- [ ] Drag a panel by its header to a new spot; **Undo** puts it back.
- [ ] **Individual** and **Grouped** views switch; **SPLIT** on a grouped panel breaks it into separate panels.
- [ ] Add a panel from the widget library (click or drag); drag a panel back onto the library to remove it.
- [ ] Each preset (Overview, Gamma desk, Flow tape) changes the layout; **Reset layout** restores it.
- [ ] Futures / Index prices switch. A "Demo data" pill shows (expected until optterm writes snapshots).

## 4. Account menu

- [ ] Your name in the header opens it, with Account & settings, Advanced access, Support and FAQ.
- [ ] Change your email: "Email saved."; using `tester_adv@example.com` instead says another account uses it.
- [ ] Change your password with the wrong current password (refused), then the right one ("Password changed").
      A second browser signed in as you is signed out.
- [ ] Support: send a message. It says it was sent.
- [ ] FAQ search finds "cancel".

## 5. Forgotten password

- [ ] Sign out → **Forgot password?** → enter your account's email → "Check your email".
- [ ] Open the newest file in `data/outbox/` (any text editor). Copy the `http://127.0.0.1:8000/?reset=…` link into the browser.
- [ ] Set a new password → "Password updated" → sign in with it. Opening the same link again says it expired or was used.
- [ ] An email with no account also says "Check your email", and no new file appears in `data/outbox/`.

## 6. Owner and dev panel

- [ ] Sign in as `dev`: **OWNER** badge, no Advanced offer, a dark **DEV** button in the header (Ctrl+Shift+D also opens it).
- [ ] Overview: account counts, sign-up chart, newest accounts, open support messages. No "Sample data" banner.
- [ ] Users: search and the plan filter work. Open `tester_free`, change the plan to Advanced; in that user's browser, reload: **ADVANCED**.
- [ ] Support: your message from step 4 is there. **Reply by email** opens your mail app; **Mark resolved** moves it out of Open.
- [ ] Tools → View the app as Free: badges and the Advanced tab change; Owner switches back.
- [ ] As `tester_free` (not owner): no DEV button, and Ctrl+Shift+D does nothing.

## 7. Phone

- [ ] Open the app on a phone on the same Wi-Fi: start the server with `HOST=0.0.0.0 ./start.sh`
      (Windows: `set HOST=0.0.0.0` then `start.bat`) and visit
      `http://<your computer's IP>:8000/`, or use your browser's device toolbar.
- [ ] Nothing scrolls sideways; the menu button opens the side menu; the account menu tabs fit.

## 8. Last: delete an account

- [ ] Signed in as the account you created in step 2: Account & settings → Delete account. It only goes through after
      typing the username exactly; afterwards that account can't sign in and disappears from the dev panel's Users.

## Automated checks

`make test` (API, 16 tests) and `make test-browser` (the real page in Chromium, 6 tests) cover most of the above.
