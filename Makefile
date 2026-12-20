# Shortcuts. Everything also works without make: see README.md.
.PHONY: start setup test test-browser seed owner check docker clean

start:            ## set up if needed, then run on http://127.0.0.1:8000/
	./start.sh
setup:            ## create .venv with the test tools
	python3 -m venv .venv && .venv/bin/pip install -q -r requirements-dev.txt && touch .venv/.installed
test: setup       ## API tests
	.venv/bin/python -m pytest -q
test-browser: setup  ## real-browser tests (installs Playwright + Chromium the first time)
	.venv/bin/pip install -q -r requirements-browser.txt && .venv/bin/python -m playwright install chromium
	.venv/bin/python -m pytest -q tests/browser
seed:             ## add test accounts (password: test-pass-2026)
	./start.sh seed
owner:            ## create the owner account
	./start.sh create-owner
check:            ## show settings (no secret values)
	./start.sh check-config
docker:           ## run in Docker on http://127.0.0.1:8000/
	docker compose up --build
clean:            ## remove the virtualenv and caches (keeps data/)
	rm -rf .venv .pytest_cache && find . -name __pycache__ -prune -exec rm -rf {} +
