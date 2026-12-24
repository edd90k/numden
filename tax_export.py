"""Tax pack export for NumDen.

Builds a plain, self-contained pack from prepared ledger data:
  - a readable PDF summary with orders, expenses and attachments index
  - an Excel workbook (Summary / Orders / Expenses / Invoices)
  - copies of the invoice and receipt attachments for the period
  - one zip containing all of the above

Uses only the Python standard library so it works identically inside the
Flatpak runtime and in tests.
"""

from __future__ import annotations

import re
import shutil
import threading
import zipfile
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

_EXPORT_LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

PAGE_W = 841.89
PAGE_H = 595.28
MARGIN = 36.0
BOTTOM_LIMIT = 38.0
CONTENT_W = PAGE_W - 2 * MARGIN

DARK = (0.12, 0.16, 0.2)
MUTED = (0.42, 0.45, 0.5)
ORANGE = (1.0, 0.302, 0.11)
AMBER = (0.6, 0.42, 0.09)
WHITE = (1.0, 1.0, 1.0)
LIGHT_BG = (0.965, 0.965, 0.975)
ZEBRA = (0.975, 0.978, 0.984)
LINE = (0.85, 0.87, 0.9)
SOFT_ORANGE = (1.0, 0.945, 0.92)

# Helvetica widths (per 1000 units) for ASCII 32..126, enough for clean
# right-aligned amounts and column truncation.
_ASCII_WIDTHS = [
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333,
    278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278,
    584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278,
    500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944,
    667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556,
    278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500,
    278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
]


def _pdf_escape(text: str) -> str:
    text = str(text)
    for src, dst in (
        ("₹", "Rs "),
        ("\u2018", "'"),
        ("\u2019", "'"),
        ("\u201c", '"'),
        ("\u201d", '"'),
        ("\u2013", "-"),
        ("\u2014", "-"),
        ("\u00a0", " "),
    ):
        text = text.replace(src, dst)
    try:
        data = text.encode("cp1252")
    except UnicodeEncodeError:
        data = text.encode("cp1252", "replace")
    # cp1252 bytes decoded as latin-1 preserve the WinAnsi byte values in the PDF.
    return data.decode("latin-1").replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _text_width(text: str, size: float, bold: bool = False) -> float:
    units = 0.0
    for ch in str(text):
        code = ord(ch)
        units += _ASCII_WIDTHS[code - 32] if 32 <= code <= 126 else 556
    width = units / 1000.0 * size
    return width * (1.04 if bold else 1.0)


class PDFDoc:
    def __init__(self, footer_left: str) -> None:
        self.footer_left = footer_left
        self.pages: list[list[str]] = []
        self.ops: list[str] = []
        self.y = PAGE_H - 46.0
        self.new_page()

    def new_page(self) -> None:
        self.ops = []
        self.pages.append(self.ops)
        self.y = PAGE_H - 46.0

    def _color(self, color, stroke=False) -> str:
        op = "RG" if stroke else "rg"
        return f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} {op}"

    def text(self, x, y, text, size=9.0, bold=False, color=DARK, align="left") -> None:
        value = str(text)
        width = _text_width(value, size, bold)
        if align == "right":
            x -= width
        elif align == "center":
            x -= width / 2
        font = "F2" if bold else "F1"
        self.ops.append(
            f"BT /{font} {size:.2f} Tf {self._color(color)} "
            f"1 0 0 1 {x:.2f} {y:.2f} Tm ({_pdf_escape(value)}) Tj ET"
        )

    def width(self, text, size=9.0, bold=False) -> float:
        return _text_width(str(text), size, bold)

    def fit(self, text, max_width, size, bold=False) -> str:
        value = str(text)
        if _text_width(value, size, bold) <= max_width:
            return value
        while len(value) > 1 and _text_width(value + "…", size, bold) > max_width:
            value = value[:-1]
        return value.rstrip() + "…"

    def rect(self, x, y, w, h, fill=None, stroke=None, line=0.5) -> None:
        ops = []
        if fill is not None:
            ops.append(self._color(fill))
        if stroke is not None:
            ops.append(self._color(stroke, True))
            ops.append(f"{line:.2f} w")
        ops.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re")
        if fill is not None and stroke is not None:
            ops.append("B")
        elif fill is not None:
            ops.append("f")
        elif stroke is not None:
            ops.append("S")
        self.ops.append(" ".join(ops))

    def line(self, x1, y1, x2, y2, color=LINE, width=0.5) -> None:
        self.ops.append(
            f"{self._color(color, True)} {width:.2f} w "
            f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S"
        )

    def ensure(self, needed: float) -> bool:
        if self.y - needed < BOTTOM_LIMIT:
            self.new_page()
            return True
        return False

    def finish(self) -> bytes:
        total = len(self.pages)
        for index, ops in enumerate(self.pages, 1):
            ops.append(f"{self._color(LINE, True)} 0.5 w {MARGIN:.2f} 34.00 m {PAGE_W - MARGIN:.2f} 34.00 l S")
            # Footer is appended as raw PDF operators; escape via helper.
            left = _pdf_escape(self.footer_left)
            ops.append(
                f"BT /F1 7.5 Tf {self._color(MUTED)} 1 0 0 1 {MARGIN:.2f} 22.00 Tm ({left}) Tj ET"
            )
            ops.append(
                f"BT /F1 7.5 Tf {self._color(MUTED)} 1 0 0 1 {PAGE_W - MARGIN:.2f} 22.00 Tm (Page {index} of {total}) Tj ET"
            )

        page_ids = [5 + i * 2 for i in range(total)]
        objects: list[bytes] = []
        font_regular = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        font_bold = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{pid} 0 R" for pid in page_ids)
        objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {total} >>".encode())
        objects.append(font_regular)
        objects.append(font_bold)

        for i, ops in enumerate(self.pages):
            content = "\n".join(ops).encode("latin-1", "replace")
            page_id = 5 + i * 2
            content_id = page_id + 1
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W:.2f} {PAGE_H:.2f}] "
                    f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_id} 0 R >>"
                ).encode()
            )
            objects.append(
                f"<< /Length {len(content)} >>\nstream\n".encode()
                + content
                + b"\nendstream"
            )

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0] * (len(objects) + 1)
        for number, obj in enumerate(objects, 1):
            offsets[number] = len(out)
            out += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
        xref_at = len(out)
        out += f"xref\n0 {len(objects) + 1}\n".encode()
        out += b"0000000000 65535 f \n"
        for number in range(1, len(objects) + 1):
            out += f"{offsets[number]:010d} 00000 n \n".encode()
        out += (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_at}\n%%EOF\n"
        ).encode()
        return bytes(out)


