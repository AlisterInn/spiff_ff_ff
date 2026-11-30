"""Finance dashboard: sign in (+ emailed code), import Karl's file, send invitations and
reminders, deadline escalation, review / approve W-9s, view TIN (role-limited), audit log."""
from __future__ import annotations

import re
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

from flask import (Blueprint, Response, abort, current_app, flash, redirect, render_template, request,
                   session, url_for)

import importer
import mail
import security
import services as S
import w9
from config import ADMIN_USERS

bp = Blueprint("admin", __name__, url_prefix="/admin")


def admin_required(role: str | None = None):
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            name, user = S.current_admin()
            if not name:
                return redirect(url_for(".login", next=request.path))
            if role and user["role"] != role:
                S.audit(name, "access_denied", kwargs.get("rid"), f"needs role {role}")
                S.conn().commit()
                abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return deco


def me():
    return S.current_admin()[0]


def _year():
    try:
        return int(request.values.get("year") or S.latest_year() or date.today().year)
    except ValueError:
        abort(400)


# ================================================================ sign in

@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if not S.limiter().hit(f"admin-login:{S.client_ip()}", 10, 600):
            abort(429)
        name = request.form.get("username", "").strip().lower()
        ok = name in ADMIN_USERS and security.same(request.form.get("password", ""), S.cfg("ADMIN_PASSWORD"))
        if ok:
            S.clear(S.ADMIN_KEYS)
            session["pending_admin"] = {"name": name, "at": S.iso(S.utcnow()),
                                        "next": request.args.get("next", "")}
            S.issue_code("admin", name, ADMIN_USERS[name]["email"], ADMIN_USERS[name]["display"])
            S.audit(name, "admin_password_ok_code_sent")
            S.conn().commit()
            return redirect(url_for(".verify"))
        S.audit(name or "unknown", "admin_login_failed")
        S.conn().commit()
        flash("Incorrect username or password.", "error")
    return render_template("admin_login.html", users=ADMIN_USERS)


@bp.route("/verify", methods=["GET", "POST"])
def verify():
    p = session.get("pending_admin")
    if not p or S.utcnow() - S.parse(p["at"]) > timedelta(minutes=15):
        return redirect(url_for(".login"))
    if request.method == "POST":
        result = S.check_code("admin", p["name"], request.form.get("code"))
        if result == "ok":
            S.clear(S.ADMIN_KEYS)
            session["admin"] = p["name"]
            session["admin_seen"] = S.iso(S.utcnow())
            S.audit(p["name"], "admin_signed_in")
            S.conn().commit()
            nxt = p.get("next") or ""
            return redirect(nxt if nxt.startswith("/admin") else url_for(".dashboard"))
        S.conn().commit()
        flash(S.CODE_MESSAGES[result], "error")
    return render_template("code.html", title="Finance sign-in: check your email",
                           intro="Enter the 6-digit code sent to your work email. "
                                 "(In production, company SSO handles this step.)",
                           action=url_for(".verify"), resend=url_for(".resend"), back=url_for(".login"),
                           purpose="admin")


@bp.post("/resend")
def resend():
    p = session.get("pending_admin")
    if not p:
        return redirect(url_for(".login"))
    result = S.issue_code("admin", p["name"], ADMIN_USERS[p["name"]]["email"], ADMIN_USERS[p["name"]]["display"])
    S.conn().commit()
    flash(*S.SEND_MESSAGES[result])
    return redirect(url_for(".verify"))


@bp.post("/logout")
def logout():
    name = me()
    if name:
        S.audit(name, "admin_signed_out")
        S.conn().commit()
    S.clear(S.ADMIN_KEYS)
    return redirect(url_for(".login"))


# ================================================================ dashboard

