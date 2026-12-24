"""NumDen: a small local bookkeeping app for a sole trader's shop.

Single-process Flask app with SQLite and file uploads stored under DATA_DIR.
Money is stored as integer cents everywhere to keep totals exact.
"""

from __future__ import annotations

import calendar
import csv
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from backup import (
    BackupScheduler,
    backup_check_seconds,
    backup_interval_days,
    backup_keep_count,
    create_backup,
    data_lock,
    latest_backup,
    list_backups,
    maybe_backup,
)
from csv_import import (
    IMPORT_SOURCES,
    ORDER_STATUSES,
    PAYMENT_KINDS,
    CsvImportError,
    mark_duplicates,
    mark_financial_matches,
    mark_shipping_matches,
    parse_import_data,
)

from tax_export import generate_tax_pack
from updater import (
    UpdateChecker,
    auto_update_enabled,
    check_for_update,
    dismiss_update,
    download_and_install_update,
    read_update_state,
)
from version import __version__ as APP_VERSION

DEFAULT_SETTINGS = {
    "business_name": "My shop",
    "currency": "£",
    "tax_profile": "uk",
    "tax_base_rate": "20",
    "custom_tax_rate": "20",
    "custom_tax_allowance": "0.00",
    "custom_tax_name": "Custom tax estimate",
    "theme": "vstanced",
    "font": "inter",
    "auto_update_check": "1",
    "setup_complete": "0",
    "default_period": "last_30_days",
}

PERIOD_OPTIONS = [
    ("last_30_days", "Last 30 days"),
    ("this_month", "This month"),
    ("last_month", "Last month"),
    ("this_year", "This year"),
    ("tax_year", "UK tax year"),
    ("all", "All time"),
]
DEFAULT_PERIOD_KEYS = {key for key, _label in PERIOD_OPTIONS}

CURRENCY_PRESETS = [
    ("£", "GBP"),
    ("$", "USD"),
    ("€", "EUR"),
    ("¥", "JPY"),
    ("₹", "INR"),
    ("A$", "AUD"),
    ("C$", "CAD"),
]

THEMES = {
    "vstanced": {"label": "VStanced", "tagline": "Dark garage · signal orange"},
    "dracula": {"label": "Dracula", "tagline": "Dark purple · pink"},
    "tokyo": {"label": "Tokyo Night", "tagline": "Midnight blue · cyan"},
    "catppuccin": {"label": "Catppuccin Mocha", "tagline": "Dark mauve · teal"},
    "cozy_latte": {"label": "Cozy Latte", "tagline": "Bright cream · caramel"},
    "cozy_sage": {"label": "Cozy Sage", "tagline": "Bright sage · forest"},
}

FONT_OPTIONS = {
    "inter": {
        "label": "Inter",
        "family": "Inter",
        "tagline": "Neutral · highly legible",
    },
    "roboto": {
        "label": "Roboto",
        "family": "Roboto",
        "tagline": "Clean · versatile",
    },
    "open_sans": {
        "label": "Open Sans",
        "family": "Open Sans",
        "tagline": "Friendly · easy reading",
    },
    "lato": {
        "label": "Lato",
        "family": "Lato",
        "tagline": "Warm · classic",
    },
    "montserrat": {
        "label": "Montserrat",
        "family": "Montserrat",
        "tagline": "Geometric · bold",
    },
    "poppins": {
        "label": "Poppins",
        "family": "Poppins",
        "tagline": "Rounded · modern",
    },
}

DEFAULT_PLATFORMS = [
    "Shopify",
    "Etsy",
    "eBay",
    "Depop",
    "Vinted",
    "TikTok Shop",
    "Instagram",
    "Facebook Marketplace",
    "Other",
]

CATEGORY_BUCKETS = {
    "materials": "Materials",
    "equipment": "Equipment",
    "packaging": "Packaging",
    "platform": "Platform + Shipping",
    "marketing": "Marketing",
    "other": "Other",
}

CATEGORY_BUCKET_HINTS = {
    "materials": "Stock, blanks and parts that go into an order.",
    "equipment": "Tools and equipment for the business, e.g. printer, scales or software.",
    "packaging": "Mailers, boxes, tissue, tape and labels you buy yourself.",
    "platform": "Platform bills, subscriptions, shipping labels and fees.",
    "marketing": "Promo stickers, samples, ads and promotion costs.",
    "other": "Anything else.",
}

# Built-in expense categories. Keys are stored on expenses; labels, hints and
# totals buckets can be edited in Settings. The key never changes.
DEFAULT_CATEGORIES = [
    {
        "key": "material",
        "label": "Materials",
        "hint": "Stock, blanks and parts that go into an order.",
        "bucket": "materials",
        "sort_order": 10,
    },
    {
        "key": "equipment",
        "label": "Equipment",
        "hint": "Tools and equipment for the business, e.g. printer, scales or software.",
        "bucket": "equipment",
        "sort_order": 20,
    },
    {
        "key": "packaging",
        "label": "Packaging",
        "hint": "Mailers, boxes, tissue, tape and labels you buy yourself.",
        "bucket": "packaging",
        "sort_order": 30,
    },
    {
        "key": "platform_bill",
        "label": "Platform + Shipping",
        "hint": "One platform bill covering your plan and shipping/labels, e.g. your monthly Shopify bill.",
        "bucket": "platform",
        "sort_order": 40,
    },
    {
        "key": "marketing",
        "label": "Marketing",
        "hint": "Promo stickers, samples, ads and other promotion costs.",
        "bucket": "marketing",
        "sort_order": 50,
    },
    {
        "key": "other",
        "label": "Other",
        "hint": "Anything that does not fit the other categories.",
        "bucket": "other",
        "sort_order": 1000,
    },
]

# Legacy built-in categories from the first version. They are removed on
# migration when unused, or kept (with their existing expenses) when in use.
LEGACY_CATEGORY_KEYS = ("subscription", "shipping")

# UK sole trader estimate settings. These are England/Wales/NI rates for
# 2024/25 onwards (thresholds frozen through 2027/28): personal allowance
# £12,570; basic-rate band £37,700; higher-rate threshold £50,270;
# additional-rate threshold £125,140; Class 4 NIC 6% / 2%.
TAX_RATE_OPTIONS = [
    ("0", "0% — no main job (use UK bands)"),
    ("20", "20% — basic rate (main job)"),
    ("40", "40% — higher rate (main job)"),
    ("45", "45% — additional rate (main job)"),
]
TAX_RATE_VALUES = {value for value, _label in TAX_RATE_OPTIONS}
TAX_RATE_SHORT_LABELS = {
    "0": "No main job — UK bands",
    "20": "20% basic rate (main job)",
    "40": "40% higher rate (main job)",
    "45": "45% additional rate (main job)",
}

# Tax/market profiles. Only the UK profile runs the detailed UK sole-trader
# calculator; other markets are profit & loss only unless the user chooses
# the custom flat-rate calculator.
TAX_PROFILE_OPTIONS = [
    ("uk", "United Kingdom — sole trader estimate (default)"),
    ("custom", "Custom tax rate estimate"),
    ("none", "Generic — profit & loss only (no tax calculation)"),
    ("us", "United States — profit & loss only"),
    ("canada", "Canada — profit & loss only"),
    ("eu", "European Union — profit & loss only"),
    ("australia", "Australia — profit & loss only"),
    ("new_zealand", "New Zealand — profit & loss only"),
]
TAX_PROFILE_VALUES = {key for key, _label in TAX_PROFILE_OPTIONS}
TAX_PROFILE_DEFAULT = "uk"
TAX_PROFILE_INFO = {
    "uk": {
        "label": "United Kingdom — sole trader estimate",
        "short_label": "UK sole trader",
        "jurisdiction": "United Kingdom",
        "kind": "uk",
        "year_mode": "uk",
        "tax_name": "Tax estimate",
        "year_note": "UK tax years run 6 April to 5 April.",
        "export_title": "Export to tax man",
    },
    "custom": {
        "label": "Custom tax rate estimate",
        "short_label": "Custom tax rate",
        "jurisdiction": "Custom",
        "kind": "custom",
        "year_mode": "calendar",
        "tax_name": "Custom tax estimate",
        "year_note": "Custom estimates use the calendar year (1 January to 31 December).",
        "export_title": "Export tax pack",
    },
    "none": {
        "label": "Generic — profit & loss only",
        "short_label": "Profit & loss only",
        "jurisdiction": "Generic",
        "kind": "none",
        "year_mode": "calendar",
        "tax_name": "No tax calculation",
        "year_note": "Generic profit & loss reports use the calendar year (1 January to 31 December).",
        "export_title": "Export tax pack",
    },
    "us": {
        "label": "United States — profit & loss only",
        "short_label": "United States (P&L only)",
        "jurisdiction": "United States",
        "kind": "none",
        "year_mode": "calendar",
        "tax_name": "No tax calculation",
        "year_note": "United States reports use the calendar year (1 January to 31 December).",
        "export_title": "Export tax pack",
    },
    "canada": {
        "label": "Canada — profit & loss only",
        "short_label": "Canada (P&L only)",
        "jurisdiction": "Canada",
        "kind": "none",
        "year_mode": "calendar",
        "tax_name": "No tax calculation",
        "year_note": "Canada reports use the calendar year (1 January to 31 December).",
        "export_title": "Export tax pack",
    },
    "eu": {
        "label": "European Union — profit & loss only",
        "short_label": "European Union (P&L only)",
        "jurisdiction": "European Union",
        "kind": "none",
        "year_mode": "calendar",
        "tax_name": "No tax calculation",
        "year_note": "European Union reports use the calendar year (1 January to 31 December).",
        "export_title": "Export tax pack",
    },
    "australia": {
        "label": "Australia — profit & loss only",
        "short_label": "Australia (P&L only)",
        "jurisdiction": "Australia",
        "kind": "none",
        "year_mode": "jul_jun",
        "tax_name": "No tax calculation",
        "year_note": "Australian reports use the financial year 1 July to 30 June.",
        "export_title": "Export tax pack",
    },
    "new_zealand": {
        "label": "New Zealand — profit & loss only",
        "short_label": "New Zealand (P&L only)",
        "jurisdiction": "New Zealand",
        "kind": "none",
        "year_mode": "apr_mar",
        "tax_name": "No tax calculation",
        "year_note": "New Zealand reports use the financial year 1 April to 31 March.",
        "export_title": "Export tax pack",
    },
}
TAX_RESPONSIBILITY_NOTE = (
    "NumDen is mainly designed for UK sole traders. All figures, imports, totals and tax "
    "calculations are estimates provided for guidance only — you are responsible for "
    "checking them (and getting professional advice where needed) before submitting "
    "anything to a tax authority. This is not tax or accounting advice."
)
UK_PERSONAL_ALLOWANCE_CENTS = 1_257_000
UK_BASIC_BAND_CENTS = 3_770_000
UK_HIGHER_THRESHOLD_CENTS = 5_027_000
UK_ADDITIONAL_THRESHOLD_CENTS = 12_514_000
UK_CLASS4_LOWER_CENTS = 1_257_000
UK_CLASS4_UPPER_CENTS = 5_027_000

ALLOWED_UPLOADS = {
    ".pdf": ("application/pdf", "pdf"),
    ".png": ("image/png", "png"),
    ".jpg": ("image/jpeg", "jpg"),
    ".jpeg": ("image/jpeg", "jpg"),
    ".webp": ("image/webp", "webp"),
    ".gif": ("image/gif", "gif"),
    ".csv": ("text/csv", "text"),
    ".txt": ("text/plain", "text"),
}

UPLOAD_ACCEPT = (
    ".pdf,.png,.jpg,.jpeg,.webp,.gif,.csv,.txt,"
    "application/pdf,image/png,image/jpeg,image/webp,image/gif,text/csv,text/plain"
)