def _wrap_text(doc, value, max_width, font_size, bold=False) -> list[str]:
    text = str(value or "")
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if doc.width(candidate, font_size, bold) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            while len(word) > 1 and doc.width(word, font_size, bold) > max_width:
                cut = len(word)
                while cut > 1 and doc.width(word[:cut], font_size, bold) > max_width:
                    cut -= 1
                lines.append(word[:cut])
                word = word[cut:]
            current = word
        lines.append(current)
    return lines or [""]


def _draw_table(doc, headers, rows, widths, aligns, font_size=8.4, row_h=14.5) -> None:
    line_height = 11.5

    def draw_header():
        y0 = doc.y
        doc.rect(MARGIN, y0 - 19.0, sum(widths), 19.0, fill=DARK)
        x = MARGIN
        for head, width, align in zip(headers, widths, aligns):
            tx = x + 5 if align == "left" else x + width - 5
            fitted = doc.fit(head, width - 10, 7.8, bold=True)
            doc.text(tx, y0 - 12.9, fitted, 7.8, bold=True, color=WHITE, align=align)
            x += width
        doc.y = y0 - 19.0

    prepared = []
    for row in rows:
        cells = [
            _wrap_text(doc, value, width - 10, font_size)
            for value, width in zip(row, widths)
        ]
        height = max(row_h, max(len(c) for c in cells) * line_height + 3.0)
        prepared.append((cells, height))

    doc.ensure(19.0 + prepared[0][1] if prepared else 19.0 + row_h)
    draw_header()
    for index, (cells, height) in enumerate(prepared):
        if doc.y - height < BOTTOM_LIMIT:
            doc.new_page()
            draw_header()
        y0 = doc.y
        if index % 2 == 1:
            doc.rect(MARGIN, y0 - height, sum(widths), height, fill=ZEBRA)
        doc.line(MARGIN, y0 - height, MARGIN + sum(widths), y0 - height, LINE, 0.4)
        x = MARGIN
        for pieces, width, align in zip(cells, widths, aligns):
            tx = x + 5 if align == "left" else x + width - 5
            for line_no, piece in enumerate(pieces):
                doc.text(
                    tx,
                    y0 - 10.2 - line_no * line_height,
                    piece,
                    font_size,
                    color=DARK,
                    align=align,
                )
            x += width
        doc.y = y0 - height


def _section_title(doc, title, note=None) -> None:
    doc.ensure(34)
    doc.y -= 8
    doc.text(MARGIN, doc.y, title, 12.5, bold=True, color=DARK)
    doc.rect(MARGIN, doc.y - 4.5, 40, 2.0, fill=ORANGE)
    if note:
        doc.text(PAGE_W - MARGIN, doc.y, note, 8.0, color=MUTED, align="right")
    doc.y -= 16


def _kv_table(doc, rows) -> None:
    """rows: list of (label, value, emphasised)"""
    label_w = CONTENT_W - 130
    value_w = 130
    row_h = 17.0
    for index, (label, value, emphasised) in enumerate(rows):
        if doc.y - row_h < BOTTOM_LIMIT:
            doc.new_page()
        y0 = doc.y
        if emphasised:
            doc.rect(MARGIN, y0 - row_h, CONTENT_W, row_h, fill=SOFT_ORANGE)
        elif index % 2 == 1:
            doc.rect(MARGIN, y0 - row_h, CONTENT_W, row_h, fill=ZEBRA)
        doc.line(MARGIN, y0 - row_h, PAGE_W - MARGIN, y0 - row_h, LINE, 0.4)
        doc.text(MARGIN + 5, y0 - row_h + 5.1, label, 8.8, bold=emphasised, color=DARK)
        doc.text(PAGE_W - MARGIN - 5, y0 - row_h + 5.1, value, 8.8, bold=emphasised,
                 color=ORANGE if emphasised else DARK, align="right")
        doc.y = y0 - row_h


