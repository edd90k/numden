from __future__ import annotations

import io
import os
import re
import sqlite3
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import (  # noqa: E402
    compute_summary,
    compute_tax_estimate,
    create_app,
    current_tax_year_start,
    estimate_uk_tax,
    format_money,
    parse_money,
    resolve_period,
    resolve_tax_year,
    uk_tax_year_bounds,
    uk_tax_year_for_date,
)
from backup import (  # noqa: E402
    backup_due,
    create_backup,
    database_has_data,
    list_backups,
    maybe_backup,
)

PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


class NumDenTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.app = create_app(data_dir=self.data_dir, start_scheduler=False)
        self.app.config.update(TESTING=True)
        # Most tests exercise an already-configured ledger; setup flow has its own test.
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        conn.execute("UPDATE settings SET value = '1' WHERE key = 'setup_complete'")
        conn.commit()
        conn.close()
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------

    def csrf(self, path="/"):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        match = re.search(r'name="_csrf" value="([^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(match, "CSRF token not found in page")
        return match.group(1)

    def post(self, path, data, **kwargs):
        if "attachments" in data:
            kwargs.setdefault("content_type", "multipart/form-data")
        return self.client.post(path, data=data, **kwargs)

    def order_payload(self, token, **overrides):
        data = {
            "_csrf": token,
            "order_date": date.today().isoformat(),
            "name": "Order 1",
            "platform": "Shopify",
            "total": "25.00",
            "shipping": "4.00",
            "fees": "1.50",
            "notes": "",
        }
        data.update(overrides)
        return data

    def create_order(self, token, **overrides):
        response = self.post("/orders/new?period=all", self.order_payload(token, **overrides))
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        return response

    def expense_payload(self, token, **overrides):
        data = {
            "_csrf": token,
            "expense_date": date.today().isoformat(),
            "name": "Kraft mailers",
            "category": "material",
            "amount": "6.00",
            "vendor": "Packaging Co",
            "notes": "",
        }
        data.update(overrides)
        return data

    def create_expense(self, token, **overrides):
        response = self.post("/expenses/new?period=all", self.expense_payload(token, **overrides))
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        return response

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        conn.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    # -- pure helpers ----------------------------------------------------

    def test_parse_money(self):
        self.assertEqual(parse_money("12.50"), 1250)
        self.assertEqual(parse_money("12,50"), 1250)
        self.assertEqual(parse_money("1,234.56"), 123456)
        self.assertEqual(parse_money("1.234,56"), 123456)
        self.assertEqual(parse_money("£ 1,000"), 100000)
        self.assertEqual(parse_money("0"), 0)
        self.assertEqual(parse_money("", required=False), 0)
        for bad in ("abc", "12.345", "-5", "£-5", "1,23,4", "12.3.4"):
            with self.assertRaises(ValueError, msg=bad):
                parse_money(bad)
        with self.assertRaises(ValueError):
            parse_money("", required=True)
        self.assertEqual(format_money(123456, "£"), "£1,234.56")
        self.assertEqual(format_money(-50, "£"), "-£0.50")
        self.assertEqual(format_money(-5, "$"), "-$0.05")

    def test_resolve_period(self):
        today = date(2026, 3, 15)
        this_month = resolve_period({"period": "this_month"}, today=today)
        self.assertEqual((this_month["start"], this_month["end"]), (date(2026, 3, 1), date(2026, 3, 31)))

        last_month = resolve_period({"period": "last_month"}, today=today)
        self.assertEqual((last_month["start"], last_month["end"]), (date(2026, 2, 1), date(2026, 2, 28)))

        last_30 = resolve_period({"period": "last_30_days"}, today=today)
        self.assertEqual((last_30["start"], last_30["end"]), (date(2026, 2, 14), date(2026, 3, 15)))
        self.assertEqual(last_30["label"], "Last 30 days")
        self.assertEqual(last_30["query"], {"period": "last_30_days"})

        default = resolve_period({}, today=today)
        self.assertEqual(default["key"], "last_30_days")
        self.assertEqual((default["start"], default["end"]), (date(2026, 2, 14), date(2026, 3, 15)))
        self.assertEqual(default["query"], {"period": "last_30_days"})

        custom_default = resolve_period({}, today=today, default_key="this_month")
        self.assertEqual(custom_default["key"], "this_month")
        self.assertEqual((custom_default["start"], custom_default["end"]), (date(2026, 3, 1), date(2026, 3, 31)))

        jan = resolve_period({"period": "last_month"}, today=date(2026, 1, 10))
        self.assertEqual((jan["start"], jan["end"]), (date(2025, 12, 1), date(2025, 12, 31)))

        this_year = resolve_period({"period": "this_year"}, today=today)
        self.assertEqual((this_year["start"], this_year["end"]), (date(2026, 1, 1), date(2026, 12, 31)))

        all_time = resolve_period({"period": "all"}, today=today)
        self.assertIsNone(all_time["start"])
        self.assertIsNone(all_time["end"])
        self.assertEqual(all_time["query"], {"period": "all"})

        custom = resolve_period({"period": "custom", "from": "2026-03-10", "to": "2026-03-02"}, today=today)
        self.assertEqual((custom["start"], custom["end"]), (date(2026, 3, 2), date(2026, 3, 10)))
        self.assertEqual(custom["query"], {"period": "custom", "from": "2026-03-02", "to": "2026-03-10"})

        invalid = resolve_period({"period": "custom", "from": "nope", "to": "2026-03-02"}, today=today)
        self.assertEqual(invalid["key"], "last_30_days")
        self.assertEqual((invalid["start"], invalid["end"]), (date(2026, 2, 14), date(2026, 3, 15)))
        invalid_month = resolve_period({"period": "custom", "from": "nope", "to": "2026-03-02"}, today=today, default_key="this_month")
        self.assertEqual(invalid_month["key"], "this_month")
        self.assertEqual((invalid_month["start"], invalid_month["end"]), (date(2026, 3, 1), date(2026, 3, 31)))

    # -- pages -----------------------------------------------------------

    def test_empty_dashboard_and_health(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertNotIn("Books at", html)
        self.assertNotIn("Every sale, fee, postage label", html)
        self.assertIn('class="period-hero"', html)
        self.assertIn(">My shop</a>", html)
        self.assertNotIn("SHOP<span", html)
        self.assertIn("No orders in this period", html)
        self.assertIn("No expenses in this period", html)
        self.assertIn("Content-Security-Policy", response.headers)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")

        health = self.client.get("/healthz")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json(), {"status": "ok"})

        missing = self.client.get("/orders/999/edit")
        self.assertEqual(missing.status_code, 404)
        self.assertIn("Not found", missing.get_data(as_text=True))

    def test_version_is_shown_in_settings_and_footer(self):
        from version import __version__

        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="about"', html)
        self.assertIn(f"v{__version__}", html)
        self.assertIn("Desktop Flatpak", html)
        self.assertIn(f"NumDen v{__version__}", self.client.get("/").get_data(as_text=True))

    def test_csrf_is_required(self):
        response = self.post("/orders/new", {"name": "No token"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.query("SELECT * FROM orders"), [])

        response = self.post("/backup-now", {})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list_backups(self.data_dir / "backups"), [])

    # -- orders + totals -------------------------------------------------

    def test_order_crud_and_totals(self):
        token = self.csrf("/")
        self.create_order(token)
        self.create_order(token, name="Order 2", total="10.00", shipping="0.00", fees="0.50")

        orders = self.query("SELECT * FROM orders ORDER BY id")
        self.assertEqual(len(orders), 2)
        self.assertEqual(orders[0]["total_cents"], 2500)
        self.assertEqual(orders[0]["shipping_cents"], 400)
        self.assertEqual(orders[0]["fees_cents"], 150)

        with self.app.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["order_count"], 2)
        self.assertEqual(summary["turnover"], 3500)
        self.assertEqual(summary["order_shipping"], 400)
        self.assertEqual(summary["order_fees"], 200)
        self.assertEqual(summary["order_costs"], 600)
        self.assertEqual(summary["order_left"], 2900)
        self.assertEqual(summary["total_expenses"], 600)
        self.assertEqual(summary["left_over"], 2900)
        self.assertEqual(summary["avg_order"], 1750)

        html = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("£35.00", html)
        self.assertIn("£6.00", html)
        self.assertIn("£29.00", html)
        self.assertIn("£17.50", html)
        self.assertIn("2 orders", html)
        self.assertIn("Order 2", html)

        # Edit the first order.
        edit = self.client.get("/orders/1/edit?period=all")
        self.assertEqual(edit.status_code, 200)
        self.assertIn('value="25.00"', edit.get_data(as_text=True))
        response = self.post(
            "/orders/1/edit?period=all",
            self.order_payload(token, name="Order 1 edited", total="30.00", shipping="5.00", fees="2.00", notes="Updated"),
        )
        self.assertEqual(response.status_code, 302)
        row = self.query("SELECT * FROM orders WHERE id = 1")[0]
        self.assertEqual(row["name"], "Order 1 edited")
        self.assertEqual(row["total_cents"], 3000)
        self.assertEqual(row["notes"], "Updated")

        with self.app.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["turnover"], 4000)
        self.assertEqual(summary["left_over"], 3250)

        # Delete the second order.
        response = self.post("/orders/2/delete?period=all", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.query("SELECT * FROM orders")), 1)

    def test_order_validation(self):
        token = self.csrf("/")
        response = self.post(
            "/orders/new?period=all",
            self.order_payload(token, order_date="not-a-date", name="", platform="", total="abc", shipping="-2", fees="1.234"),
        )
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn("must be a valid date", html)
        self.assertIn("Order / customer is required", html)
        self.assertIn("Platform is required", html)
        self.assertIn("Total price must be a number", html)
        self.assertIn("cannot be negative", html)
        self.assertIn("at most 2 decimal places", html)
        self.assertEqual(self.query("SELECT * FROM orders"), [])

    def test_new_order_prefill_and_fee_history(self):
        # No history: empty next number, 30.00 total, zero shipping and fees.
        html = self.client.get("/orders/new").get_data(as_text=True)
        self.assertIn('id="name" name="name" value=""', html)
        self.assertIn('id="total" name="total" inputmode="decimal" value="30.00"', html)
        self.assertIn('id="shipping" name="shipping" inputmode="decimal" value="0.00"', html)
        self.assertIn('id="fees" name="fees" inputmode="decimal" value="0.00"', html)
        self.assertIn('<option value="0.00">', html)

        token = self.csrf("/")
        self.create_order(token, name="2000", fees="0.85")
        self.create_order(token, name="2001", fees="0.85")
        self.create_order(token, name="2003", fees="1.25")
        self.create_order(token, name="Shopify sale 01 Jan 2027", fees="1.17")
        self.create_order(token, name="9999", platform="Etsy", fees="4.14")

        html = self.client.get("/orders/new").get_data(as_text=True)
        self.assertIn('id="name" name="name" value="2004"', html)
        self.assertIn('id="total" name="total" inputmode="decimal" value="30.00"', html)
        self.assertIn('id="shipping" name="shipping" inputmode="decimal" value="0.00"', html)
        self.assertIn('id="fees" name="fees" inputmode="decimal" value="0.00"', html)
        self.assertIn('list="fee-suggestions"', html)

        datalist = html.split('<datalist id="fee-suggestions">', 1)[1].split("</datalist>", 1)[0]
        fees = re.findall(r'<option value="([^"]+)">', datalist)
        self.assertEqual(fees[0], "0.00")
        self.assertEqual(fees[1], "0.85")
        self.assertIn("1.25", fees)
        self.assertIn("1.17", fees)
        self.assertNotIn("4.14", fees)  # Etsy-only fee is not a Shopify suggestion

        # Editing an existing order still shows its stored values.
        edit_html = self.client.get("/orders/1/edit").get_data(as_text=True)
        self.assertIn('id="name" name="name" value="2000"', edit_html)
        self.assertIn('id="fees" name="fees" inputmode="decimal" value="0.85"', edit_html)

    def test_expenses_and_full_totals(self):
        token = self.csrf("/")
        self.create_order(token)  # 25.00 total, 4.00 postage, 1.50 fees
        self.create_expense(token, name="Kraft mailers", category="material", amount="6.00", vendor="Packaging Co")
        self.create_expense(token, name="Label printer", category="equipment", amount="10.00", vendor="Tech Shop")
        self.create_expense(token, name="Boxes & tissue", category="packaging", amount="3.00", vendor="Packaging Co")
        self.create_expense(token, name="Shopify monthly bill", category="platform_bill", amount="25.00", vendor="Shopify")
        self.create_expense(token, name="Promo stickers", category="marketing", amount="4.00", vendor="StickerMule")
        self.create_expense(token, name="Bank charge", category="other", amount="1.00", vendor="Bank")

        with self.app.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["materials"], 600)
        self.assertEqual(summary["equipment"], 1000)
        self.assertEqual(summary["packaging"], 300)
        self.assertEqual(summary["platform_bills"], 2500)
        self.assertEqual(summary["platform_total"], 2500)
        self.assertEqual(summary["marketing"], 400)
        self.assertEqual(summary["other"], 100)
        self.assertEqual(summary["logged_expenses"], 4900)
        self.assertEqual(summary["total_expenses"], 4900 + 400 + 150)
        self.assertEqual(summary["left_over"], 2500 - 5450)
        self.assertEqual(summary["order_left"], 1950)
        self.assertAlmostEqual(summary["margin"], -118.0)

        html = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("£25.00", html)
        self.assertIn("£54.50", html)
        self.assertIn("-£29.50", html)
        self.assertIn("stat--negative", html)
        self.assertIn("Kraft mailers", html)
        self.assertIn("Packaging Co", html)
        self.assertIn("Label printer", html)
        self.assertIn("Promo stickers", html)
        for label in ("Materials", "Equipment", "Packaging", "Platform + Shipping", "Marketing", "Other"):
            self.assertIn(label, html)

        # Edit an expense and move it to another category.
        edit = self.client.get("/expenses/1/edit?period=all")
        self.assertEqual(edit.status_code, 200)
        response = self.post(
            "/expenses/1/edit?period=all",
            self.expense_payload(token, name="Kraft mailers x2", amount="8.50", category="other", vendor="New Supplier"),
        )
        self.assertEqual(response.status_code, 302)
        row = self.query("SELECT * FROM expenses WHERE id = 1")[0]
        self.assertEqual(row["amount_cents"], 850)
        self.assertEqual(row["category"], "other")
        self.assertEqual(row["vendor"], "New Supplier")

        response = self.post("/expenses/2/delete?period=all", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.query("SELECT * FROM expenses")), 5)

    def test_expense_validation(self):
        token = self.csrf("/")
        response = self.post(
            "/expenses/new?period=all",
            self.expense_payload(token, name="", category="bogus", amount="", expense_date="2026-13-40"),
        )
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn("Name is required", html)
        self.assertIn("Choose a valid category", html)
        self.assertIn("Cost is required", html)
        self.assertIn("valid date", html)
        self.assertEqual(self.query("SELECT * FROM expenses"), [])

    def test_period_filtering(self):
        token = self.csrf("/")
        today = date.today()
        this_month_date = today.replace(day=1)
        last_month_date = this_month_date - timedelta(days=1)
        last_year_date = date(today.year - 1, 6, 15)

        for name, day in (
            ("This Month Order", this_month_date),
            ("Last Month Order", last_month_date),
            ("Last Year Order", last_year_date),
        ):
            self.create_order(token, name=name, order_date=day.isoformat())

        this_html = self.client.get("/?period=this_month").get_data(as_text=True)
        self.assertIn("This Month Order", this_html)
        self.assertNotIn("Last Month Order", this_html)
        self.assertNotIn("Last Year Order", this_html)

        last_html = self.client.get("/?period=last_month").get_data(as_text=True)
        self.assertIn("Last Month Order", last_html)
        self.assertNotIn("This Month Order", last_html)

        year_html = self.client.get("/?period=this_year").get_data(as_text=True)
        self.assertIn("This Month Order", year_html)
        self.assertNotIn("Last Year Order", year_html)

        all_html = self.client.get("/?period=all").get_data(as_text=True)
        for name in ("This Month Order", "Last Month Order", "Last Year Order"):
            self.assertIn(name, all_html)

        custom_url = (
            f"/?period=custom&from={last_month_date.isoformat()}&to={this_month_date.isoformat()}"
        )
        custom_html = self.client.get(custom_url).get_data(as_text=True)
        self.assertIn("This Month Order", custom_html)
        self.assertIn("Last Month Order", custom_html)
        self.assertNotIn("Last Year Order", custom_html)

    def test_default_period_is_last_30_days_and_settings_override(self):
        token = self.csrf("/")
        today = date.today()
        self.create_order(token, name="Recent Order", order_date=today.isoformat())
        self.create_order(
            token,
            name="Old Order",
            order_date=(today - timedelta(days=40)).isoformat(),
        )

        # No period in the URL -> defaults to Last 30 days.
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="pill is-active" href="/?period=last_30_days"', html)
        self.assertIn("Recent Order", html)
        self.assertNotIn("Old Order", html)
        self.assertIn("Last 30 days", html)

        # Change the default to This month in Settings.
        response = self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "My shop",
                "currency_preset": "£",
                "currency_custom": "",
                "theme": "vstanced",
                "default_period": "this_month",
            },
        )
        self.assertEqual(response.status_code, 302)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["default_period"], "this_month")

        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="pill is-active" href="/?period=this_month"', html)
        self.assertIn("Recent Order", html)
        self.assertNotIn("Old Order", html)
        self.assertIn("This month", html)
        settings_html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="default_period" name="default_period"', settings_html)
        self.assertIn("Last 30 days", settings_html)

        # Invalid default values are rejected.
        response = self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "My shop",
                "currency_preset": "£",
                "theme": "vstanced",
                "default_period": "nonsense",
            },
        )
        self.assertEqual(response.status_code, 400)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["default_period"], "this_month")

        # Default to All time.
        self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "My shop",
                "currency_preset": "£",
                "theme": "vstanced",
                "default_period": "all",
            },
        )
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="pill is-active" href="/?period=all"', html)
        self.assertIn("Recent Order", html)
        self.assertIn("Old Order", html)

    def test_last_30_days_filter(self):
        token = self.csrf("/")
        today = date.today()
        for name, day in (
            ("Today Order", today),
            ("Day 29 Order", today - timedelta(days=29)),
            ("Day 30 Order", today - timedelta(days=30)),
        ):
            self.create_order(token, name=name, order_date=day.isoformat())

        html = self.client.get("/?period=last_30_days").get_data(as_text=True)
        self.assertIn("Today Order", html)
        self.assertIn("Day 29 Order", html)
        self.assertNotIn("Day 30 Order", html)
        self.assertIn('class="pill is-active" href="/?period=last_30_days"', html)
        self.assertIn("Last 30 days", html)

    # -- attachments -----------------------------------------------------

    def test_attachment_upload_download_and_delete(self):
        token = self.csrf("/")
        data = self.order_payload(token)
        data["attachments"] = [
            (io.BytesIO(PDF), "../../receipt.pdf"),
            (io.BytesIO(PNG), "screenshot.png"),
        ]
        response = self.post("/orders/new?period=all", data)
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))

        attachments = self.query("SELECT * FROM attachments ORDER BY id")
        self.assertEqual(len(attachments), 2)
        self.assertEqual(attachments[0]["filename"], "receipt.pdf")
        self.assertEqual(attachments[0]["mime"], "application/pdf")
        self.assertEqual(attachments[1]["mime"], "image/png")
        for item in attachments:
            self.assertNotIn("/", item["stored_name"])
            self.assertNotIn("..", item["stored_name"])
            path = self.data_dir / "uploads" / item["stored_name"]
            self.assertTrue(path.is_file())

        download = self.client.get(f"/attachments/{attachments[0]['id']}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, PDF)
        self.assertEqual(download.mimetype, "application/pdf")
        self.assertIn("inline", download.headers["Content-Disposition"])
        self.assertIn("receipt.pdf", download.headers["Content-Disposition"])
        self.assertEqual(download.headers["Cache-Control"], "private, no-store")
        download.close()

        # Add another file on edit and remove one existing attachment.
        edit_data = self.order_payload(token, name="Order 1")
        edit_data["attachments"] = [(io.BytesIO(b"hello invoice\n"), "notes.txt")]
        response = self.post("/orders/1/edit?period=all", edit_data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.query("SELECT * FROM attachments")), 3)

        removed = attachments[1]
        response = self.post(f"/attachments/{removed['id']}/delete?period=all", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertFalse((self.data_dir / "uploads" / removed["stored_name"]).exists())
        self.assertEqual(len(self.query("SELECT * FROM attachments")), 2)

        # Deleting the order removes the remaining files and rows.
        response = self.post("/orders/1/delete?period=all", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT * FROM attachments"), [])
        self.assertEqual(list((self.data_dir / "uploads").iterdir()), [])

    def test_upload_rejections_leave_no_partial_record(self):
        token = self.csrf("/")

        data = self.order_payload(token)
        data["attachments"] = (io.BytesIO(b"MZ\x90\x00"), "virus.exe")
        response = self.post("/orders/new?period=all", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("not an allowed file type", response.get_data(as_text=True))
        self.assertEqual(self.query("SELECT * FROM orders"), [])

        data = self.order_payload(token)
        data["attachments"] = (io.BytesIO(b"this is not a pdf"), "fake.pdf")
        response = self.post("/orders/new?period=all", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("does not look like a valid PDF", response.get_data(as_text=True))
        self.assertEqual(self.query("SELECT * FROM orders"), [])

        self.app.config["MAX_FILES_PER_UPLOAD"] = 2
        data = self.order_payload(token)
        data["attachments"] = [
            (io.BytesIO(PDF), "a.pdf"),
            (io.BytesIO(PDF), "b.pdf"),
            (io.BytesIO(PDF), "c.pdf"),
        ]
        response = self.post("/orders/new?period=all", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("at most 2 files", response.get_data(as_text=True))
        self.assertEqual(self.query("SELECT * FROM orders"), [])

        self.app.config["MAX_FILES_PER_UPLOAD"] = 5
        self.app.config["MAX_UPLOAD_BYTES"] = 16
        data = self.order_payload(token)
        data["attachments"] = (io.BytesIO(PDF), "big.pdf")
        response = self.post("/orders/new?period=all", data)
        self.assertEqual(response.status_code, 400)
        self.assertIn("larger than 16 B", response.get_data(as_text=True))
        self.assertEqual(self.query("SELECT * FROM orders"), [])

        # Expense uploads use the same validation.
        data = self.expense_payload(token)
        data["attachments"] = (io.BytesIO(b"not a pdf"), "fake-invoice.pdf")
        response = self.post("/expenses/new?period=all", data)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.query("SELECT * FROM expenses"), [])

    def test_missing_attachment_file_returns_404(self):
        token = self.csrf("/")
        data = self.order_payload(token)
        data["attachments"] = (io.BytesIO(PDF), "receipt.pdf")
        self.post("/orders/new?period=all", data)
        item = self.query("SELECT * FROM attachments")[0]
        (self.data_dir / "uploads" / item["stored_name"]).unlink()
        response = self.client.get(f"/attachments/{item['id']}")
        self.assertEqual(response.status_code, 404)

    # -- notes -----------------------------------------------------------

    def test_notes_crud(self):
        token = self.csrf("/")
        response = self.post("/notes?period=all", {"_csrf": token, "body": "Order more mailers\nby Friday"})
        self.assertEqual(response.status_code, 302)
        notes = self.query("SELECT * FROM notes")
        self.assertEqual(len(notes), 1)
        html = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Order more mailers", html)

        response = self.post("/notes/1/edit?period=all", {"_csrf": token, "body": "Updated note"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT * FROM notes")[0]["body"], "Updated note")

        response = self.post("/notes?period=all", {"_csrf": token, "body": "   "})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.query("SELECT * FROM notes")), 1)

        response = self.post("/notes/1/delete?period=all", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.query("SELECT * FROM notes"), [])
        response = self.post("/notes/99/delete?period=all", {"_csrf": token})
        self.assertEqual(response.status_code, 404)

    # -- settings --------------------------------------------------------

    def test_settings_and_currency(self):
        token = self.csrf("/settings")
        response = self.post(
            "/settings",
            {"_csrf": token, "business_name": "Depep Workshop", "currency": "$"},
        )
        self.assertEqual(response.status_code, 302)
        self.create_order(token, total="12.50", shipping="0", fees="0")
        html = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Depep Workshop", html)
        self.assertIn("$12.50", html)
        self.assertNotIn("£12.50", html)

        response = self.post("/settings", {"_csrf": token, "business_name": "", "currency": ""})
        self.assertEqual(response.status_code, 400)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["business_name"], "Depep Workshop")
        self.assertEqual(settings["currency"], "$")

    def test_backup_download_works_and_old_import_removed(self):
        token = self.csrf("/settings")
        self.post("/backup-now", {"_csrf": token})
        backup = list_backups(self.data_dir / "backups")[0]
        download = self.client.get(f"/backups/{backup['name']}/download")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.mimetype, "application/gzip")
        self.assertTrue(download.data.startswith(b"\x1f\x8b"))
        self.assertIn("attachment", download.headers["Content-Disposition"])
        download.close()
        self.assertEqual(self.client.get("/backups/ledger.db/download").status_code, 404)
        self.assertEqual(self.client.get("/backups/shop-ledger-20260101-000000.tar.gz/download").status_code, 404)
        self.assertEqual(self.post("/import-backup", {"_csrf": token}).status_code, 404)
        self.assertIn("CSV import", self.client.get("/settings").get_data(as_text=True))
        self.assertNotIn("Import from 90ks", self.client.get("/settings").get_data(as_text=True))

    def test_backup_archive_contains_db_uploads_and_manifest(self):
        token = self.csrf("/")
        data = self.order_payload(token, name="Backup Test Order")
        data["attachments"] = (io.BytesIO(PDF), "receipt.pdf")
        self.post("/orders/new?period=all", data)
        attachment = self.query("SELECT * FROM attachments")[0]

        backup_dir = self.data_dir / "backups"
        # No backup exists yet and there is data, so the scheduler would create one.
        first = maybe_backup(self.data_dir / "ledger.db", self.data_dir / "uploads", backup_dir, force=False)
        self.assertIsNotNone(first)
        self.assertIsNone(maybe_backup(self.data_dir / "ledger.db", self.data_dir / "uploads", backup_dir, force=False))
        archive = maybe_backup(self.data_dir / "ledger.db", self.data_dir / "uploads", backup_dir, force=True)
        self.assertIsNotNone(archive)
        self.assertNotEqual(archive, first)
        self.assertTrue(archive.is_file())
        self.assertTrue(archive.name.startswith("numden-"))

        with tarfile.open(archive, "r:gz") as tar:
            names = tar.getnames()
            self.assertIn("ledger.db", names)
            self.assertIn("manifest.json", names)
            self.assertIn(f"uploads/{attachment['stored_name']}", names)

            extract_dir = Path(self.tmp.name) / "restored"
            extract_dir.mkdir()
            tar.extractall(extract_dir, filter="data")

        manifest = (extract_dir / "manifest.json").read_text(encoding="utf-8")
        self.assertIn('"orders": 1', manifest)
        self.assertIn('"attachments": 1', manifest)
        restored = sqlite3.connect(extract_dir / "ledger.db")
        try:
            row = restored.execute("SELECT name, total_cents FROM orders").fetchone()
            self.assertEqual(row, ("Backup Test Order", 2500))
        finally:
            restored.close()
        self.assertEqual((extract_dir / "uploads" / attachment["stored_name"]).read_bytes(), PDF)

    def test_backup_due_retention_and_manual_button(self):
        db_path = self.data_dir / "ledger.db"
        upload_dir = self.data_dir / "uploads"
        backup_dir = self.data_dir / "backups"

        self.assertFalse(database_has_data(db_path))
        self.assertTrue(backup_due(backup_dir))
        self.assertIsNone(maybe_backup(db_path, upload_dir, backup_dir))

        token = self.csrf("/settings")
        self.create_order(token)
        self.assertTrue(database_has_data(db_path))

        archive = maybe_backup(db_path, upload_dir, backup_dir)
        self.assertIsNotNone(archive)
        self.assertFalse(backup_due(backup_dir))

        # Make the archive look 31 days old: a new one becomes due (monthly).
        old_time = time.time() - 31 * 86400
        os.utime(archive, (old_time, old_time))
        self.assertTrue(backup_due(backup_dir))
        second = maybe_backup(db_path, upload_dir, backup_dir)
        self.assertIsNotNone(second)
        self.assertNotEqual(second, archive)

        # Retention keeps only the newest N archives.
        for _ in range(3):
            time.sleep(0.01)
            create_backup(db_path, upload_dir, backup_dir, keep=2)
        self.assertEqual(len(list_backups(backup_dir)), 2)

        # The manual "Back up now" button creates an archive.
        before = len(list_backups(backup_dir))
        response = self.post("/backup-now", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(list_backups(backup_dir)), before + 1)
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Backup created", page)
        self.assertIn("numden-", page)

    def test_monthly_backup_reminder_snooze_and_open_folder(self):
        token = self.csrf("/")
        self.create_order(token)

        # No backup yet + data -> monthly reminder modal on the dashboard.
        html = self.client.get("/?period=this_month").get_data(as_text=True)
        self.assertIn("Monthly backup reminder", html)
        self.assertIn("no backup of your ledger yet", html)
        self.assertIn("Open backup folder", html)

        # Remind me later snoozes the prompt.
        response = self.post("/backup-snooze", {"_csrf": token, "next": "/"})
        self.assertEqual(response.status_code, 302)
        html = self.client.get("/?period=this_month").get_data(as_text=True)
        self.assertNotIn("backup-modal", html)

        # Back up now (from the settings panel) creates an archive and opens the folder.
        with mock.patch("app.open_folder_in_file_manager", return_value=True) as opener:
            response = self.post(
                "/backup-now",
                {"_csrf": token, "next": "/", "open_folder": "1"},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        opener.assert_called_once()
        html = response.get_data(as_text=True)
        self.assertIn("Backup created", html)
        self.assertIn("Opened the backups folder", html)

        # Fresh backup -> no reminder.
        html = self.client.get("/?period=this_month").get_data(as_text=True)
        self.assertNotIn("backup-modal", html)

        # A backup older than 30 days makes the monthly prompt due again.
        backup = list_backups(self.data_dir / "backups")[0]["path"]
        old_time = time.time() - 31 * 86400
        os.utime(backup, (old_time, old_time))
        html = self.client.get("/?period=this_month").get_data(as_text=True)
        self.assertIn("backup-modal", html)
        self.assertIn("Time to back up your ledger", html)
        self.assertIn("31 days ago", html)

        # Explicit open-folder button.
        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/backups/open-folder",
                {"_csrf": token, "next": "/settings#backups"},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Opened the backups folder", response.get_data(as_text=True))

    # -- expense categories ---------------------------------------------

    def test_platform_bill_category_and_totals(self):
        token = self.csrf("/")
        form_html = self.client.get("/expenses/new").get_data(as_text=True)
        self.assertIn("Platform + Shipping", form_html)
        self.assertIn("One platform bill covering your plan and shipping/labels", form_html)

        self.create_order(token)  # 25.00 total, 4.00 postage, 1.50 fees
        self.create_expense(
            token,
            name="Shopify monthly bill",
            category="platform_bill",
            amount="25.00",
            vendor="Shopify",
            notes="Plan + shipping labels on one bill",
        )

        with self.app.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["platform_bills"], 2500)
        self.assertEqual(summary["platform_total"], 2500)
        self.assertEqual(summary["subscriptions"], 0)
        self.assertEqual(summary["platform_shipping"], 0)
        self.assertEqual(summary["platform_other"], 0)
        self.assertEqual(summary["materials"], 0)
        self.assertEqual(summary["equipment"], 0)
        self.assertEqual(summary["packaging"], 0)
        self.assertEqual(summary["marketing"], 0)
        self.assertEqual(summary["logged_expenses"], 2500)
        self.assertEqual(summary["total_expenses"], 3050)
        self.assertEqual(summary["left_over"], -550)

        html = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Platform + Shipping", html)
        self.assertIn("£25.00", html)
        self.assertIn("-£5.50", html)

        edit_html = self.client.get("/expenses/1/edit?period=all").get_data(as_text=True)
        self.assertIn('value="platform_bill" selected', edit_html)

    def test_category_admin_add_edit_regroup_delete(self):
        token = self.csrf("/settings")
        settings_html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Expense categories", settings_html)
        for label in ("Materials", "Equipment", "Packaging", "Platform + Shipping", "Marketing", "Other"):
            self.assertIn(label, settings_html)
        self.assertIn("Add category", settings_html)

        # Add a custom category.
        response = self.post(
            "/settings/categories/new",
            {
                "_csrf": token,
                "label": "Samples & inserts",
                "bucket": "materials",
                "hint": "Promo samples and inserts.",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/settings#categories"))
        row = self.query("SELECT * FROM expense_categories WHERE key = 'samples_inserts'")[0]
        self.assertEqual(row["label"], "Samples & inserts")
        self.assertEqual(row["bucket"], "materials")
        self.assertEqual(row["is_builtin"], 0)

        form_html = self.client.get("/expenses/new").get_data(as_text=True)
        self.assertIn("Samples &amp; inserts", form_html)
        self.assertIn("Promo samples and inserts.", form_html)

        # Use it on an expense: it lands under Materials.
        self.create_expense(
            token,
            name="Sample pack",
            category="samples_inserts",
            amount="7.50",
            vendor="Print Shop",
        )
        with self.app.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["materials"], 750)
        self.assertEqual(summary["platform_total"], 0)

        # Rename and regroup it under Marketing.
        response = self.post(
            "/settings/categories/samples_inserts/edit",
            {
                "_csrf": token,
                "label": "Samples & promo",
                "bucket": "marketing",
                "hint": "Samples and promo inserts.",
            },
        )
        self.assertEqual(response.status_code, 302)
        row = self.query("SELECT * FROM expense_categories WHERE key = 'samples_inserts'")[0]
        self.assertEqual(row["label"], "Samples & promo")
        self.assertEqual(row["bucket"], "marketing")

        with self.app.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["materials"], 0)
        self.assertEqual(summary["marketing"], 750)
        self.assertEqual(summary["platform_total"], 0)

        html = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Samples &amp; promo", html)
        self.assertIn("Marketing", html)
        self.assertIn("£7.50", html)

        # A category in use cannot be deleted.
        response = self.post(
            "/settings/categories/samples_inserts/delete",
            {"_csrf": token},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("used by 1 expense", response.get_data(as_text=True))
        self.assertEqual(
            len(self.query("SELECT * FROM expense_categories WHERE key = 'samples_inserts'")),
            1,
        )

        # Remove the expense, then the custom category can go.
        self.post("/expenses/1/delete?period=all", {"_csrf": token})
        response = self.post("/settings/categories/samples_inserts/delete", {"_csrf": token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.query("SELECT * FROM expense_categories WHERE key = 'samples_inserts'"), []
        )
        self.assertNotIn(
            "Samples &amp; promo",
            self.client.get("/expenses/new").get_data(as_text=True),
        )

    def test_builtin_category_edit_restart_and_delete_protection(self):
        token = self.csrf("/settings")

        # Duplicate names and bad groups are rejected.
        response = self.post(
            "/settings/categories/new",
            {"_csrf": token, "label": "Materials", "bucket": "materials", "hint": ""},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("already exists", response.get_data(as_text=True))

        response = self.post(
            "/settings/categories/new",
            {"_csrf": token, "label": "Odd bucket", "bucket": "nonsense", "hint": ""},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("valid totals group", response.get_data(as_text=True))

        # Built-in platform_bill can be renamed; the key stays stable.
        response = self.post(
            "/settings/categories/platform_bill/edit",
            {
                "_csrf": token,
                "label": "Shopify monthly bill",
                "bucket": "platform",
                "hint": "Plan and shipping on one bill.",
            },
        )
        self.assertEqual(response.status_code, 302)
        row = self.query("SELECT * FROM expense_categories WHERE key = 'platform_bill'")[0]
        self.assertEqual(row["label"], "Shopify monthly bill")
        self.assertEqual(row["is_builtin"], 1)

        # Existing expenses pick up the new label, and the dropdown shows it.
        self.create_expense(
            token,
            name="Shopify bill",
            category="platform_bill",
            amount="25.00",
            vendor="Shopify",
        )
        self.assertIn("Shopify monthly bill", self.client.get("/expenses/new").get_data(as_text=True))
        self.assertIn("Shopify monthly bill", self.client.get("/?period=all").get_data(as_text=True))

        # A custom category with a colliding slug gets a unique key.
        for label in ("Shopify fees", "Shopify fees!"):
            response = self.post(
                "/settings/categories/new",
                {"_csrf": token, "label": label, "bucket": "platform", "hint": ""},
            )
            self.assertEqual(response.status_code, 302)
        keys = [r["key"] for r in self.query("SELECT key FROM expense_categories WHERE label LIKE 'Shopify fees%' ORDER BY key")]
        self.assertEqual(keys, ["shopify_fees", "shopify_fees_2"])

        # Built-ins cannot be deleted.
        response = self.post(
            "/settings/categories/material/delete",
            {"_csrf": token},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Built-in categories cannot be deleted", response.get_data(as_text=True))
        self.assertEqual(
            len(self.query("SELECT * FROM expense_categories WHERE key = 'material'")), 1
        )

        # Restarting the app keeps renames and custom categories.
        restarted = create_app(data_dir=self.data_dir, start_scheduler=False)
        restarted.config.update(TESTING=True)
        client = restarted.test_client()
        page = client.get("/settings").get_data(as_text=True)
        self.assertIn("Shopify monthly bill", page)
        self.assertIn("Shopify fees!", page)
        self.assertEqual(
            self.query("SELECT label FROM expense_categories WHERE key = 'platform_bill'")[0]["label"],
            "Shopify monthly bill",
        )


    # -- first-run setup + themes ----------------------------------------

    def test_first_run_setup_flow(self):
        fresh_dir = Path(self.tmp.name) / "fresh"
        fresh = create_app(data_dir=fresh_dir, start_scheduler=False)
        fresh.config.update(TESTING=True)
        client = fresh.test_client()

        # A brand-new install is gated to setup.
        response = client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/setup"))
        self.assertEqual(client.get("/orders/new").status_code, 302)

        page = client.get("/setup")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for text in (
            "First-run setup",
            "Store name",
            "Currency",
            "Base tax rate",
            "Theme",
            "Ledger Paper",
            "Dracula",
            "Tokyo Night",
            "Catppuccin Mocha",
            "Cozy Latte",
            "Cozy Sage",
        ):
            self.assertIn(text, html)

        token = re.search(
            r'name="_csrf" value="([^"]+)"', html
        ).group(1)

        # Validation errors keep you on setup.
        bad = client.post(
            "/setup",
            data={
                "_csrf": token,
                "business_name": "",
                "currency_preset": "£",
                "currency_custom": "",
                "tax_base_rate": "33",
                "theme": "unknown",
            },
        )
        self.assertEqual(bad.status_code, 400)
        bad_html = bad.get_data(as_text=True)
        self.assertIn("Store name is required", bad_html)
        self.assertIn("valid tax rate", bad_html)
        self.assertIn("Choose a theme", bad_html)

        # A custom currency and bright theme are saved, then setup closes.
        response = client.post(
            "/setup",
            data={
                "_csrf": token,
                "business_name": "Moss & Mortar",
                "currency_preset": "",
                "currency_custom": "kr",
                "tax_base_rate": "40",
                "theme": "cozy_latte",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/"))

        conn = sqlite3.connect(fresh_dir / "ledger.db")
        conn.row_factory = sqlite3.Row
        settings = {
            row["key"]: row["value"]
            for row in conn.execute("SELECT key, value FROM settings").fetchall()
        }
        conn.close()
        self.assertEqual(settings["business_name"], "Moss & Mortar")
        self.assertEqual(settings["currency"], "kr")
        self.assertEqual(settings["tax_base_rate"], "40")
        self.assertEqual(settings["theme"], "cozy_latte")
        self.assertEqual(settings["setup_complete"], "1")

        dashboard = client.get("/")
        self.assertEqual(dashboard.status_code, 200)
        dash_html = dashboard.get_data(as_text=True)
        self.assertIn('data-theme="cozy_latte"', dash_html)
        self.assertIn("Moss &amp; Mortar", dash_html)
        self.assertIn("kr0.00", dash_html)

        # Setup cannot be reopened once complete.
        again = client.get("/setup")
        self.assertEqual(again.status_code, 302)
        self.assertTrue(again.headers["Location"].endswith("/"))

    def test_settings_theme_and_currency_picker(self):
        token = self.csrf("/settings")
        html = self.client.get("/settings").get_data(as_text=True)
        for text in ("Cozy Latte", "Dracula", "Tokyo Night", "Catppuccin Mocha", "Custom"):
            self.assertIn(text, html)

        response = self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "Night Shop",
                "currency_preset": "$",
                "currency_custom": "",
                "theme": "tokyo",
            },
        )
        self.assertEqual(response.status_code, 302)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["theme"], "tokyo")
        self.assertEqual(settings["currency"], "$")

        dash = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn('data-theme="tokyo"', dash)
        self.assertIn("Night Shop", dash)

        # Invalid themes are rejected.
        response = self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "Night Shop",
                "currency_preset": "$",
                "theme": "nonsense",
            },
        )
        self.assertEqual(response.status_code, 400)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["theme"], "tokyo")

    # -- tax export --------------------------------------------------------

    def test_tax_export_generates_pdf_xlsx_zip_and_invoices(self):
        token = self.csrf("/")
        today = date.today()
        year = current_tax_year_start(today)
        start, _end = uk_tax_year_bounds(year)

        data = self.order_payload(
            token,
            order_date=start.isoformat(),
            name="Export order",
            total="30.00",
            shipping="4.45",
            fees="0.85",
        )
        data["attachments"] = (io.BytesIO(PDF), "order.pdf")
        self.assertEqual(
            self.post("/orders/new?period=all", data, content_type="multipart/form-data").status_code,
            302,
        )
        expense = self.expense_payload(
            token,
            expense_date=start.isoformat(),
            name="Export filament",
            category="material",
            amount="10.00",
            vendor="Amazon",
        )
        expense["attachments"] = (io.BytesIO(PDF), "invoice.pdf")
        self.assertEqual(
            self.post("/expenses/new?period=all", expense, content_type="multipart/form-data").status_code,
            302,
        )

        page = self.client.get("/tax-export")
        self.assertEqual(page.status_code, 200)
        page_html = page.get_data(as_text=True)
        self.assertIn("Export to tax man", page_html)
        self.assertIn("Generate tax pack", page_html)
        self.assertIn(f"year:{year}", page_html)
        self.assertIn("All time", page_html)

        with mock.patch("app.open_folder_in_file_manager", return_value=True) as opener:
            response = self.post(
                "/tax-export",
                {"_csrf": token, "term": f"year:{year}", "from": "", "to": ""},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        opener.assert_called_once()
        html = response.get_data(as_text=True)
        self.assertIn("Tax pack ready", html)
        self.assertIn("Open exports folder", html)
        self.assertIn("2 files in invoices/", html)

        slug = f"{year}-{str(year + 1)[-2:]}"
        exports = self.data_dir / "exports"
        folder = exports / f"NumDen-Tax-Pack-{slug}"
        pdf_path = folder / f"NumDen-Tax-Pack-{slug}.pdf"
        xlsx_path = folder / f"NumDen-Tax-Pack-{slug}.xlsx"
        zip_path = exports / f"NumDen-Tax-Pack-{slug}.zip"
        self.assertTrue(pdf_path.is_file())
        self.assertTrue(xlsx_path.is_file())
        self.assertTrue(zip_path.is_file())

        pdf_bytes = pdf_path.read_bytes()
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertIn(b"Tax estimate", pdf_bytes)
        self.assertIn(b"Export order", pdf_bytes)
        self.assertIn(b"Export filament", pdf_bytes)
        self.assertIn(b"Invoices and receipts", pdf_bytes)

        with zipfile.ZipFile(xlsx_path) as workbook:
            names = workbook.namelist()
            for required in (
                "xl/workbook.xml",
                "xl/styles.xml",
                "xl/worksheets/sheet1.xml",
                "xl/worksheets/sheet2.xml",
                "xl/worksheets/sheet3.xml",
                "xl/worksheets/sheet4.xml",
            ):
                self.assertIn(required, names)
            self.assertIn("Export order", workbook.read("xl/worksheets/sheet2.xml").decode())
            self.assertIn("Export filament", workbook.read("xl/worksheets/sheet3.xml").decode())

        invoice_files = sorted((folder / "invoices").iterdir())
        self.assertEqual(len(invoice_files), 2)
        self.assertTrue(all(p.read_bytes() == PDF for p in invoice_files))
        with zipfile.ZipFile(zip_path) as bundle:
            bundled = bundle.namelist()
            self.assertIn(f"NumDen-Tax-Pack-{slug}.pdf", bundled)
            self.assertIn(f"NumDen-Tax-Pack-{slug}.xlsx", bundled)
            self.assertEqual(len([n for n in bundled if n.startswith("invoices/")]), 2)

        # Previous tax year must not contain this year's records.
        previous = year - 1
        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/tax-export",
                {"_csrf": token, "term": f"year:{previous}"},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("There are no orders or expenses in this term", response.get_data(as_text=True))
        prev_slug = f"{previous}-{str(year)[-2:]}"
        previous_pdf = (exports / f"NumDen-Tax-Pack-{prev_slug}" / f"NumDen-Tax-Pack-{prev_slug}.pdf").read_bytes()
        self.assertNotIn(b"Export order", previous_pdf)
        self.assertIn(b"No orders in this period", previous_pdf)

        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/exports/open-folder",
                {"_csrf": token, "next": "/tax-export"},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Opened the exports folder", response.get_data(as_text=True))

    # -- UK tax estimate -------------------------------------------------

    def test_uk_tax_year_helpers_and_pure_estimate(self):
        self.assertEqual(uk_tax_year_bounds(2026), (date(2026, 4, 6), date(2027, 4, 5)))
        self.assertEqual(uk_tax_year_for_date(date(2026, 4, 5)), 2025)
        self.assertEqual(uk_tax_year_for_date(date(2026, 4, 6)), 2026)
        self.assertEqual(uk_tax_year_for_date(date(2027, 1, 1)), 2026)
        self.assertEqual(current_tax_year_start(date(2026, 4, 5)), 2025)
        self.assertEqual(current_tax_year_start(date(2026, 4, 6)), 2026)
        self.assertEqual(resolve_tax_year({"tax_year": "2024"}, today=date(2026, 12, 21)), 2024)
        self.assertEqual(resolve_tax_year({}, today=date(2026, 12, 21)), 2026)
        self.assertEqual(resolve_tax_year({"tax_year": "nope"}, today=date(2026, 12, 21)), 2026)
        self.assertEqual(resolve_tax_year({"tax_year": "1999"}, today=date(2026, 12, 21)), 2026)

        # No tax on a loss or nil profit.
        self.assertEqual(
            estimate_uk_tax(0, "40"),
            {"income_tax": 0, "class4_nic": 0, "total_tax": 0},
        )
        self.assertEqual(
            estimate_uk_tax(-10000, "40"),
            {"income_tax": 0, "class4_nic": 0, "total_tax": 0},
        )
        # £2,600 at 40% -> £1,040; below the Class 4 threshold.
        self.assertEqual(
            estimate_uk_tax(260000, "40"),
            {"income_tax": 104000, "class4_nic": 0, "total_tax": 104000},
        )
        # £2,500 at 20% -> £500.
        self.assertEqual(estimate_uk_tax(250000, "20")["income_tax"], 50000)
        # £2,500 with no main job is under the personal allowance.
        self.assertEqual(estimate_uk_tax(250000, "0")["total_tax"], 0)

        # £15,000, no main job: PA £12,570, 20% on £2,430, Class 4 6% on £2,430.
        self.assertEqual(
            estimate_uk_tax(1500000, "0"),
            {"income_tax": 48600, "class4_nic": 14580, "total_tax": 63180},
        )
        # £60,000, no main job: 20% on £37,700 + 40% on £9,730;
        # Class 4 6% on £37,700 + 2% on £9,730.
        self.assertEqual(
            estimate_uk_tax(6000000, "0"),
            {"income_tax": 1143200, "class4_nic": 245660, "total_tax": 1388860},
        )
        # £60,000, higher-rate main job: 40% on all profit + same Class 4.
        self.assertEqual(
            estimate_uk_tax(6000000, "40"),
            {"income_tax": 2400000, "class4_nic": 245660, "total_tax": 2645660},
        )

    def test_font_selection_setup_and_settings(self):
        fresh_dir = Path(self.tmp.name) / "font-setup"
        fresh = create_app(data_dir=fresh_dir, start_scheduler=False)
        fresh.config.update(TESTING=True)
        client = fresh.test_client()
        setup_html = client.get("/setup").get_data(as_text=True)
        for text in ("Font", "Inter", "Roboto", "Open Sans", "Lato", "Montserrat", "Poppins"):
            self.assertIn(text, setup_html)
        token = re.search(r'name="_csrf" value="([^"]+)"', setup_html).group(1)
        response = client.post(
            "/setup",
            data={
                "_csrf": token,
                "business_name": "Font Shop",
                "currency_preset": "£",
                "currency_custom": "",
                "tax_profile": "uk",
                "tax_base_rate": "20",
                "theme": "vstanced",
                "font": "roboto",
            },
        )
        self.assertEqual(response.status_code, 302)
        dash = client.get("/").get_data(as_text=True)
        self.assertIn('data-font="roboto"', dash)

        conn = sqlite3.connect(fresh_dir / "ledger.db")
        conn.row_factory = sqlite3.Row
        settings = {row["key"]: row["value"] for row in conn.execute("SELECT * FROM settings")}
        conn.close()
        self.assertEqual(settings["font"], "roboto")

        token = self.csrf("/settings")
        settings_html = self.client.get("/settings").get_data(as_text=True)
        for text in ("Font", "Roboto", "Open Sans", "Lato", "Montserrat", "Poppins"):
            self.assertIn(text, settings_html)
        self.assertIn('value="inter"', settings_html)
        response = self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "My shop",
                "currency_preset": "£",
                "theme": "vstanced",
                "font": "poppins",
            },
        )
        self.assertEqual(response.status_code, 302)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["font"], "poppins")
        dash = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn('data-font="poppins"', dash)

        response = self.post(
            "/settings",
            {
                "_csrf": token,
                "business_name": "My shop",
                "currency_preset": "£",
                "theme": "vstanced",
                "font": "comic-sans",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Choose a valid font", response.get_data(as_text=True))
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["font"], "poppins")

    def test_uk_tax_example_years_and_dashboard(self):
        token = self.csrf("/settings")

        # Year 1 (2025/26): sales 3,500; expenses 3,600 -> 100 loss.
        self.create_order(token, order_date="2025-06-15", total="3500.00", shipping="0.00", fees="0.00", name="Year 1 sales")
        self.create_expense(token, expense_date="2025-07-01", name="Year 1 materials", category="material", amount="1200.00")
        self.create_expense(token, expense_date="2025-07-02", name="Year 1 equipment", category="equipment", amount="1500.00")
        self.create_expense(token, expense_date="2025-07-03", name="Year 1 packaging", category="packaging", amount="500.00")
        self.create_expense(token, expense_date="2025-07-04", name="Year 1 other", category="other", amount="400.00")

        # Year 2 (2026/27): sales 6,000; expenses 3,400 -> 2,600 profit.
        self.create_order(token, order_date="2026-06-15", total="6000.00", shipping="0.00", fees="0.00", name="Year 2 sales")
        self.create_expense(token, expense_date="2026-07-01", name="Year 2 materials", category="material", amount="2000.00")
        self.create_expense(token, expense_date="2026-07-02", name="Year 2 packaging", category="packaging", amount="900.00")
        self.create_expense(token, expense_date="2026-07-03", name="Year 2 other", category="other", amount="500.00")

        # Set the main-job base rate to 40% and redirect back to the dashboard.
        response = self.post(
            "/settings/tax",
            {
                "_csrf": token,
                "tax_base_rate": "40",
                "next": "/?period=this_month&tax_year=2026",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/?period=this_month&tax_year=2026")
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["tax_base_rate"], "40")

        with self.app.app_context():
            from app import get_db

            year1 = compute_tax_estimate(get_db(), 2025, "40")
            year2 = compute_tax_estimate(get_db(), 2026, "40")
            year2_20 = compute_tax_estimate(get_db(), 2026, "20")
            year2_0 = compute_tax_estimate(get_db(), 2026, "0")

        self.assertTrue(year1["is_loss"])
        self.assertEqual(year1["turnover"], 350000)
        self.assertEqual(year1["allowable_expenses"], 360000)
        self.assertEqual(year1["profit_before_loss"], -10000)
        self.assertEqual(year1["loss_created"], 10000)
        self.assertEqual(year1["loss_carried_forward"], 10000)
        self.assertEqual(year1["taxable_profit"], 0)
        self.assertEqual(year1["total_tax"], 0)

        self.assertFalse(year2["is_loss"])
        self.assertEqual(year2["turnover"], 600000)
        self.assertEqual(year2["allowable_expenses"], 340000)
        self.assertEqual(year2["profit_before_loss"], 260000)
        self.assertEqual(year2["loss_brought_forward"], 10000)
        self.assertEqual(year2["loss_used"], 10000)
        self.assertEqual(year2["taxable_profit"], 250000)
        self.assertEqual(year2["income_tax"], 100000)
        self.assertEqual(year2["class4_nic"], 0)
        self.assertEqual(year2["total_tax"], 100000)
        self.assertEqual(year2["profit_after_tax"], 160000)
        self.assertEqual(year2["loss_carried_forward"], 0)
        self.assertEqual(year2_20["total_tax"], 50000)
        self.assertEqual(year2_0["total_tax"], 0)
        self.assertEqual(year1["year_options"][:2], [2026, 2025])

        loss_html = self.client.get("/?period=this_month&tax_year=2025").get_data(as_text=True)
        self.assertIn("Tax estimate", loss_html)
        self.assertIn("2025/26", loss_html)
        self.assertIn("-£100.00", loss_html)
        self.assertIn("Trading loss of £100.00", loss_html)
        self.assertIn("Loss carried forward", loss_html)
        self.assertIn("No income tax or Class 4 NIC is due on a loss", loss_html)

        profit_html = self.client.get("/?period=this_month&tax_year=2026").get_data(as_text=True)
        self.assertIn("2026/27", profit_html)
        self.assertIn("£2,600.00", profit_html)
        self.assertIn("£2,500.00", profit_html)
        self.assertIn("£1,000.00", profit_html)
        self.assertIn("Losses used this year", profit_html)
        self.assertIn("40% higher rate (main job)", profit_html)
        self.assertIn("Class 4 NIC", profit_html)
        self.assertIn('value="2025"', profit_html)
        self.assertIn('value="2026" selected', profit_html)

    def test_uk_tax_setting_validation_and_safe_redirect(self):
        token = self.csrf("/settings")

        response = self.post(
            "/settings/tax",
            {"_csrf": token, "tax_base_rate": "33", "next": "/settings#tax"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Choose a valid base rate", response.get_data(as_text=True))
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["tax_base_rate"], "20")

        # External next targets are ignored.
        response = self.post(
            "/settings/tax",
            {"_csrf": token, "tax_base_rate": "45", "next": "https://example.com/phish"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/settings#tax"))
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["tax_base_rate"], "45")

    def test_market_profiles_custom_tax_and_disclaimers(self):
        from app import (
            compute_tax_for_profile,
            tax_profile_year_bounds,
            tax_profile_year_for_date,
            tax_profile_year_label,
        )

        # Calendar/fiscal-year helpers for the predefined markets.
        self.assertEqual(
            tax_profile_year_bounds("us", 2026),
            (date(2026, 1, 1), date(2026, 12, 31)),
        )
        self.assertEqual(
            tax_profile_year_bounds("australia", 2026),
            (date(2026, 7, 1), date(2027, 6, 30)),
        )
        self.assertEqual(
            tax_profile_year_bounds("new_zealand", 2026),
            (date(2026, 4, 1), date(2027, 3, 31)),
        )
        self.assertEqual(tax_profile_year_for_date("australia", date(2026, 6, 30)), 2025)
        self.assertEqual(tax_profile_year_for_date("australia", date(2026, 7, 1)), 2026)
        self.assertEqual(tax_profile_year_for_date("new_zealand", date(2026, 3, 31)), 2025)
        self.assertEqual(tax_profile_year_for_date("new_zealand", date(2026, 4, 1)), 2026)
        self.assertEqual(tax_profile_year_label("us", 2026), "2026")
        self.assertEqual(tax_profile_year_label("uk", 2026), "2026/27")

        # Settings: switch to the custom flat-rate calculator.
        token = self.csrf("/settings")
        response = self.post(
            "/settings/tax",
            {
                "_csrf": token,
                "tax_profile": "custom",
                "custom_tax_rate": "20.5",
                "custom_tax_allowance": "200.00",
                "custom_tax_name": "My tax estimate",
                "next": "/settings#tax",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Tax and market settings saved", response.get_data(as_text=True))
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["tax_profile"], "custom")
        self.assertEqual(settings["custom_tax_rate"], "20.5")
        self.assertEqual(settings["custom_tax_allowance"], "200.00")
        self.assertEqual(settings["custom_tax_name"], "My tax estimate")

        # Custom estimate: 2026 profit 1000, 20.5% after 200 allowance = 164.
        self.create_order(token, order_date="2026-06-15", name="Custom sale", total="1200.00", shipping="0.00", fees="0.00")
        self.create_expense(token, expense_date="2026-06-16", name="Custom cost", category="material", amount="200.00")
        with self.app.app_context():
            from app import get_db

            tax = compute_tax_for_profile(get_db(), 2026, settings)
        self.assertEqual((tax["start"], tax["end"]), (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(tax["year_label"], "2026")
        self.assertTrue(tax["tax_enabled"])
        self.assertEqual(tax["tax_kind"], "custom")
        self.assertEqual(tax["allowance_applied"], 20000)
        self.assertEqual(tax["taxable_profit"], 80000)
        self.assertEqual(tax["total_tax"], 16400)
        self.assertEqual(tax["profit_after_tax"], 83600)
        self.assertIn("20.5% custom rate", tax["rate_label"])

        dash = self.client.get("/?period=all&tax_year=2026").get_data(as_text=True)
        self.assertIn("My tax estimate", dash)
        self.assertIn("20.5% custom rate", dash)
        self.assertIn("Tax-free allowance", dash)
        self.assertIn("mainly designed for UK sole traders", dash)
        self.assertIn("you are responsible for checking", dash)

        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/tax-export",
                {"_csrf": token, "term": "year:2026", "from": "", "to": ""},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        custom_pdf = (
            self.data_dir / "exports" / "NumDen-Tax-Pack-2026" / "NumDen-Tax-Pack-2026.pdf"
        ).read_bytes()
        self.assertIn(b"My tax estimate", custom_pdf)
        self.assertIn(b"Tax-free allowance", custom_pdf)
        self.assertNotIn(b"Class 4 NIC", custom_pdf)

        # Predefined non-UK markets are profit & loss only (no tax number).
        response = self.post(
            "/settings/tax",
            {"_csrf": token, "tax_profile": "us", "next": "/settings#tax"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        us_dash = self.client.get("/?period=all&tax_year=2026").get_data(as_text=True)
        self.assertIn("United States — profit &amp; loss only", us_dash)
        self.assertIn("Not calculated", us_dash)
        self.assertIn("No tax calculation selected", us_dash)
        self.assertNotIn("Estimated tax to set aside", us_dash)
        export_page = self.client.get("/tax-export?term=year:2026").get_data(as_text=True)
        self.assertIn("Export tax pack", export_page)
        self.assertIn("United States reports use the calendar year", export_page)
        self.assertIn("Estimate and responsibility notice", export_page)
        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/tax-export",
                {"_csrf": token, "term": "year:2026", "from": "", "to": ""},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        us_pdf = (
            self.data_dir / "exports" / "NumDen-Tax-Pack-2026" / "NumDen-Tax-Pack-2026.pdf"
        ).read_bytes()
        self.assertIn(b"Profit & loss", us_pdf)
        self.assertNotIn(b"Class 4 NIC", us_pdf)

        # Invalid custom rate is rejected and does not overwrite saved values.
        response = self.post(
            "/settings/tax",
            {
                "_csrf": token,
                "tax_profile": "custom",
                "custom_tax_rate": "150",
                "custom_tax_allowance": "0.00",
                "next": "/settings#tax",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("between 0 and 100", response.get_data(as_text=True))
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["tax_profile"], "us")
        self.assertEqual(settings["custom_tax_rate"], "20.5")

        # Disclaimer/warning text is present on orders, expenses and CSV import.
        for path in ("/orders/new", "/expenses/new", "/import/csv"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn("mainly designed for UK sole traders", html)
            self.assertIn("responsible for", html)
        import_html = self.client.get("/import/csv").get_data(as_text=True)
        self.assertIn("Check imported data", import_html)
        order_html = self.client.get("/orders/new").get_data(as_text=True)
        self.assertIn("Check your figures", order_html)

    def test_setup_offers_markets_and_custom_tax_profile(self):
        fresh_dir = Path(self.tmp.name) / "market-setup"
        fresh = create_app(data_dir=fresh_dir, start_scheduler=False)
        fresh.config.update(TESTING=True)
        client = fresh.test_client()
        html = client.get("/setup").get_data(as_text=True)
        for text in (
            "Market &amp; tax estimate",
            "United Kingdom — sole trader estimate",
            "Custom tax rate estimate",
            "United States — profit &amp; loss only",
            "Australia — profit &amp; loss only",
            "mainly designed for UK sole traders",
            "Estimate and responsibility notice",
        ):
            self.assertIn(text, html)
        token = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
        response = client.post(
            "/setup",
            data={
                "_csrf": token,
                "business_name": "Dummy Shop",
                "currency_preset": "£",
                "currency_custom": "",
                "tax_profile": "custom",
                "tax_base_rate": "20",
                "custom_tax_rate": "22.5",
                "custom_tax_allowance": "100.00",
                "custom_tax_name": "Flat estimate",
                "theme": "vstanced",
            },
        )
        self.assertEqual(response.status_code, 302)
        conn = sqlite3.connect(fresh_dir / "ledger.db")
        conn.row_factory = sqlite3.Row
        settings = {
            row["key"]: row["value"]
            for row in conn.execute("SELECT key, value FROM settings").fetchall()
        }
        conn.close()
        self.assertEqual(settings["tax_profile"], "custom")
        self.assertEqual(settings["custom_tax_rate"], "22.5")
        self.assertEqual(settings["custom_tax_allowance"], "100.00")
        self.assertEqual(settings["custom_tax_name"], "Flat estimate")

    # -- migration -------------------------------------------------------

    def test_category_migration_from_previous_version(self):
        legacy_dir = Path(self.tmp.name) / "legacy"
        (legacy_dir / "uploads").mkdir(parents=True)
        (legacy_dir / "backups").mkdir()
        conn = sqlite3.connect(legacy_dir / "ledger.db")
        conn.executescript(
            """
            CREATE TABLE expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                expense_date TEXT NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
                vendor TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE expense_categories (
                key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                hint TEXT NOT NULL DEFAULT '',
                bucket TEXT NOT NULL DEFAULT 'other' CHECK (bucket IN ('material', 'platform', 'other')),
                is_builtin INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        old_hint = "Stock, packaging, blanks, parts — anything that goes into or around an order."
        conn.executemany(
            "INSERT INTO expense_categories VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("material", "Materials", old_hint, "material", 1, 10, "2026-01-01", "2026-01-01"),
                ("platform_bill", "Platform bill (subscription + shipping)", "One platform bill that covers the plan and shipping/labels, e.g. your monthly Shopify bill.", "platform", 1, 20, "2026-01-01", "2026-01-01"),
                ("subscription", "Platform subscription", "Platform plan billed on its own, separate from shipping.", "platform", 1, 30, "2026-01-01", "2026-01-01"),
                ("shipping", "Platform shipping charge", "Labels or postage billed separately through the platform.", "platform", 1, 40, "2026-01-01", "2026-01-01"),
                ("other", "Other", "Anything that does not fit the other categories.", "other", 1, 1000, "2026-01-01", "2026-01-01"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO expenses
                (expense_date, name, category, amount_cents, vendor, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, '', '2026-12-07', '2026-12-07')
            """,
            [
                ("2026-12-07", "123-3d filament", "material", 5600, "123-3d"),
                ("2026-12-01", "Old platform plan", "subscription", 2500, "Shopify"),
            ],
        )
        conn.commit()
        conn.close()

        migrated = create_app(data_dir=legacy_dir, start_scheduler=False)
        migrated.config.update(TESTING=True)

        conn = sqlite3.connect(legacy_dir / "ledger.db")
        conn.row_factory = sqlite3.Row
        try:
            categories = {
                row["key"]: dict(row)
                for row in conn.execute("SELECT * FROM expense_categories").fetchall()
            }
            expenses = [
                dict(row)
                for row in conn.execute(
                    "SELECT name, category, amount_cents FROM expenses ORDER BY id"
                ).fetchall()
            ]
            settings = {
                row["key"]: row["value"]
                for row in conn.execute("SELECT key, value FROM settings").fetchall()
            }
        finally:
            conn.close()

        self.assertEqual(
            expenses,
            [
                {"name": "123-3d filament", "category": "material", "amount_cents": 5600},
                {"name": "Old platform plan", "category": "subscription", "amount_cents": 2500},
            ],
        )
        self.assertEqual(categories["material"]["bucket"], "materials")
        self.assertEqual(categories["material"]["hint"], "Stock, blanks and parts that go into an order.")
        self.assertEqual(categories["platform_bill"]["label"], "Platform + Shipping")
        self.assertEqual(categories["platform_bill"]["bucket"], "platform")
        # The unused legacy category is removed; the one still in use is kept.
        self.assertNotIn("shipping", categories)
        self.assertIn("subscription", categories)
        self.assertEqual(categories["subscription"]["bucket"], "platform")
        for key in ("equipment", "packaging", "marketing", "other"):
            self.assertIn(key, categories)
        self.assertEqual(settings["tax_base_rate"], "20")

        with migrated.app_context():
            from app import get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["materials"], 5600)
        self.assertEqual(summary["platform_total"], 2500)
        self.assertEqual(summary["logged_expenses"], 8100)

        client = migrated.test_client()
        page = client.get("/?period=all").get_data(as_text=True)
        self.assertIn("123-3d filament", page)
        self.assertIn("Old platform plan", page)
        self.assertIn("Equipment", page)
        self.assertIn("Marketing", page)


    # -- new ledger, refunds, recurring, CSV import and restore features --

    def test_uk_tax_year_period_preset(self):
        resolved = resolve_period({"period": "tax_year"}, today=date(2026, 3, 15))
        self.assertEqual(resolved["key"], "tax_year")
        self.assertEqual((resolved["start"], resolved["end"]), (date(2025, 4, 6), date(2026, 4, 5)))
        self.assertIn("2025/26", resolved["label"])

    def test_order_status_refunds_and_copy_entry(self):
        token = self.csrf("/")
        self.create_order(token, name="Refund test", total="30.00", shipping="4.00", fees="1.00")

        edit_page = self.client.get("/orders/1/edit").get_data(as_text=True)
        self.assertIn('name="status"', edit_page)
        self.assertIn('name="refund"', edit_page)

        response = self.post(
            "/orders/1/edit?period=all",
            self.order_payload(
                token,
                name="Refund test",
                total="30.00",
                shipping="4.00",
                fees="1.00",
                status="part_refunded",
                refund="10.00",
            ),
        )
        self.assertEqual(response.status_code, 302)
        order = self.query("SELECT * FROM orders WHERE id = 1")[0]
        self.assertEqual((order["status"], order["refund_cents"]), ("part_refunded", 1000))
        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["turnover"], 2000)
        self.assertEqual(summary["order_left"], 1500)
        self.assertEqual(summary["refunded_total"], 1000)
        page = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Part refunded", page)
        self.assertIn("£20.00", page)
        self.assertIn("Duplicate order", page)
        self.assertIn("/orders/1/copy", page)

        # A refund larger than the total is rejected and changes nothing.
        response = self.post(
            "/orders/1/edit?period=all",
            self.order_payload(
                token,
                name="Refund test",
                total="30.00",
                shipping="4.00",
                fees="1.00",
                status="part_refunded",
                refund="40.00",
            ),
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Refund amount cannot be more than the total price", response.get_data(as_text=True))
        self.assertEqual(self.query("SELECT refund_cents FROM orders WHERE id = 1")[0]["refund_cents"], 1000)

        # Fully refunded orders become zero turnover; cancelled orders leave the count too.
        self.post(
            "/orders/1/edit?period=all",
            self.order_payload(
                token, name="Refund test", total="30.00", shipping="4.00", fees="1.00",
                status="refunded", refund="",
            ),
        )
        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["turnover"], 0)
        self.assertEqual(summary["order_count"], 1)

        self.post(
            "/orders/1/edit?period=all",
            self.order_payload(
                token, name="Refund test", total="30.00", shipping="4.00", fees="1.00",
                status="cancelled", refund="",
            ),
        )
        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["order_count"], 0)
        self.assertEqual(summary["turnover"], 0)

        copy_page = self.client.get("/orders/1/copy")
        self.assertEqual(copy_page.status_code, 200)
        html = copy_page.get_data(as_text=True)
        self.assertIn("Refund test (copy)", html)
        self.assertIn(date.today().isoformat(), html)

    def test_receipt_missing_ledger_filters_and_csv_export(self):
        token = self.csrf("/")
        self.create_order(token, name="Finder order", platform="Etsy", total="25.00", shipping="4.00", fees="1.50")
        self.create_expense(token, name="Missing receipt item", amount="11.00", receipt_missing="1")
        self.create_expense(token, name="Kraft mailers", amount="6.00")

        page = self.client.get("/ledger?period=all").get_data(as_text=True)
        self.assertIn("Search &amp; ledger", page)
        self.assertIn("Finder order", page)
        self.assertIn("Missing receipt item", page)
        self.assertIn("Kraft mailers", page)

        missing = self.client.get("/ledger?period=all&type=expenses&receipt=missing").get_data(as_text=True)
        self.assertIn("Missing receipt item", missing)
        self.assertNotIn("Kraft mailers", missing)

        searched = self.client.get("/ledger?period=all&type=orders&q=finder").get_data(as_text=True)
        self.assertIn("Finder order", searched)
        self.assertNotIn("Missing receipt item", searched)

        status_page = self.client.get("/ledger?period=all&type=orders&status=paid").get_data(as_text=True)
        self.assertIn("Finder order", status_page)
        status_none = self.client.get("/ledger?period=all&type=orders&status=refunded").get_data(as_text=True)
        self.assertNotIn("Finder order", status_none)

        orders_csv = self.client.get("/ledger/export.csv?period=all&type=orders&export=orders&q=Finder")
        self.assertEqual(orders_csv.status_code, 200)
        self.assertEqual(orders_csv.mimetype, "text/csv")
        order_text = orders_csv.get_data(as_text=True)
        self.assertIn("Order / customer,Platform,Status", order_text)
        self.assertIn("Finder order,Etsy,Paid,25.00", order_text)

        expenses_csv = self.client.get(
            "/ledger/export.csv?period=all&type=expenses&export=expenses&receipt=missing"
        ).get_data(as_text=True)
        self.assertIn("Missing receipt item,Materials,Packaging Co,11.00,yes", expenses_csv)
        self.assertNotIn("Kraft mailers", expenses_csv)

        # Receipt-missing flag can be changed on edit.
        expense_id = self.query("SELECT id FROM expenses WHERE name = 'Missing receipt item'")[0]["id"]
        edit_html = self.client.get(f"/expenses/{expense_id}/edit").get_data(as_text=True)
        self.assertIn('name="receipt_missing" value="1" checked', edit_html)
        self.post(
            f"/expenses/{expense_id}/edit?period=all",
            self.expense_payload(
                token, name="Missing receipt item", amount="11.00", receipt_missing=""
            ),
        )
        self.assertEqual(
            self.query("SELECT receipt_missing FROM expenses WHERE id = ?", (expense_id,))[0][
                "receipt_missing"
            ],
            0,
        )

        # Copying an expense starts a fresh expense for today.
        copy_page = self.client.get(f"/expenses/{expense_id}/copy").get_data(as_text=True)
        self.assertIn("Missing receipt item", copy_page)
        self.assertIn(date.today().isoformat(), copy_page)

    def test_recurring_expense_post_once_and_pause(self):
        token = self.csrf("/")
        response = self.post(
            "/recurring/new",
            {
                "_csrf": token,
                "name": "Shopify plan",
                "category": "platform_bill",
                "amount": "25.00",
                "vendor": "Shopify",
                "notes": "Monthly plan",
                "day_of_month": "1",
                "active": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        recurring = self.query("SELECT * FROM recurring_expenses")[0]
        self.assertEqual((recurring["name"], recurring["amount_cents"]), ("Shopify plan", 2500))
        page = self.client.get("/recurring").get_data(as_text=True)
        self.assertIn("Shopify plan", page)
        self.assertIn("Post this month", page)

        response = self.post(f"/recurring/{recurring['id']}/post", {"_csrf": token}, follow_redirects=True)
        self.assertIn("Posted", response.get_data(as_text=True))
        expenses = self.query("SELECT * FROM expenses")
        self.assertEqual(len(expenses), 1)
        self.assertEqual(expenses[0]["name"], "Shopify plan")
        self.assertEqual(
            expenses[0]["expense_date"],
            date(date.today().year, date.today().month, 1).isoformat(),
        )

        response = self.post(f"/recurring/{recurring['id']}/post", {"_csrf": token}, follow_redirects=True)
        self.assertIn("already been posted", response.get_data(as_text=True))
        self.assertEqual(len(self.query("SELECT * FROM expenses")), 1)

        # Paused templates stay listed but cannot be posted.
        self.post(
            f"/recurring/{recurring['id']}/edit",
            {
                "_csrf": token,
                "name": "Shopify plan",
                "category": "platform_bill",
                "amount": "25.00",
                "vendor": "Shopify",
                "notes": "Monthly plan",
                "day_of_month": "1",
            },
        )
        self.assertEqual(self.query("SELECT active FROM recurring_expenses")[0]["active"], 0)
        self.post(f"/recurring/{recurring['id']}/delete", {"_csrf": token})
        self.assertEqual(self.query("SELECT * FROM recurring_expenses"), [])

    def test_edit_save_returns_to_source_or_stays_on_edit(self):
        from urllib.parse import quote

        token = self.csrf("/")
        self.create_expense(token, name="Receipt chase", amount="9.00")
        self.create_order(token, name="#5001", total="25.00")
        expense_id = self.query("SELECT id FROM expenses LIMIT 1")[0]["id"]
        order_id = self.query("SELECT id FROM orders LIMIT 1")[0]["id"]
        ledger_url = "/ledger?period=all&type=expenses"
        edit_url = f"/expenses/{expense_id}/edit?period=last_30_days&next={quote(ledger_url, safe='')}"
        page = self.client.get(edit_url).get_data(as_text=True)
        self.assertIn(f'name="next" value="{ledger_url.replace("&", "&amp;")}"', page)

        data = self.expense_payload(token, name="Receipt chase", amount="9.00")
        data["next"] = ledger_url
        data["attachments"] = (io.BytesIO(PDF), "invoice.pdf")
        response = self.post(
            f"/expenses/{expense_id}/edit?period=all",
            data,
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], ledger_url)

        # Without a return URL, saving stays on the same edit page.
        response = self.post(
            f"/expenses/{expense_id}/edit?period=all",
            self.expense_payload(token, name="Receipt chase", amount="9.00"),
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith(f"/expenses/{expense_id}/edit"))

        order_ledger = "/ledger?period=all&type=orders"
        order_data = self.order_payload(token, name="#5001", total="25.00")
        order_data["next"] = order_ledger
        response = self.post(f"/orders/{order_id}/edit?period=all", order_data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], order_ledger)

        # Dashboard edit links carry the current page as the return target.
        dashboard = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("/expenses/1/edit?period=all&amp;next=", dashboard)
        self.assertIn("/orders/1/edit?period=all&amp;next=", dashboard)

    def test_csv_import_preview_confirm_backup_and_dedupe(self):
        from csv_import import parse_import_data

        etsy_csv = (
            b"Sale Date,Order ID,Order Total,Shipping Cost,Full Name,Order Value\n"
            b"2026-04-06 12:00:00,123456,30.00,4.45,Jane,25.55\n"
            b"2026-04-07 12:00:00,123457,45.50,5.00,Bob,40.50\n"
        )
        parsed_etsy = parse_import_data(etsy_csv, "auto")
        self.assertEqual(parsed_etsy["source"], "etsy")
        self.assertEqual(len(parsed_etsy["rows"]), 2)
        first = parsed_etsy["rows"][0]["data"]
        self.assertEqual((first["order_date"], first["name"], first["total_cents"]), ("2026-04-06", "Etsy order 123456", 3000))
        self.assertEqual(first["shipping_cents"], 0)

        token = self.csrf("/import/csv")
        self.create_order(
            token,
            name="1064",
            order_date="2026-11-23",
            total="28.50",
            shipping="0.00",
            fees="0.00",
        )
        csv_bytes = (
            "Name,Created at,Total,Shipping,Financial Status\n"
            "#1064,2026-11-23 10:00:00,28.50,0.00,paid\n"
            "#1065,2026-11-27 11:00:00,30.00,4.45,paid\n"
            "#1065,2026-11-27 11:00:00,30.00,4.45,paid\n"
            "#bad,not-a-date,10.00,0.00,paid\n"
        ).encode()
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(csv_bytes), "orders.csv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        preview = response.get_data(as_text=True)
        self.assertIn("Check before importing", preview)
        self.assertIn("Duplicates skipped", preview)
        self.assertIn("Rows with errors", preview)
        self.assertIn("#1065", preview)
        # Preview does not change data or create a backup yet.
        self.assertEqual(len(self.query("SELECT * FROM orders")), 1)
        self.assertEqual(list_backups(self.data_dir / "backups"), [])
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)

        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "shopify"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        confirm_html = response.get_data(as_text=True)
        self.assertIn("Imported 1 order", confirm_html)
        self.assertIn("Skipped 2 duplicate(s) and 1 row(s) with errors", confirm_html)
        self.assertIn("Previous ledger backed up as numden-", confirm_html)
        orders = self.query("SELECT * FROM orders ORDER BY id")
        self.assertEqual([o["name"] for o in orders], ["1064", "#1065"])
        self.assertEqual(orders[1]["platform"], "Shopify")
        self.assertEqual(orders[1]["shipping_cents"], 0)
        self.assertGreaterEqual(len(list_backups(self.data_dir / "backups")), 1)
        self.assertEqual(list((self.data_dir / "imports").glob("pending-*.csv")), [])

        # Uploading the same file again marks every valid row as duplicate.
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(csv_bytes), "orders.csv")},
            content_type="multipart/form-data",
        )
        preview_again = response.get_data(as_text=True)
        self.assertIn("Choose another file", preview_again)
        self.assertNotIn('name="staged"', preview_again)
        self.assertEqual(len(self.query("SELECT * FROM orders")), 2)

    def test_restore_backup_button_and_data_folder(self):
        token = self.csrf("/settings")
        self.create_order(token, name="Original order")
        self.post("/backup-now", {"_csrf": token})
        archive = list_backups(self.data_dir / "backups")[0]["name"]
        self.create_order(token, name="Later order")

        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/data/open-folder",
                {"_csrf": token, "next": "/settings#about"},
                follow_redirects=True,
            )
        self.assertIn("Opened NumDen", response.get_data(as_text=True))

        response = self.post(
            f"/backups/{archive}/restore",
            {"_csrf": token},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Restored", html)
        self.assertIn("Original order", html)
        self.assertNotIn("Later order", html)
        orders = self.query("SELECT name FROM orders")
        self.assertEqual([o["name"] for o in orders], ["Original order"])
        self.assertGreaterEqual(len(list_backups(self.data_dir / "backups")), 2)
        self.assertEqual(self.post("/backups/ledger.db/restore", {"_csrf": token}).status_code, 404)

    def test_restore_from_uploaded_tar_zip_and_legacy_numden_backup(self):
        token = self.csrf("/settings")
        self.create_order(token, name="Target order")

        source_dir = Path(self.tmp.name) / "restore-source"
        source = create_app(data_dir=source_dir, start_scheduler=False)
        source.config.update(TESTING=True)
        source_client = source.test_client()
        setup_html = source_client.get("/setup").get_data(as_text=True)
        source_token = re.search(r'name="_csrf" value="([^"]+)"', setup_html).group(1)
        source_client.post(
            "/setup",
            data={
                "_csrf": source_token,
                "business_name": "Source Shop",
                "currency_preset": "£",
                "currency_custom": "",
                "tax_base_rate": "20",
                "theme": "vstanced",
            },
        )
        source_client.post(
            "/orders/new?period=all",
            data=self.order_payload(source_token, name="Restored source order", total="42.00"),
        )
        archive = create_backup(source_dir / "ledger.db", source_dir / "uploads", source_dir / "backups")
        archive_bytes = archive.read_bytes()

        # Upload a legacy SolBook-named .tar.gz backup file.
        response = self.post(
            "/restore-backup",
            {
                "_csrf": token,
                "backup": (io.BytesIO(archive_bytes), "solbook-20260101-000000.tar.gz"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Restored solbook-20260101-000000.tar.gz", html)
        self.assertIn("Restored source order", html)
        self.assertNotIn("Target order", html)
        self.assertEqual([o["name"] for o in self.query("SELECT name FROM orders")], ["Restored source order"])

        # Zip backup containing ledger.db.
        self.create_order(token, name="Before zip restore")
        zip_path = Path(self.tmp.name) / "backup.zip"
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "ledger.db"
            src = sqlite3.connect(source_dir / "ledger.db")
            dst = sqlite3.connect(snapshot)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.write(snapshot, "ledger.db")
        response = self.post(
            "/restore-backup",
            {
                "_csrf": token,
                "backup": (io.BytesIO(zip_path.read_bytes()), "numden-backup.zip"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Restored numden-backup.zip", html)
        self.assertNotIn("Before zip restore", html)
        self.assertEqual([o["name"] for o in self.query("SELECT name FROM orders")], ["Restored source order"])

        # Legacy SolBook archive sitting in backups/ is listed, downloadable and restorable.
        legacy_name = "solbook-20260102-000000.tar.gz"
        (self.data_dir / "backups" / legacy_name).write_bytes(archive_bytes)
        settings_html = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Restore from backup file", settings_html)
        self.assertIn("Take backup", settings_html)
        self.assertIn("Open backup folder", settings_html)
        self.assertIn("CSV import", settings_html)
        self.assertIn(legacy_name, settings_html)
        legacy_download = self.client.get(f"/backups/{legacy_name}/download")
        self.assertEqual(legacy_download.status_code, 200)
        legacy_download.close()
        self.create_order(token, name="Should be replaced")
        response = self.post(
            f"/backups/{legacy_name}/restore",
            {"_csrf": token},
            follow_redirects=True,
        )
        self.assertIn("Restored", response.get_data(as_text=True))
        self.assertEqual([o["name"] for o in self.query("SELECT name FROM orders")], ["Restored source order"])

        # Invalid restore upload is rejected without changing data.
        response = self.post(
            "/restore-backup",
            {
                "_csrf": token,
                "backup": (io.BytesIO(b"not a backup"), "bad.tar.gz"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("not a valid backup", response.get_data(as_text=True))

    def test_payment_csv_formats_and_dedupe(self):
        from csv_import import mark_duplicates as mark_pay_duplicates
        from csv_import import parse_import_data

        shopify_tx = (
            b"Transaction Date,Type,Order,Payout Status,Payout ID,Amount,Fee,Net,Currency\n"
            b"2026-04-06 10:00:00 +0000,charge,#1064,paid,po_1,30.00,-0.85,29.15,GBP\n"
            b"2026-04-07 10:00:00 +0000,refund,#1064,paid,po_1,-10.00,0.00,-10.00,GBP\n"
            b"2026-04-08 10:00:00 +0000,adjustment,,paid,po_2,-2.00,-0.20,-2.20,GBP\n"
        )
        parsed = parse_import_data(shopify_tx, "auto")
        self.assertEqual((parsed["source"], parsed["kind"]), ("shopify_payments", "payments"))
        rows = parsed["rows"]
        self.assertEqual([r["data"]["kind"] for r in rows], ["sale", "refund", "adjustment"])
        self.assertEqual(rows[0]["data"]["net_cents"], 2915)
        self.assertEqual(rows[0]["data"]["fee_cents"], -85)
        marked = mark_pay_duplicates(parsed, [], [], [])
        self.assertEqual(marked["counts"]["ok"], 3)
        existing = [
            dict(r["data"], fingerprint=r["fingerprint"])
            for r in marked["rows"]
            if r["status"] == "ok"
        ]
        again = mark_pay_duplicates(parse_import_data(shopify_tx, "auto"), [], [], existing)
        self.assertEqual(again["counts"]["duplicate"], 3)
        self.assertEqual(again["counts"]["ok"], 0)

        payouts = (
            b"Payout Date,Status,Charges,Refunds,Adjustments,Fees,Total,Currency,Bank Reference\n"
            b"2026-04-08,deposited,30.00,-10.00,-2.00,-1.05,16.95,GBP,BANK-123\n"
            b"2026-04-15,pending,50.00,0.00,0.00,-1.50,48.50,GBP,BANK-124\n"
        )
        parsed_payouts = parse_import_data(payouts, "auto")
        self.assertEqual(parsed_payouts["source"], "shopify_payments")
        self.assertEqual(parsed_payouts["rows"][0]["data"]["kind"], "payout")
        self.assertEqual(parsed_payouts["rows"][0]["data"]["net_cents"], 1695)
        self.assertEqual(parsed_payouts["rows"][0]["data"]["status"], "deposited")
        self.assertEqual(parsed_payouts["rows"][1]["data"]["status"], "pending")

        etsy_statement = (
            b"Date,Type,Title,Info,Currency,Amount,Fees & Taxes,Net\n"
            b"2026-04-06,Sale,Payment for Order #3001,3001,GBP,37.80,--,37.80\n"
            b"2026-04-06,Transaction,Etsy fee for Order #3001,3001,GBP,--,-2.46,-2.46\n"
            b"2026-04-10,Deposit,\xa349.00 sent to your bank account,,GBP,--,--,--\n"
            b"2026-04-11,Refund,Refund for Order #3002,3002,GBP,-20.00,1.10,-18.90\n"
        )
        parsed_etsy = parse_import_data(etsy_statement, "auto")
        self.assertEqual((parsed_etsy["source"], parsed_etsy["kind"]), ("etsy_payments", "payments"))
        kinds = [r["data"]["kind"] for r in parsed_etsy["rows"]]
        self.assertEqual(kinds, ["sale", "fee", "payout", "refund"])
        self.assertEqual(parsed_etsy["rows"][2]["data"]["net_cents"], 4900)
        self.assertEqual(parsed_etsy["rows"][3]["data"]["net_cents"], -1890)
        self.assertEqual(parsed_etsy["rows"][3]["data"]["fee_cents"], 110)

        etsy_sales = (
            b"Payment ID,Order ID,Order Date,Gross Amount,Fees,Net Amount,Currency\n"
            b"pay1,3001,2026-04-06,37.80,-2.46,35.34,GBP\n"
        )
        sales = parse_import_data(etsy_sales, "auto")
        self.assertEqual(sales["source"], "etsy_payments")
        self.assertEqual(sales["rows"][0]["data"]["kind"], "sale")
        self.assertEqual(sales["rows"][0]["data"]["net_cents"], 3534)

        etsy_deposits = b"Deposit ID,Date,Amount,Currency\n dep1,2026-04-10,49.00,GBP\n"
        deposits = parse_import_data(etsy_deposits, "auto")
        self.assertEqual(deposits["rows"][0]["data"]["kind"], "payout")
        self.assertEqual(deposits["rows"][0]["data"]["net_cents"], 4900)

    def test_payments_import_dashboard_ledger_and_tax_export(self):
        token = self.csrf("/import/csv")
        tx_csv = (
            "Transaction Date,Type,Order,Payout Status,Payout ID,Amount,Fee,Net,Currency\n"
            "2026-04-06 10:00:00 +0000,charge,#1064,paid,po_1,30.00,-0.85,29.15,GBP\n"
            "2026-04-07 10:00:00 +0000,refund,#1064,paid,po_1,-10.00,0.00,-10.00,GBP\n"
            "2026-04-08 10:00:00 +0000,adjustment,,paid,po_2,-2.00,-0.20,-2.20,GBP\n"
        ).encode()
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(tx_csv), "transactions_export.csv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        preview = response.get_data(as_text=True)
        self.assertIn("Payments &amp; payouts import", preview)
        self.assertIn("Shopify payments / payouts CSV", preview)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)
        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "shopify_payments"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Imported 3 payment rows", response.get_data(as_text=True))
        self.assertEqual(len(self.query("SELECT * FROM payments")), 3)

        payouts_csv = (
            "Payout Date,Status,Charges,Refunds,Adjustments,Fees,Total,Currency,Bank Reference\n"
            "2026-04-08,deposited,30.00,-10.00,-2.00,-1.05,16.95,GBP,BANK-123\n"
            "2026-04-15,pending,50.00,0.00,0.00,-1.50,48.50,GBP,BANK-124\n"
        ).encode()
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(payouts_csv), "payouts_export.csv")},
            content_type="multipart/form-data",
        )
        preview = response.get_data(as_text=True)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)
        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "shopify_payments"},
            follow_redirects=True,
        )
        self.assertIn("Imported 2 payment rows", response.get_data(as_text=True))

        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["payment_count"], 5)
        self.assertEqual(summary["payment_turnover"], 1800)
        self.assertEqual(summary["payment_fees"], -105)
        self.assertEqual(summary["payment_net"], 1695)
        self.assertEqual(summary["payout_total"], 1695)
        self.assertEqual(summary["payout_pending"], 4850)

        dashboard = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Payments &amp; payouts", dashboard)
        self.assertIn("Order payment turnover", dashboard)
        self.assertIn("£18.00", dashboard)
        self.assertIn("£16.95", dashboard)
        self.assertIn("£48.50", dashboard)

        payout_ledger = self.client.get("/ledger?period=all&type=payments&ptype=payout").get_data(as_text=True)
        self.assertIn("Payments &amp; payouts", payout_ledger)
        self.assertIn("BANK-123", payout_ledger)
        self.assertNotIn("charge ·", payout_ledger)

        payments_csv = self.client.get(
            "/ledger/export.csv?period=all&type=payments&export=payments"
        ).get_data(as_text=True)
        self.assertIn("Date,Platform,Type,Reference,Description", payments_csv)
        self.assertIn("Shopify,Payout to bank,BANK-123", payments_csv)

        # Re-importing a payment file skips its rows as duplicates.
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(payouts_csv), "payouts_export.csv")},
            content_type="multipart/form-data",
        )
        self.assertIn("Choose another file", response.get_data(as_text=True))
        self.assertEqual(len(self.query("SELECT * FROM payments")), 5)

        # Tax export now includes a Payments sheet and payment summary rows.
        with mock.patch("app.open_folder_in_file_manager", return_value=True):
            response = self.post(
                "/tax-export",
                {"_csrf": token, "term": "all", "from": "", "to": ""},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        folder = self.data_dir / "exports" / "NumDen-Tax-Pack-all-time"
        xlsx = folder / "NumDen-Tax-Pack-all-time.xlsx"
        pdf = folder / "NumDen-Tax-Pack-all-time.pdf"
        with zipfile.ZipFile(xlsx) as workbook:
            names = workbook.namelist()
            self.assertIn("xl/worksheets/sheet5.xml", names)
            self.assertIn("Payments", workbook.read("xl/workbook.xml").decode())
            sheet5 = workbook.read("xl/worksheets/sheet5.xml").decode()
            self.assertIn("BANK-123", sheet5)
        self.assertIn(b"Payments & payouts", pdf.read_bytes())

        payment_id = self.query("SELECT id FROM payments LIMIT 1")[0]["id"]
        response = self.post(
            f"/payments/{payment_id}/delete",
            {"_csrf": token, "next": "/ledger?period=all&type=payments"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.query("SELECT * FROM payments")), 4)

    def test_manual_payout_add_edit_delete_and_summary(self):
        token = self.csrf("/payments/new?period=all")
        page = self.client.get("/payments/new?period=all").get_data(as_text=True)
        self.assertIn("Add a payout", page)
        self.assertIn("Paid in", page)
        self.assertIn("Fee deducted", page)

        response = self.post(
            "/payments/new?period=all",
            {
                "_csrf": token,
                "payment_date": "2026-05-10",
                "platform": "Shopify",
                "reference": "BANK-MAN-1",
                "description": "Shopify payout",
                "net": "98.42",
                "fee": "1.20",
                "status": "paid",
                "currency": "gbp",
                "next": "/ledger?period=all&type=payments",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/ledger?period=all&type=payments"))

        rows = self.query("SELECT * FROM payments")
        self.assertEqual(len(rows), 1)
        payout = rows[0]
        self.assertEqual(payout["kind"], "payout")
        self.assertEqual(payout["platform"], "Shopify")
        self.assertEqual(payout["amount_cents"], 9962)
        self.assertEqual(payout["fee_cents"], -120)
        self.assertEqual(payout["net_cents"], 9842)
        self.assertEqual(payout["currency"], "GBP")
        self.assertEqual(payout["fingerprint"], "")

        ledger = self.client.get("/ledger?period=all&type=payments").get_data(as_text=True)
        self.assertIn("BANK-MAN-1", ledger)
        self.assertIn("Payout to bank", ledger)
        self.assertIn(f"/payments/{payout['id']}/edit", ledger)

        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["payout_total"], 9842)
        self.assertEqual(summary["payout_pending"], 0)
        self.assertEqual(summary["platform_extra_fees"], 120)
        self.assertEqual(summary["platform_extra_fee_details"], {"Shopify": 120})
        self.assertEqual(summary["total_expenses"], 120)
        self.assertEqual(summary["left_over"], -120)

        dashboard = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Other platform fees", dashboard)
        self.assertIn("£98.42", dashboard)
        self.assertIn("£1.20", dashboard)

        payments_csv = self.client.get(
            "/ledger/export.csv?period=all&type=payments&export=payments"
        ).get_data(as_text=True)
        self.assertIn("Shopify,Payout to bank,BANK-MAN-1", payments_csv)

        edit_page = self.client.get(
            f"/payments/{payout['id']}/edit?period=all"
        ).get_data(as_text=True)
        self.assertIn("Edit payout", edit_page)
        self.assertIn("BANK-MAN-1", edit_page)

        response = self.post(
            f"/payments/{payout['id']}/edit?period=all",
            {
                "_csrf": token,
                "payment_date": "2026-05-11",
                "platform": "Etsy",
                "reference": "BANK-MAN-2",
                "description": "Etsy deposit",
                "net": "90.00",
                "fee": "0.50",
                "status": "pending",
                "currency": "gbp",
                "next": "/ledger?period=all&type=payments",
            },
        )
        self.assertEqual(response.status_code, 302)
        updated = self.query("SELECT * FROM payments WHERE id = ?", (payout["id"],))[0]
        self.assertEqual(updated["platform"], "Etsy")
        self.assertEqual(updated["reference"], "BANK-MAN-2")
        self.assertEqual(updated["description"], "Etsy deposit")
        self.assertEqual(updated["amount_cents"], 9050)
        self.assertEqual(updated["fee_cents"], -50)
        self.assertEqual(updated["net_cents"], 9000)
        self.assertEqual(updated["status"], "pending")

        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["payout_total"], 0)
        self.assertEqual(summary["payout_pending"], 9000)
        self.assertEqual(summary["platform_extra_fees"], 50)
        self.assertEqual(summary["platform_extra_fee_details"], {"Etsy": 50})

        response = self.post(
            f"/payments/{payout['id']}/delete",
            {"_csrf": token, "next": "/ledger?period=all&type=payments"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.query("SELECT * FROM payments"), [])

    def test_manual_payout_validation_and_no_fee_payout(self):
        token = self.csrf("/payments/new?period=all")
        response = self.post(
            "/payments/new?period=all",
            {
                "_csrf": token,
                "payment_date": "2026-05-10",
                "platform": "",
                "reference": "",
                "description": "",
                "net": "",
                "fee": "0.00",
                "status": "paid",
                "currency": "GBP",
            },
        )
        self.assertEqual(response.status_code, 400)
        html = response.get_data(as_text=True)
        self.assertIn("Platform is required.", html)
        self.assertIn("Paid in amount is required.", html)

        response = self.post(
            "/payments/new?period=all",
            {
                "_csrf": token,
                "payment_date": "2026-05-10",
                "platform": "Etsy",
                "net": "0",
                "fee": "0.00",
                "status": "deposited",
                "currency": "GBP",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Paid in amount must be more than 0.00.", response.get_data(as_text=True))

        response = self.post(
            "/payments/new?period=all",
            {
                "_csrf": token,
                "payment_date": "2026-05-10",
                "platform": "Etsy",
                "description": "Etsy deposit",
                "net": "50.00",
                "fee": "0.00",
                "status": "deposited",
                "currency": "GBP",
            },
        )
        self.assertEqual(response.status_code, 302)
        row = self.query("SELECT * FROM payments")[0]
        self.assertEqual(row["amount_cents"], 5000)
        self.assertEqual(row["fee_cents"], 0)
        self.assertEqual(row["net_cents"], 5000)
        self.assertEqual(row["status"], "deposited")
        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["payout_total"], 5000)
        self.assertEqual(summary["platform_extra_fees"], 0)

    def test_etsy_deposits_direct_checkout_and_sold_orders_formats(self):
        from csv_import import mark_duplicates as mark_pay_duplicates
        from csv_import import parse_import_data

        deposits_csv = (
            b"Date,Amount,Currency,Status,Bank Account Ending Digits\n"
            b"10/28/2026,142.19,GBP,Completed,1234\n"
            b"10/30/2026,63.81,GBP,Completed,1234\n"
        )
        deposits = parse_import_data(deposits_csv, "auto")
        self.assertEqual((deposits["source"], deposits["kind"]), ("etsy_payments", "payments"))
        self.assertEqual([r["data"]["kind"] for r in deposits["rows"]], ["payout", "payout"])
        self.assertEqual(
            [r["data"]["net_cents"] for r in deposits["rows"]], [14219, 6381]
        )
        self.assertEqual(deposits["rows"][0]["data"]["payment_date"], "2026-10-28")
        self.assertEqual(deposits["rows"][0]["data"]["status"], "Completed")
        marked = mark_pay_duplicates(deposits, [], [], [])
        self.assertEqual(marked["counts"]["ok"], 2)

        direct_csv = (
            b"Payment ID,Order ID,Order Date,Gross Amount,Fees,Net Amount,Refund Amount,Currency,Exchange Rate\n"
            b"pay_1,3001,04/06/2026,37.80,2.46,35.34,0.00,GBP,1.00\n"
            b"pay_2,3002,04/07/2026,20.00,1.30,18.70,0.00,GBP,1.00\n"
        )
        direct = parse_import_data(direct_csv, "auto")
        self.assertEqual((direct["source"], direct["kind"]), ("etsy_payments", "payments"))
        row = direct["rows"][0]["data"]
        self.assertEqual((row["kind"], row["amount_cents"], row["fee_cents"], row["net_cents"]), ("sale", 3780, -246, 3534))
        self.assertEqual(row["reference"], "3001")

        sold_csv = (
            b"Sale Date,Order ID,Number of Items,Order Value,Discount Amount,Shipping,Sales Tax,Order Total,Card Processing Fees,Order Net,Full Name,Currency,Status\n"
            b"04/06/2026,3001,1,30.00,0.00,4.00,0.00,34.00,1.20,32.80,Jane,GBP,Completed\n"
        )
        sold = parse_import_data(sold_csv, "auto")
        self.assertEqual((sold["source"], sold["kind"]), ("etsy", "orders"))
        order = sold["rows"][0]["data"]
        self.assertEqual((order["order_date"], order["name"], order["total_cents"], order["shipping_cents"]), ("2026-04-06", "Etsy order 3001", 3400, 0))
        self.assertEqual(order["platform"], "Etsy")

    def test_reset_selected_data_keeps_expenses_settings_and_backup(self):
        token = self.csrf("/settings")
        order_data = self.order_payload(token, name="Reset me order")
        order_data["attachments"] = (io.BytesIO(PDF), "order-file.pdf")
        self.post("/orders/new?period=all", order_data, content_type="multipart/form-data")
        expense_data = self.expense_payload(token, name="Keep me expense", amount="14.00")
        expense_data["attachments"] = (io.BytesIO(PDF), "expense-file.pdf")
        self.post("/expenses/new?period=all", expense_data, content_type="multipart/form-data")
        self.post("/notes", {"_csrf": token, "body": "Reset me note"})
        self.post(
            "/recurring/new",
            {
                "_csrf": token,
                "name": "Reset me template",
                "category": "platform_bill",
                "amount": "5.00",
                "vendor": "Shopify",
                "notes": "",
                "day_of_month": "1",
                "active": "1",
            },
        )
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        conn.execute(
            """
            INSERT INTO payments (payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, fingerprint, created_at)
            VALUES ('2026-04-06', 'Etsy', 'payout', 'dep1', 'Etsy deposit', 0, 0, 4900, 'fp1', '2026-04-06T00:00:00+00:00')
            """
        )
        conn.commit()
        conn.close()
        order_file = self.query(
            "SELECT stored_name FROM attachments WHERE entity_type = 'order'"
        )[0]["stored_name"]
        expense_row = self.query(
            "SELECT a.stored_name FROM attachments a WHERE a.entity_type = 'expense'"
        )[0]["stored_name"]
        self.assertTrue((self.data_dir / "uploads" / order_file).is_file())
        self.assertTrue((self.data_dir / "uploads" / expense_row).is_file())

        # Confirmation is required.
        response = self.post(
            "/settings/reset-data",
            {"_csrf": token, "clear_orders": "1", "clear_payments": "1"},
            follow_redirects=True,
        )
        self.assertIn("Tick the confirmation box", response.get_data(as_text=True))
        self.assertEqual(len(self.query("SELECT * FROM orders")), 1)

        response = self.post(
            "/settings/reset-data",
            {
                "_csrf": token,
                "clear_orders": "1",
                "clear_payments": "1",
                "clear_notes": "1",
                "clear_recurring": "1",
                "confirm_reset": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Reset complete", html)
        self.assertIn("Safety backup", html)
        self.assertEqual(self.query("SELECT * FROM orders"), [])
        self.assertEqual(self.query("SELECT * FROM payments"), [])
        self.assertEqual(self.query("SELECT * FROM notes"), [])
        self.assertEqual(self.query("SELECT * FROM recurring_expenses"), [])
        expenses = self.query("SELECT * FROM expenses")
        self.assertEqual(len(expenses), 1)
        self.assertEqual(expenses[0]["name"], "Keep me expense")
        self.assertFalse((self.data_dir / "uploads" / order_file).exists())
        self.assertTrue((self.data_dir / "uploads" / expense_row).is_file())
        self.assertGreaterEqual(len(list_backups(self.data_dir / "backups")), 1)
        persisted_token = self.query("SELECT value FROM settings WHERE key = 'business_name'")
        self.assertEqual(persisted_token[0]["value"], "My shop")
        self.assertEqual(len(self.query("SELECT * FROM expense_categories")), 6)
        self.assertEqual(
            self.query("SELECT COUNT(*) AS n FROM attachments WHERE entity_type = 'expense'")[0]["n"],
            1,
        )

    def test_real_etsy_exports_reconcile_fees_and_payouts(self):
        from csv_import import parse_import_data as parse_pay

        # Exact Etsy column names/date styles from the 2026 downloads, including
        # mixed 04/28/26 (US slash) and 07-04-26 (UK dash) dates.
        sold_csv = (
            "\ufeffSale Date,Order ID,,,,,Number of Items,,Date Shipped,,,,,,Ship Country,Currency,Order Value,Coupon Code,Coupon Details,Discount Amount,Shipping Discount,Shipping,Sales Tax,Order Total,Status,Card Processing Fees,Order Net,Adjusted Order Total,Adjusted Card Processing Fees,Adjusted Net Order Amount,,Order Type,Payment Type,InPerson Discount,InPerson Location,SKU\n"
            "04/28/26,4046979215,,,,,1,,04/29/26,,,,,,United Kingdom,GBP,30.00,,,0.00,0.00,0.00,0,30.00,,1.40,28.60,0.00,0.00,0.00,,online,online_cc,,,EDD90K-PK\n"
            "07-04-26,4025358733,,,,,1,,07-04-26,,,,,,United Kingdom,GBP,30.00,,,0.00,0.00,0.00,0,30.00,,1.40,28.60,0.00,0.00,0.00,,online,online_cc,,,EDD90K-PK\n"
        ).encode("utf-8")
        parsed_sold = parse_pay(sold_csv, "auto")
        self.assertEqual((parsed_sold["source"], parsed_sold["kind"]), ("etsy", "orders"))
        self.assertEqual(parsed_sold["rows"][0]["data"]["order_date"], "2026-04-28")
        self.assertEqual(parsed_sold["rows"][1]["data"]["order_date"], "2026-04-07")
        self.assertEqual(parsed_sold["rows"][0]["data"]["fees_cents"], 140)
        self.assertEqual(parsed_sold["rows"][0]["data"]["name"], "Etsy order 4046979215")

        direct_csv = (
            "\ufeffPayment ID,,,Order ID,Gross Amount,Fees,Net Amount,Posted Gross,Posted Fees,Posted Net,Adjusted Gross,Adjusted Fees,Adjusted Net,Currency,Listing Amount,Listing Currency,Exchange Rate,VAT Amount,Gift Card Applied?,Status,Funds Available,Order Date,,Order Type,Payment Type,Refund Amount\n"
            "197832541392,,,4022930629,30.00,1.40,28.60,30.00,1.40,28.60,,,,GBP,30.00,GBP,1,0.00,No,SETTLED,04/18/2026,04-04-26,,online,online_cc,0\n"
            "201458692901,,,4040972208,30.00,1.40,28.60,30.00,1.40,28.60,,,,GBP,30.00,GBP,1,0.00,No,SETTLED,04/18/2026,04/28/2026,,online,online_cc,0\n"
        ).encode("utf-8")
        parsed_direct = parse_pay(direct_csv, "auto")
        self.assertEqual(parsed_direct["source"], "etsy_payments")
        self.assertEqual(parsed_direct["rows"][0]["data"]["payment_date"], "2026-04-04")
        self.assertEqual(parsed_direct["rows"][1]["data"]["payment_date"], "2026-04-28")
        self.assertEqual(parsed_direct["rows"][0]["data"]["net_cents"], 2860)

        # Full flow: orders + direct checkout payments + deposits. Deposits are
        # not extra sales; the gap reconciles into Etsy's other selling fees.
        token = self.csrf("/import/csv")

        def upload(content, filename):
            response = self.post(
                "/import/csv",
                {"_csrf": token, "source": "auto", "csv": (io.BytesIO(content), filename)},
                content_type="multipart/form-data",
            )
            page = response.get_data(as_text=True)
            self.assertIn('name="staged"', page, page[:500])
            staged = re.search(r'name="staged" value="([0-9a-f]{32})"', page).group(1)
            source = re.search(r'name="source" value="([^"]+)"', page).group(1)
            return self.post(
                "/import/csv/confirm",
                {"_csrf": token, "staged": staged, "source": source},
                follow_redirects=True,
            )

        upload(sold_csv, "EtsySoldOrders2026.csv")
        upload(direct_csv, "EtsyDirectCheckoutPayments2026.csv")
        deposits_csv = (
            "Date,Amount,Currency,Status,\"Bank Account Ending Digits\"\n"
            "\"April 20, 2026\",56.26,GBP,Executed,8919\n"
        ).encode("utf-8")
        upload(deposits_csv, "EtsyDeposits2026.csv")

        with self.app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        self.assertEqual(summary["turnover"], 6000)
        self.assertEqual(summary["order_fees"], 280)
        self.assertEqual(summary["payment_turnover"], 6000)
        self.assertEqual(summary["payment_processing_fees"], 280)
        self.assertEqual(summary["payment_other_fees"], 94)
        self.assertEqual(summary["payment_export_fees"], 374)
        self.assertEqual(summary["payment_net"], 5720)
        self.assertEqual(summary["payment_net_after_fees"], 5626)
        self.assertEqual(summary["payment_platform_balance"], 0)
        self.assertEqual(summary["payout_total"], 5626)
        self.assertEqual(summary["platform_extra_fees"], 94)
        self.assertEqual(summary["platform_extra_fee_details"], {"Etsy": 94})
        self.assertEqual(summary["total_expenses"], 374)
        self.assertEqual(summary["left_over"], 5626)
        # Order payment rows and deposit rows are stored separately, not summed
        # as two incomes.
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM orders")[0]["n"], 2)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM payments")[0]["n"], 3)

    def test_multi_file_csv_batch_preview_and_import(self):
        token = self.csrf("/import/csv")
        orders_csv = (
            "Name,Created at,Total,Shipping,Financial Status\n"
            "#2001,2026-05-01 10:00:00,30.00,0.00,paid\n"
            "#2002,2026-05-02 10:00:00,45.00,0.00,paid\n"
        ).encode()
        payouts_csv = (
            "Payout Date,Status,Charges,Refunds,Adjustments,Fees,Total,Currency,Bank Reference\n"
            "2026-05-05,paid,75.00,0.00,0.00,-2.25,72.75,GBP,BANK-MULTI\n"
        ).encode()
        response = self.post(
            "/import/csv",
            {
                "_csrf": token,
                "source": "auto",
                "csv": [
                    (io.BytesIO(orders_csv), "orders.csv"),
                    (io.BytesIO(orders_csv), "orders-copy.csv"),
                    (io.BytesIO(payouts_csv), "payouts.csv"),
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        preview = response.get_data(as_text=True)
        self.assertIn("orders.csv", preview)
        self.assertIn("orders-copy.csv", preview)
        self.assertIn("payouts.csv", preview)
        self.assertIn('name="staged"', preview)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM orders")[0]["n"], 0)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)
        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "auto"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Imported 3 rows: 2 orders, 1 payment row.", html)
        self.assertIn("Skipped 2 duplicate(s) and 0 row(s) with errors", html)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM orders")[0]["n"], 2)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM payments")[0]["n"], 1)
        self.assertEqual(list((self.data_dir / "imports").glob("pending-*")), [])

        # Uploading the whole batch again finds everything already imported.
        response = self.post(
            "/import/csv",
            {
                "_csrf": token,
                "source": "auto",
                "csv": [
                    (io.BytesIO(orders_csv), "orders.csv"),
                    (io.BytesIO(payouts_csv), "payouts.csv"),
                ],
            },
            content_type="multipart/form-data",
        )
        preview = response.get_data(as_text=True)
        self.assertNotIn('name="staged"', preview)
        self.assertIn("Choose another file", preview)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM orders")[0]["n"], 2)
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM payments")[0]["n"], 1)

    def test_shopify_multiline_orders_and_refund_amounts(self):
        from csv_import import parse_import_data

        shopify_csv = (
            "\ufeffName,,Financial Status,Paid at,Fulfillment Status,Fulfilled at,Accepts Marketing,Currency,Subtotal,Shipping,Taxes,Total,Created at,Lineitem name,Refunded Amount,Cancelled at\n"
            "#1072,,paid,2026-12-18 20:35:02 +0000,fulfilled,,yes,GBP,38.33,32.19,5.65,76.17,2026-12-18 20:35:01 +0000,Item A,0.00,\n"
            "#1051,,paid,2026-08-18 09:53:10 +0100,fulfilled,,no,GBP,135.34,20.26,27.00,155.60,2026-08-18 09:53:09 +0100,Item A,0.00,\n"
            "#1051,,,,,,,,,,,,2026-08-18 09:53:09 +0100,Item B,,\n"
            "#1048,,refunded,2026-08-06 04:32:50 +0100,cancelled,,no,GBP,31.18,31.18,0.00,67.82,2026-08-06 04:32:50 +0100,Item A,67.70,2026-08-06 15:19:21 +0100\n"
        ).encode("utf-8")
        parsed = parse_import_data(shopify_csv, "auto")
        self.assertEqual(parsed["source"], "shopify")
        # Secondary line-item rows are ignored, not reported as broken orders.
        self.assertEqual(len(parsed["rows"]), 3)
        self.assertTrue(all(not r["errors"] for r in parsed["rows"]))
        shipped, first, refunded = parsed["rows"]
        self.assertEqual(shipped["data"]["name"], "#1072")
        # Turnover matches the platform-reported order Total (what the customer
        # paid, including shipping, taxes and duties): 38.33 + 32.19 + 5.65.
        self.assertEqual(shipped["data"]["total_cents"], 7617)
        self.assertEqual(shipped["data"]["gross_total_cents"], 7617)
        # Shopify "Shipping" is what the customer paid, not the label cost.
        self.assertEqual(shipped["data"]["shipping_cents"], 0)
        self.assertEqual(first["data"]["name"], "#1051")
        self.assertEqual(first["data"]["total_cents"], 15560)
        self.assertEqual(refunded["data"]["total_cents"], 6782)
        self.assertEqual(refunded["data"]["refund_cents"], 6782)
        self.assertEqual(refunded["data"]["status"], "refunded")

    def test_platform_order_totals_include_customer_tax_and_legacy_migration(self):
        from csv_import import parse_import_data

        etsy_csv = (
            "Sale Date,Order ID,Order Value,Discount Amount,Shipping,Sales Tax,Order Total,Card Processing Fees,Status\n"
            "04/06/2026,3001,30.00,0.00,4.00,2.40,36.40,1.20,Completed\n"
        ).encode("utf-8")
        etsy = parse_import_data(etsy_csv, "auto")
        # Buyer-paid duties/fees/taxes (Order Total − Order Value − Shipping)
        # are remitted by Etsy and excluded from seller turnover.
        self.assertEqual(etsy["rows"][0]["data"]["total_cents"], 3400)

        # Older NumDen CSV imports stored subtotal+shipping (excluding customer
        # tax/duties) in total_cents while preserving the platform Total in
        # gross_total_cents. On upgrade that original Total must become turnover.
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        now = "2026-12-22T12:00:00+00:00"
        conn.execute(
            """
            INSERT INTO orders
                (order_date, name, platform, total_cents, gross_total_cents,
                 shipping_cents, fees_cents, status, refund_cents, notes,
                 created_at, updated_at)
            VALUES ('2026-12-18', '#1072', 'Shopify', 7052, 7617, 0, 0, 'paid', 0, '', ?, ?)
            """,
            (now, now),
        )
        conn.execute(
            """
            INSERT INTO orders
                (order_date, name, platform, total_cents, gross_total_cents,
                 shipping_cents, fees_cents, status, refund_cents, notes,
                 created_at, updated_at)
            VALUES ('2026-08-06', '#1048', 'Shopify', 6236, 6782, 0, 0, 'refunded', 6236, '', ?, ?)
            """,
            (now, now),
        )
        conn.execute(
            """
            INSERT INTO orders
                (order_date, name, platform, total_cents, gross_total_cents,
                 shipping_cents, fees_cents, status, refund_cents, notes,
                 created_at, updated_at)
            VALUES ('2026-12-01', '#2000', 'Shopify', 5000, 6000, 0, 0, 'part_refunded', 1000, '', ?, ?)
            """,
            (now, now),
        )
        # Simulate a pre-0.1.2 database where the one-time migration has not run.
        conn.execute(
            "DELETE FROM settings WHERE key = 'migration_turnover_total_v012'"
        )
        conn.commit()
        conn.close()

        migrated_app = create_app(data_dir=self.data_dir, start_scheduler=False)
        rows = {row["name"]: row for row in self.query("SELECT * FROM orders")}
        self.assertEqual(rows["#1072"]["total_cents"], 7617)
        self.assertEqual(rows["#1072"]["refund_cents"], 0)
        self.assertEqual(rows["#1048"]["total_cents"], 6782)
        self.assertEqual(rows["#1048"]["refund_cents"], 6782)
        self.assertEqual(rows["#2000"]["total_cents"], 6000)
        self.assertEqual(rows["#2000"]["refund_cents"], 1000)
        with migrated_app.app_context():
            from app import compute_summary, get_db

            summary = compute_summary(get_db(), None, None)
        # 7617 paid + 0 refunded + (6000 - 1000) part-refunded.
        self.assertEqual(summary["turnover"], 12617)
        self.assertEqual(summary["order_count"], 3)

        # A later outstanding-balance row has total_cents intentionally below
        # gross_total_cents and must not be promoted by a second startup.
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        conn.execute(
            """
            INSERT INTO orders
                (order_date, name, platform, total_cents, gross_total_cents,
                 shipping_cents, fees_cents, status, refund_cents, notes,
                 created_at, updated_at)
            VALUES ('2026-08-18', '#1051', 'Shopify', 8793, 15560, 0, 0, 'paid', 0, '', ?, ?)
            """,
            (now, now),
        )
        conn.commit()
        conn.close()
        create_app(data_dir=self.data_dir, start_scheduler=False)
        rows = {row["name"]: row for row in self.query("SELECT * FROM orders")}
        self.assertEqual(rows["#1072"]["total_cents"], 7617)
        self.assertEqual(rows["#1048"]["refund_cents"], 6782)
        self.assertEqual(rows["#2000"]["refund_cents"], 1000)
        self.assertEqual(rows["#1051"]["total_cents"], 8793)
        self.assertEqual(rows["#1051"]["gross_total_cents"], 15560)

    def test_shopify_outstanding_balance_and_financial_export_refresh(self):
        from csv_import import parse_import_data

        orders_csv = (
            "Name,Created at,Total,Shipping,Financial Status,Outstanding Balance\n"
            "#1051,2026-08-18 09:53:09 +0100,155.60,20.26,paid,67.67\n"
        ).encode("utf-8")
        parsed = parse_import_data(orders_csv, "auto")
        order = parsed["rows"][0]["data"]
        # Shopify Total 155.60 minus outstanding balance 67.67 = 87.93 paid.
        self.assertEqual(order["total_cents"], 8793)
        self.assertEqual(order["gross_total_cents"], 15560)
        self.assertTrue(
            any("Outstanding balance" in warning for warning in parsed["rows"][0]["warnings"])
        )

        token = self.csrf("/import/csv")
        self.create_order(
            token,
            name="#1051",
            platform="Shopify",
            order_date="2026-08-18",
            total="155.60",
            shipping="4.00",
            fees="0.50",
        )
        financial_csv = (
            "order_number,order_id,currency,total_sales,gross_sales,discounts,"
            "sales_reversals,shipping_charges,taxes,gross_customer_payments,refunded_payments\n"
            "#1051,7663008186697,GBP,87.93,111.86,0,-55.93,16.74,15.26,87.93,0\n"
        ).encode("utf-8")
        financial = parse_import_data(financial_csv, "auto")
        self.assertEqual((financial["source"], financial["kind"]), ("shopify_financial", "financial"))
        self.assertEqual(financial["rows"][0]["data"]["total_sales_cents"], 8793)

        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(financial_csv), "financial.csv")},
            content_type="multipart/form-data",
        )
        preview = response.get_data(as_text=True)
        self.assertIn("Shopify financial export", preview)
        self.assertIn("Updates turnover from 155.60 to 87.93", preview)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)
        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "shopify_financial"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Updated turnover on 1 Shopify order", response.get_data(as_text=True))
        row = self.query("SELECT * FROM orders WHERE name = '#1051'")[0]
        self.assertEqual(row["total_cents"], 8793)
        self.assertEqual(row["gross_total_cents"], 15560)
        # Reconcile turnover without losing shipping/fees entered on the order.
        self.assertEqual(row["shipping_cents"], 400)
        self.assertEqual(row["fees_cents"], 50)

        # Importing the same financial export again changes nothing.
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(financial_csv), "financial.csv")},
            content_type="multipart/form-data",
        )
        second_preview = response.get_data(as_text=True)
        self.assertNotIn('name="staged"', second_preview)
        self.assertIn("Choose another file", second_preview)

    def test_reimport_orders_csv_updates_changed_existing_turnover(self):
        token = self.csrf("/import/csv")
        self.create_order(
            token,
            name="Etsy order 4040972208",
            platform="Etsy",
            order_date="2026-04-28",
            total="101.79",
            shipping="5.00",
            fees="1.40",
        )
        etsy_csv = (
            "Sale Date,Order ID,Order Value,Discount Amount,Shipping,Sales Tax,Order Total,Card Processing Fees,Status\n"
            "04/28/26,4040972208,60.00,0.00,27.00,0,101.79,4.27,Completed\n"
        ).encode("utf-8")
        response = self.post(
            "/import/csv",
            {"_csrf": token, "source": "auto", "csv": (io.BytesIO(etsy_csv), "EtsySoldOrders2026.csv")},
            content_type="multipart/form-data",
        )
        preview = response.get_data(as_text=True)
        self.assertIn("Updates existing order turnover from 101.79 to 87.00", preview)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)
        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "etsy"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Updated 1 existing order from CSV", response.get_data(as_text=True))
        row = self.query("SELECT * FROM orders WHERE name = 'Etsy order 4040972208'")[0]
        # Turnover excludes buyer-paid duties/fees/taxes (Order Total 101.79
        # vs Order Value 60 + Shipping 27 = 87.00).
        self.assertEqual(row["total_cents"], 8700)
        self.assertEqual(row["gross_total_cents"], 10179)
        self.assertEqual(row["shipping_cents"], 500)
        self.assertEqual(row["fees_cents"], 140)
        self.assertEqual(len(self.query("SELECT * FROM orders")), 1)

    def test_update_api_routes_and_dialog_markup(self):
        from updater import read_update_state, write_update_state
        from version import __version__

        write_update_state(
            self.data_dir,
            {
                "available": True,
                "latest_version": "9.9.9",
                "tag": "v9.9.9",
                "name": "NumDen 9.9.9",
                "body": "Dummy release notes",
                "html_url": "https://github.com/edd90k/numden/releases/tag/v9.9.9",
                "asset_name": "NumDen-9.9.9-x86_64.flatpak",
                "asset_url": "https://example.test/NumDen-9.9.9-x86_64.flatpak",
                "asset_size": 1234,
                "sha256_url": "https://example.test/NumDen-9.9.9-x86_64.flatpak.sha256",
                "last_checked": "2026-12-23T10:00:00+00:00",
                "last_checked_epoch": 1,
            },
        )
        token = self.csrf("/settings")
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn('id="update-dialog"', page)
        self.assertIn('name="csrf-token"', page)

        response = self.client.get("/api/update")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertTrue(data["available"])
        self.assertEqual(data["latest_version"], "9.9.9")
        self.assertEqual(data["current_version"], __version__)

        response = self.client.post(
            "/api/update/dismiss",
            json={"version": "9.9.9"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(read_update_state(self.data_dir)["dismissed_version"], "9.9.9")

        with mock.patch(
            "app.download_and_install_update",
            return_value={
                "ok": True,
                "installed": True,
                "message": "Update installed. Restart NumDen to use the new version.",
            },
        ) as installer:
            response = self.client.post(
                "/api/update/install", headers={"X-CSRF-Token": token}
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["installed"])
        installer.assert_called_once_with(
            self.data_dir.resolve(),
            "https://example.test/NumDen-9.9.9-x86_64.flatpak",
            "NumDen-9.9.9-x86_64.flatpak",
            "https://example.test/NumDen-9.9.9-x86_64.flatpak.sha256",
            expected_size=1234,
        )

    def test_update_settings_toggle_and_manual_check(self):
        token = self.csrf("/settings")
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Check for updates now", page)
        self.assertIn("Check for updates automatically", page)
        self.assertIn("Automatic checks", page)

        # Disable automatic checks.
        response = self.post(
            "/settings/updates",
            {
                "_csrf": token,
                "next": "/settings#updates",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Update preferences saved", response.get_data(as_text=True))
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["auto_update_check"], "0")
        page = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("Off", page)

        # Re-enable automatic checks.
        response = self.post(
            "/settings/updates",
            {
                "_csrf": token,
                "auto_update_check": "1",
                "next": "/settings#updates",
            },
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        settings = {row["key"]: row["value"] for row in self.query("SELECT * FROM settings")}
        self.assertEqual(settings["auto_update_check"], "1")

        # Manual check: update available.
        with mock.patch(
            "app.check_for_update",
            return_value={
                "available": True,
                "latest_version": "9.9.9",
                "last_error": "",
            },
        ) as checker:
            response = self.post(
                "/settings/update-check",
                {"_csrf": token, "next": "/settings#updates"},
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("NumDen 9.9.9 is available", response.get_data(as_text=True))
        checker.assert_called_once()

        # Manual check: up to date.
        with mock.patch(
            "app.check_for_update",
            return_value={
                "available": False,
                "latest_version": "0.2.1",
                "last_error": "",
            },
        ):
            response = self.post(
                "/settings/update-check",
                {"_csrf": token, "next": "/settings#updates"},
                follow_redirects=True,
            )
        self.assertIn("NumDen is up to date", response.get_data(as_text=True))

        # Manual check: network error.
        with mock.patch(
            "app.check_for_update",
            return_value={
                "available": False,
                "latest_version": "",
                "last_error": "offline",
            },
        ):
            response = self.post(
                "/settings/update-check",
                {"_csrf": token, "next": "/settings#updates"},
                follow_redirects=True,
            )
        self.assertIn("Could not check for updates: offline", response.get_data(as_text=True))

    def test_shipping_cost_csv_matches_existing_orders(self):
        token = self.csrf("/import/csv")
        self.create_order(
            token,
            name="Etsy 1",
            platform="Etsy",
            order_date="2026-04-06",
            total="50.00",
            shipping="0.00",
            fees="0.00",
        )
        # Simulate an old imported order (subtotal total, original platform Total in gross).
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        conn.execute(
            "UPDATE orders SET gross_total_cents = 5500 WHERE name = 'Etsy 1'"
        )
        conn.commit()
        conn.close()
        for idx in (1, 2, 3):
            self.create_order(
                token,
                name=f"#{1000 + idx}",
                platform="Shopify",
                order_date="2026-04-29",
                total="30.00",
                shipping="0.00",
                fees="0.00",
            )
        shipping_csv = (
            "Date,Platform,Order total,Shipping cost\n"
            "6/4/2026,Etsy,55.00,22.60\n"
            "29/4/2026,Shopify,30.00,4.45\n"
            "29/4/2026,Shopify,30.00,4.45\n"
            "29/4/2026,Shopify,30.00,4.45\n"
        ).encode()
        response = self.post(
            "/import/csv",
            {
                "_csrf": token,
                "source": "auto",
                "csv": (io.BytesIO(shipping_csv), "shipping-costs.csv"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        preview = response.get_data(as_text=True)
        self.assertIn("Shipping costs import", preview)
        self.assertIn("Matched", preview)
        self.assertIn("Etsy 1", preview)
        self.assertIn('name="staged"', preview)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', preview).group(1)
        response = self.post(
            "/import/csv/confirm",
            {"_csrf": token, "staged": staged, "source": "shipping"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Updated shipping cost on 4 orders.", response.get_data(as_text=True))
        self.assertEqual(self.query("SELECT COUNT(*) AS n FROM orders")[0]["n"], 4)
        etsy = self.query("SELECT shipping_cents FROM orders WHERE name = 'Etsy 1'")[0]
        self.assertEqual(etsy["shipping_cents"], 2260)
        shopify = self.query(
            "SELECT shipping_cents FROM orders WHERE platform = 'Shopify' ORDER BY id"
        )
        self.assertEqual([r["shipping_cents"] for r in shopify], [445, 445, 445])

    def test_long_order_lists_collapse_to_ten(self):
        token = self.csrf("/")
        for idx in range(12):
            self.create_order(token, name=f"Order {idx + 1}", order_date="2026-05-01", total="10.00")
        dashboard = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn('id="dash-orders-table"', dashboard)
        self.assertIn("Show all 12 orders", dashboard)
        self.assertIn("Collapse to 10", dashboard)
        self.assertIn("is-collapsed", dashboard)
        self.assertIn("is-extra", dashboard)
        ledger = self.client.get("/ledger?period=all&type=orders").get_data(as_text=True)
        self.assertIn('id="ledger-orders-table"', ledger)
        self.assertIn("Show all 12 orders", ledger)
        self.assertIn("Collapse to 10", ledger)

    def test_scroll_position_preserved_on_same_page_form_submits(self):
        root = Path(__file__).resolve().parent.parent
        css = (root / "static" / "style.css").read_text(encoding="utf-8")
        self.assertNotIn("scroll-behavior: smooth", css)
        self.assertIn("scroll-behavior: auto", css)
        js = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("numden:scroll-preserve", js)
        self.assertIn('addEventListener("submit"', js)
        self.assertIn("window.scrollY", js)
        base = (root / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("numden:scroll-preserve", base)
        self.assertIn("window.scrollTo(0, y)", base)

    def test_auto_backup_created_on_launch_when_data_changed(self):
        auto_dir = Path(self.tmp.name) / "auto-backup"
        first = create_app(data_dir=auto_dir, start_scheduler=False)
        first.config.update(TESTING=True)
        first_client = first.test_client()
        token = re.search(
            r'name="_csrf" value="([^"]+)"', first_client.get("/setup").get_data(as_text=True)
        ).group(1)
        conn = sqlite3.connect(auto_dir / "ledger.db")
        conn.execute("UPDATE settings SET value = '1' WHERE key = 'setup_complete'")
        conn.commit()
        conn.close()
        response = first_client.post("/orders/new?period=all", data=self.order_payload(token))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list_backups(auto_dir / "backups"), [])

        create_app(data_dir=auto_dir, start_scheduler=False)
        self.assertGreaterEqual(len(list_backups(auto_dir / "backups")), 1)


if __name__ == "__main__":
    unittest.main()
