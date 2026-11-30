"""Recipient pages: register, sign in (password + emailed code), reset password,
dashboard, W-9 form and 1099 delivery preference."""
from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request,
                   session, url_for)

import mail
import security
import services as S
import w9

bp = Blueprint("account", __name__)

STEP_MINUTES = 15  # how long a verified step stays valid (e.g. code -> choose password)


def _pending(key):
    """A {'uid':..., 'at':...} marker set after a code is verified, if still fresh."""
    p = session.get(key)
    if not p or S.utcnow() - S.parse(p["at"]) > timedelta(minutes=STEP_MINUTES):
        session.pop(key, None)
        return None
    return p


def _record_by_uid(uid):
    return S.conn().execute("SELECT * FROM recipients WHERE user_id=? COLLATE NOCASE ORDER BY year DESC LIMIT 1",
                            (uid,)).fetchone()


def _code_page(title, intro, action, resend, back, purpose):
    return render_template("code.html", title=title, intro=intro, action=action, resend=resend, back=back,
                           purpose=purpose)


def _limit(key, n=20, window=600):
    if not S.limiter().hit(f"{key}:{S.client_ip()}", n, window):
        abort(429)


# ================================================================ registration

@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        _limit("register", 10)
        uid = request.form.get("user_id", "").strip()
        email = request.form.get("email", "").strip().lower()
        rec = _record_by_uid(uid)
        S.clear(S.RECIPIENT_KEYS)
        if rec and rec["email"] == email:
            uid = rec["user_id"]
            if S.conn().execute("SELECT 1 FROM accounts WHERE user_id=?", (uid,)).fetchone():
                mail.already_registered(S.conn(), rec["email"], rec["name"])
                S.audit("recipient", "register_attempt_existing_account", rec["id"])
                demo_tip = f"Demo tip: {uid} already has an account, so no code was sent. Use Sign in instead."
            else:
                result = S.issue_code("register", uid, rec["email"], rec["name"])
                S.audit("recipient", "registration_started", rec["id"])
                demo_tip = None if result == "sent" else "Demo tip: " + S.SEND_MESSAGES[result][0]
        else:
            S.audit("anonymous", "registration_no_match", None, f"User ID entered: {uid[:40]}")
            demo_tip = None
        S.conn().commit()
        session["pending_register"] = uid
        # Same message either way, so the page doesn't reveal who is on the list.
        flash("If those details match our records, we've emailed you a 6-digit code.", "info")
        if S.cfg("DEMO_MODE") and demo_tip:
            flash(demo_tip, "error")
        elif S.cfg("DEMO_MODE") and not (rec and rec["email"] == email):
            # Demo-only help. The real site never says this, so attackers can't test who is on the list.
            if not S.conn().execute("SELECT 1 FROM recipients").fetchone():
                flash("Demo tip: no code was sent because no recipients are imported yet. Sign in as Finance "
                      "and import sample_recipients.xlsx first.", "error")
            else:
                flash("Demo tip: no code was sent because that User ID and email don't match the imported list. "
                      "Try SP-10021 with maria.gonzalez@example.com.", "error")
        return redirect(url_for(".register_verify"))
    return render_template("register.html", user_id=request.args.get("user_id", ""))


@bp.route("/register/verify", methods=["GET", "POST"])
def register_verify():
    uid = session.get("pending_register")
    if not uid:
        return redirect(url_for(".register"))
    if request.method == "POST":
        _limit("code", 30)
        result = S.check_code("register", uid, request.form.get("code"))
        S.conn().commit()
        if result == "ok":
            session.pop("pending_register", None)
            session["pending_register_ok"] = {"uid": uid, "at": S.iso(S.utcnow())}
            return redirect(url_for(".register_create"))
        flash(S.CODE_MESSAGES[result], "error")
    return _code_page("Confirm your email", "Enter the 6-digit code we emailed you to confirm your address.",
                      url_for(".register_verify"), url_for(".register_resend"), url_for(".register"), "register")


@bp.post("/register/resend")
def register_resend():
    uid = session.get("pending_register")
    if not uid:
        return redirect(url_for(".register"))
    rec = _record_by_uid(uid)
    has_account = S.conn().execute("SELECT 1 FROM accounts WHERE user_id=?", (uid,)).fetchone()
    result = S.issue_code("register", uid, rec["email"], rec["name"]) if rec and not has_account else "sent"
    S.conn().commit()
    flash(*S.SEND_MESSAGES[result])
    return redirect(url_for(".register_verify"))


