"""Settings, read once from environment variables. Secrets never have defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

PKG_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = PKG_ROOT / ".env") -> None:
    """Read KEY=VALUE lines from .env into the environment. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = (x.strip() for x in line.split("=", 1))
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        if key and val and key not in os.environ:
            os.environ[key] = val


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None or v == "" else v.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    v = os.environ.get(name, "").strip()
    return int(v) if v else default


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("DATA_DIR", PKG_ROOT / "data")))
    ui_dir: Path = field(default_factory=lambda: Path(os.environ.get("UI_DIR", PKG_ROOT / "ui")))
    snapshot_dir: Path | None = field(default_factory=lambda: Path(p) if (p := os.environ.get("SNAPSHOT_DIR")) else None)
    public_url: str = field(default_factory=lambda: (os.environ.get("PUBLIC_URL") or f"http://127.0.0.1:{os.environ.get('PORT') or 8000}").rstrip("/"))
    cookie_secure: bool | None = field(default_factory=lambda: None if os.environ.get("COOKIE_SECURE") in (None, "") else _flag("COOKIE_SECURE", True))
    trust_proxy: bool = field(default_factory=lambda: _flag("TRUST_PROXY", False))
    session_hours: int = field(default_factory=lambda: _int("SESSION_HOURS", 12))
    remember_days: int = field(default_factory=lambda: _int("REMEMBER_DAYS", 30))
    reset_minutes: int = 30  # the page tells people the link lasts 30 minutes

    # email: dry-run by default, like optterm's ALERTS_LIVE
    email_live: bool = field(default_factory=lambda: _flag("EMAIL_LIVE", False))
    smtp_host: str = field(default_factory=lambda: os.environ.get("SMTP_HOST", ""))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: os.environ.get("SMTP_USER", ""))
    smtp_password: str = field(default_factory=lambda: os.environ.get("SMTP_PASSWORD", ""), repr=False)
    mail_from: str = field(default_factory=lambda: os.environ.get("MAIL_FROM", ""))
    support_notify: str = field(default_factory=lambda: os.environ.get("SUPPORT_NOTIFY_EMAIL", ""))

    # Stripe (hosted Checkout + Customer Portal). Billing is off until all three are set.
    stripe_secret_key: str = field(default_factory=lambda: os.environ.get("STRIPE_SECRET_KEY", ""), repr=False)
    stripe_price_id: str = field(default_factory=lambda: os.environ.get("STRIPE_PRICE_ID", ""))
    stripe_webhook_secret: str = field(default_factory=lambda: os.environ.get("STRIPE_WEBHOOK_SECRET", ""), repr=False)

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        self.ui_dir = Path(self.ui_dir)
        if self.snapshot_dir is None:
            self.snapshot_dir = self.data_dir / "snapshots"
        if self.cookie_secure is None:
            self.cookie_secure = self.public_url.startswith("https://")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "optterm.db"

    @property
    def outbox(self) -> Path:
        return self.data_dir / "outbox"

    @property
    def public_origin(self) -> str:
        u = urlsplit(self.public_url)
        return f"{u.scheme}://{u.netloc}"

    @property
    def billing_ready(self) -> bool:
        return bool(self.stripe_secret_key and self.stripe_price_id and self.stripe_webhook_secret)

    def report(self) -> list[tuple[str, str]]:
        """What check-config prints. Never includes secret values."""
        have = lambda v: "set" if v else "not set"
        return [
            ("DATA_DIR", str(self.data_dir)),
            ("UI_DIR", f"{self.ui_dir} ({'found' if (self.ui_dir / 'index.html').is_file() else 'index.html MISSING'})"),
            ("SNAPSHOT_DIR", str(self.snapshot_dir)),
            ("PUBLIC_URL", self.public_url),
            ("COOKIE_SECURE", str(self.cookie_secure)),
            ("TRUST_PROXY", str(self.trust_proxy)),
            ("EMAIL_LIVE", f"{self.email_live} ({'sends by SMTP' if self.email_live else 'writes to ' + str(self.outbox)})"),
            ("SMTP_HOST", self.smtp_host or "not set"),
            ("SMTP_USER / SMTP_PASSWORD", f"{have(self.smtp_user)} / {have(self.smtp_password)}"),
            ("MAIL_FROM", self.mail_from or "not set"),
            ("SUPPORT_NOTIFY_EMAIL", self.support_notify or "not set"),
            ("STRIPE_SECRET_KEY", have(self.stripe_secret_key)),
            ("STRIPE_PRICE_ID", self.stripe_price_id or "not set"),
            ("STRIPE_WEBHOOK_SECRET", have(self.stripe_webhook_secret)),
            ("billing", "ready" if self.billing_ready else "off (needs all three STRIPE_ settings)"),
        ]