EXPENSE_CATEGORIES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS expense_categories (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    hint TEXT NOT NULL DEFAULT '',
    bucket TEXT NOT NULL DEFAULT 'other' CHECK (bucket IN ('materials', 'equipment', 'packaging', 'platform', 'marketing', 'other')),
    is_builtin INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_date TEXT NOT NULL,
    name TEXT NOT NULL,
    platform TEXT NOT NULL,
    total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
    gross_total_cents INTEGER NOT NULL DEFAULT 0,
    shipping_cents INTEGER NOT NULL DEFAULT 0 CHECK (shipping_cents >= 0),
    fees_cents INTEGER NOT NULL DEFAULT 0 CHECK (fees_cents >= 0),
    status TEXT NOT NULL DEFAULT 'paid',
    refund_cents INTEGER NOT NULL DEFAULT 0 CHECK (refund_cents >= 0),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_orders_date ON orders(order_date);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    expense_date TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    vendor TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    receipt_missing INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(expense_date);

CREATE TABLE IF NOT EXISTS recurring_expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
    vendor TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    day_of_month INTEGER NOT NULL DEFAULT 1 CHECK (day_of_month BETWEEN 1 AND 28),
    active INTEGER NOT NULL DEFAULT 1,
    last_posted_month TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    payment_date TEXT NOT NULL,
    platform TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other',
    reference TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER NOT NULL DEFAULT 0,
    fee_cents INTEGER NOT NULL DEFAULT 0,
    net_cents INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payments_date ON payments(payment_date);
CREATE INDEX IF NOT EXISTS idx_payments_fingerprint ON payments(fingerprint);

""" + EXPENSE_CATEGORIES_TABLE_SQL + """

CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('order', 'expense')),
    entity_id INTEGER NOT NULL,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL UNIQUE,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_entity ON attachments(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

PERIOD_KEYS = ("this_month", "last_month", "last_30_days", "this_year", "tax_year", "all", "custom")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_next_url(raw: str | None, fallback: str) -> str:
    if (
        raw
        and raw.startswith("/")
        and not raw.startswith("//")
        and "\\" not in raw
        and "\r" not in raw
        and "\n" not in raw
    ):
        return raw
    return fallback


def like_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def open_folder_in_file_manager(path: Path) -> bool:
    """Open a folder on the desktop; returns True when the launcher accepts it."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    for cmd in (["xdg-open", str(path)], ["gio", "open", str(path)]):
        try:
            result = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
            if result.returncode == 0:
                return True
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            continue
    return False


def backup_reminder_state(
    db: sqlite3.Connection,
    backup_dir: Path,
    latest: dict | None = None,
    now: datetime | None = None,
) -> dict:
    """Monthly reminder: due when there is data and no backup in the last 30 days."""
    now = now or datetime.now(timezone.utc)
    interval_days = backup_interval_days()
    has_data = False
    for table in ("orders", "expenses", "notes", "payments"):
        if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            has_data = True
            break
    if not has_data:
        return {"due": False, "latest": latest, "age_days": None, "interval_days": interval_days}

    if latest is None:
        latest = latest_backup(backup_dir)
    age_days = None
    if latest is not None:
        age_days = max(0, int((now.timestamp() - latest["mtime_ts"]) // 86400))
        if age_days < interval_days:
            return {
                "due": False,
                "latest": latest,
                "age_days": age_days,
                "interval_days": interval_days,
            }

    row = db.execute(
        "SELECT value FROM settings WHERE key = 'backup_snooze_until'"
    ).fetchone()
    if row and row["value"]:
        try:
            until = datetime.fromisoformat(row["value"])
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if now < until:
                return {
                    "due": False,
                    "latest": latest,
                    "age_days": age_days,
                    "interval_days": interval_days,
                    "snoozed_until": until,
                }
        except ValueError:
            pass
    return {
        "due": True,
        "latest": latest,
        "age_days": age_days,
        "interval_days": interval_days,
    }


def historical_fee_suggestions(db: sqlite3.Connection, platform: str = "Shopify", limit: int = 8) -> list[str]:
    """Most common positive fees for the platform, prefixed with 0.00."""
    rows = db.execute(
        """
        SELECT fees_cents, COUNT(*) AS n
          FROM orders
         WHERE fees_cents > 0 AND lower(platform) = lower(?)
         GROUP BY fees_cents
         ORDER BY n DESC, fees_cents ASC
         LIMIT ?
        """,
        (platform, limit),
    ).fetchall()
    values = ["0.00"]
    for row in rows:
        formatted = money_to_input(row["fees_cents"])
        if formatted not in values:
            values.append(formatted)
    return values


def next_order_name_prefill(db: sqlite3.Connection) -> str:
    """Next Shopify order number: highest purely numeric Shopify name + 1."""
    numbers = []
    for row in db.execute(
        "SELECT name FROM orders WHERE lower(platform) = 'shopify'"
    ).fetchall():
        match = re.fullmatch(r"#?\s*(\d+)", (row["name"] or "").strip())
        if match:
            numbers.append(int(match.group(1)))
    return str(max(numbers) + 1) if numbers else ""


def currency_from_form(form) -> str:
    custom = (form.get("currency_custom") or "").strip()[:4]
    preset = (form.get("currency_preset") or "").strip()[:4]
    if custom:
        return custom
    if preset:
        return preset
    return (form.get("currency") or "").strip()[:4]


def money_to_input(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def format_money(cents: int, symbol: str) -> str:
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(int(cents)), 100)
    return f"{sign}{symbol}{whole:,}.{frac:02d}"


def order_net_cents(order: dict) -> int:
    """Turnover this order contributes after refunds/cancellation."""
    status = (order.get("status") or "paid").strip().lower()
    if status == "cancelled":
        return 0
    total = int(order.get("total_cents") or 0)
    refund = int(order.get("refund_cents") or 0)
    if status == "refunded":
        if refund <= 0:
            return 0
        return max(0, total - refund)
    return max(0, total - refund)


def order_status_label(order_or_status) -> str:
    if isinstance(order_or_status, dict):
        status = order_or_status.get("status") or "paid"
    else:
        status = order_or_status or "paid"
    return ORDER_STATUSES.get(str(status), "Paid")


def format_filesize(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def parse_money(raw: str | None, *, label: str = "Amount", required: bool = False) -> int:
    """Parse a human money string into integer cents.

    Accepts 12.50, 12,50, 1,234.56, 1.234,56 and currency symbols. Rejects
    negative values and more than two decimal places.
    """
    text = (raw or "").strip()
    if not text:
        if required:
            raise ValueError(f"{label} is required.")
        return 0

    text = text.replace(" ", "").replace("\u00a0", "").replace("−", "-")
    cleaned = re.sub(r"[^0-9.,+-]", "", text)
    negative = False
    if cleaned.startswith("-"):
        negative = True
        cleaned = cleaned[1:]
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if not cleaned or "-" in cleaned or "+" in cleaned:
        raise ValueError(f"{label} must be a number like 12.50.")
    if not re.search(r"\d", cleaned):
        raise ValueError(f"{label} must be a number like 12.50.")

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and 1 <= len(parts[1]) <= 2:
            cleaned = parts[0] + "." + parts[1]
        elif all(part.isdigit() and len(part) == 3 for part in parts[1:]):
            cleaned = "".join(parts)
        else:
            raise ValueError(f"{label} must be a number like 12.50.")

    if cleaned.count(".") > 1:
        raise ValueError(f"{label} must be a number like 12.50.")

    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a number like 12.50.") from exc

    if negative:
        amount = -amount
    if amount < 0:
        raise ValueError(f"{label} cannot be negative.")
    if amount.as_tuple().exponent < -2:
        raise ValueError(f"{label} can have at most 2 decimal places.")

    cents = int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if cents > 9_999_999_999:
        raise ValueError(f"{label} is too large.")
    return cents


def parse_iso_date(raw: str | None, *, label: str = "Date") -> date:
    text = (raw or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError(f"{label} must be a valid date.")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} must be a valid date.") from exc
    if parsed.year < 2000 or parsed.year > 2100:
        raise ValueError(f"{label} is out of range.")
    return parsed


def month_bounds(year: int, month: int) -> tuple[date, date]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def resolve_period(
    args,
    today: date | None = None,
    default_key: str = "last_30_days",
    profile_key: str = "uk",
) -> dict:
    """Work out the reporting period from query arguments."""
    today = today or date.today()
    profile_key = normalize_tax_profile(profile_key)
    if default_key not in DEFAULT_PERIOD_KEYS:
        default_key = "last_30_days"
    key = (args.get("period") or default_key).strip().lower()
    if key not in PERIOD_KEYS:
        key = default_key

    this_start, this_end = month_bounds(today.year, today.month)
    start: date | None
    end: date | None

    if key == "custom":
        raw_from = (args.get("from") or "").strip()
        raw_to = (args.get("to") or "").strip()
        try:
            parsed_from = date.fromisoformat(raw_from) if raw_from else None
            parsed_to = date.fromisoformat(raw_to) if raw_to else None
        except ValueError:
            parsed_from = parsed_to = None
        if parsed_from and parsed_to:
            if parsed_from > parsed_to:
                parsed_from, parsed_to = parsed_to, parsed_from
            start, end = parsed_from, parsed_to
            label = "Custom range"
        else:
            key = default_key

    if key == "this_month":
        start, end = this_start, this_end
        label = "This month"
    elif key == "last_month":
        first_this = today.replace(day=1)
        previous_end = first_this - timedelta(days=1)
        start, end = month_bounds(previous_end.year, previous_end.month)
        label = "Last month"
    elif key == "last_30_days":
        start = today - timedelta(days=29)
        end = today
        label = "Last 30 days"
    elif key == "this_year":
        start, end = date(today.year, 1, 1), date(today.year, 12, 31)
        label = "This year"
    elif key == "tax_year":
        info = tax_profile_info(profile_key)
        year_start = tax_profile_current_year_start(profile_key, today)
        start, end = tax_profile_year_bounds(profile_key, year_start)
        if info["year_mode"] == "uk":
            label = f"UK tax year {tax_year_label(year_start)}"
        else:
            label = f"{info['short_label']} {tax_profile_year_label(profile_key, year_start)}"
    elif key == "all":
        start, end = None, None
        label = "All time"

    if start and end:
        custom_from, custom_to = start, end
    else:
        custom_from, custom_to = this_start, this_end

    if key == "custom" and start and end:
        query = {
            "period": "custom",
            "from": start.isoformat(),
            "to": end.isoformat(),
        }
    elif key in ("this_month", "last_month", "last_30_days", "this_year", "tax_year", "all"):
        query = {"period": key}
    else:
        query = {"period": default_key}

    return {
        "key": key,
        "label": label,
        "profile_key": profile_key,
        "start": start,
        "end": end,
        "from_str": start.isoformat() if start else "",
        "to_str": end.isoformat() if end else "",
        "custom_from": custom_from.isoformat(),
        "custom_to": custom_to.isoformat(),
        "query": query,
    }


def date_filter(column: str, start: date | None, end: date | None) -> tuple[str, tuple]:
    # ``column`` is always an internal constant, never user input.
    if start and end:
        return f" WHERE {column} BETWEEN ? AND ?", (start.isoformat(), end.isoformat())
    return "", ()


# ---------------------------------------------------------------------------
# UK sole trader tax estimate
# ---------------------------------------------------------------------------


def uk_tax_year_for_date(day: date) -> int:
    """The start year of the UK tax year containing ``day`` (6 Apr–5 Apr)."""
    return day.year if (day.month, day.day) >= (4, 6) else day.year - 1


def uk_tax_year_bounds(start_year: int) -> tuple[date, date]:
    return date(start_year, 4, 6), date(start_year + 1, 4, 5)


def current_tax_year_start(today: date | None = None) -> int:
    return uk_tax_year_for_date(today or date.today())


def normalize_tax_profile(value) -> str:
    key = str(value or TAX_PROFILE_DEFAULT).strip().lower()
    return key if key in TAX_PROFILE_VALUES else TAX_PROFILE_DEFAULT


def tax_profile_info(profile_key: str | None) -> dict:
    return TAX_PROFILE_INFO[normalize_tax_profile(profile_key)]


def tax_profile_year_for_date(profile_key: str, day: date) -> int:
    mode = tax_profile_info(profile_key)["year_mode"]
    if mode == "uk":
        return uk_tax_year_for_date(day)
    if mode == "jul_jun":
        return day.year if day.month >= 7 else day.year - 1
    if mode == "apr_mar":
        return day.year if day.month >= 4 else day.year - 1
    return day.year


def tax_profile_year_bounds(profile_key: str, start_year: int) -> tuple[date, date]:
    mode = tax_profile_info(profile_key)["year_mode"]
    if mode == "uk":
        return date(start_year, 4, 6), date(start_year + 1, 4, 5)
    if mode == "jul_jun":
        return date(start_year, 7, 1), date(start_year + 1, 6, 30)
    if mode == "apr_mar":
        return date(start_year, 4, 1), date(start_year + 1, 3, 31)
    return date(start_year, 1, 1), date(start_year, 12, 31)


def tax_profile_current_year_start(
    profile_key: str, today: date | None = None
) -> int:
    return tax_profile_year_for_date(profile_key, today or date.today())


def tax_profile_year_label(profile_key: str, start_year: int) -> str:
    mode = tax_profile_info(profile_key)["year_mode"]
    if mode == "calendar":
        return str(start_year)
    return f"{start_year}/{str(start_year + 1)[-2:]}"


def tax_profile_year_slug(profile_key: str, start_year: int) -> str:
    mode = tax_profile_info(profile_key)["year_mode"]
    if mode == "calendar":
        return str(start_year)
    return f"{start_year}-{str(start_year + 1)[-2:]}"


def resolve_tax_year(
    args, today: date | None = None, profile_key: str = "uk"
) -> int:
    current = tax_profile_current_year_start(profile_key, today)
    raw = (args.get("tax_year") or "").strip()
    try:
        year = int(raw)
    except (TypeError, ValueError):
        return current
    if year < 2000 or year > 2100:
        return current
    return year


def percentage_cents(amount_cents: int, rate_percent: str | int | Decimal) -> int:
    if amount_cents <= 0:
        return 0
    value = Decimal(amount_cents) * Decimal(str(rate_percent)) / Decimal(100)
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def estimate_uk_tax(taxable_profit_cents: int, base_rate: str) -> dict:
    """Estimate UK income tax and Class 4 NIC on taxable profit.

    ``base_rate`` is the main-job marginal band: "20", "40" or "45" applies
    that rate to all taxable profit (the personal allowance is already used by
    the main job). "0" means no main job, so the UK bands and personal
    allowance are applied. Class 4 NIC is always calculated separately.
    """
    base_rate = str(base_rate)
    income_tax = 0
    class4 = 0

    if taxable_profit_cents > 0:
        if base_rate == "0":
            # Personal allowance taper above £100,000: reduce by £1 for every
            # £2 of income above £100,000, to a minimum of £0.
            taper_excess = max(0, taxable_profit_cents - 10_000_000)
            allowance = max(
                0,
                UK_PERSONAL_ALLOWANCE_CENTS - (taper_excess // 2),
            )
            after_allowance = max(0, taxable_profit_cents - allowance)
            basic = min(after_allowance, UK_BASIC_BAND_CENTS)
            higher_band = UK_ADDITIONAL_THRESHOLD_CENTS - UK_HIGHER_THRESHOLD_CENTS
            higher = min(max(after_allowance - UK_BASIC_BAND_CENTS, 0), higher_band)
            additional = max(
                after_allowance - (UK_ADDITIONAL_THRESHOLD_CENTS - UK_PERSONAL_ALLOWANCE_CENTS),
                0,
            )
            income_tax = (
                percentage_cents(basic, 20)
                + percentage_cents(higher, 40)
                + percentage_cents(additional, 45)
            )
        else:
            income_tax = percentage_cents(taxable_profit_cents, base_rate)

        main_class4 = max(
            0,
            min(taxable_profit_cents, UK_CLASS4_UPPER_CENTS)
            - UK_CLASS4_LOWER_CENTS,
        )
        upper_class4 = max(0, taxable_profit_cents - UK_CLASS4_UPPER_CENTS)
        class4 = percentage_cents(main_class4, 6) + percentage_cents(upper_class4, 2)

    return {
        "income_tax": income_tax,
        "class4_nic": class4,
        "total_tax": income_tax + class4,
    }


def parse_tax_rate_percent(raw, label: str = "Custom tax rate") -> str:
    text = str(raw or "").strip().replace("%", "").replace(" ", "")
    if not text:
        raise ValueError(f"{label} is required.")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a number like 20 or 20.5.") from exc
    if value < 0 or value > 100:
        raise ValueError(f"{label} must be between 0 and 100.")
    if value.as_tuple().exponent < -2:
        raise ValueError(f"{label} can have at most 2 decimal places.")
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def custom_tax_settings(settings: dict) -> tuple[str, int, str]:
    try:
        rate = parse_tax_rate_percent(settings.get("custom_tax_rate", "20"))
    except ValueError:
        rate = "20"
    try:
        allowance = parse_money(
            settings.get("custom_tax_allowance", "0.00"),
            label="Tax-free allowance",
            required=False,
        )
    except ValueError:
        allowance = 0
    name = str(settings.get("custom_tax_name") or "Custom tax estimate").strip()[:60]
    return rate, allowance, name or "Custom tax estimate"


def parse_tax_settings_form(
    form: dict, current: dict | None = None
) -> tuple[dict, list[str]]:
    """Validate market/profile + custom tax calculator settings."""
    current = current or {}
    errors: list[str] = []

    def form_value(key: str, default):
        return form.get(key) if key in form else current.get(key, default)

    profile = str(form_value("tax_profile", TAX_PROFILE_DEFAULT) or "").strip().lower()
    if profile not in TAX_PROFILE_VALUES:
        errors.append("Choose a valid tax market/profile.")
        profile = normalize_tax_profile(current.get("tax_profile"))

    base_rate = str(form_value("tax_base_rate", "20") or "").strip()
    if profile == "uk" and base_rate not in TAX_RATE_VALUES:
        errors.append(
            "Choose a valid base rate (valid tax rate): 0%, 20%, 40% or 45%."
        )
        fallback = str(current.get("tax_base_rate", "20"))
        base_rate = fallback if fallback in TAX_RATE_VALUES else "20"
    elif base_rate not in TAX_RATE_VALUES:
        fallback = str(current.get("tax_base_rate", "20"))
        base_rate = fallback if fallback in TAX_RATE_VALUES else "20"

    try:
        custom_rate = parse_tax_rate_percent(
            form_value("custom_tax_rate", "20")
        )
    except ValueError as exc:
        if profile == "custom":
            errors.append(str(exc))
        fallback_rate = str(current.get("custom_tax_rate", "20"))
        try:
            custom_rate = parse_tax_rate_percent(fallback_rate)
        except ValueError:
            custom_rate = "20"

    try:
        allowance_cents = parse_money(
            form_value("custom_tax_allowance", "0.00"),
            label="Tax-free allowance",
            required=False,
        )
        custom_allowance = money_to_input(allowance_cents)
    except ValueError as exc:
        if profile == "custom":
            errors.append(str(exc))
        fallback_allowance = str(current.get("custom_tax_allowance", "0.00"))
        try:
            custom_allowance = money_to_input(
                parse_money(
                    fallback_allowance,
                    label="Tax-free allowance",
                    required=False,
                )
            )
        except ValueError:
            custom_allowance = "0.00"

    custom_name = str(
        form_value("custom_tax_name", "Custom tax estimate") or ""
    ).strip()[:60]
    if not custom_name:
        custom_name = "Custom tax estimate"

    return (
        {
            "tax_profile": profile,
            "tax_base_rate": base_rate,
            "custom_tax_rate": custom_rate,
            "custom_tax_allowance": custom_allowance,
            "custom_tax_name": custom_name,
        },
        errors,
    )


def estimate_custom_tax(
    taxable_profit_cents: int, rate_percent: str, allowance_cents: int = 0
) -> dict:
    if taxable_profit_cents <= 0:
        return {
            "income_tax": 0,
            "class4_nic": 0,
            "total_tax": 0,
            "allowance_applied": 0,
        }
    allowance_applied = min(max(0, allowance_cents), taxable_profit_cents)
    after_allowance = max(0, taxable_profit_cents - allowance_applied)
    tax = percentage_cents(after_allowance, rate_percent)
    return {
        "income_tax": tax,
        "class4_nic": 0,
        "total_tax": tax,
        "allowance_applied": allowance_applied,
    }


def tax_profile_year_options(
    db: sqlite3.Connection,
    profile_key: str,
    selected: int,
    today: date | None = None,
) -> list[int]:
    profile_key = normalize_tax_profile(profile_key)
    current = tax_profile_current_year_start(profile_key, today)
    years = {current - offset for offset in range(4)}
    years.add(selected)
    rows = db.execute(
        "SELECT order_date AS d FROM orders "
        "UNION ALL SELECT expense_date AS d FROM expenses "
        "UNION ALL SELECT payment_date AS d FROM payments"
    ).fetchall()
    for row in rows:
        try:
            years.add(
                tax_profile_year_for_date(
                    profile_key, date.fromisoformat(row["d"])
                )
            )
        except (TypeError, ValueError):
            continue
    return sorted((year for year in years if 2000 <= year <= 2100), reverse=True)


def tax_year_options(
    db: sqlite3.Connection, selected: int, today: date | None = None
) -> list[int]:
    return tax_profile_year_options(db, "uk", selected, today)


def compute_tax_for_profile(
    db: sqlite3.Connection,
    year_start: int,
    settings: dict,
    today: date | None = None,
) -> dict:
    """Profit/loss plus the selected market/custom tax estimate."""
    profile_key = normalize_tax_profile(settings.get("tax_profile"))
    info = tax_profile_info(profile_key)
    kind = info["kind"]
    start, end = tax_profile_year_bounds(profile_key, year_start)

    base_rate = str(settings.get("tax_base_rate", "20"))
    if base_rate not in TAX_RATE_VALUES:
        base_rate = "20"
    custom_rate, custom_allowance, custom_name = custom_tax_settings(settings)

    earliest_row = db.execute(
        """
        SELECT MIN(d) AS d FROM (
            SELECT order_date AS d FROM orders
            UNION ALL
            SELECT expense_date AS d FROM expenses
            UNION ALL
            SELECT payment_date AS d FROM payments
        )
        """
    ).fetchone()
    earliest_year = None
    if earliest_row and earliest_row["d"]:
        try:
            earliest_year = tax_profile_year_for_date(
                profile_key, date.fromisoformat(earliest_row["d"])
            )
        except (TypeError, ValueError):
            earliest_year = None

    loss_carried = 0
    if kind != "none" and earliest_year is not None:
        for prior_year in range(max(2000, earliest_year), year_start):
            prior = compute_summary(
                db, *tax_profile_year_bounds(profile_key, prior_year)
            )
            prior_result = prior["left_over"]
            if prior_result < 0:
                loss_carried += -prior_result
            elif prior_result > 0 and loss_carried > 0:
                loss_carried -= min(loss_carried, prior_result)

    summary = compute_summary(db, start, end)
    turnover = summary["turnover"]
    allowable_expenses = summary["total_expenses"]
    profit_before_loss = summary["left_over"]

    if kind == "none":
        loss_brought_forward = 0
        loss_used = 0
        loss_created = 0
        loss_carried_forward = 0
        taxable_profit = 0
        allowance_applied = 0
        tax = {"income_tax": 0, "class4_nic": 0, "total_tax": 0}
        rate_label = "No tax calculation"
        profit_after_tax = profit_before_loss
        tax_name = "No tax calculation"
    else:
        loss_brought_forward = loss_carried
        if profit_before_loss < 0:
            loss_created = -profit_before_loss
            loss_used = 0
            profit_after_losses = 0
            loss_carried_forward = loss_brought_forward + loss_created
        else:
            loss_created = 0
            loss_used = min(loss_brought_forward, profit_before_loss)
            profit_after_losses = profit_before_loss - loss_used
            loss_carried_forward = loss_brought_forward - loss_used

        if kind == "custom":
            calc = estimate_custom_tax(
                profit_after_losses, custom_rate, custom_allowance
            )
            tax = calc
            allowance_applied = calc.get("allowance_applied", 0)
            taxable_profit = max(0, profit_after_losses - allowance_applied)
            rate_label = f"{custom_rate}% custom rate"
            tax_name = custom_name
        else:
            tax = estimate_uk_tax(profit_after_losses, base_rate)
            allowance_applied = 0
            taxable_profit = profit_after_losses
            rate_label = TAX_RATE_SHORT_LABELS.get(
                base_rate, TAX_RATE_SHORT_LABELS["20"]
            )
            tax_name = info["tax_name"]
        profit_after_tax = (
            profit_before_loss - tax["total_tax"]
            if profit_before_loss > 0
            else profit_before_loss
        )

    return {
        "profile": profile_key,
        "profile_label": info["label"],
        "profile_short_label": info["short_label"],
        "jurisdiction": info["jurisdiction"],
        "tax_kind": kind,
        "tax_enabled": kind in ("uk", "custom"),
        "tax_name": tax_name,
        "year_mode": info["year_mode"],
        "year_hint": info["year_note"],
        "export_title": info["export_title"],
        "year_start": year_start,
        "year_label": tax_profile_year_label(profile_key, year_start),
        "year_slug": tax_profile_year_slug(profile_key, year_start),
        "start": start,
        "end": end,
        "year_options": tax_profile_year_options(
            db, profile_key, year_start, today
        ),
        "base_rate": base_rate,
        "rate_label": rate_label,
        "custom_tax_rate": custom_rate,
        "custom_tax_allowance_cents": custom_allowance,
        "custom_tax_name": custom_name,
        "allowance_applied": allowance_applied,
        "turnover": turnover,
        "allowable_expenses": allowable_expenses,
        "profit_before_loss": profit_before_loss,
        "loss_brought_forward": loss_brought_forward,
        "loss_used": loss_used,
        "loss_created": loss_created,
        "loss_carried_forward": loss_carried_forward,
        "taxable_profit": taxable_profit,
        "income_tax": tax["income_tax"],
        "class4_nic": tax["class4_nic"],
        "total_tax": tax["total_tax"],
        "profit_after_tax": profit_after_tax,
        "is_loss": profit_before_loss < 0,
    }


def compute_tax_estimate(
    db: sqlite3.Connection,
    year_start: int,
    base_rate: str,
    today: date | None = None,
) -> dict:
    """Estimate UK tax for one UK tax year (default UK profile wrapper)."""
    return compute_tax_for_profile(
        db,
        year_start,
        {"tax_profile": "uk", "tax_base_rate": str(base_rate)},
        today,
    )


def tax_year_label(start_year: int) -> str:
    return f"{start_year}/{str(start_year + 1)[-2:]}"


def export_period_options(
    db: sqlite3.Connection,
    today: date | None = None,
    profile_key: str = "uk",
) -> list[dict]:
    profile_key = normalize_tax_profile(profile_key)
    info = tax_profile_info(profile_key)
    today = today or date.today()
    current = tax_profile_current_year_start(profile_key, today)
    is_calendar = info["year_mode"] == "calendar"
    options = []
    for year in tax_profile_year_options(db, profile_key, current, today):
        if year == current:
            suffix = "this year" if is_calendar else "this tax year"
        elif year == current - 1:
            suffix = "last year" if is_calendar else "last tax year"
        else:
            suffix = "year" if is_calendar else "tax year"
        options.append(
            {
                "value": f"year:{year}",
                "label": f"{tax_profile_year_label(profile_key, year)} — {suffix}",
                "start_year": year,
            }
        )
    options.append({"value": "all", "label": "All time", "start_year": None})
    options.append({"value": "custom", "label": "Custom date range", "start_year": None})
    return options


def resolve_export_period(
    args,
    today: date | None = None,
    db: sqlite3.Connection | None = None,
    profile_key: str = "uk",
) -> dict:
    profile_key = normalize_tax_profile(profile_key)
    info = tax_profile_info(profile_key)
    today = today or date.today()
    current = tax_profile_current_year_start(profile_key, today)
    term = (args.get("term") or "").strip()
    raw_year = (args.get("year") or "").strip()
    if not term and raw_year.isdigit():
        term = f"year:{int(raw_year)}"

    if not term and db is not None:
        claimed = False
        start, end = tax_profile_year_bounds(profile_key, current)
        if db.execute(
            "SELECT (SELECT COUNT(*) FROM orders WHERE order_date BETWEEN ? AND ?) + "
            "(SELECT COUNT(*) FROM expenses WHERE expense_date BETWEEN ? AND ?) + "
            "(SELECT COUNT(*) FROM payments WHERE payment_date BETWEEN ? AND ?)",
            (
                start.isoformat(),
                end.isoformat(),
                start.isoformat(),
                end.isoformat(),
                start.isoformat(),
                end.isoformat(),
            ),
        ).fetchone()[0]:
            claimed = True
        if not claimed:
            row = db.execute(
                "SELECT MAX(d) AS d FROM ("
                "SELECT order_date AS d FROM orders "
                "UNION ALL SELECT expense_date AS d FROM expenses "
                "UNION ALL SELECT payment_date AS d FROM payments)"
            ).fetchone()
            if row and row["d"]:
                try:
                    term = (
                        "year:"
                        + str(
                            tax_profile_year_for_date(
                                profile_key, date.fromisoformat(row["d"])
                            )
                        )
                    )
                except ValueError:
                    term = f"year:{current}"
        if not term:
            term = f"year:{current}"
    if not term:
        term = f"year:{current}"

    if term.startswith("year:"):
        try:
            year = int(term.split(":", 1)[1])
        except ValueError:
            year = current
        if year < 2000 or year > 2100:
            year = current
        start, end = tax_profile_year_bounds(profile_key, year)
        label = tax_profile_year_label(profile_key, year)
        slug = tax_profile_year_slug(profile_key, year)
        year_word = "Year" if info["year_mode"] == "calendar" else "Tax year"
        return {
            "key": "year",
            "term": f"year:{year}",
            "tax_year": year,
            "start": start,
            "end": end,
            "label": label,
            "description": f"{year_word} {label}",
            "slug": slug,
            "date_from": start,
            "date_to": end,
        }

    order_by = "order_date, id"
    if term == "all":
        date_from = date_to = None
        if db is not None:
            first = db.execute(
                "SELECT MIN(d) AS d FROM ("
                "SELECT order_date AS d FROM orders "
                "UNION ALL SELECT expense_date AS d FROM expenses "
                "UNION ALL SELECT payment_date AS d FROM payments)"
            ).fetchone()
            last = db.execute(
                "SELECT MAX(d) AS d FROM ("
                "SELECT order_date AS d FROM orders "
                "UNION ALL SELECT expense_date AS d FROM expenses "
                "UNION ALL SELECT payment_date AS d FROM payments)"
            ).fetchone()
            try:
                if first and first["d"]:
                    date_from = date.fromisoformat(first["d"])
                if last and last["d"]:
                    date_to = date.fromisoformat(last["d"])
            except ValueError:
                date_from = date_to = None
        return {
            "key": "all",
            "term": "all",
            "tax_year": None,
            "start": None,
            "end": None,
            "label": "All time",
            "description": "All time",
            "slug": "all-time",
            "date_from": date_from,
            "date_to": date_to,
        }

    raw_from = (args.get("from") or "").strip()
    raw_to = (args.get("to") or "").strip()
    if not raw_from or not raw_to:
        raise ValueError("Custom export dates must include both a from and to date.")
    try:
        start = parse_iso_date(raw_from, label="From date")
        end = parse_iso_date(raw_to, label="To date")
    except ValueError as exc:
        raise ValueError("Custom export dates must be valid dates.") from exc
    if start > end:
        start, end = end, start
    return {
        "key": "custom",
        "term": "custom",
        "tax_year": None,
        "start": start,
        "end": end,
        "label": "Custom range",
        "description": "Custom date range",
        "slug": f"{start.isoformat()}-to-{end.isoformat()}",
        "date_from": start,
        "date_to": end,
    }

def build_tax_export_data(
    db: sqlite3.Connection,
    period: dict,
    shop_settings: dict,
    upload_dir: Path,
    today: date | None = None,
) -> dict:
    summary = compute_summary(db, period["start"], period["end"])
    currency = shop_settings.get("currency", "£")
    profile_key = normalize_tax_profile(shop_settings.get("tax_profile"))
    info = tax_profile_info(profile_key)
    kind = info["kind"]
    base_rate = str(shop_settings.get("tax_base_rate", "20"))
    if base_rate not in TAX_RATE_VALUES:
        base_rate = "20"
    custom_rate, custom_allowance, custom_name = custom_tax_settings(shop_settings)

    if period["tax_year"] is not None:
        tax = compute_tax_for_profile(db, period["tax_year"], shop_settings, today)
        if kind == "uk":
            tax_basis_note = (
                "UK tax-year estimate; earlier trading losses are carried forward against "
                "later profits. Estimate only — check all figures and calculations yourself "
                "before submitting anything."
            )
        elif kind == "custom":
            tax_basis_note = (
                f"Custom estimate: {custom_rate}% applied after a "
                f"{format_money(custom_allowance, currency)} annual allowance and "
                "carried-forward losses; calendar year. Estimate only — check all figures "
                "and calculations yourself before submitting anything."
            )
        else:
            tax_basis_note = (
                f"{info['label']} — profit & loss only; no tax is calculated. "
                "Check all figures yourself before submitting anything."
            )
    else:
        profit = summary["left_over"]
        if kind == "uk":
            calc = estimate_uk_tax(max(0, profit), base_rate)
            tax = {
                "taxable_profit": max(0, profit),
                "income_tax": calc["income_tax"],
                "class4_nic": calc["class4_nic"],
                "total_tax": calc["total_tax"],
                "profit_after_tax": profit - calc["total_tax"] if profit > 0 else profit,
                "allowance_applied": 0,
                "rate_label": TAX_RATE_SHORT_LABELS.get(
                    base_rate, TAX_RATE_SHORT_LABELS["20"]
                ),
                "tax_name": info["tax_name"],
            }
            tax_basis_note = (
                "Indicative UK tax on this period's profit (not a full UK tax-year "
                "computation; prior-year losses are not included). Estimate only — check "
                "all figures and calculations yourself before submitting anything."
            )
        elif kind == "custom":
            calc = estimate_custom_tax(max(0, profit), custom_rate, custom_allowance)
            tax = {
                "taxable_profit": max(
                    0, profit - calc.get("allowance_applied", 0)
                ),
                "income_tax": calc["income_tax"],
                "class4_nic": 0,
                "total_tax": calc["total_tax"],
                "profit_after_tax": profit - calc["total_tax"] if profit > 0 else profit,
                "allowance_applied": calc.get("allowance_applied", 0),
                "rate_label": f"{custom_rate}% custom rate",
                "tax_name": custom_name,
            }
            tax_basis_note = (
                f"Indicative custom estimate ({custom_rate}%) on this period's profit; "
                "calendar year; prior-period losses are not included. Estimate only — "
                "check all figures and calculations yourself before submitting anything."
            )
        else:
            tax = {
                "taxable_profit": 0,
                "income_tax": 0,
                "class4_nic": 0,
                "total_tax": 0,
                "profit_after_tax": profit,
                "allowance_applied": 0,
                "rate_label": "No tax calculation",
                "tax_name": "No tax calculation",
            }
            tax_basis_note = (
                f"{info['label']} — profit & loss only; no tax is calculated. Check "
                "all figures yourself before submitting anything."
            )
        tax = {
            **tax,
            "profile": profile_key,
            "profile_label": info["label"],
            "tax_kind": kind,
            "tax_enabled": kind in ("uk", "custom"),
            "tax_name": tax.get("tax_name", info["tax_name"]),
            "year_hint": info["year_note"],
            "export_title": info["export_title"],
            "year_label": period["label"],
            "year_slug": period["slug"],
            "base_rate": base_rate,
            "rate_label": tax["rate_label"],
            "custom_tax_rate": custom_rate,
            "custom_tax_allowance_cents": custom_allowance,
            "custom_tax_name": custom_name,
            "turnover": summary["turnover"],
            "allowable_expenses": summary["total_expenses"],
            "profit_before_loss": profit,
            "loss_brought_forward": 0,
            "loss_used": 0,
            "taxable_profit": tax["taxable_profit"],
            "income_tax": tax["income_tax"],
            "class4_nic": tax["class4_nic"],
            "total_tax": tax["total_tax"],
            "profit_after_tax": tax["profit_after_tax"],
            "loss_carried_forward": max(0, -profit),
            "is_loss": profit < 0,
        }

    rate_label = tax.get("rate_label", "No tax calculation")

    where, params = date_filter("order_date", period["start"], period["end"])
    orders = [
        dict(row)
        for row in db.execute(
            f"SELECT * FROM orders{where} ORDER BY order_date, id", params
        ).fetchall()
    ]
    for order in orders:
        order["net_cents"] = order_net_cents(order)
        order["left_cents"] = order["net_cents"] - order["shipping_cents"] - order["fees_cents"]
        order["status"] = order.get("status") or "paid"
        order["status_label"] = order_status_label(order)
        order["date"] = order["order_date"]
    ewhere, eparams = date_filter("expense_date", period["start"], period["end"])
    expenses = [
        dict(row)
        for row in db.execute(
            f"SELECT * FROM expenses{ewhere} ORDER BY expense_date, id", eparams
        ).fetchall()
    ]
    category_labels = {cat["key"]: cat["label"] for cat in list_categories(db)}
    for expense in expenses:
        expense["category_label"] = category_labels.get(expense["category"], "Other")
        expense["date"] = expense["expense_date"]
        expense["receipt_missing"] = int(expense.get("receipt_missing") or 0)

    payment_where, payment_params = date_filter("payment_date", period["start"], period["end"])
    payments = [
        dict(row)
        for row in db.execute(
            f"SELECT * FROM payments{payment_where} ORDER BY payment_date, id",
            payment_params,
        ).fetchall()
    ]
    for payment in payments:
        payment["date"] = payment["payment_date"]
        payment["kind_label"] = PAYMENT_KINDS.get(payment.get("kind"), "Other")

    order_files = list_attachments_for(db, "order", {o["id"] for o in orders})
    expense_files = list_attachments_for(db, "expense", {e["id"] for e in expenses})
    for order in orders:
        order["attachments"] = order_files.get(order["id"], [])
    for expense in expenses:
        expense["attachments"] = expense_files.get(expense["id"], [])

    invoices: list[dict] = []
    for order in orders:
        for file in order["attachments"]:
            invoices.append(
                {
                    "entity": "order",
                    "entity_label": "Order",
                    "entity_id": order["id"],
                    "date": order["order_date"],
                    "name": order["name"],
                    "filename": file["filename"],
                    "stored_name": file["stored_name"],
                    "size": file["size"],
                    "source_path": Path(upload_dir) / file["stored_name"],
                }
            )
    for expense in expenses:
        for file in expense["attachments"]:
            invoices.append(
                {
                    "entity": "expense",
                    "entity_label": "Expense",
                    "entity_id": expense["id"],
                    "date": expense["expense_date"],
                    "name": expense["name"],
                    "filename": file["filename"],
                    "stored_name": file["stored_name"],
                    "size": file["size"],
                    "source_path": Path(upload_dir) / file["stored_name"],
                }
            )

    date_from = period.get("date_from")
    date_to = period.get("date_to")
    if period["key"] == "all":
        dates = [o["order_date"] for o in orders] + [e["expense_date"] for e in expenses]
        if dates:
            date_from = date.fromisoformat(min(dates))
            date_to = date.fromisoformat(max(dates))

    notes = [
        f"Tax basis: {tax_basis_note}",
        f"Market / tax profile: {tax.get('profile_label', info['label'])} — {rate_label}.",
        "Expense categories: Materials, Equipment, Packaging, Platform + Shipping, Marketing, Other.",
        TAX_RESPONSIBILITY_NOTE,
    ]
    if summary.get("payment_mixed_currencies"):
        notes.insert(
            2,
            "Warning: payment rows use multiple currencies ("
            + ", ".join(summary.get("payment_currencies", []))
            + "); totals add them together without conversion.",
        )
    return {
        "business_name": shop_settings.get("business_name", "My shop"),
        "currency": currency,
        "period_label": period["label"],
        "period_slug": period["slug"],
        "date_from": date_from,
        "date_to": date_to,
        "generated_at": datetime.now(),
        "summary": summary,
        "tax": tax,
        "tax_profile": profile_key,
        "year_hint": info["year_note"],
        "export_title": info["export_title"],
        "base_rate": base_rate,
        "rate_label": rate_label,
        "tax_basis_note": tax_basis_note,
        "orders": orders,
        "expenses": expenses,
        "payments": payments,
        "invoices": invoices,
        "notes": notes,
        "format_money": lambda cents: format_money(cents, currency),
    }


def compute_payment_summary(
    db: sqlite3.Connection, start: date | None, end: date | None
) -> dict:
    """Summarise imported platform payments and payouts for a date range."""
    where, params = date_filter("payment_date", start, end)
    rows = [dict(row) for row in db.execute(f"SELECT * FROM payments{where}", params).fetchall()]
    held_statuses = ("pending", "scheduled", "in transit", "failed", "cancel")

    def is_held(status: str) -> bool:
        text = (status or "").strip().lower().replace("_", " ")
        return any(word in text for word in held_statuses)

    def is_dead(status: str) -> bool:
        text = (status or "").strip().lower().replace("_", " ")
        return "failed" in text or "cancel" in text

    non_payouts = [row for row in rows if (row.get("kind") or "other") != "payout"]
    payouts = [row for row in rows if (row.get("kind") or "other") == "payout"]

    # Etsy's direct-checkout export only includes card processing fees; other
    # Etsy selling fees show up as the gap between all order-payment net
    # amounts and all executed bank deposits. Use the full imported dataset to
    # work out that share, then apportion it by net payments in the period so
    # a monthly view does not mistake deposit timing for fees.
    all_rows = [
        dict(row)
        for row in db.execute(
            "SELECT platform, kind, net_cents, status FROM payments"
        ).fetchall()
    ]
    global_stats: dict[str, dict[str, int]] = {}
    for row in all_rows:
        platform = (row.get("platform") or "Other").strip().casefold()
        stat = global_stats.setdefault(
            platform,
            {
                "non_net": 0,
                "payout_net": 0,
                "payout_count": 0,
                "payout_executed_count": 0,
                "non_count": 0,
            },
        )
        if (row.get("kind") or "other") == "payout":
            stat["payout_count"] += 1
            if not is_held(row.get("status") or ""):
                stat["payout_net"] += int(row.get("net_cents") or 0)
                stat["payout_executed_count"] += 1
        else:
            stat["non_count"] += 1
            stat["non_net"] += int(row.get("net_cents") or 0)
    etsy_global = global_stats.get("etsy", {})
    etsy_other_total = 0
    if (
        etsy_global.get("non_net", 0) > 0
        and etsy_global.get("payout_executed_count", 0) > 0
    ):
        etsy_other_total = max(
            0, etsy_global["non_net"] - etsy_global["payout_net"]
        )

    # Group by platform so Etsy's payment-account fees and Shopify's payout
    # fees are understood separately and never counted as extra sales.
    groups: dict[str, dict[str, list[dict]]] = {}
    for row in rows:
        platform = (row.get("platform") or "Other").strip() or "Other"
        bucket = groups.setdefault(platform.casefold(), {"non": [], "payout": []})
        if (row.get("kind") or "other") == "payout":
            bucket["payout"].append(row)
        else:
            bucket["non"].append(row)

    fees_by_platform: dict[str, int] = {}
    payment_other_fees = 0
    payment_export_fees = 0
    processing_fees_total = 0
    payout_fees_total = 0
    platform_balance = 0
    for platform, bucket in groups.items():
        non = bucket["non"]
        payout_rows = bucket["payout"]
        txn_fees = -sum(int(r.get("fee_cents") or 0) for r in non)
        payout_fees = -sum(
            int(r.get("fee_cents") or 0)
            for r in payout_rows
            if not is_dead(r.get("status") or "")
        )
        processing_fees_total += max(0, txn_fees)
        payout_fees_total += max(0, payout_fees)
        effective_fees = payout_fees if payout_fees > 0 else txn_fees
        executed_payout = sum(
            int(r.get("net_cents") or 0)
            for r in payout_rows
            if not is_held(r.get("status") or "")
        )
        non_net = sum(int(r.get("net_cents") or 0) for r in non)
        other_fees = 0
        if platform == "etsy" and non and etsy_other_total and etsy_global.get("non_net", 0) > 0:
            other_fees = (
                non_net * etsy_other_total + etsy_global["non_net"] // 2
            ) // etsy_global["non_net"]
        payment_other_fees += other_fees
        if non:
            payment_export_fees += max(0, txn_fees) + other_fees
            platform_balance += max(0, non_net - other_fees - executed_payout)
        fees_by_platform[platform] = max(0, effective_fees + other_fees)

    payment_net = sum(int(row.get("net_cents") or 0) for row in non_payouts)
    payment_currencies = sorted(
        {
            str(row.get("currency") or "").strip().upper()
            for row in rows
            if str(row.get("currency") or "").strip()
        }
    )
    return {
        "payment_count": len(rows),
        "payment_currencies": payment_currencies,
        "payment_mixed_currencies": len(payment_currencies) > 1,
        "payment_turnover": sum(int(row.get("amount_cents") or 0) for row in non_payouts),
        "payment_fees": sum(int(row.get("fee_cents") or 0) for row in non_payouts),
        "payment_net": payment_net,
        "payment_net_after_fees": payment_net - payment_other_fees,
        "payment_platform_balance": platform_balance,
        "payment_processing_fees": processing_fees_total,
        "payout_fees": payout_fees_total,
        "payment_other_fees": payment_other_fees,
        "payment_export_fees": payment_export_fees,
        "payment_total_fees": sum(fees_by_platform.values()),
        "payment_fees_by_platform": fees_by_platform,
        "payout_count": len(payouts),
        "payout_total": sum(
            int(row.get("net_cents") or 0)
            for row in payouts
            if not is_held(row.get("status") or "")
        ),
        "payout_pending": sum(
            int(row.get("net_cents") or 0)
            for row in payouts
            if is_held(row.get("status") or "")
        ),
    }


def compute_summary(db: sqlite3.Connection, start: date | None, end: date | None) -> dict:
    where, params = date_filter("order_date", start, end)
    row = db.execute(
        f"""
        SELECT
            COALESCE(SUM(CASE WHEN lower(COALESCE(status, 'paid')) = 'cancelled' THEN 0 ELSE 1 END), 0) AS n,
            COALESCE(SUM(CASE
                WHEN lower(COALESCE(status, 'paid')) = 'cancelled' THEN 0
                WHEN total_cents > COALESCE(refund_cents, 0)
                    THEN total_cents - COALESCE(refund_cents, 0)
                ELSE 0
            END), 0) AS turnover,
            COALESCE(SUM(CASE WHEN lower(COALESCE(status, 'paid')) != 'cancelled'
                              THEN COALESCE(refund_cents, 0) ELSE 0 END), 0) AS refunded,
            COALESCE(SUM(CASE WHEN lower(COALESCE(status, 'paid')) = 'cancelled'
                              THEN 1 ELSE 0 END), 0) AS cancelled_count,
            COALESCE(SUM(shipping_cents), 0) AS shipping,
            COALESCE(SUM(fees_cents), 0) AS fees
        FROM orders{where}
        """,
        params,
    ).fetchone()

    order_count = int(row["n"])
    turnover = int(row["turnover"])
    refunded_total = int(row["refunded"])
    cancelled_count = int(row["cancelled_count"])
    order_shipping = int(row["shipping"])
    order_fees = int(row["fees"])

    ewhere, eparams = date_filter("e.expense_date", start, end)
    category_rows = db.execute(
        f"""
        SELECT e.category AS category,
               COALESCE(c.bucket, 'other') AS bucket,
               COALESCE(SUM(e.amount_cents), 0) AS total
          FROM expenses e
          LEFT JOIN expense_categories c ON c.key = e.category
          {ewhere}
         GROUP BY e.category, c.bucket
        """,
        eparams,
    ).fetchall()

    bucket_totals = {bucket: 0 for bucket in CATEGORY_BUCKETS}
    by_category: dict[str, dict] = {}
    for row in category_rows:
        bucket = row["bucket"] if row["bucket"] in CATEGORY_BUCKETS else "other"
        total = int(row["total"])
        bucket_totals[bucket] += total
        by_category[row["category"]] = {"bucket": bucket, "total": total}

    materials = bucket_totals["materials"]
    equipment = bucket_totals["equipment"]
    packaging = bucket_totals["packaging"]
    platform_total = bucket_totals["platform"]
    marketing = bucket_totals["marketing"]
    other = bucket_totals["other"]

    def platform_builtin_total(key: str) -> int:
        item = by_category.get(key)
        if item and item["bucket"] == "platform":
            return item["total"]
        return 0

    subscriptions = platform_builtin_total("subscription")
    platform_shipping = platform_builtin_total("shipping")
    platform_bills = platform_builtin_total("platform_bill")
    platform_other = (
        platform_total - subscriptions - platform_shipping - platform_bills
    )

    # Order fees are already included once per order. Payment/payout exports
    # can add fees the order export does not carry (Etsy selling fees and
    # Shopify payout fees); only the uncovered remainder is added as expenses.
    order_fee_rows = db.execute(
        f"SELECT platform, COALESCE(SUM(fees_cents), 0) AS fees FROM orders{where} GROUP BY platform",
        params,
    ).fetchall()
    order_fees_by_platform: dict[str, int] = {}
    for row in order_fee_rows:
        key = str(row["platform"] or "").strip().casefold()
        order_fees_by_platform[key] = (
            order_fees_by_platform.get(key, 0) + int(row["fees"] or 0)
        )
    payment_summary = compute_payment_summary(db, start, end)
    platform_extra_fees = 0
    platform_extra_fee_details: dict[str, int] = {}
    for platform, fee_total in payment_summary.get("payment_fees_by_platform", {}).items():
        already_counted = order_fees_by_platform.get(platform, 0)
        extra = max(0, fee_total - already_counted)
        if extra:
            platform_extra_fee_details[platform.title()] = extra
            platform_extra_fees += extra

    logged_expenses = sum(bucket_totals.values())
    order_costs = order_shipping + order_fees
    total_expenses = order_costs + logged_expenses + platform_extra_fees
    left_over = turnover - total_expenses
    order_left = turnover - order_costs
    avg_order = (turnover + order_count // 2) // order_count if order_count else 0
    margin = (left_over / turnover * 100.0) if turnover > 0 else None
    payment_summary.pop("payment_fees_by_platform", None)

    return {
        "order_count": order_count,
        "turnover": turnover,
        "refunded_total": refunded_total,
        "cancelled_count": cancelled_count,
        **payment_summary,
        "platform_extra_fees": platform_extra_fees,
        "platform_extra_fee_details": platform_extra_fee_details,
        "order_shipping": order_shipping,
        "order_fees": order_fees,
        "order_costs": order_costs,
        "order_left": order_left,
        "materials": materials,
        "equipment": equipment,
        "packaging": packaging,
        "subscriptions": subscriptions,
        "platform_shipping": platform_shipping,
        "platform_bills": platform_bills,
        "platform_other": platform_other,
        "platform_total": platform_total,
        "marketing": marketing,
        "other": other,
        "logged_expenses": logged_expenses,
        "total_expenses": total_expenses,
        "left_over": left_over,
        "avg_order": avg_order,
        "margin": margin,
    }


# ---------------------------------------------------------------------------
# Upload handling
# ---------------------------------------------------------------------------


def clean_upload_filename(raw: str | None) -> str:
    name = (raw or "").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f").strip()
    if not name:
        return ""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        return name[:160]
    ext = "." + ext.lower()
    stem = stem.strip(" .") or "file"
    max_stem = max(1, 160 - len(ext))
    return stem[:max_stem] + ext


def magic_ok(kind: str, data: bytes) -> bool:
    if kind == "pdf":
        return data.startswith(b"%PDF-")
    if kind == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "jpg":
        return data.startswith(b"\xff\xd8\xff")
    if kind == "gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if kind == "webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if kind == "text":
        if b"\x00" in data[:8192]:
            return False
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return False
        return True
    return False


def validate_uploads(files, config) -> tuple[list[dict], list[str]]:
    selected = [item for item in files if item and item.filename]
    if not selected:
        return [], []
    max_files = int(config["MAX_FILES_PER_UPLOAD"])
    if len(selected) > max_files:
        return [], [f"Attach at most {max_files} files at a time."]

    max_bytes = int(config["MAX_UPLOAD_BYTES"])
    validated: list[dict] = []
    errors: list[str] = []
    allowed_list = "PDF, PNG, JPG, WEBP, GIF, CSV or TXT"

    for item in selected:
        original = clean_upload_filename(item.filename)
        if not original:
            errors.append("One of the selected files has no usable filename.")
            continue
        ext = Path(original).suffix.lower()
        if ext not in ALLOWED_UPLOADS:
            errors.append(f"“{original}” is not an allowed file type. Use {allowed_list}.")
            continue
        data = item.stream.read(max_bytes + 1)
        if not data:
            errors.append(f"“{original}” is empty.")
            continue
        if len(data) > max_bytes:
            errors.append(
                f"“{original}” is larger than {format_filesize(max_bytes)}."
            )
            continue
        mime, kind = ALLOWED_UPLOADS[ext]
        if not magic_ok(kind, data):
            errors.append(f"“{original}” does not look like a valid {ext.lstrip('.').upper()} file.")
            continue
        validated.append(
            {
                "filename": original,
                "ext": ext,
                "mime": mime,
                "size": len(data),
                "data": data,
            }
        )
    return validated, errors


def save_uploads(
    db: sqlite3.Connection,
    upload_dir: Path,
    entity_type: str,
    entity_id: int,
    validated: list[dict],
) -> list[Path]:
    saved: list[Path] = []
    now = utc_now_iso()
    with data_lock():
        try:
            for item in validated:
                stored_name = f"{uuid.uuid4().hex}{item['ext']}"
                path = upload_dir / stored_name
                with open(path, "xb") as handle:
                    handle.write(item["data"])
                saved.append(path)
                db.execute(
                    """
                    INSERT INTO attachments
                        (entity_type, entity_id, filename, stored_name, mime, size, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entity_type,
                        entity_id,
                        item["filename"],
                        stored_name,
                        item["mime"],
                        item["size"],
                        now,
                    ),
                )
        except Exception:
            for path in saved:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
    return saved