@bp.route("/register/create", methods=["GET", "POST"])
def register_create():
    p = _pending("pending_register_ok")
    if not p:
        flash("That step timed out. Please start again.", "info")
        return redirect(url_for(".register"))
    rec = _record_by_uid(p["uid"])
    errors = {}
    if request.method == "POST":
        pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
        delivery = request.form.get("delivery")
        problem = security.password_problems(pw, pw2, rec["user_id"], S.cfg("PASSWORD_MIN_LENGTH"))
        if problem:
            errors["password"] = problem
        if delivery not in ("electronic", "paper"):
            errors["delivery"] = "Choose how you'd like to receive your Form 1099."
        if not errors:
            if S.conn().execute("SELECT 1 FROM accounts WHERE user_id=?", (rec["user_id"],)).fetchone():
                flash("You already have an account. Please sign in.", "info")
                return redirect(url_for(".login"))
            now = S.iso(S.utcnow())
            cur = S.conn().execute(
                """INSERT INTO accounts (user_id, email, password_hash, edelivery_consent, consent_updated_at, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (rec["user_id"], rec["email"], security.hash_password(pw), int(delivery == "electronic"), now, now))
            S.audit("recipient", "account_created", rec["id"],
                    "1099 delivery: " + ("electronic (consent given)" if delivery == "electronic" else "paper by mail"))
            S.sign_in_account(cur.lastrowid)
            S.conn().commit()
            flash("Your account is ready. Next, complete your W-9 below.", "success")
            return redirect(url_for(".dashboard"))
    return render_template("register_create.html", r=rec, errors=errors,
                           masked_email=security.mask_email(rec["email"]),
                           min_length=S.cfg("PASSWORD_MIN_LENGTH"), delivery=request.form.get("delivery"))


# ================================================================ sign in

@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        _limit("login", 20)
        ident = request.form.get("identifier", "").strip()
        pw = request.form.get("password", "")
        acct = S.conn().execute("SELECT * FROM accounts WHERE user_id=? COLLATE NOCASE OR email=? LIMIT 1",
                                (ident, ident.lower())).fetchone()
        rec = S.current_record(acct["user_id"]) if acct else None
        rid = rec["id"] if rec else None
        if acct and acct["locked_until"] and S.parse(acct["locked_until"]) > S.utcnow():
            S.audit("recipient", "login_blocked_locked", rid)
            S.conn().commit()
            flash(f"Too many failed sign-ins. Try again in {S.cfg('LOCKOUT_MINUTES')} minutes, "
                  "or reset your password.", "error")
            return render_template("login.html")
        if security.password_ok(acct["password_hash"] if acct else None, pw):
            S.clear(S.RECIPIENT_KEYS)
            session["pending_login"] = {"uid": acct["user_id"], "id": acct["id"], "at": S.iso(S.utcnow())}
            S.issue_code("login", acct["user_id"], acct["email"], rec["name"] if rec else acct["user_id"])
            S.audit("recipient", "password_ok_code_sent", rid)
            S.conn().commit()
            return redirect(url_for(".login_verify"))
        if acct:
            failed = acct["failed_logins"] + 1
            locked = (S.iso(S.utcnow() + timedelta(minutes=S.cfg("LOCKOUT_MINUTES")))
                      if failed >= S.cfg("MAX_FAILED_LOGINS") else None)
            S.conn().execute("UPDATE accounts SET failed_logins=?, locked_until=? WHERE id=?",
                             (0 if locked else failed, locked, acct["id"]))
            S.audit("recipient", "login_failed" + ("_now_locked" if locked else ""), rid)
        S.conn().commit()
        flash("That User ID/email and password don't match.", "error")
    return render_template("login.html")


@bp.route("/login/verify", methods=["GET", "POST"])
def login_verify():
    p = _pending("pending_login")
    if not p:
        return redirect(url_for(".login"))
    if request.method == "POST":
        _limit("code", 30)
        result = S.check_code("login", p["uid"], request.form.get("code"))
        if result == "ok":
            S.sign_in_account(p["id"])
            rec = S.current_record(p["uid"])
            S.audit("recipient", "signed_in", rec["id"] if rec else None)
            S.conn().commit()
            return redirect(url_for(".dashboard"))
        S.conn().commit()
        flash(S.CODE_MESSAGES[result], "error")
    return _code_page("Check your email", "For your security, enter the 6-digit code we just emailed you.",
                      url_for(".login_verify"), url_for(".login_resend"), url_for(".login"), "login")


@bp.post("/login/resend")
def login_resend():
    p = _pending("pending_login")
    if not p:
        return redirect(url_for(".login"))
    acct = S.conn().execute("SELECT * FROM accounts WHERE id=?", (p["id"],)).fetchone()
    rec = S.current_record(acct["user_id"])
    result = S.issue_code("login", acct["user_id"], acct["email"], rec["name"] if rec else acct["user_id"])
    S.conn().commit()
    flash(*S.SEND_MESSAGES[result])
    return redirect(url_for(".login_verify"))


@bp.post("/logout")
def logout():
    S.clear(S.RECIPIENT_KEYS)
    flash("You've signed out.", "info")
    return redirect(url_for("public.landing"))


# ================================================================ forgot password

@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        _limit("forgot", 10)
        uid = request.form.get("user_id", "").strip()
        email = request.form.get("email", "").strip().lower()
        acct = S.conn().execute("SELECT * FROM accounts WHERE user_id=? COLLATE NOCASE AND email=?",
                                (uid, email)).fetchone()
        S.clear(S.RECIPIENT_KEYS)
        if acct:
            uid = acct["user_id"]
            rec = S.current_record(uid)
            S.issue_code("reset", uid, acct["email"], rec["name"] if rec else uid)
            S.audit("recipient", "password_reset_requested", rec["id"] if rec else None)
            S.conn().commit()
        session["pending_reset"] = uid
        flash("If those details match an account, we've emailed you a 6-digit code.", "info")
        return redirect(url_for(".forgot_verify"))
    return render_template("forgot.html")


@bp.route("/forgot/verify", methods=["GET", "POST"])
def forgot_verify():
    uid = session.get("pending_reset")
    if not uid:
        return redirect(url_for(".forgot"))
    if request.method == "POST":
        _limit("code", 30)
        result = S.check_code("reset", uid, request.form.get("code"))
        S.conn().commit()
        if result == "ok":
            session.pop("pending_reset", None)
            session["pending_reset_ok"] = {"uid": uid, "at": S.iso(S.utcnow())}
            return redirect(url_for(".forgot_new"))
        flash(S.CODE_MESSAGES[result], "error")
    return _code_page("Reset your password", "Enter the 6-digit code we emailed you.",
                      url_for(".forgot_verify"), url_for(".forgot_resend"), url_for(".forgot"), "reset")


@bp.post("/forgot/resend")
def forgot_resend():
    uid = session.get("pending_reset")
    if not uid:
        return redirect(url_for(".forgot"))
    acct = S.conn().execute("SELECT * FROM accounts WHERE user_id=?", (uid,)).fetchone()
    result = "sent"
    if acct:
        rec = S.current_record(uid)
        result = S.issue_code("reset", uid, acct["email"], rec["name"] if rec else uid)
    S.conn().commit()
    flash(*S.SEND_MESSAGES[result])
    return redirect(url_for(".forgot_verify"))


@bp.route("/forgot/new", methods=["GET", "POST"])
def forgot_new():
    p = _pending("pending_reset_ok")
    if not p:
        return redirect(url_for(".forgot"))
    error = None
    if request.method == "POST":
        pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
        error = security.password_problems(pw, pw2, p["uid"], S.cfg("PASSWORD_MIN_LENGTH"))
        if not error:
            acct = S.conn().execute("SELECT * FROM accounts WHERE user_id=?", (p["uid"],)).fetchone()
            S.conn().execute("UPDATE accounts SET password_hash=?, failed_logins=0, locked_until=NULL WHERE id=?",
                             (security.hash_password(pw), acct["id"]))
            rec = S.current_record(p["uid"])
            mail.password_changed(S.conn(), acct["email"], rec["name"] if rec else p["uid"])
            S.audit("recipient", "password_changed", rec["id"] if rec else None)
            S.conn().commit()
            S.clear(S.RECIPIENT_KEYS)
            flash("Password changed. Please sign in.", "success")
            return redirect(url_for(".login"))
    return render_template("forgot_new.html", error=error, min_length=S.cfg("PASSWORD_MIN_LENGTH"))


# ================================================================ dashboard + W-9

def _signed_in():
    acct = S.current_account()
    if not acct:
        flash("Please sign in to continue.", "info")
    return acct


def _dashboard(acct, values=None, errors=None, code=200):
    rec = S.current_record(acct["user_id"])
    sub = S.latest_submission(rec["id"]) if rec else None
    return render_template(
        "dashboard.html", acct=acct, r=rec, sub=sub,
        deadline=S.deadline_for(rec["year"]) if rec else None,
        editable=bool(rec) and rec["status"] in S.OUTSTANDING,
        values=values or ({"legal_name": rec["name"]} if rec else {}), errors=errors or {},
        tax_classes=w9.TAX_CLASSES, llc_classes=w9.LLC_CLASSES, states=w9.US_STATES,
        revision=S.cfg("W9_REVISION"), certification=w9.CERTIFICATION_ITEMS,
        tax_labels=w9.TAX_CLASS_LABELS, S=S,
    ), code


@bp.get("/account")
def dashboard():
    acct = _signed_in()
    if not acct:
        return redirect(url_for(".login"))
    return _dashboard(acct)


@bp.post("/account/w9")
def submit_w9():
    acct = _signed_in()
    if not acct:
        return redirect(url_for(".login"))
    rec = S.current_record(acct["user_id"])
    if not rec or rec["status"] not in S.OUTSTANDING:
        flash("Your W-9 is already with Finance. Contact us if something needs to change.", "info")
        return redirect(url_for(".dashboard"))
    clean, errors = w9.validate(request.form)
    if errors:
        values = {k: v for k, v in clean.items() if k != "tin"}  # never send an SSN back to the browser
        return _dashboard(acct, values, errors, 400)

    now = S.utcnow()
    pdf = w9.build_pdf(clean, company=S.cfg("COMPANY_NAME"), revision=S.cfg("W9_REVISION"),
                       signed_at=now, signer_ip=S.client_ip(), user_id=rec["user_id"])
    pdf_name = f"{uuid.uuid4().hex}.pdf.enc"
    (Path(current_app.config["PDF_DIR"]) / pdf_name).write_bytes(S.cipher().encrypt_bytes(pdf))
    last4 = clean["tin"][-4:]
    S.conn().execute(
        """INSERT INTO submissions (recipient_id, legal_name, business_name, tax_class, llc_class, other_class,
           foreign_partners, exempt_payee_code, fatca_code, address, city, state, zip, tin_type, tin_encrypted,
           tin_last4, backup_withholding, signer_name, signed_at, signer_ip, signer_user_agent, pdf_file,
           form_revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (rec["id"], clean["legal_name"], clean["business_name"], clean["tax_class"], clean["llc_class"],
         clean["other_class"], int(clean["foreign_partners"]), clean["exempt_payee_code"], clean["fatca_code"],
         clean["address"], clean["city"], clean["state"], clean["zip"], clean["tin_type"],
         S.cipher().encrypt(clean["tin"]), last4, int(clean["backup_withholding"]), clean["signer_name"],
         S.iso(now), S.client_ip(), (request.user_agent.string or "")[:300], pdf_name, S.cfg("W9_REVISION")))
    S.set_status(rec["id"], S.SUBMITTED)
    masked = security.mask_tin(clean["tin_type"], last4)
    mail.submitted(S.conn(), rec, masked, now.strftime("%B %d, %Y"))
    S.audit("recipient", "w9_submitted", rec["id"], f"TIN {masked}")
    S.conn().commit()
    flash("Thank you. Your W-9 has been submitted and is now under review.", "success")
    return redirect(url_for(".dashboard"))


@bp.post("/account/delivery")
def delivery():
    acct = _signed_in()
    if not acct:
        return redirect(url_for(".login"))
    choice = request.form.get("delivery")
    if choice not in ("electronic", "paper"):
        abort(400)
    S.conn().execute("UPDATE accounts SET edelivery_consent=?, consent_updated_at=? WHERE id=?",
                     (int(choice == "electronic"), S.iso(S.utcnow()), acct["id"]))
    rec = S.current_record(acct["user_id"])
    S.audit("recipient", "1099_delivery_changed", rec["id"] if rec else None,
            "electronic (consent given)" if choice == "electronic" else "paper (consent withdrawn)")
    S.conn().commit()
    flash("Your 1099 delivery preference has been updated.", "success")
    return redirect(url_for(".dashboard"))
