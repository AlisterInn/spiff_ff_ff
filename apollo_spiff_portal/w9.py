"""Form W-9 fields, validation and the signed PDF record.

Mirrors Form W-9 (Rev. March 2024). Have the tax team confirm the wording
whenever the IRS revises the form.
"""
from __future__ import annotations

import io
import re
from datetime import datetime

from reportlab.lib.pagesizes import LETTER
from reportlab.lib.units import inch
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

TAX_CLASSES = [
    ("individual", "Individual/sole proprietor"),
    ("c_corp", "C corporation"),
    ("s_corp", "S corporation"),
    ("partnership", "Partnership"),
    ("trust", "Trust/estate"),
    ("llc", "Limited liability company (LLC)"),
    ("other", "Other"),
]
TAX_CLASS_LABELS = dict(TAX_CLASSES)

LLC_CLASSES = [("C", "C corporation"), ("S", "S corporation"), ("P", "Partnership")]
LLC_CLASS_LABELS = dict(LLC_CLASSES)

EXEMPT_PAYEE_CODES = [str(n) for n in range(1, 14)]
FATCA_CODES = list("ABCDEFGHIJKLM")

US_STATES = [
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL",
    "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE",
    "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD",
    "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "AS", "GU", "MP", "PR", "VI",
]

ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")

CERTIFICATION_ITEMS = [
    "The number shown on this form is my correct taxpayer identification number "
    "(or I am waiting for a number to be issued to me); and",
    "I am not subject to backup withholding because (a) I am exempt from backup "
    "withholding, or (b) I have not been notified by the Internal Revenue Service (IRS) "
    "that I am subject to backup withholding as a result of a failure to report all "
    "interest or dividends, or (c) the IRS has notified me that I am no longer subject "
    "to backup withholding; and",
    "I am a U.S. citizen or other U.S. person; and",
    "The FATCA code(s) entered on this form (if any) indicating that I am exempt from "
    "FATCA reporting is correct.",
]


def digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def ssn_is_valid(d: str) -> bool:
    if len(d) != 9:
        return False
    area, group, serial = d[:3], d[3:5], d[5:]
    if area in ("000", "666") or area.startswith("9"):
        return False
    return group != "00" and serial != "0000"


def ein_is_valid(d: str) -> bool:
    return len(d) == 9 and d[:2] != "00" and d != "0" * 9


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def validate(form) -> tuple[dict, dict]:
    """Check a submitted W-9. Returns (clean_values, errors_by_field)."""
    get = lambda k: (form.get(k) or "").strip()
    errors: dict[str, str] = {}
    clean: dict = {}

    clean["legal_name"] = get("legal_name")
    if not clean["legal_name"]:
        errors["legal_name"] = "Enter your name as shown on your income tax return."
    elif len(clean["legal_name"]) > 100:
        errors["legal_name"] = "Keep this under 100 characters."

    clean["business_name"] = get("business_name")[:100]

    clean["tax_class"] = get("tax_class")
    if clean["tax_class"] not in TAX_CLASS_LABELS:
        errors["tax_class"] = "Choose a federal tax classification."

    clean["llc_class"] = get("llc_class") if clean["tax_class"] == "llc" else ""
    if clean["tax_class"] == "llc" and clean["llc_class"] not in LLC_CLASS_LABELS:
        errors["llc_class"] = "Choose the LLC's tax classification (C, S or P)."

    clean["other_class"] = get("other_class")[:60] if clean["tax_class"] == "other" else ""
    if clean["tax_class"] == "other" and not clean["other_class"]:
        errors["other_class"] = "Describe the classification."

    clean["foreign_partners"] = bool(form.get("foreign_partners")) and clean["tax_class"] in (
        "partnership", "trust", "llc")

    clean["exempt_payee_code"] = get("exempt_payee_code")
    clean["fatca_code"] = get("fatca_code").upper()
    if clean["exempt_payee_code"] and clean["exempt_payee_code"] not in EXEMPT_PAYEE_CODES:
        errors["exempt_payee_code"] = "Exempt payee code must be 1 to 13."
    if clean["fatca_code"] and clean["fatca_code"] not in FATCA_CODES:
        errors["fatca_code"] = "FATCA code must be a letter from A to M."
    if clean["tax_class"] == "individual" and (clean["exempt_payee_code"] or clean["fatca_code"]):
        errors["exempt_payee_code"] = "Exemption codes apply only to certain entities, not individuals."

    clean["address"] = get("address")
    if not clean["address"]:
        errors["address"] = "Enter your street address."
    clean["city"] = get("city")
    if not clean["city"]:
        errors["city"] = "Enter your city."
    clean["state"] = get("state").upper()
    if clean["state"] not in US_STATES:
        errors["state"] = "Choose a state."
    clean["zip"] = get("zip")
    if not ZIP_RE.match(clean["zip"]):
        errors["zip"] = "Enter a 5-digit ZIP code (or ZIP+4)."

    clean["tin_type"] = get("tin_type")
    tin = digits(form.get("tin"))
    tin_confirm = digits(form.get("tin_confirm"))
    if clean["tin_type"] not in ("ssn", "ein"):
        errors["tin"] = "Choose SSN or EIN."
    elif clean["tin_type"] == "ssn" and not ssn_is_valid(tin):
        errors["tin"] = "Enter a valid 9-digit Social Security number."
    elif clean["tin_type"] == "ein" and not ein_is_valid(tin):
        errors["tin"] = "Enter a valid 9-digit Employer Identification Number."
    elif tin != tin_confirm:
        errors["tin_confirm"] = "The two numbers don't match."
    if (clean["tin_type"] == "ssn" and clean["tax_class"] in
            ("c_corp", "s_corp", "partnership", "trust", "llc")):
        errors["tin"] = "Businesses and trusts must provide an EIN."
    clean["tin"] = tin

    clean["backup_withholding"] = bool(form.get("backup_withholding"))

    if not form.get("certify"):
        errors["certify"] = "You must confirm the certification to submit."
    clean["signer_name"] = get("signer_name")
    if not clean["signer_name"]:
        errors["signer_name"] = "Type your full name to sign."
    elif clean["tax_class"] == "individual" and _norm(clean["signer_name"]) != _norm(clean["legal_name"]):
        errors["signer_name"] = "Your signature must match the name on line 1."

    return clean, errors


