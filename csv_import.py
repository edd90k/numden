"""CSV import helpers for NumDen (Shopify, Etsy, NumDen and expenses).

Pure standard-library parsing: reads uploaded CSV bytes, normalises rows into
order/expense dictionaries, and flags rows that are invalid or already in the
ledger before anything is written.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

ORDER_STATUSES = {
    "paid": "Paid",
    "part_refunded": "Part refunded",
    "refunded": "Refunded",
    "cancelled": "Cancelled",
}

PAYMENT_KINDS = {
    "sale": "Order payment",
    "refund": "Refund",
    "fee": "Fee",
    "adjustment": "Adjustment",
    "tax": "Tax",
    "payout": "Payout to bank",
    "other": "Other",
}

IMPORT_SOURCES = {
    "auto": {"label": "Auto-detect from column names", "kind": "auto", "platform": ""},
    "shopify": {"label": "Shopify orders CSV", "kind": "orders", "platform": "Shopify"},
    "etsy": {"label": "Etsy orders CSV", "kind": "orders", "platform": "Etsy"},
    "shopify_payments": {
        "label": "Shopify payments / payouts CSV",
        "kind": "payments",
        "platform": "Shopify",
    },
    "etsy_payments": {
        "label": "Etsy payments / statement CSV",
        "kind": "payments",
        "platform": "Etsy",
    },
    "numden_orders": {
        "label": "NumDen orders CSV",
        "kind": "orders",
        "platform": "",
    },
    "numden_payments": {
        "label": "NumDen payments CSV",
        "kind": "payments",
        "platform": "",
    },
    "shipping": {
        "label": "Shipping costs CSV (update existing orders)",
        "kind": "shipping",
        "platform": "",
    },
    "shopify_financial": {
        "label": "Shopify financial export (update order turnover)",
        "kind": "financial",
        "platform": "Shopify",
    },
    "expenses": {
        "label": "Expenses CSV (NumDen / generic)",
        "kind": "expenses",
        "platform": "",
    },
}


class CsvImportError(ValueError):
    """A CSV file could not be read or did not match a supported layout."""


def _norm_header(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\ufeff", "").strip().lower())


def _find(headers: list[str], aliases: tuple[str, ...]) -> str | None:
    for alias in aliases:
        key = _norm_header(alias)
        if key in headers:
            return key
    return None


def _cell(row: dict[str, str], header: str | None) -> str:
    if not header:
        return ""
    return str(row.get(header, "") or "").strip()


def _decode_csv(data: bytes) -> str:
    if not data:
        raise CsvImportError("That CSV file is empty.")
    if b"\x00" in data[:8192]:
        raise CsvImportError("That file is not a text CSV.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise CsvImportError("That CSV file could not be decoded as UTF-8.") from exc


def parse_csv_table(data: bytes) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    text = _decode_csv(data)
    if len(text) > 25 * 1024 * 1024:
        raise CsvImportError("That CSV file is too large (25 MB limit).")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    raw_rows = list(reader)
    if not raw_rows:
        raise CsvImportError("That CSV file has no rows.")
    header_index = next(
        (idx for idx, row in enumerate(raw_rows) if any(str(c).strip() for c in row)),
        None,
    )
    if header_index is None:
        raise CsvImportError("That CSV file has no header row.")
    raw_headers = raw_rows[header_index]
    headers: list[str] = []
    seen: set[str] = set()
    for raw in raw_headers:
        key = _norm_header(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        headers.append(key)
    if not headers:
        raise CsvImportError("That CSV file has no usable columns.")
    # Map each normalised header back to its original column index.
    column_index: dict[str, int] = {}
    used: set[int] = set()
    for idx, raw in enumerate(raw_headers):
        key = _norm_header(raw)
        if key and key not in column_index:
            column_index[key] = idx
            used.add(idx)
    rows: list[tuple[int, dict[str, str]]] = []
    for offset, raw in enumerate(raw_rows[header_index + 1 :], header_index + 2):
        if not any(str(c).strip() for c in raw):
            continue
        row = {
            key: (raw[col] if col < len(raw) else "")
            for key, col in column_index.items()
        }
        rows.append((offset, row))
    if not rows:
        raise CsvImportError("That CSV file has a header row but no data rows.")
    return headers, rows


def detect_source(headers: list[str]) -> str | None:
    hs = set(headers)
    joined = " ".join(headers)
    # Shopify financial export: per-order total_sales etc. Matches existing
    # orders and updates their turnover to Shopify's report figures.
    if (
        "order_number" in hs
        and "total_sales" in hs
        and any(k in hs for k in ("gross_sales", "sales_reversals", "gross_customer_payments"))
    ):
        return "shopify_financial"
    # Shipping-cost sheet: matches existing orders by date/platform/total.
    if (
        any(k in hs for k in ("shipping cost", "postage cost", "shipping paid"))
        and "platform" in hs
        and any(k in hs for k in ("order total", "total", "amount", "order value"))
        and any(k in hs for k in ("date", "order date", "sale date"))
    ):
        return "shipping"
    # NumDen payments export round-trip.
    if (
        ("platform" in hs and "type" in hs and "reference" in hs and "net" in hs)
        or ("payment_date" in hs and "platform" in hs and "net" in hs)
    ):
        return "numden_payments"
    # Shopify Payments payout list.
    if "payout date" in hs and (
        "charges" in hs or "refunds" in hs or "total" in hs or "reserved funds" in hs
    ) and "type" not in hs:
        return "shopify_payments"
    # Shopify Payments transaction export.
    if "transaction date" in hs and "type" in hs and (
        "net" in hs or "amount" in hs or "fee" in hs
    ):
        return "shopify_payments"
    # Etsy payment account monthly statement.
    if "type" in hs and ("fees & taxes" in hs or ("title" in hs and "net" in hs)):
        return "etsy_payments"
    # Etsy Payments Sales export.
    if (
        any(k in hs for k in ("gross amount", "gross"))
        and any(k in hs for k in ("net amount", "net"))
        and any(k in hs for k in ("fees", "fee"))
    ):
        return "etsy_payments"
    # Etsy Payments Deposits export (Date, Amount, Currency, Status,
    # Bank Account Ending Digits — no "deposit" word in the headers).
    if ("deposit id" in hs or "deposit date" in hs or "deposit" in joined) and any(
        k in hs for k in ("amount", "total", "net")
    ):
        return "etsy_payments"
    if (
        ("date" in hs or "deposit date" in hs)
        and "amount" in hs
        and not any(
            k in hs
            for k in ("type", "title", "name", "description", "cost", "order", "platform", "reference")
        )
    ):
        return "etsy_payments"
    if "order / customer" in hs or (
        "platform" in hs and "total" in hs and "refund" in hs and "order" in joined
    ):
        return "numden_orders"
    if (
        ("name" in hs and "created at" in hs)
        or "lineitem name" in hs
        or "financial status" in hs
        or ("name" in hs and "total" in hs and "shipping" in hs)
    ):
        return "shopify"
    if ("sale date" in hs or "order id" in hs or "sale id" in hs) and any(
        key in hs for key in ("order total", "order value", "order subtotal", "total")
    ):
        return "etsy"
    if any(k in hs for k in ("expense_date", "expense date")) or (
        any(k in hs for k in ("amount", "cost"))
        and any(k in hs for k in ("name", "description", "item"))
        and any(k in hs for k in ("date", "expense date"))
    ):
        return "expenses"
    return None


def parse_import_money(raw: str | None, *, label: str = "Amount", required: bool = False) -> int:
    text = str(raw or "").strip()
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
    if not cleaned or "-" in cleaned or "+" in cleaned or not re.search(r"\d", cleaned):
        raise ValueError(f"{label} must be a number.")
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
            raise ValueError(f"{label} must be a number.")
    if cleaned.count(".") > 1:
        raise ValueError(f"{label} must be a number.")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"{label} must be a number.") from exc
    if negative:
        raise ValueError(f"{label} cannot be negative.")
    if amount.as_tuple().exponent < -2:
        raise ValueError(f"{label} can have at most 2 decimal places.")
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def parse_import_date(raw: str | None) -> date:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Date is required.")
    # ISO timestamps are common in Shopify/Etsy exports.
    iso_candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        parsed_date = parsed.date()
        if 2000 <= parsed_date.year <= 2100:
            return parsed_date
    except ValueError:
        pass
    if len(text) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", text):
        try:
            parsed_date = date.fromisoformat(text[:10])
            if 2000 <= parsed_date.year <= 2100:
                return parsed_date
        except ValueError:
            pass
    month_text = text.replace(",", " ")
    month_text = re.sub(r"\s+", " ", month_text).strip()
    formats = (
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%m/%d/%Y %H:%M:%S %z",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y",
        "%m/%d/%y",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d/%m/%y",
        "%d-%m-%Y",
        "%d-%m-%y",
        "%m-%d-%y",
        "%m-%d-%Y",
        "%d.%m.%Y",
        "%d %b %Y",
        "%d %B %Y",
        "%b %d, %Y",
        "%B %d, %Y",
        "%d %b %y",
        "%d %B %y",
        "%b %d %y",
        "%B %d %y",
        "%Y-%m-%d %H:%M:%S %z",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
    )
    for candidate in (text, month_text):
        for fmt in formats:
            try:
                parsed_date = datetime.strptime(candidate, fmt).date()
                if 2000 <= parsed_date.year <= 2100:
                    return parsed_date
            except ValueError:
                continue
    raise ValueError(f"Could not read date “{text}”.")


def _parse_bool(raw: str) -> bool:
    return _norm_header(raw) in ("1", "yes", "y", "true", "t", "on", "missing", "receipt missing")


def _norm_status(raw: str) -> str:
    text = _norm_header(raw).replace("-", "_").replace(" ", "_")
    if text in ("paid", "complete", "completed", "settled", "processing", ""):
        return "paid"
    if text in ("refunded", "full_refund", "fully_refunded"):
        return "refunded"
    if text in ("part_refunded", "partially_refunded", "partial_refund", "partially_refunded_order"):
        return "part_refunded"
    if text in ("cancelled", "canceled", "void", "voided", "cancel"):
        return "cancelled"
    return ""


def _parse_order_rows(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]], source: str
) -> dict:
    hs = set(headers)
    if source == "shopify":
        date_col = _find(headers, ("created at", "order date", "processed at", "date"))
        name_col = _find(headers, ("name", "order name", "order number", "number", "order id"))
        total_col = _find(headers, ("total", "order total", "grand total", "total price"))
        # Shopify's "Shipping" column is what the customer paid for shipping
        # (already included in Total), not the postage label cost. Only map an
        # explicit label/postage-cost column if an export provides one.
        ship_col = _find(
            headers,
            ("shipping label cost", "label cost", "postage cost", "shipping cost paid", "actual shipping cost"),
        )
        fee_col = _find(headers, ("fees", "platform fees", "payment processing fees", "transaction fees", "fee", "payment fee"))
        refund_col = _find(headers, ("refunded amount", "refund amount", "refunds", "refund"))
        outstanding_col = _find(headers, ("outstanding balance",))
        cancel_col = _find(headers, ("cancelled at", "canceled at"))
        status_col = _find(headers, ("status", "financial status"))
        notes_col = _find(headers, ("notes", "note"))
        if not date_col or not name_col or not total_col:
            raise CsvImportError(
                "That Shopify CSV needs Name, Created at and Total columns (use the Shopify orders export)."
            )
        platform_default = "Shopify"
    elif source == "etsy":
        date_col = _find(headers, ("sale date", "order date", "created at", "date"))
        id_col = _find(headers, ("order id", "sale id", "receipt id", "order number"))
        name_col = _find(headers, ("name", "order name"))
        total_col = _find(headers, ("order total", "order value", "order subtotal", "grand total", "total", "amount"))
        order_value_col = _find(headers, ("order value", "subtotal", "order subtotal"))
        discount_col = _find(headers, ("discount amount", "discount"))
        shipping_discount_col = _find(headers, ("shipping discount",))
        shipping_charge_col = _find(headers, ("shipping", "shipping cost", "order shipping"))
        sales_tax_col = _find(headers, ("sales tax", "taxes", "tax"))
        # Like Shopify, Etsy's "Shipping" is what the buyer paid for shipping,
        # already part of Order Total — not the postage/label cost paid by the
        # seller. Only map an explicit postage/label cost column if present.
        ship_col = _find(
            headers,
            ("shipping label cost", "label cost", "postage cost", "shipping cost paid", "actual shipping cost"),
        )
        fee_col = _find(
            headers,
            (
                "card processing fees",
                "adjusted card processing fees",
                "fees",
                "transaction fee",
                "processing fee",
                "payment processing fee",
                "fee",
            ),
        )
        adjusted_total_col = _find(headers, ("adjusted order total",))
        adjusted_fee_col = _find(headers, ("adjusted card processing fees",))
        refund_col = _find(headers, ("refunded amount", "refund amount", "refund"))
        cancel_col = _find(headers, ("cancelled at", "canceled at"))
        status_col = _find(headers, ("status", "order status"))
        notes_col = _find(headers, ("notes", "note", "buyer note", "message from buyer"))
        if not date_col or not total_col or not (id_col or name_col):
            raise CsvImportError(
                "That Etsy CSV needs Sale Date, Order ID and Order Total or Order Value columns (use the Etsy orders export)."
            )
        platform_default = "Etsy"
    else:  # numden_orders
        date_col = _find(headers, ("date", "order_date", "order date"))
        name_col = _find(headers, ("order / customer", "order", "name", "order / customer name"))
        platform_col = _find(headers, ("platform",))
        total_col = _find(headers, ("total", "total price", "net total"))
        ship_col = _find(headers, ("shipping", "shipping cost"))
        fee_col = _find(headers, ("fees", "platform fees"))
        refund_col = _find(headers, ("refund", "refunded"))
        cancel_col = None
        status_col = _find(headers, ("status",))
        notes_col = _find(headers, ("notes", "note"))
        if not date_col or not name_col or not total_col:
            raise CsvImportError("That does not look like a NumDen orders CSV export.")
        platform_default = "Other"

    label = IMPORT_SOURCES[source]["label"]
    rows = []
    for line_no, raw in raw_rows:
        # Shopify exports repeat an order once per line item; order-level
        # fields (status/total) are only on the first row. Skip the extra
        # line-item rows instead of reporting them as broken orders.
        if (
            source == "shopify"
            and _cell(raw, name_col)
            and not _cell(raw, status_col)
            and not _cell(raw, total_col)
        ):
            continue
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {}
        parsed_date = None
        try:
            parsed_date = parse_import_date(_cell(raw, date_col))
            data["order_date"] = parsed_date.isoformat()
        except ValueError as exc:
            errors.append(str(exc))

        name = _cell(raw, name_col)
        if source == "etsy" and not name:
            order_id = _cell(raw, id_col)
            if order_id:
                name = f"Etsy order {order_id}"
            elif parsed_date:
                name = f"Etsy sale {parsed_date:%d %b %Y}"
        if not name:
            errors.append("Order name/number is missing.")
        elif len(name) > 120:
            warnings.append("Order name shortened to 120 characters.")
            name = name[:120]
        data["name"] = name

        platform = platform_default
        if source == "numden_orders":
            platform = _cell(raw, platform_col) or platform_default
        if not platform:
            errors.append("Platform is missing.")
        data["platform"] = platform[:60]

        def money_col(header, label_text, required=False):
            try:
                return parse_import_money(_cell(raw, header), label=label_text, required=required)
            except ValueError as exc:
                errors.append(str(exc))
                return 0

        total_cents = money_col(total_col, "Total", required=True)
        gross_total_cents = total_cents
        shipping_cents = money_col(ship_col, "Shipping", required=False)
        # Turnover follows the platform-reported order total (what the customer
        # paid, including customer-paid shipping, taxes and duties). For
        # Shopify orders with a positive outstanding balance (unpaid part),
        # use the paid amount so turnover matches Shopify's Total sales.
        outstanding_cents = 0
        if source == "shopify" and outstanding_col:
            raw_outstanding = _cell(raw, outstanding_col)
            if raw_outstanding and not _is_blank_money(raw_outstanding):
                try:
                    parsed_outstanding = parse_payment_money(raw_outstanding)
                except ValueError:
                    errors.append("Outstanding balance must be a number.")
                    parsed_outstanding = 0
                # Ignore negative rounding residuals like -0.01 on paid orders.
                if parsed_outstanding > 0:
                    outstanding_cents = parsed_outstanding
                    total_cents = max(0, gross_total_cents - outstanding_cents)
                    warnings.append(
                        f"Outstanding balance {raw_outstanding} excluded from turnover."
                    )
        elif source == "etsy" and order_value_col:
            # Etsy Order Total can include buyer-paid duties/fees/taxes remitted
            # by Etsy (shown separately on Etsy's report). Seller turnover is
            # Order Value − Discount + Shipping, matching Etsy after that line.
            order_value_raw = _cell(raw, order_value_col)
            if _is_blank_money(order_value_raw):
                # A blank Order Value is not a valid near-zero sale. Fall back
                # to Order Total minus Sales Tax when both are available.
                sales_tax_cents = (
                    money_col(sales_tax_col, "Sales tax", required=False)
                    if sales_tax_col
                    else 0
                )
                total_cents = max(0, total_cents - sales_tax_cents)
                warnings.append(
                    "Blank Order Value; used Order Total minus Sales Tax."
                )
            else:
                order_value_cents = money_col(order_value_col, "Order value", required=False)
                discount_cents = (
                    money_col(discount_col, "Discount", required=False) if discount_col else 0
                )
                shipping_charged_cents = (
                    money_col(shipping_charge_col, "Shipping charged", required=False)
                    if shipping_charge_col
                    else 0
                )
                shipping_discount_cents = (
                    money_col(shipping_discount_col, "Shipping discount", required=False)
                    if shipping_discount_col
                    else 0
                )
                total_cents = max(
                    0,
                    order_value_cents
                    - discount_cents
                    + shipping_charged_cents
                    - shipping_discount_cents,
                )
        elif source == "etsy" and sales_tax_col:
            total_cents = max(
                0, total_cents - money_col(sales_tax_col, "Sales tax", required=False)
            )
        # Refunds and cancellations are applied below.
        fees_cents = money_col(fee_col, "Fees", required=False)
        if source == "etsy" and fee_col and not _is_blank_money(_cell(raw, fee_col)):
            # Etsy's Card Processing Fees are positive costs.
            try:
                fees_cents = abs(parse_payment_money(_cell(raw, fee_col)))
            except ValueError:
                pass
        if source == "etsy" and adjusted_fee_col and not _is_blank_money(_cell(raw, adjusted_fee_col)):
            try:
                adjusted_fee = abs(parse_payment_money(_cell(raw, adjusted_fee_col)))
                if adjusted_fee > 0:
                    fees_cents = adjusted_fee
            except ValueError:
                pass
        refund_cents = money_col(refund_col, "Refund", required=False)
        if source == "etsy" and adjusted_total_col and not _is_blank_money(_cell(raw, adjusted_total_col)):
            try:
                adjusted_total = parse_payment_money(_cell(raw, adjusted_total_col))
                if 0 < adjusted_total < total_cents:
                    refund_cents = total_cents - adjusted_total
            except ValueError:
                pass
        data["total_cents"] = total_cents
        data["gross_total_cents"] = gross_total_cents
        data["shipping_cents"] = shipping_cents
        data["fees_cents"] = fees_cents

        status = "paid"
        if source == "numden_orders":
            raw_status = _norm_status(_cell(raw, status_col))
            if _cell(raw, status_col) and not raw_status:
                errors.append("Status must be paid, part_refunded, refunded or cancelled.")
            elif raw_status:
                status = raw_status
        else:
            raw_status_value = _cell(raw, status_col)
            raw_fin = _norm_status(raw_status_value)
            if raw_status_value and not raw_fin:
                warnings.append(
                    f"Unrecognized status “{raw_status_value}” treated as paid."
                )
            if raw_fin in ("refunded", "part_refunded"):
                status = raw_fin
            elif _cell(raw, cancel_col) or raw_fin == "cancelled":
                status = "cancelled"
            if refund_cents > 0 and status == "paid":
                status = "refunded" if refund_cents >= total_cents else "part_refunded"

        if total_cents >= 0 and refund_cents > total_cents:
            if status == "refunded":
                warnings.append(
                    "Full refund capped to the order total."
                )
            else:
                errors.append("Refund cannot exceed the order total.")
            refund_cents = total_cents
        if status == "refunded":
            refund_cents = max(0, total_cents)
        elif status in ("paid", "cancelled"):
            refund_cents = 0
        elif status == "part_refunded" and refund_cents <= 0:
            errors.append("Part-refunded order needs a refund amount.")
        data["status"] = status
        data["refund_cents"] = refund_cents
        data["notes"] = _cell(raw, notes_col)[:1000]
        rows.append(
            {
                "line": line_no,
                "data": data,
                "errors": errors,
                "warnings": warnings,
                "status": "error" if errors else "ok",
                "message": "; ".join(errors + warnings),
            }
        )
    return {
        "source": source,
        "source_label": label,
        "kind": "orders",
        "headers": headers,
        "rows": rows,
    }


def _parse_expense_rows(
    headers: list[str],
    raw_rows: list[tuple[int, dict[str, str]]],
    source: str,
    category_lookup: dict[str, str] | None,
) -> dict:
    date_col = _find(headers, ("date", "expense_date", "expense date"))
    name_col = _find(headers, ("name", "description", "item", "memo"))
    amount_col = _find(headers, ("cost", "amount", "total", "price", "value"))
    category_col = _find(headers, ("category", "category_label"))
    vendor_col = _find(headers, ("where from", "vendor", "supplier", "merchant"))
    notes_col = _find(headers, ("notes", "note", "reference"))
    missing_col = _find(headers, ("receipt missing", "receipt_missing", "missing receipt", "receipt to follow"))
    if not date_col or not name_col or not amount_col:
        raise CsvImportError("An expenses CSV needs Date, Name and Cost/Amount columns.")
    # Accept both keys and labels in the lookup built by the app.
    label_to_key = {}
    for key, label in (category_lookup or {}).items():
        label_to_key[_norm_header(key)] = key
        if isinstance(label, str):
            label_to_key[_norm_header(label)] = key
    default_bucket = {"materials": "material", "packaging": "packaging", "other": "other"}
    for bucket_key, key in default_bucket.items():
        label_to_key.setdefault(bucket_key, key)
    label_to_key.setdefault("platform + shipping", "platform_bill")
    label_to_key.setdefault("platform bill", "platform_bill")
    label_to_key.setdefault("equipment", "equipment")
    label_to_key.setdefault("marketing", "marketing")

    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {}
        try:
            parsed_date = parse_import_date(_cell(raw, date_col))
            data["expense_date"] = parsed_date.isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        name = _cell(raw, name_col)
        if not name:
            errors.append("Expense name is missing.")
        elif len(name) > 120:
            warnings.append("Expense name shortened to 120 characters.")
            name = name[:120]
        data["name"] = name
        try:
            data["amount_cents"] = parse_import_money(
                _cell(raw, amount_col), label="Cost", required=True
            )
        except ValueError as exc:
            errors.append(str(exc))
            data["amount_cents"] = 0
        raw_category = _cell(raw, category_col)
        if raw_category:
            mapped = label_to_key.get(_norm_header(raw_category))
            if mapped:
                data["category"] = mapped
            else:
                data["category"] = "other"
                warnings.append(f"Unknown category “{raw_category}” imported as Other.")
        else:
            data["category"] = "other"
        data["vendor"] = _cell(raw, vendor_col)[:120]
        data["notes"] = _cell(raw, notes_col)[:1000]
        data["receipt_missing"] = 1 if _parse_bool(_cell(raw, missing_col)) else 0
        rows.append(
            {
                "line": line_no,
                "data": data,
                "errors": errors,
                "warnings": warnings,
                "status": "error" if errors else "ok",
                "message": "; ".join(errors + warnings),
            }
        )
    return {
        "source": source,
        "source_label": label,
        "kind": "expenses",
        "headers": headers,
        "rows": rows,
    }


_BLANK_MONEY = ("", "-", "--", "—", "–", "n/a", "na", "none", "null")


def parse_payment_money(raw: str | None) -> int:
    """Parse signed payment/payout money; dashes and blanks mean 0."""
    text = str(raw or "").strip()
    if _norm_header(text) in _BLANK_MONEY:
        return 0
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]
    text = text.replace(" ", "").replace("\u00a0", "").replace("−", "-")
    cleaned = re.sub(r"[^0-9.,+-]", "", text)
    if cleaned.startswith("-"):
        negative = not negative
        cleaned = cleaned[1:]
    elif cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if not cleaned or "-" in cleaned or "+" in cleaned or not re.search(r"\d", cleaned):
        raise ValueError("Amount must be a number.")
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
            raise ValueError("Amount must be a number.")
    if cleaned.count(".") > 1:
        raise ValueError("Amount must be a number.")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError("Amount must be a number.") from exc
    if amount.as_tuple().exponent < -2:
        raise ValueError("Amount can have at most 2 decimal places.")
    if negative:
        amount = -amount
    return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))


def payment_kind_from_text(raw: str | None) -> str:
    text = _norm_header(raw).replace("_", " ").replace("-", " ")
    if not text:
        return "other"
    if any(
        key in text
        for key in (
            "refund failure",
            "chargeback",
            "reserve",
            "adjustment",
            "bill payment",
            "bill refund",
            "capital repayment",
            "credit repayment",
            "anomaly",
            "correction",
        )
    ):
        return "adjustment"
    if "refund" in text:
        return "refund"
    if any(key in text for key in ("payout", "deposit", "withdrawal", "bank transfer")):
        return "payout"
    if any(key in text for key in ("sales tax", "vat", "gst", "tax")):
        return "tax"
    if any(
        key in text
        for key in (
            "fee",
            "transaction",
            "listing",
            "shipping label",
            "marketing",
            "processing",
            "offsite ad",
            "etsy ad",
            "ads",
        )
    ):
        return "fee"
    if any(key in text for key in ("sale", "charge", "payment for order", "order payment")) or text in (
        "charge",
        "sale",
        "payment",
        "order",
    ):
        return "sale"
    return "other"


def _money_from_title(title: str) -> int | None:
    match = re.search(r"([-+]?\s*[£$€]?\s*\d[\d,]*(?:\.\d{1,2})?)", title or "")
    if not match:
        return None
    try:
        return parse_payment_money(match.group(1))
    except ValueError:
        return None


def _payment_row(line_no: int, data: dict, errors: list[str], warnings: list[str]) -> dict:
    return {
        "line": line_no,
        "data": data,
        "errors": errors,
        "warnings": warnings,
        "status": "error" if errors else "ok",
        "message": "; ".join(errors + warnings),
    }


def _parse_shopify_transactions(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> list[dict]:
    date_col = _find(headers, ("transaction date", "date"))
    type_col = _find(headers, ("type",))
    order_col = _find(headers, ("order", "order number", "order id"))
    amount_col = _find(headers, ("amount",))
    fee_col = _find(headers, ("fee", "fees"))
    net_col = _find(headers, ("net", "net amount"))
    currency_col = _find(headers, ("currency",))
    status_col = _find(headers, ("payout status", "status"))
    payout_id_col = _find(headers, ("payout id",))
    method_col = _find(headers, ("payment method name", "payment method", "card brand"))
    if not date_col or not type_col or not (amount_col or net_col):
        raise CsvImportError(
            "Shopify transactions CSV needs Transaction Date, Type, Amount and Net columns."
        )
    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {"platform": "Shopify"}
        try:
            data["payment_date"] = parse_import_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        type_raw = _cell(raw, type_col)
        kind = payment_kind_from_text(type_raw)
        data["kind"] = kind
        amount_cents = 0
        fee_cents = 0
        net_cents = 0
        try:
            if amount_col:
                amount_cents = parse_payment_money(_cell(raw, amount_col))
            if fee_col and not _is_blank_money(_cell(raw, fee_col)):
                fee_cents = -abs(parse_payment_money(_cell(raw, fee_col)))
            if net_col and not _is_blank_money(_cell(raw, net_col)):
                net_cents = parse_payment_money(_cell(raw, net_col))
            else:
                net_cents = amount_cents + fee_cents
        except ValueError as exc:
            errors.append(str(exc))
        data["amount_cents"] = amount_cents
        data["fee_cents"] = fee_cents
        data["net_cents"] = net_cents
        reference = _cell(raw, order_col) or _cell(raw, payout_id_col)
        description = type_raw or PAYMENT_KINDS.get(kind, "Payment")
        method = _cell(raw, method_col)
        if method:
            description = f"{description} · {method}"
        data["reference"] = reference[:120]
        data["description"] = description[:300]
        data["currency"] = _cell(raw, currency_col)[:10]
        data["status"] = _cell(raw, status_col)[:40]
        if not type_raw:
            errors.append("Transaction Type is missing.")
        rows.append(_payment_row(line_no, data, errors, warnings))
    return rows


def _parse_shopify_payouts(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> list[dict]:
    date_col = _find(headers, ("payout date", "date"))
    status_col = _find(headers, ("status",))
    charges_col = _find(headers, ("charges", "charges gross"))
    refunds_col = _find(headers, ("refunds",))
    adjustments_col = _find(headers, ("adjustments",))
    fees_col = _find(headers, ("fees", "fee"))
    total_col = _find(headers, ("total", "payout amount", "amount"))
    currency_col = _find(headers, ("currency",))
    bank_ref_col = _find(headers, ("bank reference", "payout id", "reference"))
    if not date_col or not total_col:
        raise CsvImportError("Shopify payouts CSV needs Payout Date and Total columns.")
    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {"platform": "Shopify", "kind": "payout"}
        try:
            data["payment_date"] = parse_import_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        try:
            amount_cents = parse_payment_money(_cell(raw, charges_col)) if charges_col else 0
            fee_cents = (
                -abs(parse_payment_money(_cell(raw, fees_col)))
                if fees_col and not _is_blank_money(_cell(raw, fees_col))
                else 0
            )
            net_cents = parse_payment_money(_cell(raw, total_col))
        except ValueError as exc:
            errors.append(str(exc))
            amount_cents = fee_cents = net_cents = 0
        parts = ["Shopify payout"]
        for key, col in (
            ("refunds", refunds_col),
            ("adjustments", adjustments_col),
        ):
            raw_val = _cell(raw, col)
            if col and raw_val and not _is_blank_money(raw_val):
                try:
                    if parse_payment_money(raw_val) != 0:
                        parts.append(f"{key} {raw_val}")
                except ValueError:
                    pass
        data["amount_cents"] = amount_cents
        data["fee_cents"] = fee_cents
        data["net_cents"] = net_cents
        reference = _cell(raw, bank_ref_col)
        data["reference"] = reference[:120] or (
            f"Payout {data.get('payment_date', line_no)}"
        )
        data["description"] = " · ".join(parts)[:300]
        data["currency"] = _cell(raw, currency_col)[:10]
        data["status"] = _cell(raw, status_col)[:40]
        rows.append(_payment_row(line_no, data, errors, warnings))
    return rows


def _is_blank_money(raw: str | None) -> bool:
    return _norm_header(raw or "") in _BLANK_MONEY


def _parse_etsy_statement(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> list[dict]:
    date_col = _find(headers, ("date", "payment date"))
    type_col = _find(headers, ("type",))
    title_col = _find(headers, ("title", "description"))
    info_col = _find(headers, ("info", "order number", "order id", "reference"))
    currency_col = _find(headers, ("currency",))
    amount_col = _find(headers, ("amount",))
    fee_col = _find(headers, ("fees & taxes", "fees and taxes", "fees", "fee"))
    net_col = _find(headers, ("net", "net amount"))
    if not date_col or not type_col:
        raise CsvImportError("Etsy statement CSV needs Date and Type columns.")
    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {"platform": "Etsy"}
        try:
            data["payment_date"] = parse_import_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        type_raw = _cell(raw, type_col)
        title = _cell(raw, title_col)
        info = _cell(raw, info_col)
        kind = payment_kind_from_text(type_raw)
        data["kind"] = kind
        amount_cents = 0
        fee_cents = 0
        net_cents = 0
        try:
            if amount_col:
                amount_cents = parse_payment_money(_cell(raw, amount_col))
            if fee_col and not _is_blank_money(_cell(raw, fee_col)):
                fee_cents = parse_payment_money(_cell(raw, fee_col))
            net_raw = _cell(raw, net_col)
            if net_col and not _is_blank_money(net_raw):
                net_cents = parse_payment_money(net_raw)
            else:
                net_cents = amount_cents + fee_cents
        except ValueError as exc:
            errors.append(str(exc))
        if kind == "payout":
            deposit = _money_from_title(title)
            if deposit is None and net_cents:
                deposit = net_cents
            if deposit is None:
                errors.append("Could not read the deposit amount from the row.")
                deposit = 0
            amount_cents = 0
            fee_cents = 0
            net_cents = deposit
            data["reference"] = (info or title or "Deposit")[:120]
            data["description"] = (title or "Deposit")[:300]
            data["status"] = "deposited"
        else:
            if not type_raw:
                errors.append("Payment Type is missing.")
            data["reference"] = (info or "")[:120]
            data["description"] = (
                f"{type_raw} · {title}" if title else type_raw
            )[:300]
            data["status"] = ""
        data["amount_cents"] = amount_cents
        data["fee_cents"] = fee_cents
        data["net_cents"] = net_cents
        data["currency"] = _cell(raw, currency_col)[:10]
        rows.append(_payment_row(line_no, data, errors, warnings))
    return rows


def _parse_etsy_sales(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> list[dict]:
    date_col = _find(
        headers,
        ("order date", "date", "sale date", "payment date", "created date"),
    )
    gross_col = _find(
        headers, ("gross amount", "gross", "amount gross", "amount", "posted gross")
    )
    fee_col = _find(
        headers, ("fees", "fee", "processing fees", "amount fees", "card processing fees")
    )
    net_col = _find(
        headers, ("net amount", "net", "amount net", "posted net")
    )
    adjusted_gross_col = _find(
        headers,
        ("adjusted gross", "adjusted gross amount", "adjusted amount", "adjusted order total"),
    )
    adjusted_fee_col = _find(
        headers,
        (
            "adjusted fees",
            "adjusted fee",
            "adjusted processing fees",
            "adjusted card processing fees",
            "adjusted fees and taxes",
        ),
    )
    adjusted_net_col = _find(
        headers, ("adjusted net", "adjusted net amount")
    )
    refund_col = _find(headers, ("refund amount", "refund", "refunds"))
    order_col = _find(headers, ("order id", "order number", "reference", "receipt id"))
    payment_col = _find(headers, ("payment id", "transaction id", "receipt id"))
    currency_col = _find(headers, ("currency",))
    if not date_col or not gross_col:
        raise CsvImportError("Etsy Payments Sales CSV needs Order Date and Gross Amount columns.")
    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {"platform": "Etsy", "kind": "sale"}
        try:
            data["payment_date"] = parse_import_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        adjusted_used = False
        try:
            amount_cents = parse_payment_money(_cell(raw, gross_col))
            fee_cents = (
                -abs(parse_payment_money(_cell(raw, fee_col)))
                if fee_col and not _is_blank_money(_cell(raw, fee_col))
                else 0
            )
            if net_col and not _is_blank_money(_cell(raw, net_col)):
                net_cents = parse_payment_money(_cell(raw, net_col))
            else:
                net_cents = amount_cents + fee_cents
            # Etsy's adjusted columns reflect completed refunds and any fee
            # credits. Prefer them when the export supplies non-blank values.
            if adjusted_gross_col and not _is_blank_money(_cell(raw, adjusted_gross_col)):
                amount_cents = parse_payment_money(_cell(raw, adjusted_gross_col))
                adjusted_used = True
            if adjusted_fee_col and not _is_blank_money(_cell(raw, adjusted_fee_col)):
                fee_cents = -abs(parse_payment_money(_cell(raw, adjusted_fee_col)))
                adjusted_used = True
            if adjusted_net_col and not _is_blank_money(_cell(raw, adjusted_net_col)):
                net_cents = parse_payment_money(_cell(raw, adjusted_net_col))
                adjusted_used = True
            elif adjusted_used and not (
                net_col and not _is_blank_money(_cell(raw, net_col))
            ):
                net_cents = amount_cents + fee_cents
        except ValueError as exc:
            errors.append(str(exc))
            amount_cents = fee_cents = net_cents = 0
        if adjusted_used:
            warnings.append("Used Etsy adjusted gross, fee and net values.")
        elif refund_col and not _is_blank_money(_cell(raw, refund_col)):
            try:
                if parse_payment_money(_cell(raw, refund_col)) != 0:
                    warnings.append(
                        "Etsy refund amount was present without adjusted columns; "
                        "check this sale or import the adjusted sales export."
                    )
            except ValueError:
                warnings.append("Etsy refund amount could not be read; check this sale.")
        reference = _cell(raw, order_col) or _cell(raw, payment_col)
        data["amount_cents"] = amount_cents
        data["fee_cents"] = fee_cents
        data["net_cents"] = net_cents
        data["reference"] = reference[:120]
        data["description"] = "Etsy payment"
        data["currency"] = _cell(raw, currency_col)[:10]
        data["status"] = ""
        rows.append(_payment_row(line_no, data, errors, warnings))
    return rows


def _parse_etsy_deposits(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> list[dict]:
    date_col = _find(headers, ("deposit date", "payout date", "date"))
    amount_col = _find(headers, ("amount", "total", "net", "deposit amount"))
    id_col = _find(
        headers,
        ("deposit id", "payout id", "bank reference", "reference", "bank account ending digits"),
    )
    currency_col = _find(headers, ("currency",))
    status_col = _find(headers, ("status",))
    if not date_col or not amount_col:
        raise CsvImportError(
            "Etsy deposits CSV needs Date and Amount columns (Date, Amount, Currency, Status)."
        )
    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {"platform": "Etsy", "kind": "payout"}
        try:
            data["payment_date"] = parse_import_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        try:
            net_cents = parse_payment_money(_cell(raw, amount_col))
        except ValueError as exc:
            errors.append(str(exc))
            net_cents = 0
        data["amount_cents"] = 0
        data["fee_cents"] = 0
        data["net_cents"] = net_cents
        reference = _cell(raw, id_col)
        data["reference"] = (reference or "Etsy deposit")[:120]
        bank_digits = _cell(raw, id_col) if id_col == "bank account ending digits" else ""
        description = "Etsy deposit"
        if bank_digits:
            description += f" · bank ••{bank_digits}"
        data["description"] = description[:300]
        data["currency"] = _cell(raw, currency_col)[:10]
        raw_status = _cell(raw, status_col)
        data["status"] = (raw_status or "deposited")[:40]
        rows.append(_payment_row(line_no, data, errors, warnings))
    return rows


def _parse_numden_payments(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> list[dict]:
    date_col = _find(headers, ("date", "payment_date", "payment date"))
    platform_col = _find(headers, ("platform",))
    type_col = _find(headers, ("type", "kind"))
    ref_col = _find(headers, ("reference", "order", "order id"))
    desc_col = _find(headers, ("description", "title", "notes"))
    amount_col = _find(headers, ("amount", "gross"))
    fee_col = _find(headers, ("fee", "fees"))
    net_col = _find(headers, ("net", "net amount"))
    currency_col = _find(headers, ("currency",))
    status_col = _find(headers, ("status",))
    if not date_col or not type_col:
        raise CsvImportError("That does not look like a NumDen payments CSV export.")
    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {}
        try:
            data["payment_date"] = parse_import_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        type_raw = _cell(raw, type_col)
        kind = payment_kind_from_text(type_raw)
        data["kind"] = kind
        data["platform"] = (_cell(raw, platform_col) or "Other")[:60]
        try:
            amount_cents = parse_payment_money(_cell(raw, amount_col)) if amount_col else 0
            fee_cents = (
                parse_payment_money(_cell(raw, fee_col))
                if fee_col and not _is_blank_money(_cell(raw, fee_col))
                else 0
            )
            if net_col and not _is_blank_money(_cell(raw, net_col)):
                net_cents = parse_payment_money(_cell(raw, net_col))
            else:
                net_cents = amount_cents + fee_cents
        except ValueError as exc:
            errors.append(str(exc))
            amount_cents = fee_cents = net_cents = 0
        data["amount_cents"] = amount_cents
        data["fee_cents"] = fee_cents
        data["net_cents"] = net_cents
        data["reference"] = _cell(raw, ref_col)[:120]
        data["description"] = (_cell(raw, desc_col) or PAYMENT_KINDS.get(kind, "Payment"))[:300]
        data["currency"] = _cell(raw, currency_col)[:10]
        data["status"] = _cell(raw, status_col)[:40]
        rows.append(_payment_row(line_no, data, errors, warnings))
    return rows


def _parse_payment_rows(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]], source: str
) -> dict:
    hs = set(headers)
    if source == "shopify_payments":
        if "transaction date" in hs or (
            "type" in hs and "payout date" not in hs and "charges" not in hs
        ):
            rows = _parse_shopify_transactions(headers, raw_rows)
        elif "payout date" in hs or "charges" in hs or "total" in hs:
            rows = _parse_shopify_payouts(headers, raw_rows)
        else:
            raise CsvImportError(
                "That Shopify payments CSV needs either payouts columns (Payout Date, Total) "
                "or transactions columns (Transaction Date, Type, Amount, Net)."
            )
    elif source == "etsy_payments":
        if "fees & taxes" in hs or ("type" in hs and "title" in hs):
            rows = _parse_etsy_statement(headers, raw_rows)
        elif any(key in hs for key in ("gross amount", "gross")):
            rows = _parse_etsy_sales(headers, raw_rows)
        elif "deposit id" in hs or "deposit date" in hs or (
            "date" in hs and "amount" in hs
        ):
            rows = _parse_etsy_deposits(headers, raw_rows)
        else:
            raise CsvImportError(
                "That Etsy payments CSV needs statement columns (Date, Type, Title, Net), "
                "Payments Sales columns (Gross Amount, Fees, Net Amount), or Deposits columns."
            )
    else:
        rows = _parse_numden_payments(headers, raw_rows)
    return {
        "source": source,
        "source_label": IMPORT_SOURCES[source]["label"],
        "kind": "payments",
        "headers": headers,
        "rows": rows,
    }


def _parse_shipping_rows(
    headers: list[str], raw_rows: list[tuple[int, dict[str, str]]]
) -> dict:
    date_col = _find(headers, ("date", "order date", "sale date"))
    platform_col = _find(headers, ("platform", "source", "channel"))
    total_col = _find(headers, ("order total", "total", "amount", "order value", "price"))
    ship_col = _find(headers, ("shipping cost", "postage cost", "shipping paid", "postage", "shipping"))
    name_col = _find(headers, ("order / customer", "order", "name", "order id", "reference"))
    notes_col = _find(headers, ("notes", "note"))
    if not date_col or not platform_col or not ship_col:
        raise CsvImportError(
            "A shipping costs CSV needs Date, Platform, Order total and Shipping cost columns."
        )

    def day_first_date(raw: str) -> date:
        text = str(raw or "").strip()
        for fmt in (
            "%d/%m/%Y",
            "%d/%m/%y",
            "%d-%m-%Y",
            "%d-%m-%y",
            "%Y-%m-%d",
            "%d %b %Y",
            "%d %B %Y",
        ):
            try:
                parsed_date = datetime.strptime(text, fmt).date()
                if 2000 <= parsed_date.year <= 2100:
                    return parsed_date
            except ValueError:
                continue
        return parse_import_date(text)

    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {}
        try:
            data["order_date"] = day_first_date(_cell(raw, date_col)).isoformat()
        except ValueError as exc:
            errors.append(str(exc))
        platform = _cell(raw, platform_col)
        if not platform:
            errors.append("Platform is missing.")
        data["platform"] = platform[:60]
        order_name = _cell(raw, name_col)
        data["order_name"] = order_name[:120]
        try:
            total_raw = _cell(raw, total_col)
            data["order_total_cents"] = (
                parse_import_money(total_raw, label="Order total", required=not order_name)
                if total_col
                else 0
            )
        except ValueError as exc:
            errors.append(str(exc))
            data["order_total_cents"] = 0
        try:
            data["shipping_cents"] = parse_import_money(
                _cell(raw, ship_col), label="Shipping cost", required=True
            )
        except ValueError as exc:
            errors.append(str(exc))
            data["shipping_cents"] = 0
        data["notes"] = _cell(raw, notes_col)[:300]
        rows.append(_payment_row(line_no, data, errors, warnings))
    return {
        "source": "shipping",
        "source_label": IMPORT_SOURCES["shipping"]["label"],
        "kind": "shipping",
        "headers": headers,
        "rows": rows,
    }


def _parse_financial_rows(
    headers: list[str],
    raw_rows: list[tuple[int, dict[str, str]]],
) -> dict:
    """Parse Shopify's per-order financial export (update-only)."""
    order_col = _find(headers, ("order_number", "order number", "order id", "name"))
    total_sales_col = _find(headers, ("total_sales", "total sales"))
    if not order_col or not total_sales_col:
        raise CsvImportError(
            "That Shopify financial export needs order_number and total_sales columns."
        )
    gross_sales_col = _find(headers, ("gross_sales", "gross sales"))
    discounts_col = _find(headers, ("discounts", "discount"))
    reversals_col = _find(headers, ("sales_reversals", "sales reversals", "returns"))
    shipping_col = _find(headers, ("shipping_charges", "shipping charges"))
    taxes_col = _find(headers, ("taxes", "tax"))
    gross_payments_col = _find(headers, ("gross_customer_payments",))
    refunded_payments_col = _find(headers, ("refunded_payments",))
    currency_col = _find(headers, ("currency",))

    rows = []
    for line_no, raw in raw_rows:
        errors: list[str] = []
        warnings: list[str] = []
        data: dict = {"platform": "Shopify"}
        name = _cell(raw, order_col)
        if not name:
            errors.append("Order number is missing.")
        data["name"] = name[:120]
        data["order_name"] = name[:120]

        def signed_field(header: str | None, label: str) -> int:
            if not header:
                return 0
            raw_value = _cell(raw, header)
            if _is_blank_money(raw_value):
                return 0
            try:
                return parse_payment_money(raw_value)
            except ValueError as exc:
                errors.append(f"{label} must be a number.")
                return 0

        raw_total = _cell(raw, total_sales_col)
        if _is_blank_money(raw_total):
            errors.append("Total sales is missing.")
            data["total_sales_cents"] = 0
        else:
            try:
                data["total_sales_cents"] = max(0, parse_payment_money(raw_total))
            except ValueError as exc:
                errors.append("Total sales must be a number.")
                data["total_sales_cents"] = 0
        data["gross_sales_cents"] = signed_field(gross_sales_col, "Gross sales")
        data["discounts_cents"] = signed_field(discounts_col, "Discounts")
        data["sales_reversals_cents"] = signed_field(reversals_col, "Sales reversals")
        data["shipping_charges_cents"] = signed_field(shipping_col, "Shipping charges")
        data["taxes_cents"] = signed_field(taxes_col, "Taxes")
        data["gross_customer_payments_cents"] = signed_field(
            gross_payments_col, "Gross customer payments"
        )
        data["refunded_payments_cents"] = signed_field(
            refunded_payments_col, "Refunded payments"
        )
        data["currency"] = _cell(raw, currency_col)[:10]
        rows.append(_payment_row(line_no, data, errors, warnings))
    return {
        "source": "shopify_financial",
        "source_label": IMPORT_SOURCES["shopify_financial"]["label"],
        "kind": "financial",
        "headers": headers,
        "rows": rows,
    }


