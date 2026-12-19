"""Set a new password for anyone, when it is forgotten. Run it with the app stopped or running.

    python3 tools/reset_password.py                      list the institutes and their usernames
    python3 tools/reset_password.py admin admin-pass-1   set the password of 'admin' (the only institute)
    python3 tools/reset_password.py --institute demo phys.a demo-pass-1
    python3 tools/reset_password.py --owner owner-pass-1 the platform owner's password (the /owner page)
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import envfile  # noqa: E402

envfile.load()  # the same settings as the app (.env next to it)
import control  # noqa: E402
import db  # noqa: E402
import tenancy  # noqa: E402


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--institute", help="institute code (only needed when there is more than one)")
    p.add_argument("--owner", metavar="PASSWORD", help="set the platform owner's password instead")
    p.add_argument("username", nargs="?")
    p.add_argument("password", nargs="?")
    a = p.parse_args()
    cc = control.connect()
    control.init(cc)
    if a.owner:
        salt, digest = db.hash_password(a.owner)
        cc.execute("UPDATE owners SET pw_salt = ?, pw_hash = ? WHERE username = 'owner'", (salt, digest))
        cc.commit()
        print("The owner's password is set. Sign in at /owner as 'owner'.")
        return
    slugs = [r["slug"] for r in cc.execute("SELECT slug FROM institutes ORDER BY slug")]
    if not slugs:
        sys.exit("No institute yet. Run  python3 start.py  once to create the demo institute.")
    slug = a.institute or (slugs[0] if len(slugs) == 1 else None)
    if not a.username or not slug:
        for s in slugs:
            if tenancy.exists(s):
                conn = tenancy.connect(s)
                users = ", ".join(f"{r['username']} ({'head admin' if r['role'] == 'admin' else 'staff'})"
                                  for r in conn.execute("SELECT username, role FROM users ORDER BY role, username"))
                print(f"Institute {s}: {users}")
                conn.close()
        if not slug:
            print("\nMore than one institute: add --institute <code>.")
        print("\nUsage: python3 tools/reset_password.py <username> <new password>")
        return
    if not a.password or len(a.password) < 8:
        sys.exit("Give a new password of at least 8 characters.")
    if not tenancy.exists(slug):
        sys.exit(f"No institute called {slug}.")
    conn = tenancy.connect(slug)
    row = conn.execute("SELECT id FROM users WHERE username = ?", (a.username,)).fetchone()
    if not row:
        sys.exit(f"No user {a.username!r} in {slug}. Run without arguments to list the usernames.")
    salt, digest = db.hash_password(a.password)
    conn.execute("UPDATE users SET pw_salt = ?, pw_hash = ? WHERE id = ?", (salt, digest, row["id"]))
    conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
    conn.commit()
    conn.close()
    print(f"Done: sign in as {a.username} with the new password.")


if __name__ == "__main__":
    main()