# ---------------------------------------------------------------- PDF

def build_pdf(data: dict, *, company: str, revision: str, signed_at: datetime,
              signer_ip: str, user_id: str) -> bytes:
    """Create the signed electronic W-9 record (the 'hard copy' the IRS can request)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=LETTER)
    width, height = LETTER
    left, right = 0.8 * inch, width - 0.8 * inch
    y = height - 0.8 * inch

    def line(text, size=10, bold=False, gap=14, indent=0):
        nonlocal y
        font = "Helvetica-Bold" if bold else "Helvetica"
        for part in simpleSplit(text, font, size, right - left - indent):
            c.setFont(font, size)
            c.drawString(left + indent, y, part)
            y -= gap

    def field(label, value):
        nonlocal y
        c.setFont("Helvetica", 8)
        c.setFillGray(0.4)
        c.drawString(left, y, label)
        c.setFillGray(0)
        y -= 12
        line(value or "—", size=11, gap=18)

    line(f"Form W-9 ({revision}) — Request for Taxpayer Identification Number and Certification",
         size=12, bold=True, gap=16)
    line(f"Electronic submission record collected by {company}. Recipient ID: {user_id}",
         size=9, gap=20)

    tax_class = TAX_CLASS_LABELS.get(data["tax_class"], data["tax_class"])
    if data["tax_class"] == "llc":
        tax_class += f" — tax classification: {data['llc_class']} ({LLC_CLASS_LABELS[data['llc_class']]})"
    if data["tax_class"] == "other":
        tax_class += f" — {data['other_class']}"

    tin_digits = data["tin"]
    tin_display = (f"{tin_digits[:3]}-{tin_digits[3:5]}-{tin_digits[5:]}" if data["tin_type"] == "ssn"
                   else f"{tin_digits[:2]}-{tin_digits[2:]}")

    field("1  Name (as shown on your income tax return)", data["legal_name"])
    field("2  Business name/disregarded entity name, if different from above", data["business_name"])
    field("3a Federal tax classification", tax_class)
    field("3b Foreign partners, owners, or beneficiaries", "Yes" if data["foreign_partners"] else "No")
    field("4  Exemptions — exempt payee code / FATCA code",
          f"{data['exempt_payee_code'] or '—'} / {data['fatca_code'] or '—'}")
    field("5  Address", data["address"])
    field("6  City, state, and ZIP code", f"{data['city']}, {data['state']} {data['zip']}")
    field("Part I  Taxpayer Identification Number",
          f"{'Social security number' if data['tin_type'] == 'ssn' else 'Employer identification number'}: {tin_display}")

    y -= 6
    line("Part II  Certification", size=11, bold=True, gap=16)
    line("Under penalties of perjury, I certify that:", size=10)
    for n, item in enumerate(CERTIFICATION_ITEMS, start=1):
        text = item
        if n == 2 and data["backup_withholding"]:
            text = "[CROSSED OUT BY PAYEE] " + item
        line(f"{n}. {text}", size=9, gap=12, indent=10)
    if data["backup_withholding"]:
        y -= 4
        line("The payee indicated they have been notified by the IRS that they are currently "
             "subject to backup withholding (item 2 crossed out).", size=9, bold=True, gap=12)

    y -= 10
    line(f"Signature of U.S. person: /s/ {data['signer_name']}  (electronic signature)", size=11, bold=True, gap=16)
    line(f"Signed: {signed_at.strftime('%Y-%m-%d %H:%M:%S UTC')}   IP address: {signer_ip or 'unknown'}",
         size=9, gap=12)
    line("Identity verified by single-use invite link and one-time code sent to the recipient's email.",
         size=9, gap=12)

    c.setFont("Helvetica", 7)
    c.setFillGray(0.5)
    c.drawString(left, 0.5 * inch,
                 "Electronic record of a Form W-9 submission. Contains a taxpayer identification number — "
                 "handle as confidential.")
    c.showPage()
    c.save()
    return buf.getvalue()