def parse_import_data(
    data: bytes,
    source_key: str = "auto",
    category_lookup: dict[str, str] | None = None,
) -> dict:
    source_key = (source_key or "auto").strip().lower()
    if source_key not in IMPORT_SOURCES:
        source_key = "auto"
    headers, raw_rows = parse_csv_table(data)
    if source_key == "auto":
        detected = detect_source(headers)
        if not detected:
            raise CsvImportError(
                "Could not tell which CSV this is. Choose an orders, payments or expenses export."
            )
        source_key = detected
    if source_key not in IMPORT_SOURCES:
        raise CsvImportError("Choose a valid CSV source.")
    source_kind = IMPORT_SOURCES[source_key]["kind"]
    if source_kind == "orders":
        return _parse_order_rows(headers, raw_rows, source_key)
    if source_kind == "payments":
        return _parse_payment_rows(headers, raw_rows, source_key)
    if source_kind == "shipping":
        return _parse_shipping_rows(headers, raw_rows)
    if source_kind == "financial":
        return _parse_financial_rows(headers, raw_rows)
    return _parse_expense_rows(headers, raw_rows, source_key, category_lookup)


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------


def _normalize_order_name(value: str | None) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip()).casefold()
    if text.startswith("#"):
        text = text[1:].strip()
    return text


