import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from app.mailer import is_email_send_success, send_email


def main() -> int:
    recipient = os.environ.get("TEST_EMAIL_RECIPIENT", "").strip()
    if not recipient:
        print("Missing required environment variable: TEST_EMAIL_RECIPIENT")
        return 2

    result = send_email(
        recipient,
        "Test email from Topic Tracker",
        "<p>This is a test email sent using the current mail configuration.</p>",
        "This is a test email sent using the current mail configuration.",
    )
    if is_email_send_success(result):
        print("Test email accepted. Message id:", result)
        return 0

    print(result)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
