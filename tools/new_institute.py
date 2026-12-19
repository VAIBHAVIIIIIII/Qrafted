"""Create the institute on a new server (no sample staff or questions). Run once after the first deploy.

    python3 tools/new_institute.py --code sunrise --name "Sunrise Classes" --admin-password 'a-long-password'

It gets a one-year licence for every exam (change it later on the /owner page). Sign in as 'admin' with that password.
The platform owner's password for /owner is set with:  python3 tools/reset_password.py --owner 'another-password'
"""
import argparse
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import envfile  # noqa: E402

envfile.load()
import control  # noqa: E402
import server  # noqa: E402
import tenancy  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--code", required=True, help="short code (lower-case letters, digits, dashes)")
    p.add_argument("--name", required=True, help="the institute's name, shown on every page")
    p.add_argument("--admin-password", required=True, help="the head admin's password (at least 8 characters)")
    a = p.parse_args()
    if len(a.admin_password) < 8:
        sys.exit("Use at least 8 characters for the admin password.")
    owner = server.prepare_data()
    if owner:
        print(f"Platform owner account: owner / {owner}   (for the /owner page; change it with tools/reset_password.py --owner)")
    cc = control.connect()
    try:
        if control.institute(cc, a.code):
            sys.exit(f"The institute {a.code} exists already. To set its admin password: python3 tools/reset_password.py admin <password>")
        control.add_institute(cc, a.code, a.name, (control.today_ist() + timedelta(days=365)).isoformat(),
                              list(control.EXAMS), actor="new_institute")
        cc.commit()
    finally:
        cc.close()
    tenancy.create(a.code, "admin", a.admin_password)
    print(f"Created {a.name} ({a.code}). Sign in as admin with the password you chose.")


if __name__ == "__main__":
    main()