def order_effective_cents(order: dict) -> int:
    """Turnover this order contributes after refunds/cancellation."""
    status = (order.get("status") or "paid").strip().lower()
    if status == "cancelled":
        return 0
    total = int(order.get("total_cents") or 0)
    refund = int(order.get("refund_cents") or 0)
    if status == "refunded" and refund <= 0:
        return 0
    return max(0, total - refund)


def order_dedupe_keys(order: dict) -> set[tuple]:
    platform = str(order.get("platform") or "").strip().casefold()
    name = _normalize_order_name(order.get("name"))
    date_value = str(order.get("order_date") or order.get("date") or "").strip()
    try:
        total = int(order.get("total_cents") or 0)
    except (TypeError, ValueError):
        total = 0
    keys: set[tuple] = set()
    if not platform or not name:
        return keys
    keys.add(("full", platform, name, date_value, total))
    if re.fullmatch(r"\d+", name) or name.startswith("etsy order "):
        keys.add(("name", platform, name))
    return keys


def expense_dedupe_keys(expense: dict) -> set[tuple]:
    date_value = str(expense.get("expense_date") or expense.get("date") or "").strip()
    name = re.sub(r"\s+", " ", str(expense.get("name") or "").strip()).casefold()
    vendor = re.sub(r"\s+", " ", str(expense.get("vendor") or "").strip()).casefold()
    try:
        amount = int(expense.get("amount_cents") or 0)
    except (TypeError, ValueError):
        amount = 0
    if not date_value or not name:
        return set()
    return {("expense", date_value, name, amount, vendor)}


