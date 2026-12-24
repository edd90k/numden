"""Regression tests for the remaining audit defects fixed in 0.2.6.

Expected values are hand-derived from the synthetic fixtures.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import compute_summary, create_app
from backup import create_backup, list_backups
from csv_import import mark_duplicates, parse_import_data
from updater import download_and_install_update


class RemainingAuditFixesTestCase(unittest.TestCase):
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

    def confirm_csv(self, content: bytes, filename: str, source: str = "auto") -> str:
        token = self.csrf_token("/import/csv")
        response = self.client.post(
            "/import/csv",
            data={
                "_csrf": token,
                "source": source,
                "csv": (io.BytesIO(content), filename),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        match = re.search(r'name="staged" value="([0-9a-f]{32})"', html)
        if not match:
            return html
        staged = match.group(1)
        response = self.client.post(
            "/import/csv/confirm",
            data={"_csrf": token, "staged": staged, "source": source},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_etsy_direct_checkout_and_statement_sale_are_deduplicated(self):
        direct = (
            b"Payment ID,Order ID,Order Date,Gross Amount,Fees,Net Amount,Currency\n"
            b"pay1,3001,2026-04-06,30.00,-1.40,28.60,GBP\n"
        )
        statement = (
            b"Date,Type,Title,Info,Currency,Amount,Fees & Taxes,Net\n"
            b"2026-04-06,Sale,Payment for Order #3001,3001,GBP,30.00,--,30.00\n"
        )
        parsed_direct = mark_duplicates(parse_import_data(direct, "auto"), [], [], [])
        self.assertEqual(parsed_direct["counts"]["ok"], 1)
        existing = [
            dict(parsed_direct["rows"][0]["data"], fingerprint=parsed_direct["rows"][0]["fingerprint"])
        ]
        parsed_statement = mark_duplicates(
            parse_import_data(statement, "auto"), [], [], existing
        )
        self.assertEqual(parsed_statement["counts"]["duplicate"], 1)
        self.assertEqual(parsed_statement["counts"]["ok"], 0)

        now = "2026-01-01T00:00:00+00:00"
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES ('2026-04-06', 'Etsy', 'sale', '3001', 'Etsy payment',
                      3000, -140, 2860, 'GBP', '', ?, ?)""",
            (existing[0]["fingerprint"], now),
        )
        self.conn.commit()
        summary = compute_summary(self.conn, None, None)
        self.assertEqual(summary["payment_turnover"], 3000)
        self.assertEqual(summary["payment_other_fees"], 0)

    def test_pending_payout_reimport_updates_instead_of_duplicating(self):
        pending = (
            b"Payout Date,Status,Charges,Refunds,Adjustments,Fees,Total,Currency,Bank Reference\n"
            b"2026-04-15,pending,50.00,0.00,0.00,-1.50,48.50,GBP,BANK-124\n"
        )
        self.confirm_csv(pending, "pending.csv", "shopify_payments")
        rows = self.conn.execute("SELECT * FROM payments").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "pending")

        deposited = pending.replace(b"pending", b"deposited")
        self.confirm_csv(deposited, "deposited.csv", "shopify_payments")
        rows = self.conn.execute("SELECT * FROM payments").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "deposited")
        self.assertEqual(rows[0]["net_cents"], 4850)
        self.assertNotEqual(rows[0]["fingerprint"], "")

    def test_manual_payout_matches_csv_deposit_without_reference(self):
        token = self.csrf_token("/payments/new")
        response = self.client.post(
            "/payments/new",
            data={
                "_csrf": token,
                "payment_date": "2026-04-08",
                "platform": "Shopify",
                "reference": "",
                "description": "Payout to bank",
                "net": "16.95",
                "fee": "0.00",
                "status": "paid",
                "currency": "GBP",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.conn.execute("SELECT * FROM payments").fetchall()), 1)

        payout_csv = (
            b"Payout Date,Status,Charges,Refunds,Adjustments,Fees,Total,Currency,Bank Reference\n"
            b"2026-04-08,deposited,30.00,-10.00,-2.00,-1.05,16.95,GBP,BANK-123\n"
        )
        self.confirm_csv(payout_csv, "payouts.csv", "shopify_payments")
        rows = self.conn.execute("SELECT * FROM payments").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reference"], "BANK-123")
        self.assertEqual(rows[0]["fee_cents"], -105)
        self.assertEqual(rows[0]["status"], "deposited")

    def test_mixed_currency_payment_import_is_rejected(self):
        now = "2026-01-01T00:00:00+00:00"
        existing = [
            {
                "platform": "Shopify",
                "payment_date": "2026-04-01",
                "kind": "sale",
                "reference": "1",
                "description": "charge",
                "amount_cents": 1000,
                "fee_cents": 0,
                "net_cents": 1000,
                "currency": "GBP",
                "status": "",
                "fingerprint": "existing",
            }
        ]
        csv_data = (
            b"Transaction Date,Type,Order,Payout Status,Payout ID,Amount,Fee,Net,Currency\n"
            b"2026-04-06 10:00:00 +0000,charge,#1064,paid,po_1,30.00,-0.85,29.15,USD\n"
        )
        parsed = mark_duplicates(parse_import_data(csv_data, "auto"), [], [], existing)
        row = parsed["rows"][0]
        self.assertEqual(row["status"], "error")
        self.assertIn("mixed currencies are not supported", row["message"])

        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES ('2026-04-01', 'Shopify', 'sale', '1', 'charge',
                      1000, 0, 1000, 'GBP', '', 'fp1', ?)""",
            (now,),
        )
        self.conn.execute(
            """INSERT INTO payments (
                payment_date, platform, kind, reference, description,
                amount_cents, fee_cents, net_cents, currency, status,
                fingerprint, created_at
            ) VALUES ('2026-04-02', 'Shopify', 'sale', '2', 'charge',
                      1000, 0, 1000, 'USD', '', 'fp2', ?)""",
            (now,),
        )
        self.conn.commit()
        summary = compute_summary(self.conn, None, None)
        self.assertTrue(summary["payment_mixed_currencies"])
        self.assertEqual(summary["payment_currencies"], ["GBP", "USD"])
        dashboard = self.client.get("/?period=all").get_data(as_text=True)
        self.assertIn("Mixed currencies", dashboard)

    def test_etsy_sales_adjusted_columns_are_used(self):
        csv_data = (
            b"Order ID,Order Date,Gross Amount,Fees,Net Amount,Adjusted Gross,"
            b"Adjusted Fees,Adjusted Net,Refund Amount,Currency\n"
            b"3001,2026-04-06,30.00,-1.40,28.60,15.00,-0.70,14.30,15.00,GBP\n"
        )
        parsed = parse_import_data(csv_data, "etsy_payments")
        row = parsed["rows"][0]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["data"]["amount_cents"], 1500)
        self.assertEqual(row["data"]["fee_cents"], -70)
        self.assertEqual(row["data"]["net_cents"], 1430)
        self.assertIn("adjusted", row["message"].lower())

    def test_backup_manifest_mismatch_is_rejected(self):
        uploads = self.data_dir / "uploads"
        uploads.mkdir(exist_ok=True)
        (uploads / "receipt.txt").write_bytes(b"synthetic receipt")
        archive = create_backup(
            self.data_dir / "ledger.db", uploads, self.data_dir / "backups"
        )
        tampered = self.data_dir / "tampered.tar.gz"
        with tarfile.open(archive, "r:gz") as source, tarfile.open(tampered, "w:gz") as target:
            for member in source.getmembers():
                if not member.isfile():
                    continue
                data = source.extractfile(member).read()
                if member.name == "manifest.json":
                    manifest = json.loads(data.decode("utf-8"))
                    manifest["counts"]["attachments"] = 99
                    data = json.dumps(manifest).encode("utf-8")
                info = tarfile.TarInfo(member.name)
                info.size = len(data)
                target.addfile(info, io.BytesIO(data))
        target_dir = self.data_dir / "extract-bad"
        with self.assertRaises(ValueError) as ctx:
            from app import extract_import_archive

            extract_import_archive(tampered, target_dir)
        self.assertIn("manifest", str(ctx.exception).lower())

    def test_failed_restore_rolls_back_live_database_and_uploads(self):
        token = self.csrf_token("/orders/new?period=all")
        response = self.client.post(
            "/orders/new?period=all",
            data={
                "_csrf": token,
                "order_date": "2026-04-06",
                "name": "Original order",
                "platform": "Shopify",
                "total": "25.00",
                "shipping": "0.00",
                "fees": "0.00",
                "status": "paid",
                "notes": "",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        uploads = self.data_dir / "uploads"
        (uploads / "keep.txt").write_bytes(b"original upload")
        archive = create_backup(
            self.data_dir / "ledger.db", uploads, self.data_dir / "backups"
        )
        # Add a newer order so the restore visibly changes the database if it succeeds.
        token = self.csrf_token("/orders/new?period=all")
        self.client.post(
            "/orders/new?period=all",
            data={
                "_csrf": token,
                "order_date": "2026-04-07",
                "name": "Newer order",
                "platform": "Shopify",
                "total": "30.00",
                "shipping": "0.00",
                "fees": "0.00",
                "status": "paid",
                "notes": "",
            },
            content_type="multipart/form-data",
        )
        real_replace = os.replace

        def flaky_replace(src, dst):
            src_path = Path(src)
            if src_path.name == "uploads" and src_path.parent.name.startswith(".import-"):
                raise OSError("simulated restore failure")
            return real_replace(src, dst)

        with mock.patch("app.os.replace", side_effect=flaky_replace):
            response = self.client.post(
                "/restore-backup",
                data={
                    "_csrf": token,
                    "backup": (io.BytesIO(archive.read_bytes()), "backup.tar.gz"),
                },
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("could not be restored", response.get_data(as_text=True))
        conn = sqlite3.connect(self.data_dir / "ledger.db")
        try:
            names = [row[0] for row in conn.execute("SELECT name FROM orders ORDER BY id")]
        finally:
            conn.close()
        self.assertEqual(names, ["Original order", "Newer order"])
        self.assertEqual((uploads / "keep.txt").read_bytes(), b"original upload")

    def test_tax_year_dashboard_period_uses_selected_market_profile(self):
        from datetime import date

        from app import resolve_period

        australia = resolve_period(
            {"period": "tax_year"}, today=date(2026, 3, 15), profile_key="australia"
        )
        self.assertEqual(
            (australia["start"], australia["end"]),
            (date(2025, 7, 1), date(2026, 6, 30)),
        )
        self.assertIn("2025/26", australia["label"])
        us = resolve_period(
            {"period": "tax_year"}, today=date(2026, 3, 15), profile_key="us"
        )
        self.assertEqual(
            (us["start"], us["end"]),
            (date(2026, 1, 1), date(2026, 12, 31)),
        )
        self.conn.execute(
            "UPDATE settings SET value = 'us' WHERE key = 'tax_profile'"
        )
        self.conn.commit()
        html = self.client.get("/?period=tax_year").get_data(as_text=True)
        self.assertIn("Tax year", html)
        self.assertIn("01 Jan 2026", html)
        self.assertIn("31 Dec 2026", html)

    def test_updater_rejects_architecture_and_size_mismatch(self):
        payload = b"fake-flatpak-bundle"
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                download_and_install_update(
                    tmp,
                    "https://example.test/NumDen-0.3.0-aarch64.flatpak",
                    "NumDen-0.3.0-aarch64.flatpak",
                    "https://example.test/NumDen-0.3.0-aarch64.flatpak.sha256",
                )
            def fake_download(url, destination, timeout=60.0):
                destination.write_bytes(payload)

            with mock.patch("updater._download_file", side_effect=fake_download), \
                 mock.patch("updater.fetch_sha256", return_value="0" * 64), \
                 mock.patch("updater.subprocess.run") as run:
                with self.assertRaises(ValueError) as ctx:
                    download_and_install_update(
                        tmp,
                        "https://example.test/NumDen-0.3.0-x86_64.flatpak",
                        "NumDen-0.3.0-x86_64.flatpak",
                        "https://example.test/NumDen-0.3.0-x86_64.flatpak.sha256",
                        expected_size=len(payload) + 1,
                    )
            self.assertIn("size", str(ctx.exception).lower())
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
