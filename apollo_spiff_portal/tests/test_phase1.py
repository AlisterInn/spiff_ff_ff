"""End-to-end tests for the Phase 1 demo.  Run:  python -m pytest -q"""
import re
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import create_app  # noqa: E402

SSN = "123-45-6789"
PASSWORD = "Tyres-and-Tax-2026!"


@pytest.fixture()
def app(tmp_path):
    return create_app({"INSTANCE_DIR": str(tmp_path), "TESTING": True, "SERVER_NAME": "localhost",
                       "ADMIN_PASSWORD": "pw", "CODE_RESEND_COOLDOWN_SECONDS": 0})


def q(app, sql, *args):
    c = sqlite3.connect(app.config["DATABASE"])
    c.row_factory = sqlite3.Row
    return c.execute(sql, args).fetchall()


def csrf(client, path):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def last_code(app, to):
    body = q(app, "SELECT body FROM outbox WHERE to_addr=? AND kind LIKE 'code_%' ORDER BY id DESC LIMIT 1", to)[0][0]
    return re.search(r"\b(\d{6})\b", body).group(1)


def admin_login(app, client, user="finance"):
    t = csrf(client, "/admin/login")
    client.post("/admin/login", data={"csrf_token": t, "username": user, "password": "pw"})
    email = {"finance": "finance.lead@example.com", "coordinator": "spiff.coordinator@example.com"}[user]
    t = csrf(client, "/admin/verify")
    r = client.post("/admin/verify", data={"csrf_token": t, "code": last_code(app, email)})
    assert r.status_code == 302 and r.headers["Location"].endswith("/admin")


def import_sample(app, admin, filename="sample_recipients.xlsx", deadline_days=7):
    t = csrf(admin, "/admin")
    with open(ROOT / filename, "rb") as fh:
        admin.post("/admin/import", data={"csrf_token": t, "year": "2026",
                                          "deadline": (date.today() + timedelta(days=deadline_days)).isoformat(),
                                          "file": (fh, filename)}, content_type="multipart/form-data")


def register(app, client, uid="SP-10021", email="maria.gonzalez@example.com", delivery="electronic"):
    t = csrf(client, "/register")
    client.post("/register", data={"csrf_token": t, "user_id": uid, "email": email})
    t = csrf(client, "/register/verify")
    r = client.post("/register/verify", data={"csrf_token": t, "code": last_code(app, email)})
    assert r.headers["Location"].endswith("/register/create")
    t = csrf(client, "/register/create")
    r = client.post("/register/create", data={"csrf_token": t, "password": PASSWORD, "password2": PASSWORD,
                                              "delivery": delivery})
    assert r.headers["Location"].endswith("/account")


def w9(token, **over):
    d = {"csrf_token": token, "legal_name": "Maria Gonzalez", "tax_class": "individual", "address": "12 Main St",
         "city": "Atlanta", "state": "GA", "zip": "30328", "tin_type": "ssn", "tin": SSN, "tin_confirm": SSN,
         "certify": "1", "signer_name": "Maria Gonzalez"}
    d.update(over)
    return d


def test_import_sums_payouts_and_rejects_tax_columns(app):
    admin = app.test_client()
    admin_login(app, admin)
    import_sample(app, admin)
    maria = q(app, "SELECT * FROM recipients WHERE user_id='SP-10021'")[0]
    assert maria["payout_total"] == 1850 and maria["payout_count"] == 3
    assert len(q(app, "SELECT * FROM recipients")) == 8

    t = csrf(admin, "/admin")
    import io
    bad = b"User ID,User Name,Email,SPIFF Payout,Assigned Sales Rep,Sales Rep Email,SSN\nX,Y,y@example.com,1,R,r@example.com,1\n"
    admin.post("/admin/import", data={"csrf_token": t, "year": "2026", "deadline": "2026-12-31",
                                      "file": (io.BytesIO(bad), "bad.csv")}, content_type="multipart/form-data")
    assert not q(app, "SELECT * FROM recipients WHERE user_id='X'")


def test_full_recipient_journey(app):
    admin, person = app.test_client(), app.test_client()
    admin_login(app, admin)
    import_sample(app, admin)
    t = csrf(admin, "/admin")
    admin.post("/admin/invite", data={"csrf_token": t, "year": "2026"})
    assert len(q(app, "SELECT * FROM outbox WHERE kind='invitation'")) == 8

    register(app, person)
    page = person.get("/account").get_data(as_text=True)
    assert "SP-10021" in page and "$1,850.00" in page and "3 payouts" in page
    assert q(app, "SELECT edelivery_consent FROM accounts")[0][0] == 1

    # invalid form: errors shown, SSN never echoed back
    t = csrf(person, "/account")
    r = person.post("/account/w9", data=w9(t, zip="ABC"))
    assert r.status_code == 400 and "6789" not in r.get_data(as_text=True)

    r = person.post("/account/w9", data=w9(t))
    assert r.headers["Location"].endswith("/account")
    rec = q(app, "SELECT * FROM recipients WHERE user_id='SP-10021'")[0]
    assert rec["status"] == "Submitted / Under review"
    sub = q(app, "SELECT * FROM submissions")[0]
    assert "123456789" not in sub["tin_encrypted"] and sub["tin_last4"] == "6789"
    assert not (Path(app.config["PDF_DIR"]) / sub["pdf_file"]).read_bytes().startswith(b"%PDF")
    page = person.get("/account").get_data(as_text=True)
    assert "***-**-6789" in page and "Form W-9 <small>" not in page  # form hidden after submit

    # Finance sends it back, recipient fixes it, Finance approves
    rid = rec["id"]
    t = csrf(admin, f"/admin/recipient/{rid}")
    admin.post(f"/admin/recipient/{rid}/action-required", data={"csrf_token": t, "reason": "Use your legal name"})
    assert "Use your legal name" in person.get("/account").get_data(as_text=True)
    t = csrf(person, "/account")
    person.post("/account/w9", data=w9(t, legal_name="Maria L Gonzalez", signer_name="Maria L Gonzalez"))
    t = csrf(admin, "/admin")
    admin.post("/admin/approve-all", data={"csrf_token": t, "year": "2026"})
    assert q(app, "SELECT status FROM recipients WHERE id=?", rid)[0][0] == "Approved"
    assert q(app, "SELECT * FROM outbox WHERE kind='approved' AND to_addr='maria.gonzalez@example.com'")

    # Finance lead can view the full SSN (with a reason) and download the PDF; both are logged
    t = csrf(admin, f"/admin/recipient/{rid}")
    assert SSN in admin.post(f"/admin/recipient/{rid}/reveal",
                             data={"csrf_token": t, "reason": "1099 prep"}).get_data(as_text=True)
    assert admin.get(f"/admin/recipient/{rid}/w9.pdf").data.startswith(b"%PDF")
    actions = {r[0] for r in q(app, "SELECT action FROM audit_events WHERE recipient_id=?", rid)}
    assert {"full_tin_viewed", "w9_pdf_downloaded", "w9_approved", "w9_submitted"} <= actions