def payment_base_key(payment: dict) -> str:
    def text(value) -> str:
        return re.sub(r"\s+", " ", str(value or "").strip()).casefold()

    kind = text(payment.get("kind"))
    if kind not in PAYMENT_KINDS:
        kind = payment_kind_from_text(payment.get("kind"))
    parts = [
        text(payment.get("platform")),
        text(payment.get("payment_date") or payment.get("date")),
        kind,
        text(payment.get("reference")),
        text(payment.get("description")),
        str(int(payment.get("amount_cents") or 0)),
        str(int(payment.get("fee_cents") or 0)),
        str(int(payment.get("net_cents") or 0)),
        text(payment.get("currency")),
        text(payment.get("status")),
    ]
    return "\x1f".join(parts)


def payment_fingerprint(payment: dict, occurrence: int = 1) -> str:
    base = payment_base_key(payment)
    return hashlib.sha256(f"{base}|occ={occurrence}".encode("utf-8")).hexdigest()[:40]


def _payment_text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def payment_identity_keys(payment: dict) -> set[tuple]:
    """Stable keys for matching the same payment across export formats.

    The full fingerprint intentionally includes description, status and
    signed fee/net values, so it cannot recognise an Etsy sale that appears
    in both a Direct Checkout and a monthly statement export, or a payout
    whose status changes from pending to completed. These narrower keys do.
    """
    platform = _payment_text(payment.get("platform"))
    if not platform:
        return set()
    kind = _payment_text(payment.get("kind"))
    if kind not in PAYMENT_KINDS:
        kind = payment_kind_from_text(payment.get("kind"))
    reference = _payment_text(payment.get("reference"))
    keys: set[tuple] = set()
    if kind == "sale" and reference:
        keys.add(("sale", platform, reference))
    elif kind == "payout" and reference:
        date_value = _payment_text(payment.get("payment_date") or payment.get("date"))
        net = int(payment.get("net_cents") or 0)
        if date_value:
            keys.add(("payout", platform, reference, date_value, net))
    return keys


