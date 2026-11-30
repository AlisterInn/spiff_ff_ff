"""Settings for the Apollo SPIFF Tax Portal (Phase 1 demo).

Every value can be overridden with an environment variable, so the same code
can later run in AWS with production settings.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


class Config:
    COMPANY_NAME = os.environ.get("COMPANY_NAME", "Apollo Tyres")
    SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "spiff-tax@example.com")

    # Demo mode: shows the on-screen mailbox, demo buttons and the reset button.
    # MUST be "0" anywhere outside a laptop demo.
    DEMO_MODE = os.environ.get("DEMO_MODE", "1") == "1"

    # Local storage for the demo (database, keys, encrypted PDFs).
    # Production: RDS/DynamoDB, AWS KMS, encrypted S3 bucket.
    INSTANCE_DIR = os.environ.get("SPIFF_INSTANCE_DIR", str(BASE_DIR / "instance"))

    # Finance login for the demo. Production: company SSO with MFA.
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "demo-admin")

    # True whenever served over HTTPS (always outside localhost).
    SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "0") == "1"

    # Verification codes (registration, login MFA, password reset)
    CODE_TTL_MINUTES = 10
    CODE_MAX_ATTEMPTS = 5
    CODE_RESEND_COOLDOWN_SECONDS = 60
    CODE_MAX_PER_HOUR = 5

    # Passwords and lockout
    PASSWORD_MIN_LENGTH = 12
    MAX_FAILED_LOGINS = 5
    LOCKOUT_MINUTES = 15

    # Sign out after this long without activity
    IDLE_TIMEOUT_MINUTES = 30

    # Reminders go out this many days before the deadline
    REMINDER_DAYS = (7, 3, 1)

    W9_REVISION = "Rev. March 2024"


# Finance users for the demo. Production: groups in the company identity provider.
#   coordinator -> import, send emails, review/approve, see last 4 digits only
#   tin_viewer  -> everything above, plus reveal a full SSN/EIN and download the signed W-9
ADMIN_USERS = {
    "finance": {"role": "tin_viewer", "display": "Finance lead (can view full TINs)",
                "email": "finance.lead@example.com"},
    "coordinator": {"role": "coordinator", "display": "SPIFF coordinator",
                    "email": "spiff.coordinator@example.com"},
}
