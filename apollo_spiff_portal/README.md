# Apollo SPIFF Tax Portal: Phase 1 demo

A working practice version of the website from Karl's requirements (Phase 1:
collecting W-9s). It runs only on your laptop, with fake data.

**Never type a real SSN into the demo.** Use a made-up one, like `123-45-6789`.

---

## 1. Start it (one time setup, about 2 minutes)

You need Python 3.10 or newer. Open a terminal in this folder and run:

```
pip install -r requirements.txt
python app.py
```

Then open **http://127.0.0.1:5000** in your browser.
To stop it, press `Ctrl + C` in the terminal.

## 2. The idea in one picture

```
Karl's Excel file ──► Finance imports it ──► "Send invitations" email
                                                     │
Recipient: Register (User ID + email) ──► code by email ──► choose password
        ──► sees User ID, name, payouts ──► fills in W-9 ──► status: Submitted / Under review
                                                     │
Finance: reviews ──► Approve  (or "Action required" ──► recipient fixes it)
Deadline missed ──► email to recipient + email to their sales rep
```

**Demo mailbox:** the demo doesn't send real emails. Every email (invitations,
codes, reminders) shows up on the **Demo mailbox** page instead. Open it whenever
a step says "check your email".

## 3. Demo script for Karl (about 7 minutes)

| # | Do this | What it shows |
|---|---|---|
| 1 | Open the home page | Requirement 1: information page about the 1099 process, why, deadline, steps |
| 2 | Click **Finance** (top right). Sign in as `finance`, password `demo-admin`. Get the 6-digit code from **Demo mailbox** | Finance login with MFA (in real life: company SSO) |
| 3 | Pick a deadline a week from today, choose `sample_recipients.xlsx`, click **Import** | Requirement 2: Karl's file comes in. Several payout rows per person are added up automatically |
| 4 | Click **Send invitations**, then open **Demo mailbox** | Requirement 4: bulk invitations |
| 5 | Open a **private/incognito window**. In Maria's invitation, click the link, enter `maria.gonzalez@example.com`, get the code from the mailbox, choose a password, pick electronic 1099 delivery | Requirement 1: secure account, email verified, MFA, plus the IRS e-delivery consent |
| 6 | Look at Maria's dashboard | Requirement 2: User ID, name and payouts shown automatically |
| 7 | Fill in the W-9 with a wrong ZIP first, then fix it and **Sign and submit** | Requirement 3: digital W-9, validation, status changes to *Submitted / Under review* |
| 8 | Back in the Finance window: open Maria, click **Send back for correction** with a note | Status *Action required*. Maria sees the note and gets an email |
| 9 | Maria fixes and resubmits. Finance clicks **Approve W-9** | Status *Approved*, email to Maria |
| 10 | Finance: type a reason and click **View full SSN/EIN**, then open **Audit log** | Security: only this role can see it, and every view is recorded |
| 11 | Click **Demo: pretend the deadline passed**, then check **Demo mailbox** | Requirement 4: overdue emails to recipients, one summary per sales rep |
| 12 | Use the **status** and **sales rep** filters on the dashboard | Admin dashboard filters |
| 13 | Sign out, sign in as `coordinator` and try to view a full SSN | Role-based access: blocked |

**Reset all demo data** (bottom of the Finance dashboard) clears everything for the next run.

## 4. What's in Phase 1 and what isn't

**In:** information page; register/sign in with password + email code; Karl's
CSV/Excel import; pre-filled dashboard; digital W-9 with validation; 4 statuses with
Finance approval; invitations, reminders 7/3/1 days before, overdue emails to the
recipient and sales rep; Finance dashboard with filters; two Finance roles; encryption;
audit log; 1099 e-delivery consent.

**Phase 2 (shown as "coming in phase 2"):** Finance uploads 1099s, recipients get an
email and download them.

**Decided not to build:** W-9 PDF uploads, generating 1099s on the site (tax software
does that), live status updates.

## 5. Things the demo fakes (and what replaces them for real)

| Demo | Real version on AWS |
|---|---|
| Demo mailbox page | Real emails through Amazon SES |
| Database file on the laptop | Amazon RDS (managed database, encrypted) |
| Encryption key in a local file | AWS KMS |
| Finance username + password + email code | Apollo single sign-on with MFA |
| "Run daily check" button | Runs automatically every morning |
| "Pretend the deadline passed" button | Removed |

Before going live, the tax team should confirm the W-9 wording, the e-delivery consent
text (marked "draft") and the email wording, and the security team reviews and tests it.

## 6. For developers

```
app.py              starts the app, security headers
routes_public.py    home page, demo mailbox
routes_account.py   register, sign in, password reset, dashboard, W-9
routes_admin.py     Finance dashboard, import, emails, review, audit
services.py         shared helpers: statuses, email codes, sessions
importer.py         reads Karl's CSV/Excel file
w9.py               W-9 fields, validation, signed PDF
mail.py             all email wording
security.py         encryption, passwords, codes, rate limits
db.py               database tables
tests/              python -m pytest -q
```