def write_tax_pdf(data: dict, path: Path) -> None:
    business = data["business_name"]
    label = data["period_label"]
    date_from = data.get("date_from")
    date_to = data.get("date_to")
    summary = data["summary"]
    tax = data["tax"]
    currency = data["currency"]
    money = data["format_money"]

    title = f"Tax pack — {label}"
    doc = PDFDoc(f"NumDen · Sole traders book · {business} · {label}")
    footer_title = title

    # Header band
    doc.rect(0, PAGE_H - 9, PAGE_W, 9, fill=ORANGE)
    doc.text(MARGIN, PAGE_H - 29, "NumDen", 12, bold=True, color=ORANGE)
    doc.text(PAGE_W - MARGIN, PAGE_H - 29, "Sole traders book", 8.8, color=MUTED, align="right")
    doc.y = PAGE_H - 50
    doc.text(MARGIN, doc.y, footer_title, 23, bold=True, color=DARK)
    doc.y -= 15
    if date_from and date_to:
        range_text = f"{date_from:%d %b %Y} – {date_to:%d %b %Y}"
    else:
        range_text = "All dates in the ledger"
    doc.text(
        MARGIN,
        doc.y,
        f"{business}  ·  {range_text}  ·  Generated {data['generated_at']:%d %b %Y %H:%M}",
        8.8,
        color=MUTED,
    )
    doc.y -= 15

    # KPI tiles
    tile_gap = 10.0
    tile_w = (CONTENT_W - 2 * tile_gap) / 3
    tile_h = 58.0
    tile_y = doc.y - tile_h
    kpis = [
        ("TURNOVER", money(summary["turnover"]), f"{summary['order_count']} orders", ORANGE),
        ("TOTAL EXPENSES", money(summary["total_expenses"]), f"incl. {money(summary['order_costs'])} order costs", MUTED),
        ("PROFIT / LOSS", money(summary["left_over"]),
         "profit before tax" if summary["left_over"] >= 0 else "trading loss for the period",
         ORANGE if summary["left_over"] >= 0 else (0.72, 0.2, 0.2)),
    ]
    for i, (kicker, value, sub, accent) in enumerate(kpis):
        x = MARGIN + i * (tile_w + tile_gap)
        doc.rect(x, tile_y, tile_w, tile_h, fill=LIGHT_BG)
        doc.rect(x, tile_y + tile_h - 2.2, tile_w, 2.2, fill=accent)
        doc.text(x + 12, tile_y + tile_h - 15, kicker, 7.6, bold=True, color=MUTED)
        doc.text(x + 12, tile_y + 22, doc.fit(value, tile_w - 24, 22, bold=True), 22, bold=True, color=accent)
        doc.text(x + 12, tile_y + 8, doc.fit(sub, tile_w - 24, 8.0), 8.0, color=MUTED)
    doc.y = tile_y - 13

    tax_enabled = tax.get("tax_enabled", True)
    tax_kind = tax.get("tax_kind", "uk")
    section_title = tax.get("tax_name", "Tax estimate") if tax_enabled else "Profit & loss"
    section_sub = (
        f"Rate: {tax['rate_label']}"
        if tax_enabled
        else "No tax calculation selected"
    )
    _section_title(doc, section_title, section_sub)
    if tax_enabled:
        tax_rows = [
            ("Turnover", money(tax["turnover"]), False),
            ("Allowable expenses", money(tax["allowable_expenses"]), False),
            ("Profit / loss before losses", money(tax["profit_before_loss"]), False),
        ]
        if tax.get("loss_brought_forward"):
            tax_rows.append(("Losses brought forward", money(tax["loss_brought_forward"]), False))
        if tax.get("loss_used"):
            tax_rows.append(("Losses used this year", "-" + money(tax["loss_used"]), False))
        if tax_kind == "custom" and tax.get("allowance_applied"):
            tax_rows.append(("Tax-free allowance", "-" + money(tax["allowance_applied"]), False))
        tax_rows.append(("Taxable profit", money(tax["taxable_profit"]), True))
        if tax_kind == "uk":
            tax_rows.extend([
                ("Income tax", money(tax["income_tax"]), False),
                ("Class 4 NIC", money(tax["class4_nic"]), False),
            ])
        else:
            tax_rows.append(("Estimated tax", money(tax["income_tax"]), False))
        tax_rows.extend([
            ("Total estimated tax to set aside", money(tax["total_tax"]), True),
            ("Profit after estimated tax", money(tax["profit_after_tax"]), False),
        ])
        if tax.get("loss_carried_forward"):
            tax_rows.append(("Loss carried forward", money(tax["loss_carried_forward"]), False))
    else:
        tax_rows = [
            ("Turnover", money(tax["turnover"]), False),
            ("Allowable expenses", money(tax["allowable_expenses"]), False),
            ("Profit / loss", money(tax["profit_before_loss"]), True),
        ]
    _kv_table(doc, tax_rows)
    doc.y -= 9
    doc.text(MARGIN, doc.y, doc.fit(data["tax_basis_note"], CONTENT_W, 7.3), 7.3, color=MUTED)
    doc.y -= 12

    _section_title(doc, "Expenses by category")
    category_rows = [
        ("Materials", summary["materials"]),
        ("Equipment", summary["equipment"]),
        ("Packaging", summary["packaging"]),
        ("Platform + Shipping", summary["platform_total"]),
        ("Marketing", summary["marketing"]),
        ("Other", summary["other"]),
    ]
    _draw_table(
        doc,
        ["Category", "Amount"],
        [[name, money(amount)] for name, amount in category_rows] + [["Total logged expenses", money(summary["logged_expenses"])]],
        [CONTENT_W - 150, 150],
        ["left", "right"],
        font_size=8.8,
        row_h=15.5,
    )
    doc.y -= 9
    doc.ensure(12)
    doc.text(
        MARGIN,
        doc.y,
        doc.fit(
            "Order postage and platform fees are already included in total expenses above; the category table shows logged expenses only."
            + (
                f" Other platform/payout fees included: {money(summary.get('platform_extra_fees', 0))}."
                if summary.get("platform_extra_fees")
                else ""
            ),
            CONTENT_W,
            7.8,
        ),
        7.8,
        color=MUTED,
    )

    # Orders
    doc.new_page()
    _section_title(doc, "Orders", f"{summary['order_count']} orders · {money(summary['turnover'])} turnover")
    order_rows = []
    for order in data["orders"]:
        order_rows.append(
            [
                order["date"],
                order["name"],
                order.get("status_label", "Paid"),
                order["platform"],
                money(order["total_cents"]),
                money(order.get("refund_cents", 0)) if order.get("refund_cents") else "—",
                money(order["shipping_cents"]),
                money(order["fees_cents"]),
                money(order["left_cents"]),
                "\n".join(a["filename"] for a in order["attachments"]) or "—",
            ]
        )
    if not order_rows:
        order_rows = [["—", "No orders in this period", "", "", "", "", "", "", "", ""]]
    _draw_table(
        doc,
        ["Date", "Order / customer", "Status", "Platform", "Total", "Refund", "Shipping", "Fees", "Left over", "PDF / attachment"],
        order_rows,
        [54, 142, 62, 56, 58, 54, 54, 50, 64, CONTENT_W - (54 + 142 + 62 + 56 + 58 + 54 + 54 + 50 + 64)],
        ["left", "left", "left", "left", "right", "right", "right", "right", "right", "left"],
        font_size=8.4,
        row_h=14.5,
    )

    # Expenses
    doc.new_page()
    _section_title(doc, "Expenses", f"{len(data['expenses'])} entries · {money(summary['logged_expenses'])} logged")
    expense_rows = []
    for expense in data["expenses"]:
        attachment_text = "\n".join(a["filename"] for a in expense["attachments"])
        if not attachment_text and expense.get("receipt_missing"):
            attachment_text = "Receipt missing"
        expense_rows.append(
            [
                expense["date"],
                expense["name"],
                expense["category_label"],
                expense["vendor"] or "—",
                money(expense["amount_cents"]),
                attachment_text or "—",
            ]
        )
    if not expense_rows:
        expense_rows = [["—", "No expenses in this period", "", "", "", ""]]
    _draw_table(
        doc,
        ["Date", "Name", "Category", "Where from", "Cost", "Invoice / receipt"],
        expense_rows,
        [60, 165, 125, 95, 78, CONTENT_W - (60 + 165 + 125 + 95 + 78)],
        ["left", "left", "left", "left", "right", "left"],
        font_size=8.4,
        row_h=14.5,
    )

    # Payments and payouts
    if data.get("payments"):
        doc.new_page()
        _section_title(
            doc,
            "Payments & payouts",
            f"{summary.get('payment_count', 0)} rows · {money(summary.get('payout_total', 0))} paid to bank",
        )
        _kv_table(
            doc,
            [
                ("Order payment turnover", money(summary.get("payment_turnover", 0)), False),
                ("Platform fees", money(summary.get("payment_fees", 0)), False),
                ("Order payment balance after fees", money(summary.get("payment_net_after_fees", 0)), False),
                ("Held in platform account", money(summary.get("payment_platform_balance", 0)), False),
                ("Payout to bank (received)", money(summary.get("payout_total", 0)), True),
                ("Pending payouts", money(summary.get("payout_pending", 0)), False),
            ],
        )
        doc.y -= 10
        payment_rows = []
        for payment in data["payments"]:
            payment_rows.append(
                [
                    payment["date"],
                    payment["platform"],
                    payment.get("kind_label") or "Other",
                    payment.get("reference") or "—",
                    payment.get("description") or "—",
                    money(payment["amount_cents"]),
                    money(payment["fee_cents"]) if payment.get("fee_cents") else "—",
                    money(payment["net_cents"]),
                    payment.get("status") or "—",
                ]
            )
        _draw_table(
            doc,
            ["Date", "Platform", "Type", "Reference", "Description", "Amount", "Fee", "Net", "Status"],
            payment_rows,
            [54, 50, 74, 82, CONTENT_W - (54 + 50 + 74 + 82 + 68 + 58 + 68 + 70), 68, 58, 68, 70],
            ["left", "left", "left", "left", "left", "right", "right", "right", "left"],
            font_size=8.4,
            row_h=14.5,
        )

    # Attachments index
    if data["invoices"]:
        doc.new_page()
        copied_count = int(data.get("copied_invoice_count") or len(data["invoices"]))
        missing_count = int(data.get("missing_invoice_count") or 0)
        note = f"{copied_count} attached files copied into the pack"
        if missing_count:
            note += f" · {missing_count} missing from uploads"
        _section_title(doc, "Invoices and receipts", note)
        invoice_rows = []
        for idx, inv in enumerate(data["invoices"], 1):
            invoice_rows.append(
                [
                    f"{idx:02d}",
                    inv["entity_label"],
                    inv["date"],
                    inv["name"],
                    inv["filename"],
                    inv["export_name"],
                ]
            )
        _draw_table(
            doc,
            ["#", "Type", "Date", "Record", "Original file", "Copy in pack"],
            invoice_rows,
            [30, 48, 58, 110, 182, CONTENT_W - (30 + 48 + 58 + 110 + 182)],
            ["right", "left", "left", "left", "left", "left"],
            font_size=8.2,
            row_h=14.5,
        )

    doc.y -= 14
    doc.ensure(46)
    doc.text(MARGIN, doc.y, "Notes", 10.5, bold=True, color=DARK)
    doc.y -= 14
    for line in data["notes"]:
        doc.ensure(14)
        wrapped = []
        current = ""
        for word in line.split():
            candidate = (current + " " + word).strip()
            if doc.width(candidate, 8.2) > CONTENT_W:
                if current:
                    wrapped.append(current)
                current = word
            else:
                current = candidate
        if current:
            wrapped.append(current)
        for piece in wrapped:
            doc.ensure(13)
            doc.text(MARGIN, doc.y, piece, 8.2, color=MUTED)
            doc.y -= 11.5
        doc.y -= 2.5

    path.write_bytes(doc.finish())


