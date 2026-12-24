"""Regression tests for defects fixed after the independent audit.

Each test verifies a specific calculation, import, export, or updater fix.
The expected values were derived independently from the implementation.
"""

from __future__ import annotations

import io
import re
import sqlite3
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import (
    create_app,
    estimate_uk_tax,
    resolve_export_period,
)
from csv_import import parse_import_data
from desktop_launcher import pick_port
from tax_export import _styles_xml
from updater import download_and_install_update


class AuditFixesTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.flask_app = create_app(data_dir=self.data_dir, start_scheduler=False)
        self.flask_app.config.update(TESTING=True)
        self.client = self.flask_app.test_client()
        self.conn = sqlite3.connect(self.data_dir / "ledger.db")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("UPDATE settings SET value='1' WHERE key='setup_complete'")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def csrf_token(self, path: str = "/") -> str:
        html = self.client.get(path).get_data(as_text=True)
        match = re.search(r'name="_csrf" value="([^"]+)"', html)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_new_order_and_financial_update_in_one_csv_batch(self):
        """A new order and its Shopify financial update must reconcile.

        Current defect: the staged order uses placeholder id 0, so the
        financial matcher targets a non-existent order and the update is
        silently skipped at confirmation.
        """
        token = self.csrf_token("/import/csv")
        order_csv = b"Name,Created at,Total\n#9001,2026-01-05,100.00\n"
        financial_csv = (
            b"order_number,order_id,currency,total_sales,gross_sales,discounts,"
            b"sales_reversals,shipping_charges,taxes,gross_customer_payments,refunded_payments\n"
            b"#9001,9001,GBP,80.00,100.00,0,0,0,0,80.00,0\n"
        )
        response = self.client.post(
            "/import/csv",
            data={
                "_csrf": token,
                "source": "auto",
                "csv": [
                    (io.BytesIO(order_csv), "orders.csv"),
                    (io.BytesIO(financial_csv), "financial.csv"),
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        staged = re.search(r'name="staged" value="([0-9a-f]{32})"', html).group(1)
        response = self.client.post(
            "/import/csv/confirm",
            data={"_csrf": token, "staged": staged, "source": "auto"},
        )
        self.assertEqual(response.status_code, 302)
        row = self.conn.execute(
            "SELECT name, total_cents FROM orders WHERE name = '#9001'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["total_cents"], 8_000)

    def test_pending_etsy_payout_is_not_treated_as_other_fees(self):
        """A pending deposit must not turn net sales into fees.

        Current defect: the global Etsy reconciliation counts pending
        payouts as evidence for inferred selling fees, even though their
        net amount is excluded from executed deposits.
        """
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES (?, 'Etsy', 'sale', 'S1', 'sale', 10_000, -200, 9_800,
                      'GBP', '', 'fp-sale', ?)""",
            ("2026-01-05", now),
        )
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES (?, 'Etsy', 'payout', 'P1', 'deposit', 0, 0, 9_800,
                      'GBP', 'pending', 'fp-payout', ?)""",
            ("2026-01-06", now),
        )
        self.conn.commit()
        from app import compute_summary

        summary = compute_summary(self.conn, None, None)
        self.assertEqual(summary["payment_processing_fees"], 200)
        self.assertEqual(summary["payment_other_fees"], 0)
        self.assertEqual(summary["payment_platform_balance"], 9_800)
        self.assertEqual(summary["payout_pending"], 9_800)

    def test_uk_base_rate_zero_applies_personal_allowance_taper(self):
        """UK base-rate 0 must reduce the personal allowance above £100k.

        Current defect always uses the full £12,570 allowance.
        """
        profit_cents = 11_000_000  # £110,000
        result = estimate_uk_tax(profit_cents, "0")
        # £110,000 income: allowance tapers to £7,570.
        self.assertEqual(result["income_tax"], 3_343_200)

    def test_updater_rejects_missing_checksum(self):
        """Automatic installation must refuse to proceed without a checksum."""
        payload = b"fake-flatpak-bundle"
        completed = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch("updater._download_file", side_effect=lambda url, dest: dest.write_bytes(payload)), \
             mock.patch("updater.subprocess.run", return_value=completed) as run, \
             mock.patch("updater.is_flatpak_environment", return_value=True):
            with self.assertRaises(ValueError):
                download_and_install_update(
                    self.data_dir,
                    "https://example.test/NumDen-0.3.0-x86_64.flatpak",
                    "NumDen-0.3.0-x86_64.flatpak",
                    sha256_url="",
                )
        run.assert_not_called()

    def test_custom_currency_quote_produces_valid_xlsx_xml(self):
        """A custom currency containing a quote must not break styles.xml."""
        xml = _styles_xml('"')
        ET.fromstring(xml)

    def test_invalid_custom_export_dates_are_rejected(self):
        """An impossible custom export date must not silently select a year."""
        with self.assertRaises(ValueError):
            resolve_export_period(
                {
                    "term": "custom",
                    "from": "2026-02-30",
                    "to": "2026-03-31",
                }
            )

    def test_payment_only_years_are_discovered_for_loss_carry_forward(self):
        """A year containing only payment fees must be considered a loss year."""
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES (?, 'Shopify', 'fee', 'F1', 'fee', 0, -100, -100,
                      'GBP', '', 'fp-fee', ?)""",
            ("2025-01-05", now),
        )
        self.conn.execute(
            """INSERT INTO orders (
                order_date, name, platform, total_cents, gross_total_cents,
                shipping_cents, fees_cents, status, refund_cents, notes,
                created_at, updated_at
            ) VALUES ('2026-06-05', 'Profit sale', 'Shopify', 10_000, 10_000,
                      0, 0, 'paid', 0, '', ?, ?)""",
            (now, now),
        )
        self.conn.commit()
        from app import compute_tax_for_profile

        settings = {"tax_profile": "uk", "tax_base_rate": "20"}
        result = compute_tax_for_profile(self.conn, 2026, settings)
        self.assertEqual(result["loss_brought_forward"], 100)
        self.assertEqual(result["loss_used"], 100)
        self.assertEqual(result["taxable_profit"], 9_900)
        self.assertEqual(result["income_tax"], 1_980)

    def test_numden_payment_csv_preserves_positive_fee_credit(self):
        """A positive fee must stay a credit instead of becoming a charge."""
        csv_data = (
            b"Date,Platform,Type,Reference,Description,Amount,Fee,Net,Currency,Status\n"
            b"2026-01-01,Etsy,Refund,R1,refund,-20.00,1.10,-18.90,GBP,paid\n"
        )
        parsed = parse_import_data(csv_data, "numden_payments")
        row = parsed["rows"][0]["data"]
        self.assertEqual(row["amount_cents"], -2_000)
        self.assertEqual(row["fee_cents"], 110)
        self.assertEqual(row["net_cents"], -1_890)

    def test_etsy_blank_order_value_falls_back_to_total_minus_tax(self):
        """A blank Order Value must not become a near-zero valid sale."""
        csv_data = (
            b"Sale Date,Order ID,Order Value,Shipping,Sales Tax,Order Total\n"
            b"2026-01-05,9001,,4.00,2.40,36.40\n"
        )
        parsed = parse_import_data(csv_data, "etsy")
        row = parsed["rows"][0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["data"]["total_cents"], 3_400)
        self.assertIn("Blank Order Value", row["message"])

    def test_etsy_shipping_discount_reduces_turnover(self):
        """Shipping Discount must reduce seller turnover when present."""
        csv_data = (
            b"Sale Date,Order ID,Order Value,Discount Amount,Shipping,Shipping Discount\n"
            b"2026-01-05,9002,30.00,2.00,5.00,1.00\n"
        )
        parsed = parse_import_data(csv_data, "etsy")
        row = parsed["rows"][0]["data"]
        self.assertEqual(row["total_cents"], 3_200)

    def test_platform_case_differences_accumulate_order_fees(self):
        """Order fees for Etsy/etsy must accumulate, not overwrite each other."""
        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO orders (
                order_date, name, platform, total_cents, gross_total_cents,
                shipping_cents, fees_cents, status, refund_cents, notes,
                created_at, updated_at
            ) VALUES ('2026-01-05', 'A', 'Etsy', 1_000, 1_000, 0, 100,
                      'paid', 0, '', ?, ?)""",
            (now, now),
        )
        self.conn.execute(
            """INSERT INTO orders (
                order_date, name, platform, total_cents, gross_total_cents,
                shipping_cents, fees_cents, status, refund_cents, notes,
                created_at, updated_at
            ) VALUES ('2026-01-05', 'B', 'etsy', 1_000, 1_000, 0, 50,
                      'paid', 0, '', ?, ?)""",
            (now, now),
        )
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES ('2026-01-06', 'etsy', 'fee', 'F1', 'fee', 0, -200, -200,
                      'GBP', '', 'fp-fee', ?)""",
            (now,),
        )
        self.conn.commit()
        from app import compute_summary

        summary = compute_summary(self.conn, None, None)
        self.assertEqual(summary["order_fees"], 150)
        self.assertEqual(summary["platform_extra_fees"], 50)

    def test_unrecognized_shopify_status_produces_warning(self):
        """Unknown Shopify statuses must not silently become paid."""
        csv_data = (
            b"Name,Created at,Total,Financial Status\n"
            b"#9002,2026-01-05,100.00,pending\n"
        )
        parsed = parse_import_data(csv_data, "shopify")
        row = parsed["rows"][0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["data"]["status"], "paid")
        self.assertIn("Unrecognized status", row["message"])

    def test_launcher_rejects_invalid_ports_and_uses_ephemeral_zero(self):
        """Launcher ports 0/out-of-range must resolve to usable ports."""
        zero_port = pick_port(0)
        self.assertIsInstance(zero_port, int)
        self.assertGreater(zero_port, 0)
        self.assertLessEqual(zero_port, 65535)
        negative_port = pick_port(-1)
        self.assertIsInstance(negative_port, int)
        self.assertGreater(negative_port, 0)
        high_port = pick_port(65536)
        self.assertIsInstance(high_port, int)
        self.assertGreater(high_port, 0)
        self.assertLessEqual(high_port, 65535)


if __name__ == "__main__":
    unittest.main()