def mark_shipping_matches(
    parsed: dict,
    existing_orders: list[dict] | None = None,
    matched_order_ids: set[int] | None = None,
) -> dict:
    """Match shipping-cost rows to existing orders without creating orders."""
    used = set(matched_order_ids or set())
    orders = [dict(order) for order in (existing_orders or [])]
    counts = {"total": len(parsed["rows"]), "ok": 0, "duplicate": 0, "error": 0}
    for row in parsed["rows"]:
        row["status"] = "error"
        if row["errors"]:
            row["message"] = "; ".join(row["errors"] + row.get("warnings", []))
            counts["error"] += 1
            continue
        data = row["data"]
        platform_key = str(data.get("platform") or "").strip().casefold()
        order_date = data.get("order_date")
        wanted_name = re.sub(
            r"\s+", " ", str(data.get("order_name") or "").strip()
        ).casefold()
        candidates = [
            order
            for order in orders
            if int(order.get("id") or 0) not in used
            and str(order.get("platform") or "").strip().casefold() == platform_key
            and str(order.get("order_date") or "") == order_date
        ]
        if wanted_name:
            name_matches = [
                order
                for order in candidates
                if re.sub(
                    r"\s+", " ", str(order.get("name") or "").strip()
                ).casefold()
                in (wanted_name, wanted_name.lstrip("#"))
                or re.sub(r"\s+", " ", str(order.get("name") or "").strip()).casefold().lstrip("#")
                == wanted_name.lstrip("#")
            ]
            if name_matches:
                candidates = name_matches
        wanted_total = int(data.get("order_total_cents") or 0)
        target = None
        match_note = ""
        if candidates:
            def gross(order) -> int:
                return int(order.get("gross_total_cents") or order.get("total_cents") or 0)

            def net(order) -> int:
                return int(order.get("total_cents") or 0)

            if wanted_total:
                exact = [
                    order
                    for order in candidates
                    if gross(order) == wanted_total or net(order) == wanted_total
                ]
                if exact:
                    target = sorted(exact, key=lambda o: int(o.get("id") or 0))[0]
                else:
                    near = [
                        order
                        for order in candidates
                        if abs(gross(order) - wanted_total) <= 2
                        or abs(net(order) - wanted_total) <= 2
                    ]
                    if near:
                        target = sorted(near, key=lambda o: int(o.get("id") or 0))[0]
                        match_note = "Matched on date/platform with a 1–2p total rounding difference."
        if target is None:
            # Shipping sheets often use fulfilment/posting dates rather
            # than order-created dates. Fall back to platform + total
            # (gross or net) and pick the closest order date; never create
            # a new order or guess purely from date.
            all_platform = [
                order
                for order in orders
                if int(order.get("id") or 0) not in used
                and str(order.get("platform") or "").strip().casefold() == platform_key
            ]
            if all_platform and wanted_total:
                def order_gross(order) -> int:
                    return int(order.get("gross_total_cents") or order.get("total_cents") or 0)

                def order_net(order) -> int:
                    return int(order.get("total_cents") or 0)

                def date_distance(order) -> tuple:
                    order_day = str(order.get("order_date") or "")
                    try:
                        delta = abs(
                            (
                                date.fromisoformat(order_day)
                                - date.fromisoformat(str(order_date))
                            ).days
                        )
                    except ValueError:
                        delta = 99999
                    return (delta, int(order.get("id") or 0))

                exact_any = [
                    order
                    for order in all_platform
                    if order_gross(order) == wanted_total
                    or order_net(order) == wanted_total
                ]
                near_any = [
                    order
                    for order in all_platform
                    if abs(order_gross(order) - wanted_total) <= 2
                    or abs(order_net(order) - wanted_total) <= 2
                ]
                if exact_any:
                    target = sorted(exact_any, key=date_distance)[0]
                    match_note = (
                        "Matched by platform and total; sheet date differs "
                        f"(order dated {target.get('order_date')})."
                    )
                elif near_any:
                    target = sorted(near_any, key=date_distance)[0]
                    match_note = (
                        "Matched by platform and total with 1–2p rounding; "
                        f"sheet date differs (order dated {target.get('order_date')})."
                    )
        if target is None:
            row["status"] = "error"
            row["message"] = (
                "No unmatched order found for "
                f"{order_date or '?'} · {data.get('platform') or '?'} · "
                f"{wanted_total / 100:.2f}."
            )
            counts["error"] += 1
            continue
        order_id = int(target["id"])
        used.add(order_id)
        row["order_id"] = order_id
        data["order_id"] = order_id
        data["matched_name"] = target.get("name") or ""
        data["matched_total_cents"] = int(target.get("total_cents") or 0)
        data["matched_gross_cents"] = int(
            target.get("gross_total_cents") or target.get("total_cents") or 0
        )
        row["status"] = "ok"
        row["message"] = match_note
        counts["ok"] += 1
    parsed["counts"] = counts
    parsed["matched_order_ids"] = used
    return parsed