@bp.get("")
@admin_required()
def dashboard():
    year = _year()
    status = request.args.get("status", "")
    rep = request.args.get("rep", "")
    sql = """SELECT r.*, a.id AS account_id, a.edelivery_consent,
                    s.tin_last4 AS last4, s.tin_type
             FROM recipients r
             LEFT JOIN accounts a ON a.user_id = r.user_id
             LEFT JOIN submissions s ON s.id = (SELECT MAX(id) FROM submissions WHERE recipient_id = r.id)
             WHERE r.year = ?"""
    params: list = [year]
    if status in S.STATUSES:
        sql += " AND r.status = ?"
        params.append(status)
    if rep:
        sql += " AND r.rep_name = ?"
        params.append(rep)
    order = {S.ACTION: 0, S.SUBMITTED: 1, S.NOT_STARTED: 2, S.APPROVED: 3}
    rows = sorted(S.conn().execute(sql, params).fetchall(), key=lambda r: (order[r["status"]], r["name"]))

    counts = {s: 0 for s in S.STATUSES}
    for row in S.conn().execute("SELECT status, COUNT(*) n FROM recipients WHERE year=? GROUP BY status", (year,)):
        counts[row["status"]] = row["n"]
    registered = S.conn().execute(
        "SELECT COUNT(*) FROM recipients r JOIN accounts a ON a.user_id=r.user_id WHERE r.year=?", (year,)).fetchone()[0]
    reps = [r[0] for r in S.conn().execute(
        "SELECT DISTINCT rep_name FROM recipients WHERE year=? AND rep_name!='' ORDER BY rep_name", (year,))]
    years = [r[0] for r in S.conn().execute("SELECT year FROM campaigns ORDER BY year DESC")]
    return render_template(
        "admin_dashboard.html", rows=rows, counts=counts, total=sum(counts.values()), registered=registered,
        year=year, years=years, status=status, rep=rep, reps=reps, statuses=S.STATUSES,
        deadline=S.deadline_for(year), days_left=S.days_left(year), today=date.today().isoformat(),
        reminder_days=", ".join(map(str, S.cfg("REMINDER_DAYS"))))