def delete_upload_file(upload_dir: Path, stored_name: str) -> None:
    # Stored names are generated, but guard against anything path-like anyway.
    if not stored_name or Path(stored_name).name != stored_name:
        return
    with data_lock():
        try:
            (upload_dir / stored_name).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            current_app.logger.warning("Could not remove upload %s", stored_name)


def list_attachments_for(
    db: sqlite3.Connection, entity_type: str, entity_ids: set[int]
) -> dict[int, list[dict]]:
    result: dict[int, list[dict]] = {}
    if not entity_ids:
        return result
    rows = db.execute(
        "SELECT * FROM attachments WHERE entity_type = ? ORDER BY id", (entity_type,)
    ).fetchall()
    for row in rows:
        if row["entity_id"] in entity_ids:
            result.setdefault(row["entity_id"], []).append(dict(row))
    return result


def attachments_for_entity(
    db: sqlite3.Connection, entity_type: str, entity_id: int
) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM attachments WHERE entity_type = ? AND entity_id = ? ORDER BY id",
        (entity_type, entity_id),
    ).fetchall()
    return [dict(row) for row in rows]


def platform_suggestions(db: sqlite3.Connection) -> list[str]:
    existing = [
        row["platform"]
        for row in db.execute(
            "SELECT platform FROM orders WHERE platform != '' "
            "UNION SELECT platform FROM payments WHERE platform != '' "
            "ORDER BY platform COLLATE NOCASE"
        ).fetchall()
        if row["platform"]
    ]
    seen = {p.casefold() for p in existing}
    combined = list(existing)
    for platform in DEFAULT_PLATFORMS:
        if platform.casefold() not in seen:
            combined.append(platform)
            seen.add(platform.casefold())
    return combined


# ---------------------------------------------------------------------------
# Form parsing
# ---------------------------------------------------------------------------


def order_form_from_row(row) -> dict:
    return {
        "order_date": row["order_date"],
        "name": row["name"],
        "platform": row["platform"],
        "total": money_to_input(row["total_cents"]),
        "shipping": money_to_input(row["shipping_cents"]),
        "fees": money_to_input(row["fees_cents"]),
        "status": row["status"] if row["status"] in ORDER_STATUSES else "paid",
        "refund": money_to_input(row["refund_cents"] or 0),
        "notes": row["notes"],
    }


def expense_form_from_row(row) -> dict:
    return {
        "expense_date": row["expense_date"],
        "name": row["name"],
        "category": row["category"],
        "amount": money_to_input(row["amount_cents"]),
        "vendor": row["vendor"],
        "notes": row["notes"],
        "receipt_missing": "1" if row["receipt_missing"] else "",
    }


def payment_form_from_row(row) -> dict:
    fee = int(row["fee_cents"] or 0)
    return {
        "payment_date": row["payment_date"],
        "platform": row["platform"],
        "reference": row["reference"],
        "description": row["description"],
        "net": money_to_input(row["net_cents"]),
        "fee": money_to_input(abs(fee)),
        "status": row["status"] or "paid",
        "currency": row["currency"],
    }


def _form_text(name: str, max_length: int) -> str:
    return (request.form.get(name) or "").strip()[:max_length]


