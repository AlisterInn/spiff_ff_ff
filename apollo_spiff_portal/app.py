"""Apollo SPIFF Tax Portal — Phase 1 demo.

Run:   python app.py      then open http://127.0.0.1:5000

Pages are split into three files:
  routes_public.py   landing page, demo mailbox
  routes_account.py  recipient registration, login (+ email code), W-9, dashboard
  routes_admin.py    Finance dashboard: import, emails, review, approve, audit
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from flask import Flask, Response, render_template, request, session, abort

import config
import db as dbm
import security
import services as S


class RedactCodes(logging.Filter):
    """Belt and braces: keep anything that looks like a 6-digit code or SSN out of logs."""
    pattern = re.compile(r"\b\d{3}-?\d{2}-?\d{4}\b|\b\d{6}\b")

    def filter(self, record):
        record.msg = self.pattern.sub("[redacted]", str(record.msg))
        return True


def create_app(overrides: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config.Config)
    if app.config["DEMO_MODE"]:
        # Demos involve a lot of retrying: don't let the security limits get in the way.
        app.config.update(CODE_MAX_PER_HOUR=100, CODE_RESEND_COOLDOWN_SECONDS=5)
    if overrides:
        app.config.update(overrides)

    inst = Path(app.config["INSTANCE_DIR"])
    (inst / "pdfs").mkdir(parents=True, exist_ok=True)
    app.config["DATABASE"] = str(inst / "portal.db")
    app.config["PDF_DIR"] = str(inst / "pdfs")
    app.secret_key = security.load_or_create_secret(inst / "secret_key")
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=app.config["SECURE_COOKIES"],
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
    )
    app.extensions["cipher"] = security.FieldCipher(security.load_or_create_fernet_key(inst / "field_key"))
    app.extensions["limiter"] = security.RateLimiter()
    dbm.init_app(app)
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("werkzeug").addFilter(RedactCodes())

    from routes_account import bp as account_bp
    from routes_admin import bp as admin_bp
    from routes_public import bp as public_bp
    app.register_blueprint(public_bp)
    app.register_blueprint(account_bp)
    app.register_blueprint(admin_bp)

    @app.before_request
    def check_csrf():
        if request.method == "POST" and not security.csrf_ok(session, request.form.get("csrf_token")):
            abort(400, "This form expired. Go back, refresh the page and try again.")

    @app.after_request
    def security_headers(resp: Response):
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'none'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if app.config["SECURE_COOKIES"]:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if not request.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.template_filter("slug")
    def slug(value):
        return re.sub(r"[^a-z0-9]+", "-", str(value).lower()).strip("-")

    @app.template_filter("money")
    def money(value):
        return f"${value:,.2f}"

    @app.template_filter("when")
    def when(value):
        return (value or "")[:16].replace("T", " ")

    @app.context_processor
    def inject():
        name, user = S.current_admin()
        return {
            "company": app.config["COMPANY_NAME"],
            "support_email": app.config["SUPPORT_EMAIL"],
            "demo_mode": app.config["DEMO_MODE"],
            "csrf_token": lambda: security.csrf_token(session),
            "admin_name": name,
            "admin_user": user,
            "signed_in_recipient": bool(session.get("account_id")),
            "mask_tin": security.mask_tin,
        }

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(429)
    def http_error(err):
        messages = {403: "You don't have permission to do that.", 404: "We couldn't find that page.",
                    413: "That file is too large (5 MB maximum).",
                    429: "Too many attempts. Please wait a few minutes and try again."}
        msg = messages.get(err.code) or getattr(err, "description", "") or "Something went wrong."
        return render_template("error.html", code=err.code, message=msg), err.code

    return app


if __name__ == "__main__":
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        print("\n  WARNING: Excel support missing. Run:  pip install -r requirements.txt\n")
    application = create_app()
    print("\n  Apollo SPIFF Tax Portal (demo) running at http://127.0.0.1:5000")
    print("  Finance sign-in: 'finance' or 'coordinator', password 'demo-admin'\n")
    application.run(host="127.0.0.1", port=5000, debug=False)  # never expose the debugger
