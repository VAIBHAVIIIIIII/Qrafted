"""Send the exam reminders that are due, for every institute with an active licence.

The server already does this every 15 minutes (QRAFTED_REMINDER_MINUTES; 0 turns it off). Use this tool from
cron or a systemd timer when the server's own loop is off:

    python3 tools/send_reminders.py [--data folder] [--base-url https://qrafted.example.com]

Reminders are logged, so running it twice sends nothing twice.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import envfile  # noqa: E402

envfile.load()  # the same settings as the app (.env next to it)
import exams  # noqa: E402
import tenancy  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Send due exam reminders.")
    parser.add_argument("--data", help="data folder (default QRAFTED_DATA or ./data)")
    parser.add_argument("--base-url", default=os.environ.get("QRAFTED_BASE_URL", ""), help="link prefix for e-mails")
    args = parser.parse_args(argv)
    if args.data:
        tenancy.configure(args.data)
    print(json.dumps(exams.reminder_pass(base_url=args.base_url.rstrip("/"))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
