"""Landing page and demo-only pages."""
import re
import shutil
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, redirect, render_template, session, url_for

import db as dbm
import services as S

bp = Blueprint("public", __name__)


@bp.get("/")
def landing():
    year = S.latest_year()
    return render_template("landing.html", year=year, deadline=S.deadline_for(year) if year else None)


def _demo_only():
    if not current_app.config["DEMO_MODE"]:
        abort(404)


@bp.get("/dev/mailbox")
def mailbox():
    _demo_only()
    url_re = re.compile(r"(https?://\S+)")
    emails = []
    for m in S.conn().execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 150"):
        parts = [(p, bool(url_re.fullmatch(p))) for p in url_re.split(m["body"]) if p]
        emails.append({"m": m, "parts": parts})
    return render_template("mailbox.html", emails=emails)


@bp.post("/dev/reset")
def reset():
    _demo_only()
    name, _ = S.current_admin()
    if not name:
        abort(403)
    dbm.close_db()
    dbm.reset_db(current_app.config["DATABASE"])
    shutil.rmtree(current_app.config["PDF_DIR"], ignore_errors=True)
    Path(current_app.config["PDF_DIR"]).mkdir(parents=True, exist_ok=True)
    S.limiter().reset()
    session.clear()
    flash("All demo data cleared.", "success")
    return redirect(url_for("public.landing"))