def mark_financial_matches(
    parsed: dict,
    existing_orders: list[dict] | None = None,
    matched_order_ids: set[int] | None = None,
) -> dict:
    """Match Shopify financial export rows to existing orders without creating orders."""
    used = set(matched_order_ids or set())
    orders = [dict(order) for order in (existing_orders or [])]
    counts = {"total": len(parsed["rows"]), "ok": 0, "duplicate": 0, "error": 0}

    for row in parsed["rows"]:
        row["status"] = "error"
        if row["errors"]:
            row["message"] = "; ".join(row["errors"] + row.get("warnings", []))
            counts["error"] += 1
            continue
        data = row["data"]
        wanted_name = _normalize_order_name(data.get("name"))
        candidates = [
            order
            for order in orders
            if str(order.get("platform") or "").strip().casefold() == "shopify"
            and _normalize_order_name(order.get("name")) == wanted_name
        ]
        if not candidates:
            row["message"] = (
                f"No matching Shopify order for {data.get('name') or '?'} — "
                "import the Shopify orders CSV first."
            )
            counts["error"] += 1
            continue
        if all(int(order.get("id") or 0) in used for order in candidates):
            row["status"] = "duplicate"
            row["message"] = "This order is already matched in this batch."
            counts["duplicate"] += 1
            continue
        target = next(
            order for order in candidates if int(order.get("id") or 0) not in used
        )
        order_id = int(target["id"])
        new_total = int(data.get("total_sales_cents") or 0)
        old_effective = order_effective_cents(target)
        data["order_id"] = order_id
        data["matched_name"] = target.get("name") or ""
        data["matched_total_cents"] = old_effective
        data["matched_gross_cents"] = int(
            target.get("gross_total_cents") or target.get("total_cents") or 0
        )
        if old_effective == new_total:
            row["status"] = "duplicate"
            row["message"] = (
                f"Already matches Shopify total sales ({new_total / 100:.2f})."
            )
            counts["duplicate"] += 1
            continue
        data["old_effective_cents"] = old_effective
        row["status"] = "ok"
        row["message"] = (
            f"Updates turnover from {old_effective / 100:.2f} to {new_total / 100:.2f}."
        )
        counts["ok"] += 1
        used.add(order_id)
    parsed["counts"] = counts
    parsed["matched_order_ids"] = used
    return parsed