def test_login_needs_password_and_email_code(app):
    admin, person = app.test_client(), app.test_client()
    admin_login(app, admin)
    import_sample(app, admin)
    register(app, person)
    person.post("/logout", data={"csrf_token": csrf(person, "/")})
    assert person.get("/account").status_code == 302

    t = csrf(person, "/login")
    r = person.post("/login", data={"csrf_token": t, "identifier": "SP-10021", "password": PASSWORD})
    assert r.headers["Location"].endswith("/login/verify")
    assert person.get("/account").status_code == 302  # password alone isn't enough
    t = csrf(person, "/login/verify")
    person.post("/login/verify", data={"csrf_token": t, "code": "000000"})
    assert person.get("/account").status_code == 302
    person.post("/login/verify", data={"csrf_token": t, "code": last_code(app, "maria.gonzalez@example.com")})
    assert person.get("/account").status_code == 200


def test_lockout_after_failed_passwords(app):
    admin, person = app.test_client(), app.test_client()
    admin_login(app, admin)
    import_sample(app, admin)
    register(app, person)
    other = app.test_client()
    t = csrf(other, "/login")
    for _ in range(5):
        other.post("/login", data={"csrf_token": t, "identifier": "SP-10021", "password": "wrong-password!!"})
    r = other.post("/login", data={"csrf_token": t, "identifier": "SP-10021", "password": PASSWORD})
    assert "Too many failed sign-ins" in r.get_data(as_text=True)


def test_registration_requires_email_on_file(app):
    admin, person = app.test_client(), app.test_client()
    admin_login(app, admin)
    import_sample(app, admin)
    t = csrf(person, "/register")
    r = person.post("/register", data={"csrf_token": t, "user_id": "SP-10021", "email": "attacker@example.com"},
                    follow_redirects=True)
    assert "If those details match" in r.get_data(as_text=True)  # same message, nothing revealed
    assert not q(app, "SELECT * FROM outbox WHERE to_addr='attacker@example.com'")
    assert not q(app, "SELECT * FROM outbox WHERE kind='code_register'")


def test_reminders_and_deadline_escalation(app):
    admin = app.test_client()
    admin_login(app, admin)
    import_sample(app, admin, deadline_days=3)
    t = csrf(admin, "/admin")
    admin.post("/admin/daily-check", data={"csrf_token": t, "year": "2026"})
    assert len(q(app, "SELECT * FROM outbox WHERE kind='reminder'")) == 8

    import_sample(app, admin, deadline_days=-1)  # re-import with a deadline in the past
    admin.post("/admin/daily-check", data={"csrf_token": t, "year": "2026"})
    assert len(q(app, "SELECT * FROM outbox WHERE kind='overdue'")) == 8
    reps = q(app, "SELECT * FROM outbox WHERE kind='rep_escalation'")
    assert len(reps) == 3 and all("$" not in r["body"] for r in reps)
    admin.post("/admin/daily-check", data={"csrf_token": t, "year": "2026"})  # no duplicates
    assert len(q(app, "SELECT * FROM outbox WHERE kind='overdue'")) == 8


def test_coordinator_cannot_see_full_tin(app):
    lead, coord, person = app.test_client(), app.test_client(), app.test_client()
    admin_login(app, lead)
    import_sample(app, lead)
    register(app, person)
    person.post("/account/w9", data=w9(csrf(person, "/account")))
    rid = q(app, "SELECT id FROM recipients WHERE user_id='SP-10021'")[0][0]
    admin_login(app, coord, "coordinator")
    t = csrf(coord, f"/admin/recipient/{rid}")
    assert coord.post(f"/admin/recipient/{rid}/reveal", data={"csrf_token": t, "reason": "x"}).status_code == 403
    assert coord.get(f"/admin/recipient/{rid}/w9.pdf").status_code == 403


def test_filters_and_security_headers(app):
    admin = app.test_client()
    admin_login(app, admin)
    import_sample(app, admin)
    page = admin.get("/admin?rep=Tom+Alvarez").get_data(as_text=True)
    assert "Michael Brown" in page and "Maria Gonzalez" not in page
    r = app.test_client().get("/")
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert app.test_client().post("/login", data={"identifier": "x", "password": "y"}).status_code == 400  # no CSRF
    assert app.test_client().get("/admin").status_code == 302
