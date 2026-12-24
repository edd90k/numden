"""Independent calculation and archive-integrity audit tests.

Expected values here are derived from the synthetic fixtures by hand, not from
copying the application's implementation. These tests are intended to detect
regressions in money parsing, totals, tax bands and backup consistency.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import backup
from app import (
    create_app,
    estimate_custom_tax,
    estimate_uk_tax,
    extract_import_archive,
    format_filesize,
    format_money,
    money_to_input,
    parse_iso_date,
    parse_money,
    percentage_cents,
)
from csv_import import parse_payment_money


class AuditCalculationsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.flask_app = create_app(data_dir=self.data_dir, start_scheduler=False)
        self.flask_app.config.update(TESTING=True)
        self.conn = sqlite3.connect(self.data_dir / "ledger.db")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("UPDATE settings SET value = '1' WHERE key = 'setup_complete'")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def insert_order(self, order_date, name, platform, total, shipping=0, fees=0, status="paid", refund=0):
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO orders (
                order_date, name, platform, total_cents, gross_total_cents,
                shipping_cents, fees_cents, status, refund_cents, notes,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)""",
            (order_date, name, platform, total, total, shipping, fees, status, refund, now, now),
        )

    def insert_expense(self, expense_date, name, category, amount, vendor="Synthetic Vendor"):
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO expenses (
                expense_date, name, category, amount_cents, vendor, notes,
                receipt_missing, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, '', 0, ?, ?)""",
            (expense_date, name, category, amount, vendor, now, now),
        )

    def insert_payment(self, payment_date, platform, kind, amount, fee, net, status=""):
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES (?, ?, ?, 'synthetic-ref', 'synthetic', ?, ?, ?, 'GBP', ?, 'synthetic-fp', ?)""",
            (payment_date, platform, kind, amount, fee, net, status, now),
        )
        self.conn.commit()

    def test_money_parsing_and_signed_rounding(self):
        expected = {
            "12.50": 1250,
            "12,50": 1250,
            "1,234.56": 123456,
            "1.234,56": 123456,
            "£1,000": 100000,
            "1,234,567": 123456700,
            "1,000.00": 100000,
        }
        for raw, cents in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_money(raw), cents)

        self.assertEqual(parse_money("0.005" if False else "0.00"), 0)
        with self.assertRaises(ValueError):
            parse_money("0.005")
        with self.assertRaises(ValueError):
            parse_money("1,23,456")
        with self.assertRaises(ValueError):
            parse_money("-12.50")

        self.assertEqual(parse_payment_money("(£1,234.56)"), -123456)
        with self.assertRaises(ValueError):
            parse_payment_money("-0.005")
        with self.assertRaises(ValueError):
            parse_payment_money("0.005")
        self.assertEqual(parse_payment_money("1,234"), 123400)
        self.assertEqual(parse_payment_money("—"), 0)

        self.assertEqual(format_money(-123456, "£"), "-£1,234.56")
        self.assertEqual(money_to_input(-123456), "-1234.56")
        self.assertEqual(format_filesize(1023), "1023 B")
        self.assertEqual(format_filesize(1024), "1.0 KB")
        self.assertEqual(format_filesize(1024 * 1024), "1.0 MB")

        self.assertEqual(percentage_cents(1001, 20), 200)
        self.assertEqual(percentage_cents(1003, 20), 201)
        self.assertEqual(percentage_cents(-100, 20), 0)

    def test_uk_tax_bands_independently_derived(self):
        cases = [
            # taxable profit, base rate, expected income tax, expected Class 4 NIC
            (0, "20", 0, 0),
            (1_000_000, "20", 200_000, 0),
            (1_000_000, "40", 400_000, 0),
            (1_000_000, "45", 450_000, 0),
            (6_000_000, "20", 1_200_000, 245_660),
            (6_000_000, "40", 2_400_000, 245_660),
            (6_000_000, "45", 2_700_000, 245_660),
            (6_000_000, "0", 1_143_200, 245_660),
            (12_570_000, "0", 4_339_650, 377_060),
        ]
        for taxable, base_rate, income_tax, class4 in cases:
            with self.subTest(taxable=taxable, base_rate=base_rate):
                result = estimate_uk_tax(taxable, base_rate)
                self.assertEqual(result["income_tax"], income_tax)
                self.assertEqual(result["class4_nic"], class4)
                self.assertEqual(result["total_tax"], income_tax + class4)

        custom = estimate_custom_tax(250_000, "20.5", 20_000)
        self.assertEqual(custom["income_tax"], 47_150)
        self.assertEqual(custom["class4_nic"], 0)
        self.assertEqual(custom["total_tax"], 47_150)
        self.assertEqual(custom["allowance_applied"], 20_000)
        capped = estimate_custom_tax(10_000, "20", 50_000)
        self.assertEqual(capped["income_tax"], 0)
        self.assertEqual(capped["allowance_applied"], 10_000)

    def test_summary_refunds_payments_and_platform_fees(self):
        self.insert_order("2026-06-15", "Shopify sale A", "Shopify", 600_000)
        self.insert_order("2025-06-15", "Shopify sale B", "Shopify", 350_000)
        self.insert_order("2026-06-16", "Etsy sale C", "Etsy", 4_500, shipping=250, fees=250)
        self.insert_order("2026-06-20", "Cancelled order", "Shopify", 9_000, shipping=100, fees=50, status="cancelled")
        self.insert_order("2026-06-21", "Refunded order", "Shopify", 7_000, status="refunded", refund=7_000)
        self.insert_order("2026-06-22", "Part refunded Etsy", "Etsy", 12_000, fees=650, status="part_refunded", refund=2_000)

        self.insert_expense("2026-07-01", "Materials", "material", 120_000)
        self.insert_expense("2026-07-02", "Equipment", "equipment", 150_000)
        self.insert_expense("2026-07-03", "Packaging", "packaging", 50_000)
        self.insert_expense("2026-07-04", "Other", "other", 40_000)
        self.insert_expense("2026-07-05", "Platform bill", "platform_bill", 15_000)

        self.insert_payment("2026-06-16", "Etsy", "sale", 4_500, -250, 4_250, "settled")
        self.insert_payment("2026-06-25", "Etsy", "payout", 0, 0, 4_000, "deposited")
        self.insert_payment("2026-06-26", "Shopify", "payout", 0, -300, 58_200, "deposited")
        self.insert_payment("2026-06-27", "Shopify", "payout", 0, -50, 1_200, "pending")
        self.insert_payment("2026-06-28", "PayPal", "payout", 0, -500, -500, "paid")

        from app import compute_summary

        summary = compute_summary(self.conn, None, None)
        expected = {
            "order_count": 5,
            "turnover": 964_500,
            "refunded_total": 9_000,
            "cancelled_count": 1,
            "order_shipping": 350,
            "order_fees": 950,
            "order_costs": 1_300,
            "order_left": 963_200,
            "materials": 120_000,
            "equipment": 150_000,
            "packaging": 50_000,
            "platform_total": 15_000,
            "marketing": 0,
            "other": 40_000,
            "logged_expenses": 375_000,
            "platform_extra_fees": 800,
            "total_expenses": 377_100,
            "left_over": 587_400,
            "avg_order": 192_900,
            "payment_count": 5,
            "payment_turnover": 4_500,
            "payment_fees": -250,
            "payment_net_after_fees": 4_000,
            "payment_platform_balance": 0,
            "payout_total": 61_700,
            "payout_pending": 1_200,
            "payment_export_fees": 500,
            "payment_total_fees": 1_350,
            "payment_processing_fees": 250,
        }
        for key, expected_value in expected.items():
            with self.subTest(field=key):
                self.assertEqual(summary[key], expected_value)

    def test_tax_loss_carry_forward_and_custom_profile(self):
        self.insert_order("2025-06-15", "Year one sale", "Shopify", 350_000)
        self.insert_order("2026-06-15", "Year two sale", "Shopify", 600_000)
        self.insert_expense("2025-07-01", "Year one materials", "material", 120_000)
        self.insert_expense("2025-07-02", "Year one equipment", "equipment", 150_000)
        self.insert_expense("2025-07-03", "Year one packaging", "packaging", 50_000)
        self.insert_expense("2025-07-04", "Year one other", "other", 40_000)
        self.insert_expense("2026-07-01", "Year two materials", "material", 200_000)
        self.insert_expense("2026-07-02", "Year two packaging", "packaging", 90_000)
        self.insert_expense("2026-07-03", "Year two other", "other", 50_000)

        from app import compute_tax_for_profile

        settings = {
            "tax_profile": "uk",
            "tax_base_rate": "40",
            "custom_tax_rate": "20.5",
            "custom_tax_allowance": "200.00",
            "custom_tax_name": "Custom estimate",
        }
        year_one = compute_tax_for_profile(self.conn, 2025, settings)
        self.assertEqual(year_one["turnover"], 350_000)
        self.assertEqual(year_one["allowable_expenses"], 360_000)
        self.assertEqual(year_one["profit_before_loss"], -10_000)
        self.assertEqual(year_one["loss_carried_forward"], 10_000)
        self.assertEqual(year_one["total_tax"], 0)
        self.assertTrue(year_one["is_loss"])

        year_two = compute_tax_for_profile(self.conn, 2026, settings)
        self.assertEqual(year_two["turnover"], 600_000)
        self.assertEqual(year_two["allowable_expenses"], 340_000)
        self.assertEqual(year_two["profit_before_loss"], 260_000)
        self.assertEqual(year_two["loss_brought_forward"], 10_000)
        self.assertEqual(year_two["loss_used"], 10_000)
        self.assertEqual(year_two["loss_carried_forward"], 0)
        self.assertEqual(year_two["taxable_profit"], 250_000)
        self.assertEqual(year_two["income_tax"], 100_000)
        self.assertEqual(year_two["class4_nic"], 0)
        self.assertEqual(year_two["total_tax"], 100_000)
        self.assertEqual(year_two["profit_after_tax"], 160_000)

        settings["tax_profile"] = "custom"
        custom = compute_tax_for_profile(self.conn, 2026, settings)
        self.assertEqual(custom["taxable_profit"], 230_000)
        self.assertEqual(custom["allowance_applied"], 20_000)
        self.assertEqual(custom["total_tax"], 47_150)
        self.assertEqual(custom["profit_after_tax"], 212_850)
        self.assertEqual(custom["tax_name"], "Custom estimate")

        settings["tax_profile"] = "us"
        pnl = compute_tax_for_profile(self.conn, 2026, settings)
        self.assertFalse(pnl["tax_enabled"])
        self.assertEqual(pnl["total_tax"], 0)
        self.assertEqual(pnl["profit_after_tax"], 260_000)

    def test_tax_year_boundaries(self):
        from app import tax_profile_year_bounds, tax_profile_year_for_date, uk_tax_year_for_date

        self.assertEqual(uk_tax_year_for_date(__import__("datetime").date(2026, 4, 5)), 2025)
        self.assertEqual(uk_tax_year_for_date(__import__("datetime").date(2026, 4, 6)), 2026)
        self.assertEqual(
            tax_profile_year_bounds("uk", 2025),
            (__import__("datetime").date(2025, 4, 6), __import__("datetime").date(2026, 4, 5)),
        )
        self.assertEqual(tax_profile_year_for_date("australia", __import__("datetime").date(2026, 7, 1)), 2026)
        self.assertEqual(tax_profile_year_for_date("australia", __import__("datetime").date(2026, 6, 30)), 2025)
        self.assertEqual(tax_profile_year_for_date("new_zealand", __import__("datetime").date(2026, 4, 1)), 2026)
        self.assertEqual(tax_profile_year_for_date("new_zealand", __import__("datetime").date(2026, 3, 31)), 2025)

    def test_backup_manifest_roundtrip_and_path_traversal_rejection(self):
        self.insert_order("2026-06-15", "Backup order", "Shopify", 3_000)
        self.insert_expense("2026-06-16", "Backup expense", "material", 1_000)
        uploads = self.data_dir / "uploads"
        uploads.mkdir(exist_ok=True)
        (uploads / "receipt.txt").write_bytes(b"synthetic receipt")
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO attachments (
                entity_type, entity_id, filename, stored_name, mime, size, created_at
            ) VALUES ('order', 1, 'receipt.txt', 'receipt.txt', 'text/plain', 17, ?)""",
            (now,),
        )
        self.conn.commit()
        archive = backup.create_backup(
            self.data_dir / "ledger.db", uploads, self.data_dir / "backups"
        )
        with tarfile.open(archive, "r:gz") as tar:
            names = set(tar.getnames())
            self.assertIn("ledger.db", names)
            self.assertIn("manifest.json", names)
            self.assertIn("uploads/receipt.txt", names)
            manifest = json.loads(tar.extractfile("manifest.json").read().decode("utf-8"))
        self.assertEqual(manifest["app"], "numden")
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(manifest["counts"]["orders"], 1)
        self.assertEqual(manifest["counts"]["expenses"], 1)
        self.assertEqual(manifest["counts"]["attachments"], 1)

        restored_dir = self.data_dir / "restored"
        extract_import_archive(archive, restored_dir)
        self.assertTrue((restored_dir / "ledger.db").is_file())
        self.assertTrue((restored_dir / "uploads" / "receipt.txt").is_file())

        evil_dir = self.data_dir / "evil"
        evil_dir.mkdir()
        evil_archive = self.data_dir / "evil.tar.gz"
        with tarfile.open(evil_archive, "w:gz") as tar:
            payload = b"not allowed"
            info = tarfile.TarInfo("../outside.txt")
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        with self.assertRaises(ValueError):
            extract_import_archive(evil_archive, evil_dir)
        self.assertFalse((self.data_dir / "outside.txt").exists())


if __name__ == "__main__":
    unittest.main()
