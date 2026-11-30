"""Reads Karl's recipient file (CSV or Excel) into clean rows.

Expected columns (friendly names like "User ID" or "Sales Rep" also work):
  user_id, name, email, payout_total, rep_name, rep_email

If the same User ID appears on several rows (one row per payout), the rows
are added together into one payout total for the year.

Files with SSN/TIN or card-number columns are rejected outright.
"""
from __future__ import annotations

import csv
import io
import re

REQUIRED = ["user_id", "name", "email", "payout_total", "rep_name", "rep_email"]

ALIASES = {
    "user_id": "user_id", "userid": "user_id", "user": "user_id", "recipient_id": "user_id", "id": "user_id",
    "name": "name", "user_name": "name", "username": "name", "recipient_name": "name", "full_name": "name",
    "email": "email", "email_address": "email", "recipient_email": "email",
    "payout_total": "payout_total", "payout": "payout_total", "spiff_payout": "payout_total",
    "spiff_payout_record": "payout_total", "amount": "payout_total", "payout_amount": "payout_total",
    "rep_name": "rep_name", "sales_rep": "rep_name", "assigned_sales_rep": "rep_name",
    "assigned_apollo_sales_representative": "rep_name", "sales_representative": "rep_name",
    "rep_email": "rep_email", "sales_rep_email": "rep_email", "sales_representative_email": "rep_email",
}

FORBIDDEN = re.compile(r"(^|_)(ssn|tin|itin|ein|pan)(_|$)|social|tax_?id|card|account_?num|routing")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ImportError_(Exception):
    pass


def _norm_header(h) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(h or "").strip().lower()).strip("_")


def _read_rows(filename: str, data: bytes) -> tuple[list[str], list[list]]:
    name = filename.lower()
    if name.endswith(".csv"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ImportError_("Save the CSV as UTF-8 and try again.")
        rows = list(csv.reader(io.StringIO(text)))
    elif name.endswith(".xlsx"):
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise ImportError_("Excel support isn't installed. In the terminal run: "
                               "pip install -r requirements.txt  (or upload sample_recipients.csv instead).")
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            raise ImportError_("That Excel file couldn't be opened.")
        rows = [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    else:
        raise ImportError_("Upload a .csv or .xlsx file.")
    rows = [r for r in rows if any(c not in (None, "") for c in r)]
    if not rows:
        raise ImportError_("The file is empty.")
    return [_norm_header(h) for h in rows[0]], rows[1:]


def parse(filename: str, data: bytes) -> tuple[dict[str, dict], list[str]]:
    """Returns ({user_id: record}, problems)."""
    headers, body = _read_rows(filename, data)
    bad = [h for h in headers if FORBIDDEN.search(h)]
    if bad:
        raise ImportError_("This file has tax ID or card-number columns "
                           f"({', '.join(bad)}). Remove them: the import must never include those.")
    mapped = [ALIASES.get(h) for h in headers]
    missing = [c for c in REQUIRED if c not in mapped]
    if missing:
        raise ImportError_(f"Missing column(s): {', '.join(missing)}. Download the template to see the format.")

    records: dict[str, dict] = {}
    problems: list[str] = []
    for line_no, raw in enumerate(body, start=2):
        row = {}
        for key, value in zip(mapped, raw):
            if key:
                row[key] = "" if value is None else str(value).strip()
        uid = row.get("user_id", "")
        if uid.endswith(".0") and uid[:-2].isdigit():  # Excel numbers
            uid = uid[:-2]
        try:
            amount = float(row.get("payout_total", "").replace("$", "").replace(",", "") or 0)
        except ValueError:
            problems.append(f"row {line_no}: payout isn't a number")
            continue
        if not uid or not row.get("name") or not EMAIL_RE.match(row.get("email", "")):
            problems.append(f"row {line_no}: needs a User ID, name and valid email")
            continue
        if row.get("rep_email") and not EMAIL_RE.match(row["rep_email"]):
            problems.append(f"row {line_no}: sales rep email isn't valid")
            continue
        rec = records.get(uid)
        if rec:
            rec["payout_total"] += amount
            rec["payout_count"] += 1
        else:
            records[uid] = {
                "user_id": uid, "name": row["name"], "email": row["email"].lower(),
                "payout_total": amount, "payout_count": 1,
                "rep_name": row.get("rep_name", ""), "rep_email": row.get("rep_email", "").lower(),
            }
    return records, problems


TEMPLATE_CSV = ",".join(REQUIRED) + "\nSP-10001,Jane Example,jane@example.com,1250.00,Rep Name,rep@example.com\n"