def mark_duplicates(
    parsed: dict,
    existing_orders: list[dict] | None = None,
    existing_expenses: list[dict] | None = None,
    existing_payments: list[dict] | None = None,
) -> dict:
    """Annotate parsed rows as ok / duplicate / error and add counts."""
    counts = {"total": len(parsed["rows"]), "ok": 0, "duplicate": 0, "error": 0}
    if parsed["kind"] == "payments":
        existing_rows = [dict(row) for row in (existing_payments or [])]
        existing_fps = {
            row.get("fingerprint")
            for row in existing_rows
            if row.get("fingerprint")
        }
        existing_identity: dict[tuple, dict] = {}
        manual_payouts: dict[tuple, dict] = {}
        existing_currencies = {
            _payment_text(row.get("currency")).upper()
            for row in existing_rows
            if _payment_text(row.get("currency"))
        }
        allowed_currencies = set(existing_currencies)
        for item in existing_rows:
            for key in payment_identity_keys(item):
                existing_identity.setdefault(key, item)
            if (
                (_payment_text(item.get("kind")) or payment_kind_from_text(item.get("kind")))
                == "payout"
                and not item.get("fingerprint")
            ):
                date_value = _payment_text(
                    item.get("payment_date") or item.get("date")
                )
                platform = _payment_text(item.get("platform"))
                net = int(item.get("net_cents") or 0)
                if platform and date_value:
                    manual_payouts.setdefault(("manual-payout", platform, date_value, net), item)
        occurrences: dict[str, int] = defaultdict(int)
        seen_identity: set[tuple] = set()
        for row in parsed["rows"]:
            if row["errors"]:
                row["status"] = "error"
                row["message"] = "; ".join(row["errors"] + row.get("warnings", []))
                counts["error"] += 1
                continue
            data = row["data"]
            currency = _payment_text(data.get("currency")).upper()
            if currency:
                if allowed_currencies and currency not in allowed_currencies:
                    row["status"] = "error"
                    row["errors"] = list(row.get("errors", [])) + [
                        f"Currency {currency} does not match the ledger currency "
                        f"({', '.join(sorted(allowed_currencies))}); mixed currencies "
                        "are not supported."
                    ]
                    row["message"] = "; ".join(
                        row["errors"] + row.get("warnings", [])
                    )
                    counts["error"] += 1
                    continue
                if not allowed_currencies:
                    allowed_currencies.add(currency)
            base = payment_base_key(data)
            occurrences[base] += 1
            fingerprint = payment_fingerprint(data, occurrences[base])
            row["fingerprint"] = fingerprint
            if fingerprint in existing_fps:
                row["status"] = "duplicate"
                row["message"] = "Already in the ledger"
                counts["duplicate"] += 1
                continue
            kind = _payment_text(data.get("kind"))
            if kind not in PAYMENT_KINDS:
                kind = payment_kind_from_text(data.get("kind"))
            identity_keys = payment_identity_keys(data)
            matched = next(
                (existing_identity[key] for key in identity_keys if key in existing_identity),
                None,
            )
            if matched is None and kind == "payout":
                date_value = _payment_text(
                    data.get("payment_date") or data.get("date")
                )
                platform = _payment_text(data.get("platform"))
                net = int(data.get("net_cents") or 0)
                if platform and date_value:
                    matched = manual_payouts.get(
                        ("manual-payout", platform, date_value, net)
                    )
            if matched is not None:
                if kind == "payout":
                    old_status = _payment_text(matched.get("status"))
                    new_status = _payment_text(data.get("status"))
                    row["status"] = "ok"
                    row["update_payment_id"] = int(matched.get("id") or 0)
                    if old_status != new_status:
                        row["message"] = (
                            f"Updates existing payout status from "
                            f"{matched.get('status') or 'blank'} to "
                            f"{data.get('status') or 'blank'}."
                        )
                    else:
                        row["message"] = "Updates existing payout details."
                    counts["ok"] += 1
                    seen_identity.update(identity_keys)
                    continue
                row["status"] = "duplicate"
                row["message"] = (
                    "Already in the ledger (matched by platform and reference)."
                )
                counts["duplicate"] += 1
                continue
            if identity_keys and identity_keys & seen_identity:
                row["status"] = "duplicate"
                row["message"] = "Duplicate row in this CSV"
                counts["duplicate"] += 1
                continue
            seen_identity.update(identity_keys)
            row["status"] = "ok"
            row["message"] = "; ".join(row.get("warnings", []))
            counts["ok"] += 1
        parsed["counts"] = counts
        return parsed

    existing_keys: set[tuple] = set()
    existing_order_lookup: dict[tuple, dict] = {}
    if parsed["kind"] == "orders":
        for order in existing_orders or []:
            keys = order_dedupe_keys(order)
            existing_keys.update(keys)
            for key in keys:
                existing_order_lookup.setdefault(key, order)
    else:
        for expense in existing_expenses or []:
            existing_keys.update(expense_dedupe_keys(expense))
    seen_file_keys: set[tuple] = set()
    for row in parsed["rows"]:
        if row["errors"]:
            row["status"] = "error"
            row["message"] = "; ".join(row["errors"] + row.get("warnings", []))
            counts["error"] += 1
            continue
        data = row["data"]
        keys = (
            order_dedupe_keys(data)
            if parsed["kind"] == "orders"
            else expense_dedupe_keys(data)
        )
        duplicate_reason = None
        if keys and keys & seen_file_keys:
            duplicate_reason = "Duplicate row in this CSV"
        elif keys and keys & existing_keys:
            matched = next(
                (
                    existing_order_lookup[key]
                    for key in keys
                    if key in existing_order_lookup
                ),
                None,
            )
            if (
                parsed["kind"] == "orders"
                and matched is not None
                and order_effective_cents(matched) != order_effective_cents(data)
            ):
                old_effective = order_effective_cents(matched)
                new_effective = order_effective_cents(data)
                row["status"] = "ok"
                row["update_order_id"] = int(matched.get("id") or 0)
                row["message"] = (
                    f"Updates existing order turnover from {old_effective / 100:.2f} "
                    f"to {new_effective / 100:.2f}."
                )
                counts["ok"] += 1
                seen_file_keys.update(keys)
                continue
            duplicate_reason = "Already in the ledger"
        if duplicate_reason:
            row["status"] = "duplicate"
            row["message"] = duplicate_reason
            counts["duplicate"] += 1
            continue
        row["status"] = "ok"
        row["message"] = "; ".join(row.get("warnings", []))
        counts["ok"] += 1
        seen_file_keys.update(keys)
    parsed["counts"] = counts
    return parsed
