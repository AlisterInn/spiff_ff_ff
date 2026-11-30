"""Email templates and sending.

Demo: emails are saved to the `outbox` table and shown on the Demo mailbox page.
Production: replace `send()` with Amazon SES. Templates stay the same.

Rules: no email ever contains an SSN/EIN, and sales reps never see payout amounts.
"""
from __future__ import annotations

from datetime import datetime, timezone

from flask import current_app, url_for


def send(conn, *, kind: str, to: str, subject: str, body: str):
    conn.execute("INSERT INTO outbox (ts, kind, to_addr, subject, body) VALUES (?,?,?,?,?)",
                 (datetime.now(timezone.utc).isoformat(timespec="seconds"), kind, to, subject, body))
    current_app.logger.info("email queued: kind=%s to=%s", kind, to)  # never log the body


def _co():
    return current_app.config["COMPANY_NAME"]


def _sig():
    return f"\n\nThank you,\n{_co()} Finance\n{current_app.config['SUPPORT_EMAIL']}\n"


def _portal():
    return url_for("public.landing", _external=True)


def invitation(conn, r, deadline):
    link = url_for("account.register", user_id=r["user_id"], _external=True)
    body = (
        f"Hi {r['name']},\n\n"
        f"{_co()} reports SPIFF payments to the IRS on Form 1099. To do that, we need a "
        "completed Form W-9 from you. It takes about 5 minutes.\n\n"
        f"1. Go to {link}\n"
        f"2. Register with your User ID: {r['user_id']}\n"
        "   and this email address. We'll email you a code to confirm it's you.\n"
        "3. Complete your W-9 online.\n\n"
        f"Deadline: {deadline}\n\n"
        "You'll also use this account to download your Form 1099 when it's ready."
        f"{_sig()}"
    )
    send(conn, kind="invitation", to=r["email"],
         subject=f"Action needed: register and submit your W-9 for {_co()} SPIFF payments", body=body)


CODE_PURPOSE_TEXT = {
    "register": "confirm your email and finish registering",
    "login": "finish signing in",
    "reset": "reset your password",
    "admin": "finish signing in to the Finance dashboard",
}


def code(conn, to, name, code_value, purpose):
    body = (
        f"Hi {name},\n\nUse this code to {CODE_PURPOSE_TEXT[purpose]}:\n\n    {code_value}\n\n"
        f"It expires in {current_app.config['CODE_TTL_MINUTES']} minutes. If you didn't request it, "
        f"ignore this email and consider changing your password.{_sig()}"
    )
    send(conn, kind=f"code_{purpose}", to=to, subject=f"Your {_co()} verification code: {code_value}", body=body)


def already_registered(conn, to, name):
    body = (f"Hi {name},\n\nSomeone tried to register an account with your details, but you "
            f"already have one. Sign in at {url_for('account.login', _external=True)}. "
            f"If you've forgotten your password, use 'Forgot password' on that page.{_sig()}")
    send(conn, kind="notice", to=to, subject=f"You already have a {_co()} SPIFF account", body=body)


def password_changed(conn, to, name):
    body = (f"Hi {name},\n\nYour password was just changed. If this wasn't you, contact "
            f"{current_app.config['SUPPORT_EMAIL']} straight away.{_sig()}")
    send(conn, kind="notice", to=to, subject="Your password was changed", body=body)


def submitted(conn, r, masked_tin, when):
    body = (f"Hi {r['name']},\n\nWe've received your Form W-9 ({when}).\n"
            f"Taxpayer ID on file: {masked_tin}\nStatus: Submitted / Under review\n\n"
            "Finance will review it and we'll email you if anything needs changing." + _sig())
    send(conn, kind="submitted", to=r["email"], subject="We've received your W-9", body=body)


def approved(conn, r):
    body = (f"Hi {r['name']},\n\nYour Form W-9 has been approved. Nothing else is needed from you "
            f"for now. We'll email you when your Form 1099 is ready.\n\nPortal: {_portal()}" + _sig())
    send(conn, kind="approved", to=r["email"], subject="Your W-9 has been approved", body=body)


def action_required(conn, r, reason, deadline):
    body = (f"Hi {r['name']},\n\nWe reviewed your Form W-9 and need you to update it:\n\n"
            f"    {reason}\n\nSign in at {url_for('account.login', _external=True)} to fix it.\n"
            f"Deadline: {deadline}" + _sig())
    send(conn, kind="action_required", to=r["email"], subject="Action required: please update your W-9", body=body)


def reminder(conn, r, deadline, days_left=None):
    when = (f"{days_left} day{'s' if days_left != 1 else ''} left" if days_left is not None and days_left >= 0
            else "reminder")
    body = (f"Hi {r['name']},\n\nWe still need your Form W-9 so we can report your SPIFF payments "
            f"correctly. Deadline: {deadline}.\n\n"
            f"Sign in or register (User ID {r['user_id']}) at {_portal()}" + _sig())
    send(conn, kind="reminder", to=r["email"], subject=f"Reminder ({when}): submit your W-9", body=body)


def overdue(conn, r, deadline):
    body = (f"Hi {r['name']},\n\nThe deadline to submit your Form W-9 was {deadline}, and we haven't "
            "received it yet. Please complete it as soon as possible. Without it, we may be required to "
            "apply backup withholding or report incomplete information to the IRS.\n\n"
            f"Sign in or register (User ID {r['user_id']}) at {_portal()}\n\n"
            "Your sales representative has also been asked to follow up with you." + _sig())
    send(conn, kind="overdue", to=r["email"], subject="Overdue: your W-9 is past the deadline", body=body)


def rep_escalation(conn, rep_name, rep_email, rows, deadline):
    lines = "\n".join(f"  - {x['name']} ({x['user_id']}): {x['status']}" for x in rows)
    body = (f"Hi {rep_name},\n\nThese SPIFF recipients you look after missed the {deadline} deadline "
            f"for their Form W-9:\n\n{lines}\n\nPlease follow up with them directly and ask them to "
            f"register or sign in at {_portal()}.\nDon't ask them to send tax details to you." + _sig())
    send(conn, kind="rep_escalation", to=rep_email,
         subject=f"Follow-up needed: {len(rows)} recipient(s) missed the W-9 deadline", body=body)