# ---------------------------------------------------------------------------
# XLSX (minimal OpenXML workbook, no third-party dependency)
# ---------------------------------------------------------------------------

STYLE_DEFAULT = 0
STYLE_TITLE = 1
STYLE_SUBTITLE = 2
STYLE_HEADER = 3
STYLE_HEADER_RIGHT = 4
STYLE_CURRENCY = 5
STYLE_CURRENCY_BOLD = 6
STYLE_LABEL_BOLD = 7
STYLE_SECTION = 8
STYLE_TEXT_BORDER = 9
STYLE_TEXT_RIGHT_BORDER = 10
STYLE_CURRENCY_TOTAL = 11


def _cell(value, style=STYLE_DEFAULT):
    return {"v": value, "s": style}


def _col_letter(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _xml_text(value) -> str:
    text = str(value)
    # Strip characters XML 1.0 cannot represent.
    text = "".join(ch for ch in text if ch in "\t\n\r" or ord(ch) >= 32)
    return xml_escape(text)


def _styles_xml(currency: str) -> str:
    symbol = currency.replace('"', '""') if currency else ""
    if symbol:
        escaped_symbol = xml_escape(symbol, {'"': "&quot;"})
        format_code = f'&quot;{escaped_symbol}&quot;#,##0.00;[Red]-&quot;{escaped_symbol}&quot;#,##0.00'
    else:
        format_code = "#,##0.00;[Red]-#,##0.00"
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="1"><numFmt numFmtId="164" formatCode="{format_code}"/></numFmts>
  <fonts count="5">
    <font><sz val="11"/><color rgb="FF1F2933"/><name val="Calibri"/></font>
    <font><b/><sz val="11"/><color rgb="FF1F2933"/><name val="Calibri"/></font>
    <font><b/><sz val="16"/><color rgb="FF1F2933"/><name val="Calibri"/></font>
    <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>
    <font><sz val="10"/><color rgb="FF6B7280"/><name val="Calibri"/></font>
  </fonts>
  <fills count="5">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF1F2933"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFFFF1EB"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF5F6F8"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left/><right/><top/><bottom style="thin"><color rgb="FFD9DDE3"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="12">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
    <xf numFmtId="0" fontId="4" fillId="0" borderId="0" xfId="0" applyFont="1"/>
    <xf numFmtId="0" fontId="3" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="3" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1"/>
    <xf numFmtId="164" fontId="1" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1"/>
    <xf numFmtId="0" fontId="1" fillId="3" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1"/>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment horizontal="right"/></xf>
    <xf numFmtId="164" fontId="1" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1"/>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''


def _sheet_xml(sheet: dict) -> str:
    rows = sheet["rows"]
    widths = sheet.get("col_widths", [])
    freeze = bool(sheet.get("freeze"))
    last_col = max((len(row) for row in rows), default=1)
    last_row = max(len(rows), 1)
    cols = ""
    if widths:
        col_parts = []
        for idx, width in enumerate(widths, 1):
            col_parts.append(
                f'<col min="{idx}" max="{idx}" width="{float(width):.1f}" customWidth="1"/>'
            )
        cols = "<cols>" + "".join(col_parts) + "</cols>"
    if freeze:
        views = '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
    else:
        views = '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'

    row_xml = []
    for r_idx, row in enumerate(rows, 1):
        cells = []
        for c_idx, cell in enumerate(row, 1):
            if cell is None:
                continue
            if not isinstance(cell, dict):
                cell = {"v": cell, "s": STYLE_DEFAULT}
            value = cell["v"]
            style = cell.get("s", STYLE_DEFAULT)
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if value is None:
                continue
            if isinstance(value, bool):
                cells.append(f'<c r="{ref}" s="{style}" t="b"><v>{1 if value else 0}</v></c>')
            elif isinstance(value, (int, float)):
                cells.append(f'<c r="{ref}" s="{style}"><v>{value:.2f}</v></c>')
            else:
                cells.append(
                    f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{_xml_text(value)}</t></is></c>'
                )
        row_xml.append(f'<row r="{r_idx}">' + "".join(cells) + "</row>")

    auto_filter = ""
    if sheet.get("auto_filter") and rows:
        auto_filter = f'<autoFilter ref="A1:{_col_letter(last_col)}{last_row}"/>'

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + views
        + cols
        + "<sheetData>"
        + "".join(row_xml)
        + "</sheetData>"
        + auto_filter
        + "</worksheet>"
    )