@bp.get("/template.csv")
@admin_required()
def template():
    return Response(importer.TEMPLATE_CSV, mimetype="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="spiff_recipients_template.csv"'})


@bp.post("/import")
@admin_required()
def import_file():
    try:
        year = int(request.form.get("year", ""))
        deadline = date.fromisoformat(request.form.get("deadline", "")).isoformat()
    except ValueError:
        flash("Enter a valid tax year and deadline.", "error")
        return redirect(url_for(".dashboard"))
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a CSV or Excel file.", "error")
        return redirect(url_for(".dashboard", year=year))
    try:
        records, problems = importer.parse(f.filename, f.read())
    except importer.ImportError_ as exc:
        flash(str(exc), "error")
        return redirect(url_for(".dashboard", year=year))

    now = S.iso(S.utcnow())
    S.conn().execute("INSERT INTO campaigns (year, deadline, created_at) VALUES (?,?,?) "
                     "ON CONFLICT(year) DO UPDATE SET deadline=excluded.deadline", (year, deadline, now))
    added = updated = 0
    for rec in records.values():
        existing = S.conn().execute("SELECT id FROM recipients WHERE year=? AND user_id=?",
                                    (year, rec["user_id"])).fetchone()
        if existing:
            S.conn().execute(
                """UPDATE recipients SET name=?, email=?, payout_total=?, payout_count=?, rep_name=?, rep_email=?,
                   updated_at=? WHERE id=?""",
                (rec["name"], rec["email"], rec["payout_total"], rec["payout_count"], rec["rep_name"],
                 rec["rep_email"], now, existing["id"]))
            updated += 1
        else:
            S.conn().execute(
                """INSERT INTO recipients (year, user_id, name, email, payout_total, payout_count, rep_name,
                   rep_email, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (year, rec["user_id"], rec["name"], rec["email"], rec["payout_total"], rec["payout_count"],
                 rec["rep_name"], rec["rep_email"], now, now))
            added += 1
    S.audit(me(), "recipients_imported", None,
            f"{year} from {f.filename}: {added} added, {updated} updated, {len(problems)} skipped")
    S.conn().commit()
    flash(f"Imported {f.filename} for {year}: {added} added, {updated} updated.", "success")
    for p in problems[:10]:
        flash(f"Skipped {p}.", "error")
    return redirect(url_for(".dashboard", year=year))


# ================================================================ emails

def _outstanding(year):
    return S.conn().execute(
        f"SELECT * FROM recipients WHERE year=? AND status IN ({','.join('?' * len(S.OUTSTANDING))}) ORDER BY name",
        (year, *S.OUTSTANDING)).fetchall()


@bp.post("/invite")
@admin_required()
def invite():
    year = _year()
    deadline = S.deadline_for(year)
    sent = 0
    for r in _outstanding(year):
        if r["invited_at"] or S.conn().execute("SELECT 1 FROM accounts WHERE user_id=?", (r["user_id"],)).fetchone():
            continue
        mail.invitation(S.conn(), r, deadline)
        S.conn().execute("UPDATE recipients SET invited_at=? WHERE id=?", (S.iso(S.utcnow()), r["id"]))
        S.audit(me(), "invitation_sent", r["id"])
        sent += 1
    S.conn().commit()
    flash(f"Sent {sent} invitation(s)." if sent else "Everyone has already been invited.", "success")
    return redirect(url_for(".dashboard", year=year))


@bp.post("/remind")
@admin_required()
def remind_all():
    """Manual 'send a reminder now' to everyone who still owes a W-9."""
    year = _year()
    deadline, left = S.deadline_for(year), S.days_left(year)
    rows = _outstanding(year)
    for r in rows:
        mail.reminder(S.conn(), r, deadline, left)
        S.conn().execute("UPDATE recipients SET last_reminder_on=? WHERE id=?", (date.today().isoformat(), r["id"]))
        S.audit(me(), "reminder_sent_manual", r["id"])
    S.conn().commit()
    flash(f"Sent {len(rows)} reminder(s).", "success")
    return redirect(url_for(".dashboard", year=year))


def escalate(year, actor):
    """Deadline passed: email each recipient once, and each sales rep one combined list."""
    deadline = S.deadline_for(year)
    rows = [r for r in _outstanding(year) if not r["escalated_on"]]
    by_rep: dict[str, list] = {}
    for r in rows:
        mail.overdue(S.conn(), r, deadline)
        S.conn().execute("UPDATE recipients SET escalated_on=? WHERE id=?", (date.today().isoformat(), r["id"]))
        S.audit(actor, "overdue_escalated", r["id"], f"rep notified: {r['rep_name'] or 'none'}")
        if r["rep_email"]:
            by_rep.setdefault(r["rep_email"], []).append(r)
    for rep_email, items in by_rep.items():
        mail.rep_escalation(S.conn(), items[0]["rep_name"] or "there", rep_email, items, deadline)
    return len(rows), len(by_rep)


@bp.post("/daily-check")
@admin_required()
def daily_check():
    """What the scheduler runs every morning in production (EventBridge -> Lambda)."""
    year = _year()
    left = S.days_left(year)
    deadline = S.deadline_for(year)
    today = date.today().isoformat()
    if left is not None and left in S.cfg("REMINDER_DAYS"):
        n = 0
        for r in _outstanding(year):
            if r["last_reminder_on"] == today:
                continue
            mail.reminder(S.conn(), r, deadline, left)
            S.conn().execute("UPDATE recipients SET last_reminder_on=? WHERE id=?", (today, r["id"]))
            S.audit("scheduler", "reminder_sent", r["id"], f"{left} day(s) left")
            n += 1
        flash(f"Daily check: {left} day(s) to the deadline, so {n} reminder(s) sent.", "success")
    elif left is not None and left < 0:
        people, reps = escalate(year, "scheduler")
        flash(f"Daily check: deadline passed. {people} overdue recipient(s) emailed, {reps} sales rep(s) alerted.",
              "success")
    else:
        flash(f"Daily check: nothing due today ({left} day(s) to the deadline). Reminders go out "
              f"{', '.join(map(str, S.cfg('REMINDER_DAYS')))} days before; escalation starts the day after.", "info")
    S.conn().commit()
    return redirect(url_for(".dashboard", year=year))


@bp.post("/simulate-overdue")
@admin_required()
def simulate_overdue():
    if not S.cfg("DEMO_MODE"):
        abort(404)
    year = _year()
    people, reps = escalate(year, me() + " (demo: deadline simulated)")
    S.conn().commit()
    flash(f"Demo: treated the deadline as passed. {people} overdue recipient(s) emailed, "
          f"{reps} sales rep(s) alerted. See the Demo mailbox.", "success")
    return redirect(url_for(".dashboard", year=year))


# ================================================================ review

@bp.post("/approve-all")
@admin_required()
def approve_all():
    year = _year()
    rows = S.conn().execute("SELECT * FROM recipients WHERE year=? AND status=?", (year, S.SUBMITTED)).fetchall()
    for r in rows:
        _approve(r)
    S.conn().commit()
    flash(f"Approved {len(rows)} W-9(s).", "success")
    return redirect(url_for(".dashboard", year=year))


def _approve(r):
    sub = S.latest_submission(r["id"])
    S.conn().execute("UPDATE submissions SET reviewed_by=?, reviewed_at=? WHERE id=?",
                     (me(), S.iso(S.utcnow()), sub["id"]))
    S.set_status(r["id"], S.APPROVED)
    mail.approved(S.conn(), r)
    S.audit(me(), "w9_approved", r["id"])


def _recipient(rid):
    r = S.conn().execute("SELECT * FROM recipients WHERE id=?", (rid,)).fetchone()
    if not r:
        abort(404)
    return r


def _recipient_page(rid, revealed=None):
    r = _recipient(rid)
    acct = S.conn().execute("SELECT * FROM accounts WHERE user_id=?", (r["user_id"],)).fetchone()
    events = S.conn().execute("SELECT * FROM audit_events WHERE recipient_id=? ORDER BY id DESC LIMIT 60",
                              (rid,)).fetchall()
    return render_template("admin_recipient.html", r=r, acct=acct, sub=S.latest_submission(rid), events=events,
                           deadline=S.deadline_for(r["year"]), revealed=revealed,
                           tax_labels=w9.TAX_CLASS_LABELS, S=S)


@bp.get("/recipient/<int:rid>")
@admin_required()
def recipient(rid):
    S.audit(me(), "recipient_viewed", rid)
    S.conn().commit()
    return _recipient_page(rid)


@bp.post("/recipient/<int:rid>/approve")
@admin_required()
def approve(rid):
    r = _recipient(rid)
    if r["status"] != S.SUBMITTED:
        flash("Only submitted W-9s can be approved.", "error")
    else:
        _approve(r)
        S.conn().commit()
        flash(f"Approved. {r['name']} has been emailed.", "success")
    return redirect(url_for(".recipient", rid=rid))


@bp.post("/recipient/<int:rid>/action-required")
@admin_required()
def action_required(rid):
    r = _recipient(rid)
    reason = request.form.get("reason", "").strip()[:300]
    if not reason:
        flash("Tell the recipient what needs fixing.", "error")
        return redirect(url_for(".recipient", rid=rid))
    S.set_status(rid, S.ACTION, reason)
    mail.action_required(S.conn(), r, reason, S.deadline_for(r["year"]))
    S.audit(me(), "marked_action_required", rid, reason[:200])
    S.conn().commit()
    flash(f"Marked as Action required and emailed {r['name']}.", "success")
    return redirect(url_for(".recipient", rid=rid))


@bp.post("/recipient/<int:rid>/remind")
@admin_required()
def remind_one(rid):
    r = _recipient(rid)
    mail.reminder(S.conn(), r, S.deadline_for(r["year"]), S.days_left(r["year"]))
    S.audit(me(), "reminder_sent_manual", rid)
    S.conn().commit()
    flash(f"Reminder sent to {r['name']}.", "success")
    return redirect(url_for(".recipient", rid=rid))


@bp.post("/recipient/<int:rid>/reveal")
@admin_required(role="tin_viewer")
def reveal(rid):
    sub = S.latest_submission(rid)
    if not sub:
        abort(404)
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("Enter a reason for viewing the full TIN. It's recorded in the audit log.", "error")
        return redirect(url_for(".recipient", rid=rid))
    tin = S.cipher().decrypt(sub["tin_encrypted"])
    S.audit(me(), "full_tin_viewed", rid, f"reason: {reason[:200]}")
    S.conn().commit()
    shown = f"{tin[:3]}-{tin[3:5]}-{tin[5:]}" if sub["tin_type"] == "ssn" else f"{tin[:2]}-{tin[2:]}"
    return _recipient_page(rid, revealed=shown)


@bp.get("/recipient/<int:rid>/w9.pdf")
@admin_required(role="tin_viewer")
def w9_pdf(rid):
    r = _recipient(rid)
    sub = S.latest_submission(rid)
    if not sub:
        abort(404)
    data = S.cipher().decrypt_bytes((Path(current_app.config["PDF_DIR"]) / sub["pdf_file"]).read_bytes())
    S.audit(me(), "w9_pdf_downloaded", rid)
    S.conn().commit()
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", r["user_id"])
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="W9_{r["year"]}_{safe_id}.pdf"'})


@bp.get("/audit")
@admin_required()
def audit_log():
    events = S.conn().execute(
        """SELECT a.*, r.name AS recipient_name, r.user_id FROM audit_events a
           LEFT JOIN recipients r ON r.id = a.recipient_id ORDER BY a.id DESC LIMIT 400""").fetchall()
    return render_template("admin_audit.html", events=events)