def validate_order_form(form: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    parsed = dict(form)

    try:
        parsed["order_date"] = parse_iso_date(form.get("order_date"), label="Date").isoformat()
    except ValueError as exc:
        errors.append(str(exc))

    name = (form.get("name") or "").strip()
    if not name:
        errors.append("Order / customer is required.")
    elif len(name) > 120:
        errors.append("Order / customer must be 120 characters or fewer.")
    parsed["name"] = name

    platform = (form.get("platform") or "").strip()
    if not platform:
        errors.append("Platform is required.")
    elif len(platform) > 60:
        errors.append("Platform must be 60 characters or fewer.")
    parsed["platform"] = platform

    for field, label, required in (
        ("total", "Total price", True),
        ("shipping", "Shipping cost", False),
        ("fees", "Platform fees", False),
    ):
        try:
            cents = parse_money(form.get(field), label=label, required=required)
            parsed[f"{field}_cents"] = cents
        except ValueError as exc:
            errors.append(str(exc))

    status = (form.get("status") or "paid").strip().lower()
    if status not in ORDER_STATUSES:
        errors.append("Choose a valid order status.")
        status = "paid"
    parsed["status"] = status
    refund_cents = 0
    total_cents = parsed.get("total_cents")
    if status == "refunded" and total_cents is not None:
        refund_cents = total_cents
    elif status == "part_refunded":
        try:
            refund_cents = parse_money(form.get("refund"), label="Refund amount", required=False)
        except ValueError as exc:
            errors.append(str(exc))
        if total_cents is not None:
            if refund_cents <= 0:
                errors.append("Enter the refunded amount for a part-refunded order.")
            elif refund_cents > total_cents:
                errors.append("Refund amount cannot be more than the total price.")
    parsed["refund_cents"] = refund_cents

    notes = (form.get("notes") or "").strip()
    if len(notes) > 1000:
        errors.append("Notes must be 1,000 characters or fewer.")
    parsed["notes"] = notes
    return parsed, errors


def validate_expense_form(form: dict, valid_categories: set[str]) -> tuple[dict, list[str]]:
    errors: list[str] = []
    parsed = dict(form)

    try:
        parsed["expense_date"] = parse_iso_date(form.get("expense_date"), label="Date").isoformat()
    except ValueError as exc:
        errors.append(str(exc))

    name = (form.get("name") or "").strip()
    if not name:
        errors.append("Name is required.")
    elif len(name) > 120:
        errors.append("Name must be 120 characters or fewer.")
    parsed["name"] = name

    category = (form.get("category") or "").strip()
    if category not in valid_categories:
        errors.append("Choose a valid category.")
    parsed["category"] = category

    try:
        parsed["amount_cents"] = parse_money(form.get("amount"), label="Cost", required=True)
    except ValueError as exc:
        errors.append(str(exc))

    vendor = (form.get("vendor") or "").strip()
    if len(vendor) > 120:
        errors.append("Where from must be 120 characters or fewer.")
    parsed["vendor"] = vendor

    notes = (form.get("notes") or "").strip()
    if len(notes) > 1000:
        errors.append("Notes must be 1,000 characters or fewer.")
    parsed["notes"] = notes
    parsed["receipt_missing"] = (
        1
        if str(form.get("receipt_missing") or "").strip().lower()
        in ("1", "on", "true", "yes")
        else 0
    )
    return parsed, errors


def validate_payment_form(form: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    parsed = dict(form)

    try:
        parsed["payment_date"] = parse_iso_date(
            form.get("payment_date"), label="Date"
        ).isoformat()
    except ValueError as exc:
        errors.append(str(exc))

    platform = (form.get("platform") or "").strip()
    if not platform:
        errors.append("Platform is required.")
    elif len(platform) > 60:
        errors.append("Platform must be 60 characters or fewer.")
    parsed["platform"] = platform

    reference = (form.get("reference") or "").strip()
    if len(reference) > 120:
        errors.append("Reference must be 120 characters or fewer.")
    parsed["reference"] = reference

    description = (form.get("description") or "").strip()
    if len(description) > 300:
        errors.append("Description must be 300 characters or fewer.")
    parsed["description"] = description

    try:
        net_cents = parse_money(
            form.get("net"), label="Paid in amount", required=True
        )
        if net_cents <= 0:
            errors.append("Paid in amount must be more than 0.00.")
        parsed["net_cents"] = net_cents
    except ValueError as exc:
        errors.append(str(exc))
        net_cents = 0
        parsed["net_cents"] = 0

    try:
        fee_cents = parse_money(
            form.get("fee"), label="Fee deducted", required=False
        )
        parsed["fee_cents"] = -fee_cents
        parsed["amount_cents"] = net_cents + fee_cents
    except ValueError as exc:
        errors.append(str(exc))
        parsed["fee_cents"] = 0
        parsed["amount_cents"] = net_cents

    status = (form.get("status") or "paid").strip()[:40] or "paid"
    parsed["status"] = status
    currency = (form.get("currency") or "").strip()[:10].upper()
    parsed["currency"] = currency
    parsed["kind"] = "payout"
    return parsed, errors


def validate_recurring_form(form: dict, valid_categories: set[str]) -> tuple[dict, list[str]]:
    errors: list[str] = []
    parsed = dict(form)
    name = (form.get("name") or "").strip()
    if not name:
        errors.append("Name is required.")
    elif len(name) > 120:
        errors.append("Name must be 120 characters or fewer.")
    parsed["name"] = name
    category = (form.get("category") or "").strip()
    if category not in valid_categories:
        errors.append("Choose a valid category.")
    parsed["category"] = category
    try:
        parsed["amount_cents"] = parse_money(form.get("amount"), label="Cost", required=True)
    except ValueError as exc:
        errors.append(str(exc))
    vendor = (form.get("vendor") or "").strip()
    if len(vendor) > 120:
        errors.append("Where from must be 120 characters or fewer.")
    parsed["vendor"] = vendor
    notes = (form.get("notes") or "").strip()
    if len(notes) > 1000:
        errors.append("Notes must be 1,000 characters or fewer.")
    parsed["notes"] = notes
    raw_day = str(form.get("day_of_month") or "1").strip()
    try:
        day = int(raw_day)
        if day < 1 or day > 28:
            raise ValueError
        parsed["day_of_month"] = day
    except ValueError:
        errors.append("Day of month must be between 1 and 28.")
        parsed["day_of_month"] = 1
    parsed["active"] = (
        1
        if str(form.get("active") or "").strip().lower() in ("1", "on", "true", "yes")
        else 0
    )
    return parsed, errors


def category_pill_for_label(label: str) -> str:
    """A short label for the expense table pill."""
    text = re.sub(r"\s*\([^)]*\)", "", label or "").strip()
    lowered = text.lower()
    if lowered == "platform subscription":
        text = "Subscription"
    elif lowered == "platform shipping charge":
        text = "Platform shipping"
    elif lowered.startswith("platform bill"):
        text = "Platform bill"
    if len(text) > 24:
        text = text[:23].rstrip() + "…"
    return text or "Other"


def make_category_key(db: sqlite3.Connection, label: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (label or "").lower()).strip("_")[:40]
    base = base or "category"
    candidate = base
    counter = 2
    while db.execute(
        "SELECT 1 FROM expense_categories WHERE key = ?", (candidate,)
    ).fetchone():
        suffix = f"_{counter}"
        candidate = base[: 40 - len(suffix)] + suffix
        counter += 1
    return candidate


def validate_category_form(form: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    parsed = dict(form)

    label = (form.get("label") or "").strip()
    if not label:
        errors.append("Category name is required.")
    elif len(label) > 60:
        errors.append("Category name must be 60 characters or fewer.")
    parsed["label"] = label

    bucket = (form.get("bucket") or "").strip()
    if bucket not in CATEGORY_BUCKETS:
        errors.append("Choose a valid totals group.")
    parsed["bucket"] = bucket

    hint = (form.get("hint") or "").strip()
    if len(hint) > 200:
        errors.append("Hint must be 200 characters or fewer.")
    parsed["hint"] = hint
    return parsed, errors


# ---------------------------------------------------------------------------
# Database access
# ---------------------------------------------------------------------------


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db = sqlite3.connect(current_app.config["DB_PATH"], timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 15000")
        g.db = db
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def get_settings() -> dict:
    if "settings" not in g:
        values = dict(DEFAULT_SETTINGS)
        rows = get_db().execute("SELECT key, value FROM settings").fetchall()
        values.update({row["key"]: row["value"] for row in rows})
        g.settings = values
    return g.settings


def list_categories(db: sqlite3.Connection | None = None) -> list[dict]:
    db = db or get_db()
    rows = db.execute(
        """
        SELECT * FROM expense_categories
         ORDER BY CASE WHEN key = 'other' THEN 1 ELSE 0 END,
                  sort_order, label COLLATE NOCASE
        """
    ).fetchall()
    return [dict(row) for row in rows]


def get_categories() -> list[dict]:
    if "categories" not in g:
        g.categories = list_categories(get_db())
    return g.categories


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(data_dir: str | Path | None = None, start_scheduler: bool | None = None) -> Flask:
    base_dir = Path(__file__).resolve().parent
    data_path = Path(data_dir or os.environ.get("DATA_DIR") or (base_dir / "data")).resolve()

    app = Flask(__name__)
    app.config.update(
        DATA_DIR=data_path,
        UPLOAD_DIR=data_path / "uploads",
        BACKUP_DIR=data_path / "backups",
        EXPORT_DIR=data_path / "exports",
        IMPORT_DIR=data_path / "imports",
        DB_PATH=data_path / "ledger.db",
        MAX_CONTENT_LENGTH=64 * 1024 * 1024,
        MAX_UPLOAD_BYTES=10 * 1024 * 1024,
        MAX_FILES_PER_UPLOAD=5,
        SESSION_COOKIE_NAME="numden_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )

    _init_storage(app)

    # Automatic local safety backup on launch when anything has changed since
    # the last backup (at most once a day). The monthly reminder still runs.
    if os.environ.get("DISABLE_AUTO_BACKUP") != "1":
        try:
            try:
                auto_interval = int(os.environ.get("AUTO_BACKUP_INTERVAL_DAYS", "1"))
            except ValueError:
                auto_interval = 1
            auto_archive = maybe_backup(
                app.config["DB_PATH"],
                app.config["UPLOAD_DIR"],
                app.config["BACKUP_DIR"],
                interval_days=max(1, auto_interval),
            )
            if auto_archive is not None:
                app.logger.info("Automatic backup created: %s", auto_archive.name)
        except Exception:
            app.logger.exception("Automatic startup backup failed")

    # -- request lifecycle --------------------------------------------------

    @app.before_request
    def before_request():
        profile_key = "uk"
        try:
            request_settings = get_settings()
            default_period = request_settings.get("default_period", "last_30_days")
            profile_key = normalize_tax_profile(request_settings.get("tax_profile"))
        except Exception:
            default_period = "last_30_days"
        g.period = resolve_period(
            request.args, default_key=default_period, profile_key=profile_key
        )
        if request.endpoint not in ("setup", "static", "healthz"):
            if get_settings().get("setup_complete") != "1":
                return redirect(url_for("setup"))
        if request.method == "POST":
            expected = session.get("_csrf")
            sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
            if (
                not expected
                or not sent
                or not hmac.compare_digest(str(sent), str(expected))
            ):
                abort(
                    400,
                    description=(
                        "Your session token was missing or expired. Go back, reload the page "
                        "and try again."
                    ),
                )

    @app.teardown_appcontext
    def teardown_db(_exc=None):
        close_db()

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if response.mimetype == "text/html":
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                "script-src 'self'; font-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'none'",
            )
        return response

    def csrf_token() -> str:
        token = session.get("_csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf"] = token
        return token

    @app.template_filter("money")
    def money_filter(cents) -> str:
        return format_money(int(cents or 0), get_settings()["currency"])

    @app.template_filter("pretty_date")
    def pretty_date_filter(value) -> str:
        try:
            return date.fromisoformat(str(value)).strftime("%d %b %Y")
        except (TypeError, ValueError):
            return str(value)

    @app.template_filter("datetime_local")
    def datetime_local_filter(value) -> str:
        if isinstance(value, datetime):
            moment = value
        elif isinstance(value, (int, float)):
            moment = datetime.fromtimestamp(value).astimezone()
        else:
            try:
                moment = datetime.fromisoformat(str(value))
            except (TypeError, ValueError):
                return str(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone().strftime("%d %b %Y, %H:%M")

    @app.template_filter("filesize")
    def filesize_filter(value) -> str:
        return format_filesize(int(value or 0))

    @app.context_processor
    def inject_globals():
        try:
            fallback_profile = normalize_tax_profile(
                get_settings().get("tax_profile")
            )
        except Exception:
            fallback_profile = "uk"
        period = getattr(g, "period", None) or resolve_period(
            request.args, profile_key=fallback_profile
        )

        def purl(endpoint: str, **kwargs) -> str:
            params = dict(period["query"])
            params.update(kwargs)
            return url_for(endpoint, **params)

        try:
            shop_settings = get_settings()
            if shop_settings.get("theme") not in THEMES:
                shop_settings["theme"] = "vstanced"
            if shop_settings.get("font") not in FONT_OPTIONS:
                shop_settings["font"] = "inter"
        except Exception:
            shop_settings = dict(DEFAULT_SETTINGS)

        latest = None
        try:
            latest = latest_backup(current_app.config["BACKUP_DIR"])
            if latest:
                latest = dict(latest)
                latest["next_due"] = latest["mtime"] + timedelta(
                    days=backup_interval_days()
                )
        except Exception:
            latest = None

        try:
            category_rows = get_categories()
        except Exception:
            category_rows = [
                dict(category, is_builtin=1) for category in DEFAULT_CATEGORIES
            ]
        category_map: dict[str, dict] = {}
        for category in category_rows:
            info = dict(category)
            info["pill"] = category_pill_for_label(category["label"])
            category_map[category["key"]] = info

        backup_reminder = {"due": False, "latest": latest, "age_days": None, "interval_days": backup_interval_days()}
        try:
            backup_reminder = backup_reminder_state(
                get_db(), current_app.config["BACKUP_DIR"], latest
            )
        except Exception:
            pass

        return {
            "settings": shop_settings,
            "app_version": APP_VERSION,
            "csrf_token": csrf_token,
            "purl": purl,
            "period": period,
            "period_query": period["query"],
            "latest_backup": latest,
            "backup_reminder": backup_reminder,
            "categories": category_map,
            "category_label": lambda key: category_map.get(key, {}).get("label", "Other"),
            "category_pill": lambda key: category_map.get(key, {}).get("pill", "Other"),
            "buckets": CATEGORY_BUCKETS,
            "bucket_hints": CATEGORY_BUCKET_HINTS,
            "tax_rate_options": TAX_RATE_OPTIONS,
            "tax_profile_options": TAX_PROFILE_OPTIONS,
            "tax_responsibility_note": TAX_RESPONSIBILITY_NOTE,
            "period_options": [
                (
                    key,
                    "Tax year"
                    if key == "tax_year"
                    and normalize_tax_profile(shop_settings.get("tax_profile")) != "uk"
                    else label,
                )
                for key, label in PERIOD_OPTIONS
            ],
            "order_statuses": ORDER_STATUSES,
            "payment_kinds": PAYMENT_KINDS,
            "themes": THEMES,
            "fonts": FONT_OPTIONS,
            "currency_presets": CURRENCY_PRESETS,
            "upload_accept": UPLOAD_ACCEPT,
            "max_upload_mb": current_app.config["MAX_UPLOAD_BYTES"] // (1024 * 1024),
            "max_files": current_app.config["MAX_FILES_PER_UPLOAD"],
        }

    # -- dashboard ----------------------------------------------------------

    @app.get("/")
    def dashboard():
        db = get_db()
        period = g.period
        summary = compute_summary(db, period["start"], period["end"])
        shop_settings = get_settings()
        tax_profile = normalize_tax_profile(shop_settings.get("tax_profile"))
        tax = compute_tax_for_profile(
            db,
            resolve_tax_year(request.args, profile_key=tax_profile),
            shop_settings,
        )
        where, params = date_filter("order_date", period["start"], period["end"])
        orders = [
            dict(row)
            for row in db.execute(
                f"SELECT * FROM orders{where} ORDER BY order_date DESC, id DESC", params
            ).fetchall()
        ]
        for order in orders:
            order["net_cents"] = order_net_cents(order)
            order["left_cents"] = (
                order["net_cents"] - order["shipping_cents"] - order["fees_cents"]
            )
            order["status"] = order.get("status") or "paid"

        ewhere, eparams = date_filter("expense_date", period["start"], period["end"])
        expenses = [
            dict(row)
            for row in db.execute(
                f"SELECT * FROM expenses{ewhere} ORDER BY expense_date DESC, id DESC",
                eparams,
            ).fetchall()
        ]

        notes = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM notes ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        ]

        order_files = list_attachments_for(db, "order", {o["id"] for o in orders})
        expense_files = list_attachments_for(db, "expense", {e["id"] for e in expenses})

        return render_template(
            "dashboard.html",
            summary=summary,
            orders=orders,
            expenses=expenses,
            notes=notes,
            order_files=order_files,
            expense_files=expense_files,
            tax=tax,
        )

    # -- ledger (search, filters and full view) ----------------------------

    def _ledger_query(args) -> dict:
        q = (args.get("q") or "").strip()[:120]
        kind = (args.get("type") or "all").strip().lower()
        if kind not in ("all", "orders", "expenses", "payments"):
            kind = "all"
        period = resolve_period(
            args,
            default_key="all",
            profile_key=normalize_tax_profile(get_settings().get("tax_profile")),
        )
        platform = (args.get("platform") or "").strip()[:60]
        status = (args.get("status") or "").strip().lower()
        if status not in ORDER_STATUSES:
            status = ""
        category = (args.get("category") or "").strip()[:60]
        receipt = (args.get("receipt") or "").strip().lower()
        if receipt not in ("missing", "with", "none"):
            receipt = ""
        payment_kind = (args.get("ptype") or "").strip().lower()
        if payment_kind not in PAYMENT_KINDS:
            payment_kind = ""
        sort = (args.get("sort") or "newest").strip().lower()
        if sort not in ("newest", "oldest", "amount"):
            sort = "newest"

        db = get_db()
        orders: list[dict] = []
        expenses: list[dict] = []
        payments: list[dict] = []
        pattern = like_pattern(q) if q else ""

        if kind in ("all", "orders"):
            clauses: list[str] = []
            params: list = []
            if period["start"] and period["end"]:
                clauses.append("o.order_date BETWEEN ? AND ?")
                params.extend([period["start"].isoformat(), period["end"].isoformat()])
            if platform:
                clauses.append("lower(o.platform) = lower(?)")
                params.append(platform)
            if status:
                clauses.append("COALESCE(o.status, 'paid') = ?")
                params.append(status)
            if q:
                clauses.append(
                    "(lower(o.name) LIKE ? ESCAPE '\\' OR lower(o.platform) LIKE ? ESCAPE '\\' "
                    "OR lower(o.notes) LIKE ? ESCAPE '\\')"
                )
                params.extend([pattern, pattern, pattern])
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            if sort == "oldest":
                order_by = "o.order_date ASC, o.id ASC"
            elif sort == "amount":
                order_by = (
                    "(CASE WHEN COALESCE(o.status, 'paid') IN ('cancelled', 'refunded') THEN 0 "
                    "WHEN o.total_cents > COALESCE(o.refund_cents, 0) "
                    "THEN o.total_cents - COALESCE(o.refund_cents, 0) ELSE 0 END) DESC, "
                    "o.order_date DESC, o.id DESC"
                )
            else:
                order_by = "o.order_date DESC, o.id DESC"
            for row in db.execute(
                f"SELECT o.* FROM orders o{where} ORDER BY {order_by}", params
            ).fetchall():
                order = dict(row)
                order["net_cents"] = order_net_cents(order)
                order["left_cents"] = (
                    order["net_cents"] - order["shipping_cents"] - order["fees_cents"]
                )
                order["status"] = order.get("status") or "paid"
                order["status_label"] = order_status_label(order)
                orders.append(order)

        if kind in ("all", "expenses"):
            clauses = []
            params = []
            if period["start"] and period["end"]:
                clauses.append("e.expense_date BETWEEN ? AND ?")
                params.extend([period["start"].isoformat(), period["end"].isoformat()])
            if category:
                clauses.append("e.category = ?")
                params.append(category)
            if receipt == "missing":
                clauses.append("COALESCE(e.receipt_missing, 0) = 1")
            elif receipt == "with":
                clauses.append(
                    "EXISTS (SELECT 1 FROM attachments a WHERE a.entity_type = 'expense' AND a.entity_id = e.id)"
                )
            elif receipt == "none":
                clauses.append(
                    "NOT EXISTS (SELECT 1 FROM attachments a WHERE a.entity_type = 'expense' AND a.entity_id = e.id)"
                )
            if q:
                clauses.append(
                    "(lower(e.name) LIKE ? ESCAPE '\\' OR lower(e.vendor) LIKE ? ESCAPE '\\' "
                    "OR lower(e.notes) LIKE ? ESCAPE '\\' "
                    "OR lower(COALESCE(c.label, e.category)) LIKE ? ESCAPE '\\')"
                )
                params.extend([pattern, pattern, pattern, pattern])
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            if sort == "oldest":
                order_by = "e.expense_date ASC, e.id ASC"
            elif sort == "amount":
                order_by = "e.amount_cents DESC, e.expense_date DESC, e.id DESC"
            else:
                order_by = "e.expense_date DESC, e.id DESC"
            for row in db.execute(
                f"SELECT e.* FROM expenses e LEFT JOIN expense_categories c ON c.key = e.category"
                f"{where} ORDER BY {order_by}",
                params,
            ).fetchall():
                expense = dict(row)
                expense["receipt_missing"] = int(expense.get("receipt_missing") or 0)
                expenses.append(expense)

        if kind in ("all", "payments"):
            clauses = []
            params = []
            if period["start"] and period["end"]:
                clauses.append("p.payment_date BETWEEN ? AND ?")
                params.extend([period["start"].isoformat(), period["end"].isoformat()])
            if platform:
                clauses.append("lower(p.platform) = lower(?)")
                params.append(platform)
            if payment_kind:
                clauses.append("p.kind = ?")
                params.append(payment_kind)
            if q:
                clauses.append(
                    "(lower(p.platform) LIKE ? ESCAPE '\\' OR lower(p.kind) LIKE ? ESCAPE '\\' "
                    "OR lower(p.reference) LIKE ? ESCAPE '\\' "
                    "OR lower(p.description) LIKE ? ESCAPE '\\' "
                    "OR lower(p.status) LIKE ? ESCAPE '\\')"
                )
                params.extend([pattern] * 5)
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            if sort == "oldest":
                order_by = "p.payment_date ASC, p.id ASC"
            elif sort == "amount":
                order_by = "ABS(p.net_cents) DESC, p.payment_date DESC, p.id DESC"
            else:
                order_by = "p.payment_date DESC, p.id DESC"
            for row in db.execute(
                f"SELECT p.* FROM payments p{where} ORDER BY {order_by}", params
            ).fetchall():
                payment = dict(row)
                payment["kind_label"] = PAYMENT_KINDS.get(payment.get("kind"), "Other")
                payments.append(payment)

        order_files = list_attachments_for(db, "order", {o["id"] for o in orders})
        expense_files = list_attachments_for(db, "expense", {e["id"] for e in expenses})
        filter_query: dict[str, str] = {}
        if q:
            filter_query["q"] = q
        if kind != "all":
            filter_query["type"] = kind
        filter_query.update(period["query"])
        for key, value in (
            ("platform", platform),
            ("status", status),
            ("category", category),
            ("receipt", receipt),
            ("ptype", payment_kind),
        ):
            if value:
                filter_query[key] = value
        if sort != "newest":
            filter_query["sort"] = sort
        non_payouts = [p for p in payments if p.get("kind") != "payout"]
        payout_rows = [p for p in payments if p.get("kind") == "payout"]

        def payout_held(row) -> bool:
            status_text = (row.get("status") or "").strip().lower().replace("_", " ")
            return any(
                word in status_text
                for word in ("pending", "scheduled", "in transit", "failed", "cancel")
            )

        return {
            "q": q,
            "kind": kind,
            "period": period,
            "platform": platform,
            "status": status,
            "category": category,
            "receipt": receipt,
            "payment_kind": payment_kind,
            "sort": sort,
            "orders": orders,
            "expenses": expenses,
            "payments": payments,
            "order_files": order_files,
            "expense_files": expense_files,
            "filter_query": filter_query,
            "ledger_totals": {
                "turnover": sum(o["net_cents"] for o in orders),
                "order_costs": sum(o["shipping_cents"] + o["fees_cents"] for o in orders),
                "expenses": sum(e["amount_cents"] for e in expenses),
                "receipts_missing": sum(1 for e in expenses if e["receipt_missing"]),
                "payment_turnover": sum(int(p.get("amount_cents") or 0) for p in non_payouts),
                "payment_fees": sum(int(p.get("fee_cents") or 0) for p in non_payouts),
                "payment_net": sum(int(p.get("net_cents") or 0) for p in non_payouts),
                "payout_total": sum(
                    int(p.get("net_cents") or 0)
                    for p in payout_rows
                    if not payout_held(p)
                ),
                "payout_pending": sum(
                    int(p.get("net_cents") or 0)
                    for p in payout_rows
                    if payout_held(p)
                ),
            },
        }

    @app.get("/ledger")
    def ledger():
        data = _ledger_query(request.args)
        db = get_db()
        order_export_query = dict(data["filter_query"], export="orders")
        expense_export_query = dict(data["filter_query"], export="expenses")
        payment_export_query = dict(data["filter_query"], export="payments")
        return render_template(
            "ledger.html",
            **data,
            order_export_query=order_export_query,
            expense_export_query=expense_export_query,
            payment_export_query=payment_export_query,
            platforms=platform_suggestions(db),
            category_list=list_categories(db),
        )

    @app.get("/ledger/export.csv")
    def ledger_export():
        data = _ledger_query(request.args)
        what = (request.args.get("export") or "").strip().lower()
        if what not in ("orders", "expenses", "payments"):
            what = data["kind"] if data["kind"] in ("orders", "expenses", "payments") else "orders"
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\n")
        if what == "orders":
            writer.writerow(
                [
                    "Date",
                    "Order / customer",
                    "Platform",
                    "Status",
                    "Total",
                    "Refund",
                    "Net total",
                    "Shipping",
                    "Fees",
                    "Left over",
                    "Notes",
                    "Files",
                ]
            )
            for order in data["orders"]:
                files = "; ".join(
                    a["filename"] for a in data["order_files"].get(order["id"], [])
                )
                writer.writerow(
                    [
                        order["order_date"],
                        order["name"],
                        order["platform"],
                        order_status_label(order),
                        money_to_input(order["total_cents"]),
                        money_to_input(order.get("refund_cents") or 0),
                        money_to_input(order["net_cents"]),
                        money_to_input(order["shipping_cents"]),
                        money_to_input(order["fees_cents"]),
                        money_to_input(order["left_cents"]),
                        order.get("notes") or "",
                        files,
                    ]
                )
        elif what == "expenses":
            writer.writerow(
                [
                    "Date",
                    "Name",
                    "Category",
                    "Where from",
                    "Cost",
                    "Receipt missing",
                    "Notes",
                    "Files",
                ]
            )
            category_map = {cat["key"]: cat["label"] for cat in get_categories()}
            for expense in data["expenses"]:
                files = "; ".join(
                    a["filename"] for a in data["expense_files"].get(expense["id"], [])
                )
                writer.writerow(
                    [
                        expense["expense_date"],
                        expense["name"],
                        category_map.get(expense["category"], "Other"),
                        expense.get("vendor") or "",
                        money_to_input(expense["amount_cents"]),
                        "yes" if expense.get("receipt_missing") else "no",
                        expense.get("notes") or "",
                        files,
                    ]
                )
        else:
            writer.writerow(
                [
                    "Date",
                    "Platform",
                    "Type",
                    "Reference",
                    "Description",
                    "Amount",
                    "Fee",
                    "Net",
                    "Currency",
                    "Status",
                ]
            )
            for payment in data["payments"]:
                writer.writerow(
                    [
                        payment["payment_date"],
                        payment["platform"],
                        payment.get("kind_label")
                        or PAYMENT_KINDS.get(payment.get("kind"), "Other"),
                        payment.get("reference") or "",
                        payment.get("description") or "",
                        money_to_input(payment["amount_cents"]),
                        money_to_input(payment["fee_cents"]),
                        money_to_input(payment["net_cents"]),
                        payment.get("currency") or "",
                        payment.get("status") or "",
                    ]
                )
        filename = f"numden-{what}-{date.today().isoformat()}.csv"
        response = Response(output.getvalue(), mimetype="text/csv; charset=utf-8")
        response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        response.headers["Cache-Control"] = "no-store"
        return response

    # -- orders -------------------------------------------------------------

    def _render_order_form(
        order, form, errors=None, files=None, status=200, next_url=None, back_url=None
    ):
        db = get_db()
        if order is None:
            action_url = url_for("new_order", **g.period["query"])
            delete_url = None
        else:
            action_url = url_for("edit_order", order_id=order["id"], **g.period["query"])
            delete_url = url_for("delete_order", order_id=order["id"], **g.period["query"])
        return (
            render_template(
                "order_form.html",
                order=order,
                form=form,
                errors=errors or [],
                files=files or [],
                platforms=platform_suggestions(db),
                fee_suggestions=historical_fee_suggestions(db),
                action_url=action_url,
                delete_url=delete_url,
                next_url=next_url or "",
                back_url=back_url or url_for("dashboard", **g.period["query"]),
            ),
            status,
        )

    @app.route("/orders/new", methods=["GET", "POST"])
    def new_order():
        if request.method == "GET":
            db = get_db()
            form = {
                "order_date": date.today().isoformat(),
                "name": next_order_name_prefill(db),
                "platform": "Shopify",
                "total": "30.00",
                "shipping": "0.00",
                "fees": "0.00",
                "status": "paid",
                "refund": "0.00",
                "notes": "",
            }
            return _render_order_form(None, form)

        form = {
            "order_date": _form_text("order_date", 10),
            "name": _form_text("name", 200),
            "platform": _form_text("platform", 100),
            "total": _form_text("total", 40),
            "shipping": _form_text("shipping", 40),
            "fees": _form_text("fees", 40),
            "status": "paid",
            "refund": "0.00",
            "notes": _form_text("notes", 2000),
        }
        parsed, errors = validate_order_form(form)
        validated, upload_errors = validate_uploads(
            request.files.getlist("attachments"), current_app.config
        )
        errors.extend(upload_errors)
        if errors:
            return _render_order_form(None, form, errors=errors, status=400)

        db = get_db()
        now = utc_now_iso()
        saved: list[Path] = []
        try:
            cursor = db.execute(
                """
                INSERT INTO orders
                    (order_date, name, platform, total_cents, gross_total_cents,
                     shipping_cents, fees_cents, status, refund_cents, notes,
                     created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    parsed["order_date"],
                    parsed["name"],
                    parsed["platform"],
                    parsed["total_cents"],
                    parsed["total_cents"],
                    parsed["shipping_cents"],
                    parsed["fees_cents"],
                    parsed["status"],
                    parsed["refund_cents"],
                    parsed["notes"],
                    now,
                    now,
                ),
            )
            order_id = cursor.lastrowid
            saved = save_uploads(
                db, current_app.config["UPLOAD_DIR"], "order", order_id, validated
            )
            db.commit()
        except Exception:
            db.rollback()
            for path in saved:
                path.unlink(missing_ok=True)
            raise

        flash("Order saved.", "success")
        return redirect(url_for("dashboard", **g.period["query"]))

    @app.route("/orders/<int:order_id>/edit", methods=["GET", "POST"])
    def edit_order(order_id: int):
        db = get_db()
        row = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            abort(404)
        order = dict(row)
        files = attachments_for_entity(db, "order", order_id)
        self_url = url_for("edit_order", order_id=order_id, **g.period["query"])
        dashboard_url = url_for("dashboard", **g.period["query"])

        if request.method == "GET":
            raw_next = request.args.get("next")
            next_url = safe_next_url(raw_next, self_url)
            back_url = next_url if raw_next else dashboard_url
            return _render_order_form(
                order,
                order_form_from_row(order),
                files=files,
                next_url=next_url,
                back_url=back_url,
            )

        raw_next = request.form.get("next") or request.args.get("next")
        next_url = safe_next_url(raw_next, self_url)
        back_url = next_url if raw_next else dashboard_url
        form = {
            "order_date": _form_text("order_date", 10),
            "name": _form_text("name", 200),
            "platform": _form_text("platform", 100),
            "total": _form_text("total", 40),
            "shipping": _form_text("shipping", 40),
            "fees": _form_text("fees", 40),
            "status": (
                request.form.get("status")
                if "status" in request.form
                else order.get("status", "paid")
            ).strip(),
            "refund": (
                request.form.get("refund")
                if "refund" in request.form
                else money_to_input(order.get("refund_cents") or 0)
            ).strip(),
            "notes": _form_text("notes", 2000),
        }
        parsed, errors = validate_order_form(form)
        validated, upload_errors = validate_uploads(
            request.files.getlist("attachments"), current_app.config
        )
        errors.extend(upload_errors)
        if errors:
            return _render_order_form(
                order,
                form,
                errors=errors,
                files=files,
                status=400,
                next_url=next_url,
                back_url=back_url,
            )

        now = utc_now_iso()
        saved: list[Path] = []
        existing_gross = int(order.get("gross_total_cents") or order["total_cents"])
        gross_total = (
            existing_gross
            if parsed["total_cents"] == int(order["total_cents"])
            else parsed["total_cents"]
        )
        try:
            db.execute(
                """
                UPDATE orders
                   SET order_date = ?, name = ?, platform = ?, total_cents = ?,
                       gross_total_cents = ?, shipping_cents = ?, fees_cents = ?,
                       status = ?, refund_cents = ?, notes = ?, updated_at = ?
                 WHERE id = ?
                """,
                (
                    parsed["order_date"],
                    parsed["name"],
                    parsed["platform"],
                    parsed["total_cents"],
                    gross_total,
                    parsed["shipping_cents"],
                    parsed["fees_cents"],
                    parsed["status"],
                    parsed["refund_cents"],
                    parsed["notes"],
                    now,
                    order_id,
                ),
            )
            saved = save_uploads(
                db, current_app.config["UPLOAD_DIR"], "order", order_id, validated
            )
            db.commit()
        except Exception:
            db.rollback()
            for path in saved:
                path.unlink(missing_ok=True)
            raise

        flash("Order updated.", "success")
        return redirect(next_url)

    @app.get("/orders/<int:order_id>/copy")
    def copy_order(order_id: int):
        db = get_db()
        row = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            abort(404)
        order = dict(row)
        form = order_form_from_row(order)
        form["order_date"] = date.today().isoformat()
        copy_name = f"{order['name']} (copy)"
        form["name"] = copy_name[:120]
        form["status"] = "paid"
        form["refund"] = "0.00"
        return _render_order_form(None, form)

    @app.post("/orders/<int:order_id>/delete")
    def delete_order(order_id: int):
        db = get_db()
        row = db.execute("SELECT id FROM orders WHERE id = ?", (order_id,)).fetchone()
        if row is None:
            abort(404)
        stored = [
            item["stored_name"]
            for item in db.execute(
                "SELECT stored_name FROM attachments WHERE entity_type = 'order' AND entity_id = ?",
                (order_id,),
            ).fetchall()
        ]
        db.execute(
            "DELETE FROM attachments WHERE entity_type = 'order' AND entity_id = ?",
            (order_id,),
        )
        db.execute("DELETE FROM orders WHERE id = ?", (order_id,))
        db.commit()
        for stored_name in stored:
            delete_upload_file(current_app.config["UPLOAD_DIR"], stored_name)
        flash("Order deleted.", "success")
        return redirect(
            safe_next_url(request.form.get("next"), url_for("dashboard", **g.period["query"]))
        )

    # -- expenses -----------------------------------------------------------

    def _render_expense_form(
        expense, form, errors=None, files=None, status=200, next_url=None, back_url=None
    ):
        if expense is None:
            action_url = url_for("new_expense", **g.period["query"])
            delete_url = None
        else:
            action_url = url_for(
                "edit_expense", expense_id=expense["id"], **g.period["query"]
            )
            delete_url = url_for(
                "delete_expense", expense_id=expense["id"], **g.period["query"]
            )
        return (
            render_template(
                "expense_form.html",
                expense=expense,
                form=form,
                errors=errors or [],
                files=files or [],
                action_url=action_url,
                delete_url=delete_url,
                next_url=next_url or "",
                back_url=back_url or url_for("dashboard", **g.period["query"]),
            ),
            status,
        )

    @app.route("/expenses/new", methods=["GET", "POST"])
    def new_expense():
        if request.method == "GET":
            form = {
                "expense_date": date.today().isoformat(),
                "name": "",
                "category": "material",
                "amount": "",
                "vendor": "",
                "notes": "",
                "receipt_missing": "",
            }
            return _render_expense_form(None, form)

        form = {
            "expense_date": _form_text("expense_date", 10),
            "name": _form_text("name", 200),
            "category": _form_text("category", 30),
            "amount": _form_text("amount", 40),
            "vendor": _form_text("vendor", 200),
            "notes": _form_text("notes", 2000),
            "receipt_missing": "1" if request.form.get("receipt_missing") else "",
        }
        parsed, errors = validate_expense_form(
            form, {category["key"] for category in get_categories()}
        )
        validated, upload_errors = validate_uploads(
            request.files.getlist("attachments"), current_app.config
        )
        errors.extend(upload_errors)
        if errors:
            return _render_expense_form(None, form, errors=errors, status=400)

        db = get_db()
        now = utc_now_iso()
        saved: list[Path] = []
        try:
            cursor = db.execute(
                """
                INSERT INTO expenses
                    (expense_date, name, category, amount_cents, vendor, notes,
                     receipt_missing, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    parsed["expense_date"],
                    parsed["name"],
                    parsed["category"],
                    parsed["amount_cents"],
                    parsed["vendor"],
                    parsed["notes"],
                    parsed["receipt_missing"],
                    now,
                    now,
                ),
            )
            expense_id = cursor.lastrowid
            saved = save_uploads(
                db, current_app.config["UPLOAD_DIR"], "expense", expense_id, validated
            )
            db.commit()
        except Exception:
            db.rollback()
            for path in saved:
                path.unlink(missing_ok=True)
            raise

        flash("Expense saved.", "success")
        return redirect(url_for("dashboard", **g.period["query"]))

    @app.route("/expenses/<int:expense_id>/edit", methods=["GET", "POST"])
    def edit_expense(expense_id: int):
        db = get_db()
        row = db.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if row is None:
            abort(404)
        expense = dict(row)
        files = attachments_for_entity(db, "expense", expense_id)
        self_url = url_for("edit_expense", expense_id=expense_id, **g.period["query"])
        dashboard_url = url_for("dashboard", **g.period["query"])

        if request.method == "GET":
            raw_next = request.args.get("next")
            next_url = safe_next_url(raw_next, self_url)
            back_url = next_url if raw_next else dashboard_url
            return _render_expense_form(
                expense,
                expense_form_from_row(expense),
                files=files,
                next_url=next_url,
                back_url=back_url,
            )

        raw_next = request.form.get("next") or request.args.get("next")
        next_url = safe_next_url(raw_next, self_url)
        back_url = next_url if raw_next else dashboard_url
        form = {
            "expense_date": _form_text("expense_date", 10),
            "name": _form_text("name", 200),
            "category": _form_text("category", 30),
            "amount": _form_text("amount", 40),
            "vendor": _form_text("vendor", 200),
            "notes": _form_text("notes", 2000),
            "receipt_missing": "1" if request.form.get("receipt_missing") else "",
        }
        parsed, errors = validate_expense_form(
            form, {category["key"] for category in get_categories()}
        )
        validated, upload_errors = validate_uploads(
            request.files.getlist("attachments"), current_app.config
        )
        errors.extend(upload_errors)
        if errors:
            return _render_expense_form(
                expense,
                form,
                errors=errors,
                files=files,
                status=400,
                next_url=next_url,
                back_url=back_url,
            )

        now = utc_now_iso()
        saved: list[Path] = []
        try:
            db.execute(
                """
                UPDATE expenses
                   SET expense_date = ?, name = ?, category = ?, amount_cents = ?,
                       vendor = ?, notes = ?, receipt_missing = ?, updated_at = ?
                 WHERE id = ?
                """,
                (
                    parsed["expense_date"],
                    parsed["name"],
                    parsed["category"],
                    parsed["amount_cents"],
                    parsed["vendor"],
                    parsed["notes"],
                    parsed["receipt_missing"],
                    now,
                    expense_id,
                ),
            )
            saved = save_uploads(
                db, current_app.config["UPLOAD_DIR"], "expense", expense_id, validated
            )
            db.commit()
        except Exception:
            db.rollback()
            for path in saved:
                path.unlink(missing_ok=True)
            raise

        flash("Expense updated.", "success")
        return redirect(next_url)

    @app.get("/expenses/<int:expense_id>/copy")
    def copy_expense(expense_id: int):
        db = get_db()
        row = db.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if row is None:
            abort(404)
        expense = dict(row)
        form = expense_form_from_row(expense)
        form["expense_date"] = date.today().isoformat()
        form["receipt_missing"] = ""
        return _render_expense_form(None, form)

    @app.post("/expenses/<int:expense_id>/delete")
    def delete_expense(expense_id: int):
        db = get_db()
        row = db.execute(
            "SELECT id FROM expenses WHERE id = ?", (expense_id,)
        ).fetchone()
        if row is None:
            abort(404)
        stored = [
            item["stored_name"]
            for item in db.execute(
                "SELECT stored_name FROM attachments WHERE entity_type = 'expense' AND entity_id = ?",
                (expense_id,),
            ).fetchall()
        ]
        db.execute(
            "DELETE FROM attachments WHERE entity_type = 'expense' AND entity_id = ?",
            (expense_id,),
        )
        db.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        db.commit()
        for stored_name in stored:
            delete_upload_file(current_app.config["UPLOAD_DIR"], stored_name)
        flash("Expense deleted.", "success")
        return redirect(
            safe_next_url(request.form.get("next"), url_for("dashboard", **g.period["query"]))
        )

    # -- recurring expenses -------------------------------------------------

    def _render_recurring_form(recurring, form, errors=None, status=200):
        if recurring is None:
            action_url = url_for("new_recurring")
            delete_url = None
        else:
            action_url = url_for("edit_recurring", recurring_id=recurring["id"])
            delete_url = url_for("delete_recurring", recurring_id=recurring["id"])
        return (
            render_template(
                "recurring_form.html",
                recurring=recurring,
                form=form,
                errors=errors or [],
                action_url=action_url,
                delete_url=delete_url,
            ),
            status,
        )

    @app.get("/recurring")
    def recurring_list():
        db = get_db()
        today = date.today()
        month_key = today.strftime("%Y-%m")
        rows = []
        for row in db.execute(
            "SELECT * FROM recurring_expenses ORDER BY active DESC, name COLLATE NOCASE, id"
        ).fetchall():
            item = dict(row)
            item["posted_this_month"] = item["last_posted_month"] == month_key
            rows.append(item)
        return render_template("recurring.html", recurring=rows, month_key=month_key)

    @app.route("/recurring/new", methods=["GET", "POST"])
    def new_recurring():
        if request.method == "GET":
            form = {
                "name": "",
                "category": "platform_bill",
                "amount": "",
                "vendor": "",
                "notes": "",
                "day_of_month": "1",
                "active": "1",
            }
            return _render_recurring_form(None, form)
        form = {
            "name": _form_text("name", 200),
            "category": _form_text("category", 30),
            "amount": _form_text("amount", 40),
            "vendor": _form_text("vendor", 200),
            "notes": _form_text("notes", 2000),
            "day_of_month": _form_text("day_of_month", 4),
            "active": "1" if request.form.get("active") else "",
        }
        parsed, errors = validate_recurring_form(
            form, {category["key"] for category in get_categories()}
        )
        if errors:
            return _render_recurring_form(None, form, errors=errors, status=400)
        db = get_db()
        now = utc_now_iso()
        db.execute(
            """
            INSERT INTO recurring_expenses
                (name, category, amount_cents, vendor, notes, day_of_month,
                 active, last_posted_month, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)
            """,
            (
                parsed["name"],
                parsed["category"],
                parsed["amount_cents"],
                parsed["vendor"],
                parsed["notes"],
                parsed["day_of_month"],
                parsed["active"],
                now,
                now,
            ),
        )
        db.commit()
        flash("Recurring expense saved.", "success")
        return redirect(url_for("recurring_list"))

    @app.route("/recurring/<int:recurring_id>/edit", methods=["GET", "POST"])
    def edit_recurring(recurring_id: int):
        db = get_db()
        row = db.execute(
            "SELECT * FROM recurring_expenses WHERE id = ?", (recurring_id,)
        ).fetchone()
        if row is None:
            abort(404)
        recurring = dict(row)
        if request.method == "GET":
            form = {
                "name": recurring["name"],
                "category": recurring["category"],
                "amount": money_to_input(recurring["amount_cents"]),
                "vendor": recurring["vendor"],
                "notes": recurring["notes"],
                "day_of_month": str(recurring["day_of_month"]),
                "active": "1" if recurring["active"] else "",
            }
            return _render_recurring_form(recurring, form)
        form = {
            "name": _form_text("name", 200),
            "category": _form_text("category", 30),
            "amount": _form_text("amount", 40),
            "vendor": _form_text("vendor", 200),
            "notes": _form_text("notes", 2000),
            "day_of_month": _form_text("day_of_month", 4),
            "active": "1" if request.form.get("active") else "",
        }
        parsed, errors = validate_recurring_form(
            form, {category["key"] for category in get_categories()}
        )
        if errors:
            return _render_recurring_form(recurring, form, errors=errors, status=400)
        db.execute(
            """
            UPDATE recurring_expenses
               SET name = ?, category = ?, amount_cents = ?, vendor = ?, notes = ?,
                   day_of_month = ?, active = ?, updated_at = ?
             WHERE id = ?
            """,
            (
                parsed["name"],
                parsed["category"],
                parsed["amount_cents"],
                parsed["vendor"],
                parsed["notes"],
                parsed["day_of_month"],
                parsed["active"],
                utc_now_iso(),
                recurring_id,
            ),
        )
        db.commit()
        flash("Recurring expense updated.", "success")
        return redirect(url_for("recurring_list"))

    @app.post("/recurring/<int:recurring_id>/delete")
    def delete_recurring(recurring_id: int):
        db = get_db()
        row = db.execute(
            "SELECT id FROM recurring_expenses WHERE id = ?", (recurring_id,)
        ).fetchone()
        if row is None:
            abort(404)
        db.execute("DELETE FROM recurring_expenses WHERE id = ?", (recurring_id,))
        db.commit()
        flash("Recurring expense deleted.", "success")
        return redirect(url_for("recurring_list"))

    @app.post("/recurring/<int:recurring_id>/post")
    def post_recurring(recurring_id: int):
        db = get_db()
        row = db.execute(
            "SELECT * FROM recurring_expenses WHERE id = ?", (recurring_id,)
        ).fetchone()
        if row is None:
            abort(404)
        recurring = dict(row)
        today = date.today()
        month_key = today.strftime("%Y-%m")
        if not recurring["active"]:
            flash("That recurring expense is paused. Edit it to make it active first.", "error")
            return redirect(url_for("recurring_list"))
        if recurring["last_posted_month"] == month_key:
            flash(
                f"“{recurring['name']}” has already been posted for {today:%B %Y}.",
                "error",
            )
            return redirect(url_for("recurring_list"))
        last_day = calendar.monthrange(today.year, today.month)[1]
        posted_day = min(int(recurring["day_of_month"]), last_day)
        posted_date = date(today.year, today.month, posted_day).isoformat()
        now = utc_now_iso()
        db.execute(
            """
            INSERT INTO expenses
                (expense_date, name, category, amount_cents, vendor, notes,
                 receipt_missing, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                posted_date,
                recurring["name"],
                recurring["category"],
                recurring["amount_cents"],
                recurring["vendor"],
                recurring["notes"],
                now,
                now,
            ),
        )
        db.execute(
            "UPDATE recurring_expenses SET last_posted_month = ?, updated_at = ? WHERE id = ?",
            (month_key, now, recurring_id),
        )
        db.commit()
        flash(
            f"Posted “{recurring['name']}” as an expense dated {posted_day} {today:%b %Y}.",
            "success",
        )
        return redirect(url_for("recurring_list"))

    # -- payments -----------------------------------------------------------

    def _render_payment_form(
        payment, form, errors=None, status=200, next_url=None, back_url=None
    ):
        if payment is None:
            action_url = url_for("new_payment", **g.period["query"])
            delete_url = None
        else:
            action_url = url_for(
                "edit_payment", payment_id=payment["id"], **g.period["query"]
            )
            delete_url = url_for(
                "delete_payment", payment_id=payment["id"], **g.period["query"]
            )
        return (
            render_template(
                "payment_form.html",
                payment=payment,
                form=form,
                errors=errors or [],
                action_url=action_url,
                delete_url=delete_url,
                next_url=next_url or "",
                back_url=back_url or url_for("dashboard", **g.period["query"]),
                platforms=platform_suggestions(get_db()),
            ),
            status,
        )

    @app.route("/payments/new", methods=["GET", "POST"])
    def new_payment():
        if request.method == "GET":
            raw_next = request.args.get("next")
            next_url = safe_next_url(raw_next, "")
            form = {
                "payment_date": date.today().isoformat(),
                "platform": "Shopify",
                "reference": "",
                "description": "Payout to bank",
                "net": "",
                "fee": "0.00",
                "status": "paid",
                "currency": "GBP",
            }
            return _render_payment_form(
                None,
                form,
                next_url=next_url,
                back_url=next_url or url_for("dashboard", **g.period["query"]),
            )

        form = {
            "payment_date": _form_text("payment_date", 10),
            "platform": _form_text("platform", 60),
            "reference": _form_text("reference", 120),
            "description": _form_text("description", 300),
            "net": _form_text("net", 40),
            "fee": _form_text("fee", 40),
            "status": request.form.get("status") or "paid",
            "currency": _form_text("currency", 10),
        }
        parsed, errors = validate_payment_form(form)
        raw_next = request.form.get("next") or request.args.get("next")
        next_url = safe_next_url(raw_next, "")
        back_url = next_url or url_for("dashboard", **g.period["query"])
        if errors:
            return _render_payment_form(
                None,
                form,
                errors=errors,
                status=400,
                next_url=next_url,
                back_url=back_url,
            )

        db = get_db()
        now = utc_now_iso()
        db.execute(
            """
            INSERT INTO payments
                (payment_date, platform, kind, reference, description,
                 amount_cents, fee_cents, net_cents, currency, status,
                 fingerprint, created_at)
            VALUES (?, ?, 'payout', ?, ?, ?, ?, ?, ?, ?, '', ?)
            """,
            (
                parsed["payment_date"],
                parsed["platform"],
                parsed["reference"],
                parsed["description"],
                parsed["amount_cents"],
                parsed["fee_cents"],
                parsed["net_cents"],
                parsed["currency"],
                parsed["status"],
                now,
            ),
        )
        db.commit()
        flash("Payout saved.", "success")
        return redirect(next_url or url_for("dashboard", **g.period["query"]))

    @app.route("/payments/<int:payment_id>/edit", methods=["GET", "POST"])
    def edit_payment(payment_id: int):
        db = get_db()
        row = db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if row is None or (row["kind"] or "") != "payout":
            abort(404)
        payment = dict(row)
        self_url = url_for("edit_payment", payment_id=payment_id, **g.period["query"])
        dashboard_url = url_for("dashboard", **g.period["query"])

        if request.method == "GET":
            raw_next = request.args.get("next")
            next_url = safe_next_url(raw_next, self_url)
            back_url = next_url if raw_next else dashboard_url
            return _render_payment_form(
                payment,
                payment_form_from_row(payment),
                next_url=next_url,
                back_url=back_url,
            )

        raw_next = request.form.get("next") or request.args.get("next")
        next_url = safe_next_url(raw_next, self_url)
        back_url = next_url if raw_next else dashboard_url
        form = {
            "payment_date": _form_text("payment_date", 10),
            "platform": _form_text("platform", 60),
            "reference": _form_text("reference", 120),
            "description": _form_text("description", 300),
            "net": _form_text("net", 40),
            "fee": _form_text("fee", 40),
            "status": request.form.get("status") or "paid",
            "currency": _form_text("currency", 10),
        }
        parsed, errors = validate_payment_form(form)
        if errors:
            return _render_payment_form(
                payment,
                form,
                errors=errors,
                status=400,
                next_url=next_url,
                back_url=back_url,
            )

        db.execute(
            """
            UPDATE payments
               SET payment_date = ?, platform = ?, kind = 'payout', reference = ?,
                   description = ?, amount_cents = ?, fee_cents = ?, net_cents = ?,
                   currency = ?, status = ?
             WHERE id = ?
            """,
            (
                parsed["payment_date"],
                parsed["platform"],
                parsed["reference"],
                parsed["description"],
                parsed["amount_cents"],
                parsed["fee_cents"],
                parsed["net_cents"],
                parsed["currency"],
                parsed["status"],
                payment_id,
            ),
        )
        db.commit()
        flash("Payout updated.", "success")
        return redirect(next_url)

    @app.post("/payments/<int:payment_id>/delete")
    def delete_payment(payment_id: int):
        db = get_db()
        row = db.execute("SELECT id FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if row is None:
            abort(404)
        db.execute("DELETE FROM payments WHERE id = ?", (payment_id,))
        db.commit()
        flash("Payment row deleted.", "success")
        return redirect(
            safe_next_url(request.form.get("next"), url_for("ledger", type="payments"))
        )

    # -- attachments --------------------------------------------------------

    @app.get("/attachments/<int:attachment_id>")
    def attachment_view(attachment_id: int):
        db = get_db()
        row = db.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()
        if row is None:
            abort(404)
        stored_name = row["stored_name"]
        if Path(stored_name).name != stored_name:
            abort(404)
        path = current_app.config["UPLOAD_DIR"] / stored_name
        if not path.is_file():
            abort(404)
        response = send_file(
            path,
            mimetype=row["mime"],
            as_attachment=False,
            download_name=row["filename"],
            max_age=0,
        )
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.post("/attachments/<int:attachment_id>/delete")
    def delete_attachment(attachment_id: int):
        db = get_db()
        row = db.execute(
            "SELECT * FROM attachments WHERE id = ?", (attachment_id,)
        ).fetchone()
        if row is None:
            abort(404)
        db.execute("DELETE FROM attachments WHERE id = ?", (attachment_id,))
        db.commit()
        delete_upload_file(current_app.config["UPLOAD_DIR"], row["stored_name"])
        flash("Attachment removed.", "success")
        raw_next = safe_next_url(request.form.get("next"), "")
        if row["entity_type"] == "order":
            target = url_for(
                "edit_order",
                order_id=row["entity_id"],
                **({"next": raw_next} if raw_next else {}),
                **g.period["query"],
            )
        else:
            target = url_for(
                "edit_expense",
                expense_id=row["entity_id"],
                **({"next": raw_next} if raw_next else {}),
                **g.period["query"],
            )
        return redirect(target)

    # -- notes --------------------------------------------------------------

    @app.post("/notes")
    def create_note():
        body = (request.form.get("body") or "").strip()
        if not body:
            flash("Write something before saving the note.", "error")
            return redirect(url_for("dashboard", **g.period["query"]))
        if len(body) > 4000:
            flash("Notes must be 4,000 characters or fewer.", "error")
            return redirect(url_for("dashboard", **g.period["query"]))
        db = get_db()
        now = utc_now_iso()
        db.execute(
            "INSERT INTO notes (body, created_at, updated_at) VALUES (?, ?, ?)",
            (body, now, now),
        )
        db.commit()
        flash("Note saved.", "success")
        return redirect(url_for("dashboard", **g.period["query"]))

    @app.post("/notes/<int:note_id>/edit")
    def update_note(note_id: int):
        db = get_db()
        row = db.execute("SELECT id FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            abort(404)
        body = (request.form.get("body") or "").strip()
        if not body:
            flash("A note cannot be empty.", "error")
            return redirect(url_for("dashboard", **g.period["query"]))
        if len(body) > 4000:
            flash("Notes must be 4,000 characters or fewer.", "error")
            return redirect(url_for("dashboard", **g.period["query"]))
        db.execute(
            "UPDATE notes SET body = ?, updated_at = ? WHERE id = ?",
            (body, utc_now_iso(), note_id),
        )
        db.commit()
        flash("Note updated.", "success")
        return redirect(url_for("dashboard", **g.period["query"]))

    @app.post("/notes/<int:note_id>/delete")
    def delete_note(note_id: int):
        db = get_db()
        row = db.execute("SELECT id FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            abort(404)
        db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        db.commit()
        flash("Note deleted.", "success")
        return redirect(url_for("dashboard", **g.period["query"]))

    # -- CSV import ---------------------------------------------------------

    def _import_category_lookup(db) -> dict[str, str]:
        return {cat["key"]: cat["label"] for cat in list_categories(db)}

    def _render_csv_import(error=None, selected_source="auto", status=200):
        return (
            render_template(
                "csv_import.html",
                sources=IMPORT_SOURCES,
                selected_source=selected_source,
                error=error,
            ),
            status,
        )

    def _cleanup_csv_batch(import_dir: Path, token: str) -> None:
        for path in import_dir.glob(f"pending-{token}*"):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def _remember_ready_rows(parsed, row, existing_orders, existing_expenses, existing_payments) -> None:
        if parsed["kind"] == "orders":
            update_id = int(row.get("update_order_id") or 0)
            staged_id = update_id if update_id else -(len(existing_orders) + 1)
            row["staged_order_id"] = staged_id
            existing_orders.append(
                dict(row["data"], id=staged_id, staged_order_id=staged_id)
            )
        elif parsed["kind"] == "expenses":
            existing_expenses.append(row["data"])
        elif parsed["kind"] == "payments":
            existing_payments.append(dict(row["data"], fingerprint=row.get("fingerprint", "")))

    @app.route("/import/csv", methods=["GET", "POST"])
    def import_csv():
        if request.method == "GET":
            return _render_csv_import()

        selected_source = (request.form.get("source") or "auto").strip().lower()
        if selected_source not in IMPORT_SOURCES:
            selected_source = "auto"
        uploads = [item for item in request.files.getlist("csv") if item and item.filename]
        if not uploads:
            return _render_csv_import(
                error="Choose one or more CSV files to import.",
                selected_source=selected_source,
                status=400,
            )
        if len(uploads) > 20:
            return _render_csv_import(
                error="Choose at most 20 CSV files at a time.",
                selected_source=selected_source,
                status=400,
            )

        db = get_db()
        category_lookup = _import_category_lookup(db)
        existing_orders = [dict(row) for row in db.execute("SELECT * FROM orders").fetchall()]
        existing_expenses = [dict(row) for row in db.execute("SELECT * FROM expenses").fetchall()]
        existing_payments = [dict(row) for row in db.execute("SELECT * FROM payments").fetchall()]

        token = uuid.uuid4().hex
        import_dir = Path(current_app.config["IMPORT_DIR"])
        import_dir.mkdir(parents=True, exist_ok=True)
        staged_entries: list[dict] = []
        preview_files: list[dict] = []
        total_counts = {"total": 0, "ok": 0, "duplicate": 0, "error": 0}
        matched_shipping_ids: set[int] = set()
        matched_financial_ids: set[int] = set()

        for idx, upload in enumerate(uploads):
            original = Path(upload.filename.replace("\\", "/")).name
            if not original.lower().endswith((".csv", ".txt")):
                preview_files.append(
                    {
                        "filename": original,
                        "error": "Not a .csv file — choose a Shopify, Etsy or NumDen CSV export.",
                    }
                )
                continue
            data = upload.read(20 * 1024 * 1024 + 1)
            if not data:
                preview_files.append({"filename": original, "error": "That CSV file is empty."})
                continue
            if len(data) > 20 * 1024 * 1024:
                preview_files.append(
                    {
                        "filename": original,
                        "error": "That file is larger than 20 MB. Split it into smaller exports.",
                    }
                )
                continue
            try:
                parsed = parse_import_data(data, selected_source, category_lookup)
            except CsvImportError as exc:
                preview_files.append({"filename": original, "error": str(exc)})
                continue
            if parsed["kind"] == "shipping":
                parsed = mark_shipping_matches(
                    parsed, existing_orders, matched_shipping_ids
                )
                matched_shipping_ids.update(parsed.get("matched_order_ids", set()))
            elif parsed["kind"] == "financial":
                parsed = mark_financial_matches(
                    parsed, existing_orders, matched_financial_ids
                )
                matched_financial_ids.update(parsed.get("matched_order_ids", set()))
            else:
                parsed = mark_duplicates(
                    parsed, existing_orders, existing_expenses, existing_payments
                )
            for key in total_counts:
                total_counts[key] += parsed["counts"][key]
            preview_files.append(
                {
                    "filename": original,
                    "parsed": parsed,
                    "rows": parsed["rows"][:500],
                    "total_rows": len(parsed["rows"]),
                }
            )
            staged_path = import_dir / f"pending-{token}-{idx}.csv"
            staged_path.write_bytes(data)
            staged_entries.append(
                {
                    "index": idx,
                    "path": staged_path.name,
                    "filename": original,
                    "source": parsed["source"],
                }
            )
            for row in parsed["rows"]:
                if row["status"] == "ok":
                    _remember_ready_rows(
                        parsed, row, existing_orders, existing_expenses, existing_payments
                    )

        if not any(item.get("parsed") for item in preview_files):
            _cleanup_csv_batch(import_dir, token)
            messages = [item["error"] for item in preview_files if item.get("error")]
            return _render_csv_import(
                error=messages[0] if len(messages) == 1 else "Could not read any selected CSV files: " + " ".join(messages),
                selected_source=selected_source,
                status=400,
            )

        staged = ""
        first_source = "auto"
        if total_counts["ok"] and staged_entries:
            manifest_path = import_dir / f"pending-{token}.json"
            manifest_path.write_text(
                json.dumps({"files": staged_entries}, indent=2), encoding="utf-8"
            )
            staged = token
            first_source = staged_entries[0]["source"]
        else:
            _cleanup_csv_batch(import_dir, token)
        return render_template(
            "csv_import_preview.html",
            preview_files=preview_files,
            total_counts=total_counts,
            staged=staged,
            source=first_source,
        )

    @app.post("/import/csv/confirm")
    def confirm_csv_import():
        token = (request.form.get("staged") or "").strip()
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            flash("That CSV preview expired. Choose the files again.", "error")
            return redirect(url_for("import_csv"))
        import_dir = Path(current_app.config["IMPORT_DIR"])
        manifest_path = import_dir / f"pending-{token}.json"
        if not manifest_path.is_file():
            flash("That CSV preview expired. Choose the files again.", "error")
            return redirect(url_for("import_csv"))
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            entries = manifest.get("files") or []
        except (ValueError, OSError):
            entries = []
        if not entries:
            _cleanup_csv_batch(import_dir, token)
            flash("That CSV preview expired. Choose the files again.", "error")
            return redirect(url_for("import_csv"))

        db = get_db()
        category_lookup = _import_category_lookup(db)
        existing_orders = [dict(row) for row in db.execute("SELECT * FROM orders").fetchall()]
        existing_expenses = [dict(row) for row in db.execute("SELECT * FROM expenses").fetchall()]
        existing_payments = [dict(row) for row in db.execute("SELECT * FROM payments").fetchall()]

        ready_by_kind: dict[str, list[dict]] = {
            "orders": [],
            "expenses": [],
            "payments": [],
            "shipping": [],
            "financial": [],
        }
        skipped = {"duplicate": 0, "error": 0}
        matched_shipping_ids: set[int] = set()
        matched_financial_ids: set[int] = set()
        for entry in entries:
            name = str(entry.get("path") or "")
            staged_path = import_dir / Path(name).name
            if not name or not staged_path.name.startswith(f"pending-{token}-") or not staged_path.is_file():
                continue
            source = str(entry.get("source") or "auto")
            try:
                parsed = parse_import_data(staged_path.read_bytes(), source, category_lookup)
            except CsvImportError:
                skipped["error"] += 1
                continue
            if parsed["kind"] == "shipping":
                parsed = mark_shipping_matches(
                    parsed, existing_orders, matched_shipping_ids
                )
                matched_shipping_ids.update(parsed.get("matched_order_ids", set()))
            elif parsed["kind"] == "financial":
                parsed = mark_financial_matches(
                    parsed, existing_orders, matched_financial_ids
                )
                matched_financial_ids.update(parsed.get("matched_order_ids", set()))
            else:
                parsed = mark_duplicates(
                    parsed, existing_orders, existing_expenses, existing_payments
                )
            skipped["duplicate"] += parsed["counts"]["duplicate"]
            skipped["error"] += parsed["counts"]["error"]
            for row in parsed["rows"]:
                if row["status"] == "ok":
                    ready_by_kind[parsed["kind"]].append(row)
                    _remember_ready_rows(
                        parsed, row, existing_orders, existing_expenses, existing_payments
                    )

        total_ready = sum(len(rows) for rows in ready_by_kind.values())
        updated_order_rows = sum(
            1 for row in ready_by_kind["orders"] if row.get("update_order_id")
        )
        if not total_ready:
            _cleanup_csv_batch(import_dir, token)
            flash("No new rows to import — every row was a duplicate or had an error.", "error")
            return redirect(url_for("import_csv"))

        config = current_app.config
        try:
            # Keep the current ledger before writing imported rows.
            safety_archive = create_backup(
                config["DB_PATH"], config["UPLOAD_DIR"], config["BACKUP_DIR"]
            )
            now = utc_now_iso()
            staged_order_id_map: dict[int, int] = {}
            for row in ready_by_kind["orders"]:
                item = row["data"]
                update_order_id = int(row.get("update_order_id") or 0)
                if update_order_id:
                    db.execute(
                        """
                        UPDATE orders
                           SET total_cents = ?, gross_total_cents = ?, status = ?,
                               refund_cents = ?, updated_at = ?
                         WHERE id = ?
                        """,
                        (
                            item["total_cents"],
                            int(item.get("gross_total_cents", item["total_cents"])),
                            item.get("status", "paid"),
                            int(item.get("refund_cents", 0)),
                            now,
                            update_order_id,
                        ),
                    )
                    continue
                cursor = db.execute(
                    """
                    INSERT INTO orders
                        (order_date, name, platform, total_cents, gross_total_cents,
                         shipping_cents, fees_cents, status, refund_cents, notes,
                         created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["order_date"],
                        item["name"],
                        item["platform"],
                        item["total_cents"],
                        int(item.get("gross_total_cents", item["total_cents"])),
                        item["shipping_cents"],
                        item["fees_cents"],
                        item.get("status", "paid"),
                        item.get("refund_cents", 0),
                        item.get("notes", ""),
                        now,
                        now,
                    ),
                )
                staged_order_id = int(row.get("staged_order_id") or 0)
                if staged_order_id < 0:
                    staged_order_id_map[staged_order_id] = int(cursor.lastrowid or 0)
            for row in ready_by_kind["expenses"]:
                item = row["data"]
                db.execute(
                    """
                    INSERT INTO expenses
                        (expense_date, name, category, amount_cents, vendor, notes,
                         receipt_missing, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["expense_date"],
                        item["name"],
                        item["category"],
                        item["amount_cents"],
                        item.get("vendor", ""),
                        item.get("notes", ""),
                        int(item.get("receipt_missing", 0)),
                        now,
                        now,
                    ),
                )
            for row in ready_by_kind["payments"]:
                item = row["data"]
                update_payment_id = int(row.get("update_payment_id") or 0)
                if update_payment_id:
                    db.execute(
                        """
                        UPDATE payments
                           SET payment_date = ?, platform = ?, kind = ?, reference = ?,
                               description = ?, amount_cents = ?, fee_cents = ?,
                               net_cents = ?, currency = ?, status = ?, fingerprint = ?
                         WHERE id = ?
                        """,
                        (
                            item["payment_date"],
                            item["platform"],
                            item["kind"],
                            item.get("reference", ""),
                            item.get("description", ""),
                            int(item.get("amount_cents", 0)),
                            int(item.get("fee_cents", 0)),
                            int(item.get("net_cents", 0)),
                            item.get("currency", ""),
                            item.get("status", ""),
                            row.get("fingerprint", ""),
                            update_payment_id,
                        ),
                    )
                    continue
                db.execute(
                    """
                    INSERT INTO payments
                        (payment_date, platform, kind, reference, description,
                         amount_cents, fee_cents, net_cents, currency, status,
                         fingerprint, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["payment_date"],
                        item["platform"],
                        item["kind"],
                        item.get("reference", ""),
                        item.get("description", ""),
                        int(item.get("amount_cents", 0)),
                        int(item.get("fee_cents", 0)),
                        int(item.get("net_cents", 0)),
                        item.get("currency", ""),
                        item.get("status", ""),
                        row.get("fingerprint", ""),
                        now,
                    ),
                )
            for row in ready_by_kind["shipping"]:
                item = row["data"]
                order_id = int(item["order_id"])
                if order_id < 0:
                    order_id = staged_order_id_map.get(order_id, 0)
                if not order_id:
                    continue
                db.execute(
                    "UPDATE orders SET shipping_cents = ?, updated_at = ? WHERE id = ?",
                    (
                        int(item.get("shipping_cents", 0)),
                        now,
                        order_id,
                    ),
                )
            for row in ready_by_kind["financial"]:
                item = row["data"]
                order_id = int(item["order_id"])
                if order_id < 0:
                    order_id = staged_order_id_map.get(order_id, 0)
                if not order_id:
                    continue
                existing = db.execute(
                    "SELECT * FROM orders WHERE id = ?", (order_id,)
                ).fetchone()
                if existing is None:
                    continue
                new_total = max(0, int(item.get("total_sales_cents", 0)))
                old_status = (existing["status"] or "paid").strip().lower()
                if new_total > 0:
                    new_status, new_refund = "paid", 0
                elif old_status in ("cancelled", "refunded"):
                    new_status, new_refund = old_status, 0
                elif old_status == "part_refunded":
                    new_status, new_refund = "refunded", 0
                else:
                    new_status, new_refund = "paid", 0
                db.execute(
                    """
                    UPDATE orders
                       SET total_cents = ?, refund_cents = ?, status = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (new_total, new_refund, new_status, now, order_id),
                )
            db.commit()
            _cleanup_csv_batch(import_dir, token)
            kind_labels = {
                "orders": ("order", "orders"),
                "expenses": ("expense", "expenses"),
                "payments": ("payment row", "payment rows"),
                "shipping": ("shipping update", "shipping updates"),
                "financial": ("order total update", "order total updates"),
            }
            nonempty = [
                kind
                for kind in ("orders", "expenses", "payments", "shipping", "financial")
                if ready_by_kind[kind]
            ]
            if len(nonempty) == 1:
                kind = nonempty[0]
                n = len(ready_by_kind[kind])
                if kind == "shipping":
                    imported_text = (
                        f"Updated shipping cost on {n} order{'s' if n != 1 else ''}."
                    )
                elif kind == "financial":
                    imported_text = (
                        f"Updated turnover on {n} Shopify order{'s' if n != 1 else ''}."
                    )
                elif kind == "orders" and updated_order_rows:
                    added_orders = n - updated_order_rows
                    if added_orders:
                        imported_text = (
                            f"Imported {added_orders} order{'s' if added_orders != 1 else ''} "
                            f"and updated {updated_order_rows} existing order"
                            f"{'s' if updated_order_rows != 1 else ''} from CSV."
                        )
                    else:
                        imported_text = (
                            f"Updated {updated_order_rows} existing order"
                            f"{'s' if updated_order_rows != 1 else ''} from CSV."
                        )
                else:
                    singular, plural = kind_labels[kind]
                    imported_text = f"Imported {n} {singular if n == 1 else plural}."
                redirect_type = "orders" if kind in ("shipping", "financial") else kind
            else:
                bits = []
                for kind in nonempty:
                    n = len(ready_by_kind[kind])
                    singular, plural = kind_labels[kind]
                    bits.append(f"{n} {singular if n == 1 else plural}")
                imported_text = f"Imported {total_ready} rows: " + ", ".join(bits) + "."
                redirect_type = "all"
            flash(
                f"{imported_text} Skipped {skipped['duplicate']} duplicate(s) and "
                f"{skipped['error']} row(s) with errors. Previous ledger backed up as {safety_archive.name}.",
                "success",
            )
            return redirect(url_for("ledger", period="all", type=redirect_type))
        except Exception:
            db.rollback()
            current_app.logger.exception("CSV import failed")
            flash("The CSV files could not be imported. Nothing was changed.", "error")
            return redirect(url_for("import_csv"))

    # -- settings and backups ----------------------------------------------

    def _render_settings(status: int = 200):
        db = get_db()
        category_list = list_categories(db)
        category_usage = {
            row["category"]: row["n"]
            for row in db.execute(
                "SELECT category, COUNT(*) AS n FROM expenses GROUP BY category"
            ).fetchall()
        }
        backups = list_backups(current_app.config["BACKUP_DIR"])
        update_state = read_update_state(current_app.config["DATA_DIR"])
        return (
            render_template(
                "settings.html",
                backups=backups,
                category_list=category_list,
                category_usage=category_usage,
                backup_keep=backup_keep_count(),
                backup_interval_days=backup_interval_days(),
                backup_check_minutes=max(1, backup_check_seconds() // 60),
                update_state=update_state,
                auto_update_check=(
                    str(get_settings().get("auto_update_check", "1")).strip().lower()
                    not in ("0", "false", "no", "off")
                ),
            ),
            status,
        )

    def _render_category_form(category, form, errors=None, usage=0, status=200):
        if category is None:
            action_url = url_for("new_category")
            delete_url = None
        else:
            action_url = url_for("edit_category", key=category["key"])
            delete_url = url_for("delete_category", key=category["key"])
        return (
            render_template(
                "category_form.html",
                category=category,
                form=form,
                errors=errors or [],
                usage=usage,
                action_url=action_url,
                delete_url=delete_url,
            ),
            status,
        )

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            business_name = (request.form.get("business_name") or "").strip()[:80]
            currency = currency_from_form(request.form)
            current = get_settings()
            theme = (request.form.get("theme") or current.get("theme") or "vstanced").strip()
            font = (request.form.get("font") or current.get("font") or "inter").strip()
            default_period = (
                request.form.get("default_period")
                or current.get("default_period")
                or "last_30_days"
            ).strip()
            errors = []
            if not business_name:
                errors.append("Business name cannot be empty.")
            if not currency:
                errors.append("Currency symbol cannot be empty.")
            if theme not in THEMES:
                errors.append("Choose a valid theme.")
            if font not in FONT_OPTIONS:
                errors.append("Choose a valid font.")
            if default_period not in DEFAULT_PERIOD_KEYS:
                errors.append("Choose a valid default dashboard period.")
            if errors:
                for error in errors:
                    flash(error, "error")
                return _render_settings(status=400)
            db = get_db()
            values = {
                "business_name": business_name,
                "currency": currency,
                "theme": theme,
                "font": font,
                "default_period": default_period,
            }
            for key, value in values.items():
                db.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (key, value),
                )
            db.commit()
            current.update(values)
            flash("Settings saved.", "success")
            return redirect(url_for("settings"))
        return _render_settings()

    # -- first-run setup ----------------------------------------------------

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if get_settings().get("setup_complete") == "1":
            return redirect(url_for("dashboard"))

        if request.method == "GET":
            form = {
                "business_name": "",
                "currency_preset": "£",
                "currency_custom": "",
                "tax_profile": "uk",
                "tax_base_rate": "20",
                "custom_tax_rate": "20",
                "custom_tax_allowance": "0.00",
                "custom_tax_name": "Custom tax estimate",
                "theme": "vstanced",
                "font": "inter",
            }
            return render_template(
                "setup.html",
                form=form,
                errors=[],
                selected_theme="vstanced",
                selected_font="inter",
            )

        form = {
            "business_name": _form_text("business_name", 200),
            "currency_preset": _form_text("currency_preset", 20),
            "currency_custom": _form_text("currency_custom", 20),
            "tax_profile": _form_text("tax_profile", 30) or "uk",
            "tax_base_rate": _form_text("tax_base_rate", 10),
            "custom_tax_rate": _form_text("custom_tax_rate", 10),
            "custom_tax_allowance": _form_text("custom_tax_allowance", 40),
            "custom_tax_name": _form_text("custom_tax_name", 80),
            "theme": _form_text("theme", 40),
            "font": _form_text("font", 30) or "inter",
        }
        errors: list[str] = []
        business_name = form["business_name"].strip()
        if not business_name:
            errors.append("Store name is required.")
        elif len(business_name) > 80:
            errors.append("Store name must be 80 characters or fewer.")
        tax_values, tax_errors = parse_tax_settings_form(
            form,
            {
                "tax_profile": "uk",
                "tax_base_rate": "20",
                "custom_tax_rate": "20",
                "custom_tax_allowance": "0.00",
                "custom_tax_name": "Custom tax estimate",
            },
        )
        errors.extend(tax_errors)
        currency = currency_from_form(form)
        if not currency:
            errors.append("Choose a currency or enter a custom symbol.")
        theme = form["theme"] if form["theme"] in THEMES else "vstanced"
        if form["theme"] not in THEMES:
            errors.append("Choose a theme.")
        font = form["font"] if form["font"] in FONT_OPTIONS else "inter"
        if form["font"] not in FONT_OPTIONS:
            errors.append("Choose a valid font.")
        if errors:
            return (
                render_template(
                    "setup.html",
                    form=form,
                    errors=errors,
                    selected_theme=theme,
                    selected_font=font,
                ),
                400,
            )

        values = {
            "business_name": business_name,
            "currency": currency,
            **tax_values,
            "theme": theme,
            "font": font,
            "setup_complete": "1",
        }
        db = get_db()
        for key, value in values.items():
            db.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
        db.commit()
        get_settings().update(values)
        flash(f"Welcome to {business_name}. Your ledger is ready.", "success")
        return redirect(url_for("dashboard"))

    @app.post("/settings/tax")
    def update_tax_settings():
        fallback = url_for("settings") + "#tax"
        target = safe_next_url(request.form.get("next"), fallback)
        current = get_settings()
        values, errors = parse_tax_settings_form(request.form, current)
        if errors:
            for error in errors:
                flash(error, "error")
            return redirect(target)
        db = get_db()
        for key, value in values.items():
            db.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
        db.commit()
        current.update(values)
        flash("Tax and market settings saved.", "success")
        return redirect(target)

    # -- expense categories (admin) ----------------------------------------

    @app.route("/settings/categories/new", methods=["GET", "POST"])
    def new_category():
        if request.method == "GET":
            return _render_category_form(
                None, {"label": "", "bucket": "material", "hint": ""}
            )

        form = {
            "label": _form_text("label", 200),
            "bucket": _form_text("bucket", 30),
            "hint": _form_text("hint", 500),
        }
        parsed, errors = validate_category_form(form)
        db = get_db()
        if parsed["label"] and db.execute(
            "SELECT 1 FROM expense_categories WHERE lower(label) = lower(?)",
            (parsed["label"],),
        ).fetchone():
            errors.append("A category with that name already exists.")
        if errors:
            return _render_category_form(None, form, errors=errors, status=400)

        key = make_category_key(db, parsed["label"])
        max_sort = db.execute(
            "SELECT COALESCE(MAX(sort_order), 0) AS m FROM expense_categories WHERE key != 'other'"
        ).fetchone()["m"]
        now = utc_now_iso()
        db.execute(
            """
            INSERT INTO expense_categories
                (key, label, hint, bucket, is_builtin, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                key,
                parsed["label"],
                parsed["hint"],
                parsed["bucket"],
                int(max_sort) + 10,
                now,
                now,
            ),
        )
        db.commit()
        g.pop("categories", None)
        flash(f"Category “{parsed['label']}” added.", "success")
        return redirect(url_for("settings") + "#categories")

    @app.route("/settings/categories/<key>/edit", methods=["GET", "POST"])
    def edit_category(key: str):
        db = get_db()
        row = db.execute(
            "SELECT * FROM expense_categories WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            abort(404)
        category = dict(row)
        usage = db.execute(
            "SELECT COUNT(*) AS n FROM expenses WHERE category = ?", (key,)
        ).fetchone()["n"]

        if request.method == "GET":
            return _render_category_form(
                category,
                {
                    "label": category["label"],
                    "bucket": category["bucket"],
                    "hint": category["hint"],
                },
                usage=usage,
            )

        form = {
            "label": _form_text("label", 200),
            "bucket": _form_text("bucket", 30),
            "hint": _form_text("hint", 500),
        }
        parsed, errors = validate_category_form(form)
        if parsed["label"] and db.execute(
            "SELECT 1 FROM expense_categories WHERE lower(label) = lower(?) AND key != ?",
            (parsed["label"], key),
        ).fetchone():
            errors.append("A category with that name already exists.")
        if errors:
            return _render_category_form(
                category, form, errors=errors, usage=usage, status=400
            )

        db.execute(
            """
            UPDATE expense_categories
               SET label = ?, hint = ?, bucket = ?, updated_at = ?
             WHERE key = ?
            """,
            (parsed["label"], parsed["hint"], parsed["bucket"], utc_now_iso(), key),
        )
        db.commit()
        g.pop("categories", None)
        flash("Category updated.", "success")
        return redirect(url_for("settings") + "#categories")

    @app.post("/settings/categories/<key>/delete")
    def delete_category(key: str):
        db = get_db()
        row = db.execute(
            "SELECT * FROM expense_categories WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            abort(404)
        if row["is_builtin"]:
            flash(
                "Built-in categories cannot be deleted. Rename it or change its totals group instead.",
                "error",
            )
            return redirect(url_for("edit_category", key=key))
        usage = db.execute(
            "SELECT COUNT(*) AS n FROM expenses WHERE category = ?", (key,)
        ).fetchone()["n"]
        if usage:
            flash(
                f"“{row['label']}” is used by {usage} expense{'s' if usage != 1 else ''}. "
                "Move or delete those expenses before removing it.",
                "error",
            )
            return redirect(url_for("edit_category", key=key))
        db.execute("DELETE FROM expense_categories WHERE key = ?", (key,))
        db.commit()
        g.pop("categories", None)
        flash("Category deleted.", "success")
        return redirect(url_for("settings") + "#categories")

    def _restore_archive(archive_path: Path, original: str, fallback: str, verb: str = "Imported"):
        config = current_app.config
        data_dir = Path(config["DATA_DIR"])
        upload_dir = Path(config["UPLOAD_DIR"])
        backup_dir = Path(config["BACKUP_DIR"])
        db_path = Path(config["DB_PATH"])
        token = uuid.uuid4().hex
        work_dir = data_dir / f".import-{token}"
        rollback_dir = data_dir / f".restore-rollback-{token}"
        safety_archive = None
        preserve_rollback = False
        try:
            extract_import_archive(archive_path, work_dir)

            db = g.get("db")
            if db is not None:
                db.close()
                g.pop("db", None)

            with data_lock():
                # Keep the current ledger as a normal archive before replacing it.
                restore_keep = max(2, backup_keep_count())
                safety_archive = create_backup(
                    db_path, upload_dir, backup_dir, keep=restore_keep
                )
                rollback_dir.mkdir(parents=True, exist_ok=False)
                moved_live: list[tuple[Path, Path]] = []
                moved_new: list[Path] = []
                try:
                    for suffix in ("", "-wal", "-shm"):
                        live_file = Path(str(db_path) + suffix)
                        if not live_file.exists():
                            continue
                        saved_file = rollback_dir / live_file.name
                        os.replace(live_file, saved_file)
                        moved_live.append((live_file, saved_file))
                    if upload_dir.exists():
                        saved_uploads = rollback_dir / "uploads"
                        os.replace(upload_dir, saved_uploads)
                        moved_live.append((upload_dir, saved_uploads))
                    os.replace(work_dir / "ledger.db", db_path)
                    moved_new.append(db_path)
                    os.replace(work_dir / "uploads", upload_dir)
                    moved_new.append(upload_dir)
                except Exception:
                    for path in moved_new:
                        try:
                            if path.is_dir():
                                shutil.rmtree(path, ignore_errors=True)
                            else:
                                path.unlink(missing_ok=True)
                        except OSError:
                            current_app.logger.exception(
                                "Could not remove partially restored data %s", path
                            )
                    restore_failed = False
                    for original_path, saved_path in reversed(moved_live):
                        try:
                            if saved_path.exists():
                                os.replace(saved_path, original_path)
                        except OSError:
                            restore_failed = True
                            current_app.logger.exception(
                                "Could not move %s back to %s",
                                saved_path,
                                original_path,
                            )
                    preserve_rollback = restore_failed
                    if not restore_failed:
                        shutil.rmtree(rollback_dir, ignore_errors=True)
                    raise
                g.pop("settings", None)
                g.pop("categories", None)

            try:
                conn = sqlite3.connect(str(db_path))
                try:
                    counts = {}
                    for table in ("orders", "expenses", "payments", "notes", "attachments"):
                        try:
                            counts[table] = conn.execute(
                                f"SELECT COUNT(*) FROM {table}"
                            ).fetchone()[0]
                        except sqlite3.OperationalError:
                            counts[table] = 0
                finally:
                    conn.close()
            except sqlite3.DatabaseError:
                current_app.logger.exception("Could not read restored database counts")
                counts = {table: 0 for table in ("orders", "expenses", "payments", "notes", "attachments")}

            imported_archive = None
            try:
                imported_archive = create_backup(
                    db_path, upload_dir, backup_dir, keep=restore_keep
                )
            except Exception:
                current_app.logger.exception("Could not save post-restore archive")
            extra = (
                f" Saved {imported_archive.name}; previous data kept as {safety_archive.name}."
                if imported_archive is not None and safety_archive is not None
                else f" Saved {imported_archive.name}."
                if imported_archive is not None
                else f" Previous data kept as {safety_archive.name}."
                if safety_archive is not None
                else ""
            )
            flash(
                f"{verb} {original}: {counts['orders']} orders, {counts['expenses']} expenses, "
                f"{counts['payments']} payment rows, {counts['notes']} notes and "
                f"{counts['attachments']} attached files.{extra}",
                "success",
            )
            return redirect(url_for("dashboard"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(fallback)
        except Exception:
            current_app.logger.exception("Backup restore failed")
            if preserve_rollback:
                suffix = (
                    f" The previous data could not be fully rolled back and remains in "
                    f"{rollback_dir.name} inside the data folder."
                )
            elif safety_archive is not None:
                suffix = f" Your previous data is still in {safety_archive.name}."
            else:
                suffix = ""
            flash(f"That backup could not be {verb.lower()}.{suffix}", "error")
            return redirect(fallback)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            if not preserve_rollback:
                shutil.rmtree(rollback_dir, ignore_errors=True)

    @app.post("/restore-backup")
    def restore_backup_upload():
        config = current_app.config
        data_dir = Path(config["DATA_DIR"])
        setup_open = get_settings().get("setup_complete") != "1"
        fallback = url_for("setup") if setup_open else url_for("settings") + "#backups"
        upload = request.files.get("backup")
        if upload is None or not upload.filename:
            flash("Choose a backup file (.tar.gz, .tgz or .zip).", "error")
            return redirect(fallback)
        original = Path(upload.filename.replace("\\", "/")).name
        lower = original.lower()
        if not lower.endswith((".tar.gz", ".tgz", ".zip")):
            flash("That is not a backup file. Choose a .tar.gz, .tgz or .zip archive.", "error")
            return redirect(fallback)
        token = uuid.uuid4().hex
        suffix = ".zip" if lower.endswith(".zip") else ".tar.gz"
        incoming = data_dir / f".restore-upload-{token}{suffix}"
        try:
            upload.save(incoming)
            return _restore_archive(incoming, original, fallback, verb="Restored")
        finally:
            try:
                incoming.unlink()
            except FileNotFoundError:
                pass

    @app.post("/backups/<path:name>/restore")
    def restore_backup(name: str):
        if (
            Path(name).name != name
            or not name.startswith(("numden-", "solbook-"))
            or not name.endswith(".tar.gz")
        ):
            abort(404)
        path = Path(current_app.config["BACKUP_DIR"]) / name
        if not path.is_file():
            abort(404)
        setup_open = get_settings().get("setup_complete") != "1"
        fallback = url_for("setup") if setup_open else url_for("settings") + "#backups"
        return _restore_archive(path, name, fallback, verb="Restored")

    @app.get("/backups/<path:name>/download")
    def download_backup(name: str):
        if (
            Path(name).name != name
            or not name.startswith(("numden-", "solbook-"))
            or not name.endswith(".tar.gz")
        ):
            abort(404)
        path = Path(current_app.config["BACKUP_DIR"]) / name
        if not path.is_file():
            abort(404)
        return send_file(
            path,
            mimetype="application/gzip",
            as_attachment=True,
            download_name=name,
            max_age=0,
        )

    # -- tax export ---------------------------------------------------------

    def _export_pack_info(folder_name: str | None) -> dict | None:
        if not folder_name or Path(folder_name).name != folder_name:
            return None
        root = Path(current_app.config["EXPORT_DIR"])
        folder = root / folder_name
        if not folder.is_dir():
            return None
        invoice_dir = folder / "invoices"
        zip_path = root / f"{folder_name}.zip"
        return {
            "slug": folder_name,
            "folder": folder,
            "pdf": next(iter(sorted(folder.glob("*.pdf"))), None),
            "xlsx": next(iter(sorted(folder.glob("*.xlsx"))), None),
            "zip": zip_path if zip_path.is_file() else None,
            "invoices": invoice_dir if invoice_dir.is_dir() else None,
            "invoice_count": len(list(invoice_dir.iterdir())) if invoice_dir.is_dir() else 0,
        }

    @app.route("/tax-export", methods=["GET", "POST"])
    def tax_export():
        db = get_db()
        today = date.today()
        export_dir = Path(current_app.config["EXPORT_DIR"])
        upload_dir = Path(current_app.config["UPLOAD_DIR"])
        shop_settings = get_settings()
        profile_key = normalize_tax_profile(shop_settings.get("tax_profile"))

        if request.method == "POST":
            period = resolve_export_period(
                {
                    "term": (request.form.get("term") or "").strip(),
                    "from": (request.form.get("from") or "").strip(),
                    "to": (request.form.get("to") or "").strip(),
                },
                today,
                db,
                profile_key,
            )
            data = build_tax_export_data(db, period, shop_settings, upload_dir, today)
            query = {"term": period["term"]}
            if period["key"] == "custom":
                query["from"] = period["start"].isoformat()
                query["to"] = period["end"].isoformat()
            try:
                result = generate_tax_pack(data, export_dir, upload_dir)
                opened = open_folder_in_file_manager(export_dir)
                flash(
                    f"Tax pack ready: {result['base_name']}.pdf + .xlsx + "
                    f"{result['invoice_count']} invoice file(s), zipped as {result['zip'].name}."
                    + (
                        " Opened exports folder."
                        if opened
                        else f" Exports folder: {export_dir}"
                    ),
                    "success",
                )
                query["generated"] = result["base_name"]
                return redirect(url_for("tax_export", **query))
            except Exception:
                current_app.logger.exception("Tax export failed")
                flash("Could not generate the tax pack. Check the application log.", "error")
                return redirect(url_for("tax_export", **query))

        period = resolve_export_period(
            request.args, today, db, profile_key
        )
        data = build_tax_export_data(db, period, shop_settings, upload_dir, today)
        options = export_period_options(db, today, profile_key)
        custom_start, custom_end = tax_profile_year_bounds(
            profile_key, tax_profile_current_year_start(profile_key, today)
        )
        if period["start"] and period["end"]:
            custom_start, custom_end = period["start"], period["end"]
        custom_from = (request.args.get("from") or "").strip() or custom_start.isoformat()
        custom_to = (request.args.get("to") or "").strip() or custom_end.isoformat()
        generated = _export_pack_info((request.args.get("generated") or "").strip())
        exports = sorted(
            (
                p
                for p in export_dir.iterdir()
                if p.is_dir() and p.name.startswith("NumDen-Tax-Pack-")
            ),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[:8]
        return render_template(
            "tax_export.html",
            period=period,
            data=data,
            options=options,
            custom_from=custom_from,
            custom_to=custom_to,
            generated=generated,
            exports=exports,
        )

    @app.post("/exports/open-folder")
    def open_exports_folder():
        target = safe_next_url(request.form.get("next"), url_for("tax_export"))
        export_dir = Path(current_app.config["EXPORT_DIR"])
        if open_folder_in_file_manager(export_dir):
            flash("Opened the exports folder.", "success")
        else:
            flash(
                f"Could not open a file manager here. Exports folder: {export_dir}",
                "error",
            )
        return redirect(target)

    # -- tax export ---------------------------------------------------------

    @app.post("/backup-now")
    def backup_now():
        config = current_app.config
        target = safe_next_url(request.form.get("next"), url_for("settings") + "#backups")
        try:
            archive = maybe_backup(
                config["DB_PATH"],
                config["UPLOAD_DIR"],
                config["BACKUP_DIR"],
                force=True,
            )
            if archive is None:
                raise RuntimeError("Backup did not produce an archive")
            db = get_db()
            db.execute(
                """
                INSERT INTO settings (key, value) VALUES ('backup_snooze_until', '')
                ON CONFLICT(key) DO UPDATE SET value = ''
                """
            )
            db.commit()
            flash(f"Backup created: {archive.name}", "success")
            if request.form.get("open_folder") == "1":
                if open_folder_in_file_manager(config["BACKUP_DIR"]):
                    flash("Opened the backups folder.", "success")
                else:
                    flash(f"Backups folder: {config['BACKUP_DIR']}", "success")
        except Exception:
            current_app.logger.exception("Manual backup failed")
            flash("Backup failed. Check the application log for details.", "error")
        return redirect(target)

    @app.post("/backups/open-folder")
    def open_backups_folder():
        target = safe_next_url(request.form.get("next"), url_for("settings") + "#backups")
        backup_dir = Path(current_app.config["BACKUP_DIR"])
        if open_folder_in_file_manager(backup_dir):
            flash("Opened the backups folder.", "success")
        else:
            flash(
                f"Could not open a file manager here. Backups folder: {backup_dir}",
                "error",
            )
        return redirect(target)

    @app.post("/settings/reset-data")
    def reset_data():
        selected = [
            key
            for key in ("orders", "payments", "expenses", "notes", "recurring")
            if request.form.get(f"clear_{key}") == "1"
        ]
        target = url_for("settings") + "#reset"
        if request.form.get("confirm_reset") != "1":
            flash("Tick the confirmation box before resetting data.", "error")
            return redirect(target)
        if not selected:
            flash("Choose at least one type of data to clear.", "error")
            return redirect(target)

        config = current_app.config
        try:
            safety_archive = create_backup(
                config["DB_PATH"], config["UPLOAD_DIR"], config["BACKUP_DIR"]
            )
        except Exception:
            current_app.logger.exception("Safety backup before reset failed")
            flash("Reset cancelled because the safety backup could not be created.", "error")
            return redirect(target)

        db = get_db()
        stored_names: list[str] = []
        cleared_tables: list[str] = []
        counts: dict[str, int] = {}
        labels = {
            "orders": "order",
            "payments": "payment row",
            "expenses": "expense",
            "notes": "note",
            "recurring": "recurring template",
        }
        try:
            if "orders" in selected:
                stored_names.extend(
                    row["stored_name"]
                    for row in db.execute(
                        "SELECT stored_name FROM attachments WHERE entity_type = 'order'"
                    ).fetchall()
                )
                db.execute("DELETE FROM attachments WHERE entity_type = 'order'")
                counts["orders"] = db.execute("DELETE FROM orders").rowcount
                cleared_tables.append("orders")
            if "expenses" in selected:
                stored_names.extend(
                    row["stored_name"]
                    for row in db.execute(
                        "SELECT stored_name FROM attachments WHERE entity_type = 'expense'"
                    ).fetchall()
                )
                db.execute("DELETE FROM attachments WHERE entity_type = 'expense'")
                counts["expenses"] = db.execute("DELETE FROM expenses").rowcount
                cleared_tables.append("expenses")
            if "payments" in selected:
                counts["payments"] = db.execute("DELETE FROM payments").rowcount
                cleared_tables.append("payments")
            if "notes" in selected:
                counts["notes"] = db.execute("DELETE FROM notes").rowcount
                cleared_tables.append("notes")
            if "recurring" in selected:
                counts["recurring"] = db.execute("DELETE FROM recurring_expenses").rowcount
                cleared_tables.append("recurring_expenses")
            for table in cleared_tables:
                db.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
            db.commit()
        except Exception:
            db.rollback()
            current_app.logger.exception("Data reset failed")
            flash("Reset failed — nothing was cleared. Check the application log.", "error")
            return redirect(target)

        for stored_name in stored_names:
            delete_upload_file(config["UPLOAD_DIR"], stored_name)

        parts = [
            f"{counts.get(key, 0)} {labels[key]}{'s' if counts.get(key, 0) != 1 else ''}"
            for key in ("orders", "payments", "expenses", "notes", "recurring")
            if key in selected
        ]
        flash(
            "Reset complete — cleared " + ", ".join(parts) + ". "
            f"Your settings, categories and backups were kept. Safety backup: {safety_archive.name}.",
            "success",
        )
        return redirect(target)

    @app.post("/data/open-folder")
    def open_data_folder():
        target = safe_next_url(request.form.get("next"), url_for("settings") + "#about")
        data_dir = Path(current_app.config["DATA_DIR"])
        if open_folder_in_file_manager(data_dir):
            flash("Opened NumDen's data folder.", "success")
        else:
            flash(f"Could not open a file manager here. Data folder: {data_dir}", "error")
        return redirect(target)

    @app.post("/backup-snooze")
    def snooze_backup():
        target = safe_next_url(request.form.get("next"), url_for("dashboard"))
        until = (
            datetime.now(timezone.utc) + timedelta(days=7)
        ).isoformat(timespec="seconds")
        db = get_db()
        db.execute(
            """
            INSERT INTO settings (key, value) VALUES ('backup_snooze_until', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (until,),
        )
        db.commit()
        flash("Okay — we'll remind you again in 7 days.", "success")
        return redirect(target)

    # -- health and errors --------------------------------------------------

    @app.get("/healthz")
    def healthz():
        get_db().execute("SELECT 1").fetchone()
        return {"status": "ok"}

    # -- updates ------------------------------------------------------------

    @app.get("/api/update")
    def update_status():
        data_dir = Path(current_app.config["DATA_DIR"])
        state = read_update_state(data_dir)
        if not state:
            state = {"available": False, "checking": True}
        state["current_version"] = APP_VERSION
        return jsonify(state)

    @app.post("/api/update/dismiss")
    def update_dismiss():
        payload = request.get_json(silent=True) or {}
        version = str(
            payload.get("version") or request.form.get("version") or ""
        ).strip()[:60]
        dismiss_update(current_app.config["DATA_DIR"], version)
        return jsonify({"ok": True})

    @app.post("/api/update/install")
    def update_install():
        data_dir = Path(current_app.config["DATA_DIR"])
        state = read_update_state(data_dir)
        if not state.get("available") or not state.get("asset_url"):
            return (
                jsonify({"ok": False, "error": "No update is available to install."}),
                400,
            )
        try:
            result = download_and_install_update(
                data_dir,
                state.get("asset_url", ""),
                state.get("asset_name", ""),
                state.get("sha256_url", ""),
                expected_size=state.get("asset_size") or None,
            )
            return jsonify(result)
        except Exception as exc:
            current_app.logger.exception("In-app update failed")
            return jsonify({"ok": False, "error": str(exc)[:500]}), 500

    @app.post("/api/update/check")
    def update_check_now_api():
        state = check_for_update(
            current_app.config["DATA_DIR"], APP_VERSION, force=True
        )
        state["current_version"] = APP_VERSION
        return jsonify(state)

    @app.post("/settings/updates")
    def save_update_settings():
        target = safe_next_url(
            request.form.get("next"), url_for("settings") + "#updates"
        )
        enabled = "1" if request.form.get("auto_update_check") else "0"
        db = get_db()
        db.execute(
            """
            INSERT INTO settings (key, value) VALUES ('auto_update_check', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (enabled,),
        )
        db.commit()
        get_settings()["auto_update_check"] = enabled
        if (
            enabled == "1"
            and current_app.config.get("UPDATE_CHECK_ALLOWED")
            and "update_checker" not in current_app.extensions
        ):
            try:
                interval = int(
                    os.environ.get("UPDATE_CHECK_INTERVAL_SECONDS", str(24 * 60 * 60))
                )
            except ValueError:
                interval = 24 * 60 * 60
            checker = UpdateChecker(
                Path(current_app.config["DATA_DIR"]),
                APP_VERSION,
                interval_seconds=interval,
            )
            checker.start()
            current_app.extensions["update_checker"] = checker
        flash("Update preferences saved.", "success")
        return redirect(target)

    @app.post("/settings/update-check")
    def check_update_now():
        target = safe_next_url(
            request.form.get("next"), url_for("settings") + "#updates"
        )
        state = check_for_update(
            current_app.config["DATA_DIR"], APP_VERSION, force=True
        )
        if state.get("last_error"):
            flash(
                f"Could not check for updates: {state['last_error']}", "error"
            )
        elif state.get("available"):
            flash(
                f"NumDen {state.get('latest_version')} is available. "
                "Use the update prompt to install it.",
                "success",
            )
        else:
            flash(f"NumDen is up to date (v{APP_VERSION}).", "success")
        return redirect(target)

    def _error_page(code: int, title: str, message: str):
        return (
            render_template("error.html", code=code, title=title, message=message),
            code,
        )

    @app.errorhandler(400)
    def handle_400(error):
        description = getattr(error, "description", None) or "The request could not be understood."
        return _error_page(400, "Bad request", description)

    @app.errorhandler(404)
    def handle_404(_error):
        return _error_page(
            404, "Not found", "That page or record does not exist. It may have been deleted."
        )

    @app.errorhandler(413)
    def handle_413(_error):
        return _error_page(
            413,
            "Upload too large",
            "That upload is too large. Keep each file under 10 MB and the whole upload under 64 MB.",
        )

    @app.errorhandler(500)
    def handle_500(_error):
        db = g.get("db")
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
        return _error_page(
            500,
            "Something went wrong",
            "The request could not be completed. Nothing was saved. Check the application log if it keeps happening.",
        )

    scheduler = None
    if start_scheduler is None:
        # NumDen uses an in-app monthly reminder; the old background weekly
        # scheduler is opt-in for anyone who still wants it running.
        start_scheduler = os.environ.get("ENABLE_BACKUP_SCHEDULER") == "1"
    if start_scheduler:
        scheduler = BackupScheduler(app)
        scheduler.start()
        app.extensions["backup_scheduler"] = scheduler

    update_allowed = (
        start_scheduler is not False
        and os.environ.get("DISABLE_UPDATE_CHECK") != "1"
    )
    app.config["UPDATE_CHECK_ALLOWED"] = update_allowed
    update_checker = None
    if update_allowed and auto_update_enabled(data_path):
        try:
            update_interval = int(
                os.environ.get(
                    "UPDATE_CHECK_INTERVAL_SECONDS",
                    str(24 * 60 * 60),
                )
            )
        except ValueError:
            update_interval = 24 * 60 * 60
        update_checker = UpdateChecker(
            data_path, APP_VERSION, interval_seconds=update_interval
        )
        update_checker.start()
        app.extensions["update_checker"] = update_checker

    return app


def _migrate_categories(conn: sqlite3.Connection, now: str) -> None:
    """Upgrade the first-version category table to the expanded bucket set."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'expense_categories'"
    ).fetchone()
    if row and row["sql"] and "'equipment'" not in row["sql"]:
        conn.execute("ALTER TABLE expense_categories RENAME TO expense_categories_legacy")
        conn.execute(EXPENSE_CATEGORIES_TABLE_SQL)
        conn.execute(
            """
            INSERT INTO expense_categories
                (key, label, hint, bucket, is_builtin, sort_order, created_at, updated_at)
            SELECT key, label, hint,
                   CASE bucket WHEN 'material' THEN 'materials' ELSE bucket END,
                   is_builtin, sort_order, created_at, updated_at
              FROM expense_categories_legacy
            """
        )
        conn.execute("DROP TABLE expense_categories_legacy")

    defaults = {category["key"]: category for category in DEFAULT_CATEGORIES}
    old_material_hint = (
        "Stock, packaging, blanks, parts — anything that goes into or around an order."
    )
    existing_rows = {
        item["key"]: dict(item)
        for item in conn.execute("SELECT * FROM expense_categories").fetchall()
    }

    material = existing_rows.get("material")
    if material and material["label"] == "Materials":
        hint = defaults["material"]["hint"] if material["hint"] == old_material_hint else material["hint"]
        conn.execute(
            "UPDATE expense_categories SET hint = ?, sort_order = ?, updated_at = ? WHERE key = 'material'",
            (hint, defaults["material"]["sort_order"], now),
        )

    bill = existing_rows.get("platform_bill")
    if bill and bill["label"] == "Platform bill (subscription + shipping)":
        conn.execute(
            """
            UPDATE expense_categories
               SET label = ?, hint = ?, sort_order = ?, updated_at = ?
             WHERE key = 'platform_bill'
            """,
            (
                defaults["platform_bill"]["label"],
                defaults["platform_bill"]["hint"],
                defaults["platform_bill"]["sort_order"],
                now,
            ),
        )
    elif bill:
        conn.execute(
            "UPDATE expense_categories SET sort_order = ?, updated_at = ? WHERE key = 'platform_bill'",
            (defaults["platform_bill"]["sort_order"], now),
        )

    other = existing_rows.get("other")
    if other and other["is_builtin"]:
        conn.execute(
            "UPDATE expense_categories SET sort_order = ?, updated_at = ? WHERE key = 'other'",
            (defaults["other"]["sort_order"], now),
        )

    for legacy_key in LEGACY_CATEGORY_KEYS:
        if legacy_key not in existing_rows:
            continue
        in_use = conn.execute(
            "SELECT 1 FROM expenses WHERE category = ? LIMIT 1", (legacy_key,)
        ).fetchone()
        if in_use:
            conn.execute(
                "UPDATE expense_categories SET bucket = 'platform', sort_order = 60, updated_at = ? WHERE key = ?",
                (now, legacy_key),
            )
        else:
            conn.execute("DELETE FROM expense_categories WHERE key = ?", (legacy_key,))


def extract_import_archive(archive_path: Path, work_dir: Path) -> None:
    """Safely extract a NumDen/SolBook .tar.gz or .zip backup and migrate its DB."""
    archive_path = Path(archive_path)
    work_dir = Path(work_dir)
    max_total = 512 * 1024 * 1024
    max_members = 5000
    manifest_bytes: bytes | None = None
    upload_names_for_validation: list[str] = []

    def validate_upload_name(filename: str, seen: set[str]) -> None:
        if (
            not filename
            or filename in (".", "..")
            or ".." in filename
            or filename in seen
        ):
            raise ValueError("That backup contains an unsafe upload name.")

    def parse_manifest(raw: bytes | None) -> dict | None:
        if raw is None:
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ValueError("That backup has an invalid manifest.json.") from exc
        if not isinstance(data, dict):
            raise ValueError("That backup has an invalid manifest.json.")
        return data

    def validate_manifest_files(manifest: dict | None, upload_names: list[str]) -> None:
        if not manifest:
            return
        files = manifest.get("files")
        if files is not None:
            if not isinstance(files, list) or sorted(
                str(name) for name in files
            ) != sorted(upload_names):
                raise ValueError(
                    "That backup's manifest does not match the uploaded files it contains."
                )

    if zipfile.is_zipfile(archive_path):
        try:
            zf = zipfile.ZipFile(archive_path)
        except (zipfile.BadZipFile, OSError) as exc:
            raise ValueError("That file is not a valid .zip backup.") from exc
        with zf:
            infos = zf.infolist()
            if len(infos) > max_members:
                raise ValueError("That backup contains too many files.")
            files = [
                info
                for info in infos
                if not (info.is_dir() or info.filename.endswith("/"))
            ]
            # Some people zip a .tar.gz backup inside a .zip; unwrap it.
            if len(files) == 1 and files[0].filename.lower().endswith((".tar.gz", ".tgz")):
                if files[0].file_size > max_total:
                    raise ValueError("That backup is too large to import.")
                nested = work_dir.parent / f".nested-{uuid.uuid4().hex}.tar.gz"
                try:
                    with zf.open(files[0]) as source, open(nested, "wb") as target:
                        shutil.copyfileobj(source, target)
                    extract_import_archive(nested, work_dir)
                    return
                finally:
                    try:
                        nested.unlink()
                    except FileNotFoundError:
                        pass
            pairs: list[tuple[zipfile.ZipInfo, str]] = []
            for info in files:
                name = info.filename
                if name.startswith("./"):
                    name = name[2:]
                pairs.append((info, name))
            names = [name for _info, name in pairs]
            if "ledger.db" not in names:
                roots = {
                    name.split("/", 1)[0]
                    for name in names
                    if "/" in name
                }
                if len(roots) == 1:
                    root = next(iter(roots))
                    if any(name == f"{root}/ledger.db" for name in names):
                        pairs = [
                            (info, name[len(root) + 1 :])
                            for info, name in pairs
                            if name.startswith(root + "/")
                        ]
            db_info = None
            manifest_info = None
            upload_infos: list[tuple[zipfile.ZipInfo, str]] = []
            seen_uploads: set[str] = set()
            total_size = 0
            for info, name in pairs:
                if not name or name.startswith("/") or "\\" in name:
                    raise ValueError("That backup contains an unsafe path.")
                parts = name.split("/")
                if ".." in parts or any(part == "." for part in parts):
                    raise ValueError("That backup contains an unsafe path.")
                total_size += info.file_size
                if total_size > max_total:
                    raise ValueError("That backup is too large to import.")
                if name == "ledger.db":
                    if db_info is not None:
                        raise ValueError("That backup contains more than one database.")
                    db_info = info
                elif name == "manifest.json":
                    if manifest_info is not None:
                        raise ValueError("That backup contains more than one manifest.")
                    manifest_info = info
                elif len(parts) == 2 and parts[0] == "uploads":
                    filename = parts[1]
                    validate_upload_name(filename, seen_uploads)
                    seen_uploads.add(filename)
                    upload_infos.append((info, filename))
                else:
                    raise ValueError(f"That backup contains an unexpected file: {name}")
            if db_info is None:
                raise ValueError("That archive does not contain a NumDen database (ledger.db).")
            if manifest_info is not None:
                manifest_bytes = zf.read(manifest_info)
            manifest_data = parse_manifest(manifest_bytes)
            upload_names_for_validation = [
                filename for _info, filename in upload_infos
            ]
            validate_manifest_files(manifest_data, upload_names_for_validation)
            work_dir.mkdir(parents=True, exist_ok=False)
            db_path = work_dir / "ledger.db"
            with zf.open(db_info) as source, open(db_path, "wb") as target:
                shutil.copyfileobj(source, target)
            uploads_dir = work_dir / "uploads"
            uploads_dir.mkdir(parents=True, exist_ok=True)
            for info, filename in upload_infos:
                with zf.open(info) as source, open(uploads_dir / filename, "wb") as target:
                    shutil.copyfileobj(source, target)
    else:
        try:
            tar = tarfile.open(archive_path, "r:gz")
        except (tarfile.TarError, OSError) as exc:
            raise ValueError(
                "That file is not a valid backup. Choose a .tar.gz, .tgz or .zip archive."
            ) from exc

        with tar:
            members = tar.getmembers()
            if len(members) > max_members:
                raise ValueError("That backup contains too many files.")
            db_member = None
            manifest_member = None
            upload_members: list[tuple[tarfile.TarInfo, str]] = []
            seen_uploads: set[str] = set()
            total_size = 0
            for member in members:
                name = member.name
                if not name or name.startswith("/") or "\\" in name:
                    raise ValueError("That backup contains an unsafe path.")
                parts = name.split("/")
                if ".." in parts:
                    raise ValueError("That backup contains an unsafe path.")
                if member.isdir():
                    if name.rstrip("/") not in ("uploads", "."):
                        raise ValueError("That backup contains unexpected folders.")
                    continue
                if not member.isfile():
                    raise ValueError("That backup contains a non-regular file.")
                total_size += member.size
                if total_size > max_total:
                    raise ValueError("That backup is too large to import.")
                if name == "ledger.db":
                    if db_member is not None:
                        raise ValueError("That backup contains more than one database.")
                    db_member = member
                elif name == "manifest.json":
                    if manifest_member is not None:
                        raise ValueError("That backup contains more than one manifest.")
                    manifest_member = member
                elif len(parts) == 2 and parts[0] == "uploads":
                    filename = parts[1]
                    validate_upload_name(filename, seen_uploads)
                    seen_uploads.add(filename)
                    upload_members.append((member, filename))
                else:
                    raise ValueError(f"That backup contains an unexpected file: {name}")

            if db_member is None:
                raise ValueError("That archive does not contain a NumDen database (ledger.db).")
            if manifest_member is not None:
                manifest_source = tar.extractfile(manifest_member)
                if manifest_source is None:
                    raise ValueError("Could not read the manifest from that backup.")
                with manifest_source:
                    manifest_bytes = manifest_source.read()
            manifest_data = parse_manifest(manifest_bytes)
            upload_names_for_validation = [
                filename for _member, filename in upload_members
            ]
            validate_manifest_files(manifest_data, upload_names_for_validation)

            work_dir.mkdir(parents=True, exist_ok=False)
            db_path = work_dir / "ledger.db"
            source = tar.extractfile(db_member)
            if source is None:
                raise ValueError("Could not read the database from that backup.")
            with source, open(db_path, "wb") as target:
                shutil.copyfileobj(source, target)

            uploads_dir = work_dir / "uploads"
            uploads_dir.mkdir(parents=True, exist_ok=True)
            for member, filename in upload_members:
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError("Could not read an upload from that backup.")
                with source, open(uploads_dir / filename, "wb") as target:
                    shutil.copyfileobj(source, target)

    # Validate and migrate the extracted database before touching live data.
    try:
        conn = sqlite3.connect(str(work_dir / "ledger.db"), timeout=15)
        try:
            check = conn.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise ValueError("The database in that backup failed its integrity check.")
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            required = {"orders", "expenses", "notes", "attachments", "settings"}
            if not required.issubset(tables):
                raise ValueError("That database is not a NumDen backup.")
            manifest = parse_manifest(manifest_bytes)
            manifest_counts = (
                manifest.get("counts") if isinstance(manifest, dict) else None
            )
            if isinstance(manifest_counts, dict):
                for table in ("orders", "expenses", "notes", "attachments", "payments"):
                    if table not in manifest_counts:
                        continue
                    try:
                        expected_count = int(manifest_counts[table])
                    except (TypeError, ValueError) as exc:
                        raise ValueError("That backup has invalid manifest counts.") from exc
                    actual_count = (
                        conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        if table in tables
                        else 0
                    )
                    if actual_count != expected_count:
                        raise ValueError(
                            "That backup's manifest counts do not match its database."
                        )
            missing_attachment_files = [
                row[0]
                for row in conn.execute("SELECT stored_name FROM attachments").fetchall()
                if row[0] not in set(upload_names_for_validation)
            ]
            if missing_attachment_files:
                raise ValueError(
                    "That backup is missing one or more attachment files listed in its database."
                )
            _prepare_database(conn)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.commit()
        finally:
            conn.close()
        # Collapse WAL into one clean database file for the swap.
        live_db = work_dir / "ledger.db"
        clean_db = work_dir / "ledger.clean.db"
        source = sqlite3.connect(str(live_db))
        try:
            target = sqlite3.connect(str(clean_db))
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
        os.replace(clean_db, live_db)
        for suffix in ("-wal", "-shm"):
            try:
                Path(str(live_db) + suffix).unlink()
            except FileNotFoundError:
                pass
    except sqlite3.DatabaseError as exc:
        raise ValueError("The database in that backup could not be read.") from exc


def _prepare_database(conn: sqlite3.Connection) -> None:
    """Create missing tables and migrate an existing NumDen database."""
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    existing_tables = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    prior_business = None
    prior_setup = None
    if "settings" in existing_tables:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'business_name'"
        ).fetchone()
        prior_business = row["value"] if row else None
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'setup_complete'"
        ).fetchone()
        prior_setup = row["value"] if row else None
    has_existing_data = False
    for table in ("orders", "expenses", "notes"):
        if table in existing_tables and conn.execute(
            f"SELECT 1 FROM {table} LIMIT 1"
        ).fetchone():
            has_existing_data = True
            break

    conn.executescript(SCHEMA_SQL)
    now = utc_now_iso()

    def ensure_column(table: str, column: str, ddl: str) -> None:
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    ensure_column("orders", "status", "TEXT NOT NULL DEFAULT 'paid'")
    ensure_column("orders", "refund_cents", "INTEGER NOT NULL DEFAULT 0")
    ensure_column("orders", "gross_total_cents", "INTEGER NOT NULL DEFAULT 0")
    ensure_column("expenses", "receipt_missing", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "UPDATE orders SET gross_total_cents = total_cents "
        "WHERE COALESCE(gross_total_cents, 0) = 0"
    )
    # Turnover now follows the platform-reported customer Total (including
    # customer-paid taxes/duties). Older CSV imports stored subtotal+shipping
    # in total_cents and the original Total in gross_total_cents; promote the
    # original Total once so existing ledgers match Shopify immediately.
    # Etsy rows are excluded because current Etsy imports intentionally
    # subtract buyer-remitted taxes/duties from total_cents.
    # The marker keeps this from touching later rows where total_cents is
    # intentionally below gross_total_cents (e.g. an unpaid outstanding balance).
    turnover_migration_key = "migration_turnover_total_v012"
    already_migrated = conn.execute(
        "SELECT 1 FROM settings WHERE key = ?", (turnover_migration_key,)
    ).fetchone()
    if not already_migrated:
        legacy_orders = conn.execute(
            "SELECT id, gross_total_cents, status, refund_cents FROM orders "
            "WHERE COALESCE(gross_total_cents, 0) > 0 "
            "AND gross_total_cents != total_cents "
            "AND lower(COALESCE(platform, '')) != 'etsy'"
        ).fetchall()
        for row in legacy_orders:
            gross = int(row["gross_total_cents"] or 0)
            status = (row["status"] or "paid").strip().lower()
            refund = int(row["refund_cents"] or 0)
            if status == "refunded":
                refund = gross
            elif status == "cancelled":
                refund = 0
            elif status == "part_refunded":
                refund = min(max(0, refund), max(0, gross - 1))
            conn.execute(
                "UPDATE orders SET total_cents = ?, refund_cents = ? WHERE id = ?",
                (gross, refund, row["id"]),
            )
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, '1')",
            (turnover_migration_key,),
        )

    _migrate_categories(conn, now)
    for key, value in DEFAULT_SETTINGS.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value)
        )
    if prior_setup is None and (
        has_existing_data or (prior_business and prior_business != "My shop")
    ):
        conn.execute("UPDATE settings SET value = '1' WHERE key = 'setup_complete'")
    for category in DEFAULT_CATEGORIES:
        conn.execute(
            """
            INSERT OR IGNORE INTO expense_categories
                (key, label, hint, bucket, is_builtin, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                category["key"],
                category["label"],
                category["hint"],
                category["bucket"],
                category["sort_order"],
                now,
                now,
            ),
        )
    conn.commit()


def _init_storage(app: Flask) -> None:
    data_dir = Path(app.config["DATA_DIR"])
    upload_dir = Path(app.config["UPLOAD_DIR"])
    backup_dir = Path(app.config["BACKUP_DIR"])
    export_dir = Path(app.config["EXPORT_DIR"])
    import_dir = Path(app.config["IMPORT_DIR"])
    for folder in (data_dir, upload_dir, backup_dir, export_dir, import_dir):
        folder.mkdir(parents=True, exist_ok=True)

    secret_path = data_dir / "secret_key"
    if secret_path.is_file():
        secret = secret_path.read_text(encoding="utf-8").strip()
    else:
        secret = secrets.token_hex(32)
        secret_path.write_text(secret + "\n", encoding="utf-8")
        try:
            os.chmod(secret_path, 0o600)
        except OSError:
            pass
    if not secret:
        secret = secrets.token_hex(32)
        secret_path.write_text(secret + "\n", encoding="utf-8")
    app.secret_key = secret

    conn = sqlite3.connect(str(app.config["DB_PATH"]), timeout=15)
    try:
        _prepare_database(conn)
    finally:
        conn.close()