def write_xlsx(sheets: list[dict], path: Path, currency: str) -> None:
    sheet_xmls = [_sheet_xml(sheet) for sheet in sheets]
    content_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        f'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        + content_overrides
        + "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    sheets_xml = "".join(
        f'<sheet name="{_xml_text(sheet["name"])}" sheetId="{i}" r:id="rId{i}"/>'
        for i, sheet in enumerate(sheets, 1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheets_xml}</sheets></workbook>"
    )
    rels_parts = [
        f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheets) + 1)
    ]
    rels_parts.append(
        f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels_parts)
        + "</Relationships>"
    )

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", root_rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        archive.writestr("xl/styles.xml", _styles_xml(currency))
        for i, xml in enumerate(sheet_xmls, 1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", xml)


# ---------------------------------------------------------------------------
# Pack assembly
# ---------------------------------------------------------------------------


def _safe_component(value: str, fallback="item") -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", (value or "").strip()).strip("-._")
    return text[:80] or fallback


def _build_sheets(data: dict) -> list[dict]:
    money_cents = data["format_money"]

    def pounds(cents: int) -> float:
        return round(cents / 100.0, 2)

    summary = data["summary"]
    tax = data["tax"]
    generated = data["generated_at"].strftime("%d %b %Y %H:%M")
    date_range = ""
    if data.get("date_from") and data.get("date_to"):
        date_range = f"{data['date_from']:%d %b %Y} – {data['date_to']:%d %b %Y}"
    else:
        date_range = "All dates in the ledger"

    summary_rows = [
        [_cell("NumDen — Tax Pack", STYLE_TITLE)],
        [_cell(f"Business: {data['business_name']}", STYLE_DEFAULT)],
        [_cell(f"Period: {data['period_label']} ({date_range})", STYLE_DEFAULT)],
        [_cell(f"Generated: {generated}", STYLE_DEFAULT)],
        [_cell(f"Tax basis: {data['tax_basis_note']}", STYLE_SUBTITLE)],
        [],
        [_cell("SUMMARY", STYLE_SECTION)],
        [_cell("Turnover", STYLE_TEXT_BORDER), _cell(pounds(summary["turnover"]), STYLE_CURRENCY)],
        [_cell("Total expenses", STYLE_TEXT_BORDER), _cell(pounds(summary["total_expenses"]), STYLE_CURRENCY)],
        [_cell("Profit / loss", STYLE_LABEL_BOLD), _cell(pounds(summary["left_over"]), STYLE_CURRENCY_BOLD)],
        [],
        [_cell("EXPENSES BY CATEGORY", STYLE_SECTION)],
    ]
    for name, amount in (
        ("Materials", summary["materials"]),
        ("Equipment", summary["equipment"]),
        ("Packaging", summary["packaging"]),
        ("Platform + Shipping", summary["platform_total"]),
        ("Marketing", summary["marketing"]),
        ("Other", summary["other"]),
        ("Order postage", summary["order_shipping"]),
        ("Order platform fees", summary["order_fees"]),
        ("Other platform fees", summary.get("platform_extra_fees", 0)),
    ):
        summary_rows.append([_cell(name, STYLE_TEXT_BORDER), _cell(pounds(amount), STYLE_CURRENCY)])
    summary_rows.append([_cell("Total expenses", STYLE_LABEL_BOLD), _cell(pounds(summary["total_expenses"]), STYLE_CURRENCY_BOLD)])
    if summary.get("payment_count"):
        summary_rows.extend([
            [],
            [_cell("PAYMENTS & PAYOUTS", STYLE_SECTION)],
            [_cell("Payment turnover", STYLE_TEXT_BORDER), _cell(pounds(summary.get("payment_turnover", 0)), STYLE_CURRENCY)],
            [_cell("Platform fees", STYLE_TEXT_BORDER), _cell(pounds(summary.get("payment_fees", 0)), STYLE_CURRENCY)],
            [_cell("Order payment balance after fees", STYLE_TEXT_BORDER), _cell(pounds(summary.get("payment_net_after_fees", 0)), STYLE_CURRENCY)],
            [_cell("Payout to bank (received)", STYLE_LABEL_BOLD), _cell(pounds(summary.get("payout_total", 0)), STYLE_CURRENCY_BOLD)],
        ])
        if summary.get("payment_platform_balance"):
            summary_rows.append([_cell("Held in platform account", STYLE_TEXT_BORDER), _cell(pounds(summary.get("payment_platform_balance", 0)), STYLE_CURRENCY)])
        if summary.get("payout_pending"):
            summary_rows.append([_cell("Pending payouts", STYLE_TEXT_BORDER), _cell(pounds(summary.get("payout_pending", 0)), STYLE_CURRENCY)])
    tax_enabled = tax.get("tax_enabled", True)
    tax_kind = tax.get("tax_kind", "uk")
    summary_rows.extend([
        [],
        [_cell("TAX ESTIMATE" if tax_enabled else "PROFIT & LOSS", STYLE_SECTION)],
        [_cell("Turnover", STYLE_TEXT_BORDER), _cell(pounds(tax["turnover"]), STYLE_CURRENCY)],
        [_cell("Allowable expenses", STYLE_TEXT_BORDER), _cell(pounds(tax["allowable_expenses"]), STYLE_CURRENCY)],
        [_cell("Profit / loss before losses", STYLE_TEXT_BORDER), _cell(pounds(tax["profit_before_loss"]), STYLE_CURRENCY)],
    ])
    if tax_enabled:
        if tax.get("loss_brought_forward"):
            summary_rows.append([_cell("Losses brought forward", STYLE_TEXT_BORDER), _cell(pounds(tax["loss_brought_forward"]), STYLE_CURRENCY)])
        if tax.get("loss_used"):
            summary_rows.append([_cell("Losses used this year", STYLE_TEXT_BORDER), _cell(-pounds(tax["loss_used"]), STYLE_CURRENCY)])
        if tax_kind == "custom" and tax.get("allowance_applied"):
            summary_rows.append([_cell("Tax-free allowance", STYLE_TEXT_BORDER), _cell(-pounds(tax["allowance_applied"]), STYLE_CURRENCY)])
        summary_rows.append([_cell("Taxable profit", STYLE_LABEL_BOLD), _cell(pounds(tax["taxable_profit"]), STYLE_CURRENCY_BOLD)])
        if tax_kind == "uk":
            summary_rows.extend([
                [_cell("Income tax", STYLE_TEXT_BORDER), _cell(pounds(tax["income_tax"]), STYLE_CURRENCY)],
                [_cell("Class 4 NIC", STYLE_TEXT_BORDER), _cell(pounds(tax["class4_nic"]), STYLE_CURRENCY)],
            ])
        else:
            summary_rows.append([_cell("Estimated tax", STYLE_TEXT_BORDER), _cell(pounds(tax["income_tax"]), STYLE_CURRENCY)])
        summary_rows.extend([
            [_cell("Total estimated tax to set aside", STYLE_LABEL_BOLD), _cell(pounds(tax["total_tax"]), STYLE_CURRENCY_TOTAL)],
            [_cell("Profit after estimated tax", STYLE_TEXT_BORDER), _cell(pounds(tax["profit_after_tax"]), STYLE_CURRENCY)],
        ])
        if tax.get("loss_carried_forward"):
            summary_rows.append([_cell("Loss carried forward", STYLE_TEXT_BORDER), _cell(pounds(tax["loss_carried_forward"]), STYLE_CURRENCY)])
        summary_rows.extend([
            [],
            [_cell(f"Rate used: {tax['rate_label']}", STYLE_SUBTITLE)],
            [_cell("NOTE: Estimate only. Check all figures and calculations yourself or with an accountant / tax authority before submitting.", STYLE_SUBTITLE)],
        ])
    else:
        summary_rows.extend([
            [],
            [_cell("No tax calculation selected — profit & loss only.", STYLE_SUBTITLE)],
            [_cell("NOTE: Check all figures yourself before submitting anything to a tax authority.", STYLE_SUBTITLE)],
        ])
    for note in data["notes"]:
        summary_rows.append([_cell(note, STYLE_SUBTITLE)])
    summary_sheet = {
        "name": "Summary",
        "rows": summary_rows,
        "col_widths": [52, 18],
        "freeze": False,
        "auto_filter": False,
    }

    order_rows = [[
        _cell("Date", STYLE_HEADER),
        _cell("Order / customer", STYLE_HEADER),
        _cell("Platform", STYLE_HEADER),
        _cell("Status", STYLE_HEADER),
        _cell("Total price", STYLE_HEADER_RIGHT),
        _cell("Refund", STYLE_HEADER_RIGHT),
        _cell("Shipping cost", STYLE_HEADER_RIGHT),
        _cell("Platform fees", STYLE_HEADER_RIGHT),
        _cell("Left over", STYLE_HEADER_RIGHT),
        _cell("Notes", STYLE_HEADER),
        _cell("PDF / attachment", STYLE_HEADER),
    ]]
    for order in data["orders"]:
        order_rows.append([
            _cell(order["date"], STYLE_TEXT_BORDER),
            _cell(order["name"], STYLE_TEXT_BORDER),
            _cell(order["platform"], STYLE_TEXT_BORDER),
            _cell(order.get("status_label", "Paid"), STYLE_TEXT_BORDER),
            _cell(pounds(order["total_cents"]), STYLE_CURRENCY),
            _cell(pounds(order.get("refund_cents", 0)), STYLE_CURRENCY),
            _cell(pounds(order["shipping_cents"]), STYLE_CURRENCY),
            _cell(pounds(order["fees_cents"]), STYLE_CURRENCY),
            _cell(pounds(order["left_cents"]), STYLE_CURRENCY),
            _cell(order["notes"], STYLE_TEXT_BORDER),
            _cell(", ".join(a["filename"] for a in order["attachments"]), STYLE_TEXT_BORDER),
        ])
    if len(order_rows) == 1:
        order_rows.append([_cell("No orders in this period", STYLE_TEXT_BORDER)])
    orders_sheet = {
        "name": "Orders",
        "rows": order_rows,
        "col_widths": [12, 28, 12, 14, 13, 12, 13, 13, 13, 36, 32],
        "freeze": True,
        "auto_filter": True,
    }

    expense_rows = [[
        _cell("Date", STYLE_HEADER),
        _cell("Name", STYLE_HEADER),
        _cell("Category", STYLE_HEADER),
        _cell("Where from", STYLE_HEADER),
        _cell("Cost", STYLE_HEADER_RIGHT),
        _cell("Receipt missing", STYLE_HEADER),
        _cell("Notes", STYLE_HEADER),
        _cell("Invoice / receipt", STYLE_HEADER),
    ]]
    for expense in data["expenses"]:
        expense_rows.append([
            _cell(expense["date"], STYLE_TEXT_BORDER),
            _cell(expense["name"], STYLE_TEXT_BORDER),
            _cell(expense["category_label"], STYLE_TEXT_BORDER),
            _cell(expense["vendor"], STYLE_TEXT_BORDER),
            _cell(pounds(expense["amount_cents"]), STYLE_CURRENCY),
            _cell("yes" if expense.get("receipt_missing") else "no", STYLE_TEXT_BORDER),
            _cell(expense["notes"], STYLE_TEXT_BORDER),
            _cell(", ".join(a["filename"] for a in expense["attachments"]), STYLE_TEXT_BORDER),
        ])
    if len(expense_rows) == 1:
        expense_rows.append([_cell("No expenses in this period", STYLE_TEXT_BORDER)])
    expenses_sheet = {
        "name": "Expenses",
        "rows": expense_rows,
        "col_widths": [12, 30, 22, 22, 13, 11, 36, 34],
        "freeze": True,
        "auto_filter": True,
    }

    payment_rows = [[
        _cell("Date", STYLE_HEADER),
        _cell("Platform", STYLE_HEADER),
        _cell("Type", STYLE_HEADER),
        _cell("Reference", STYLE_HEADER),
        _cell("Description", STYLE_HEADER),
        _cell("Amount", STYLE_HEADER_RIGHT),
        _cell("Fee", STYLE_HEADER_RIGHT),
        _cell("Net", STYLE_HEADER_RIGHT),
        _cell("Currency", STYLE_HEADER),
        _cell("Status", STYLE_HEADER),
    ]]
    for payment in data.get("payments", []):
        payment_rows.append([
            _cell(payment["date"], STYLE_TEXT_BORDER),
            _cell(payment["platform"], STYLE_TEXT_BORDER),
            _cell(payment.get("kind_label") or "Other", STYLE_TEXT_BORDER),
            _cell(payment.get("reference") or "", STYLE_TEXT_BORDER),
            _cell(payment.get("description") or "", STYLE_TEXT_BORDER),
            _cell(pounds(payment["amount_cents"]), STYLE_CURRENCY),
            _cell(pounds(payment["fee_cents"]), STYLE_CURRENCY),
            _cell(pounds(payment["net_cents"]), STYLE_CURRENCY),
            _cell(payment.get("currency") or "", STYLE_TEXT_BORDER),
            _cell(payment.get("status") or "", STYLE_TEXT_BORDER),
        ])
    if len(payment_rows) == 1:
        payment_rows.append([_cell("No payment rows in this period", STYLE_TEXT_BORDER)])
    payments_sheet = {
        "name": "Payments",
        "rows": payment_rows,
        "col_widths": [12, 12, 15, 18, 42, 13, 13, 13, 10, 14],
        "freeze": True,
        "auto_filter": True,
    }

    invoice_rows = [[
        _cell("#", STYLE_HEADER_RIGHT),
        _cell("Attached to", STYLE_HEADER),
        _cell("Date", STYLE_HEADER),
        _cell("Record", STYLE_HEADER),
        _cell("Original file", STYLE_HEADER),
        _cell("Copy in pack", STYLE_HEADER),
        _cell("Size (bytes)", STYLE_HEADER_RIGHT),
    ]]
    for idx, inv in enumerate(data["invoices"], 1):
        invoice_rows.append([
            _cell(idx, STYLE_TEXT_BORDER),
            _cell(inv["entity_label"], STYLE_TEXT_BORDER),
            _cell(inv["date"], STYLE_TEXT_BORDER),
            _cell(inv["name"], STYLE_TEXT_BORDER),
            _cell(inv["filename"], STYLE_TEXT_BORDER),
            _cell(inv["export_name"], STYLE_TEXT_BORDER),
            _cell(inv["size"], STYLE_TEXT_BORDER),
        ])
    if len(invoice_rows) == 1:
        invoice_rows.append([_cell("No invoice or receipt attachments in this period", STYLE_TEXT_BORDER)])
    invoices_sheet = {
        "name": "Invoices",
        "rows": invoice_rows,
        "col_widths": [5, 13, 12, 30, 34, 46, 13],
        "freeze": True,
        "auto_filter": True,
    }
    return [summary_sheet, orders_sheet, expenses_sheet, invoices_sheet, payments_sheet]


def _generate_tax_pack_unlocked(data: dict, export_root: Path, upload_dir: Path) -> dict:
    """Write the PDF, XLSX, invoices folder and zip into ``export_root``."""
    export_root = Path(export_root)
    upload_dir = Path(upload_dir)
    export_root.mkdir(parents=True, exist_ok=True)
    base_name = f"NumDen-Tax-Pack-{data['period_slug']}"
    folder = export_root / base_name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    invoice_dir = folder / "invoices"
    invoice_dir.mkdir()

    copied = []
    missing = []
    for idx, inv in enumerate(data["invoices"], 1):
        source = Path(inv["source_path"])
        try:
            resolved = source.resolve()
            upload_root = upload_dir.resolve()
            if resolved.parent != upload_root or not resolved.is_file():
                missing.append(inv)
                continue
        except OSError:
            missing.append(inv)
            continue
        export_name = (
            f"{idx:02d}-{inv['entity']}-{inv['date']}-"
            f"{_safe_component(inv['name'])}-{_safe_component(inv['filename'], 'file')}"
        )
        target = invoice_dir / export_name
        shutil.copy2(resolved, target)
        inv["export_name"] = export_name
        copied.append(export_name)
    for inv in missing:
        inv.setdefault("export_name", "Missing from uploads")
    data["copied_invoice_count"] = len(copied)
    data["missing_invoice_count"] = len(missing)

    pdf_path = folder / f"{base_name}.pdf"
    xlsx_path = folder / f"{base_name}.xlsx"
    write_tax_pdf(data, pdf_path)
    write_xlsx(_build_sheets(data), xlsx_path, data["currency"])

    zip_path = export_root / f"{base_name}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in sorted(folder.rglob("*")):
            if item.is_file():
                archive.write(item, item.relative_to(folder))

    return {
        "folder": folder,
        "pdf": pdf_path,
        "xlsx": xlsx_path,
        "zip": zip_path,
        "invoice_count": len(copied),
        "slug": data["period_slug"],
        "base_name": base_name,
    }


def generate_tax_pack(data: dict, export_root: Path, upload_dir: Path) -> dict:
    """Write the PDF, XLSX, invoices folder and zip into ``export_root``."""
    with _EXPORT_LOCK:
        return _generate_tax_pack_unlocked(data, export_root, upload_dir)
