"""Start Qrafted on your own computer with one command:  python start.py   (or double-click start.bat / start.command)

The first time it:
  1. installs the two small helper packages (pypdf, pillow),
  2. makes a .env file for your Gemini key (open .env in Notepad and paste the key after GEMINI_API_KEY=),
  3. creates a demo institute, with sample staff and practice questions so you can try everything.
Then it starts the app and opens http://127.0.0.1:8000 in your browser. Close this window (or press Ctrl+C) to stop it.

    python3 start.py --share    also gives a public https link (a free Cloudflare quick tunnel) for a pilot
"""
import os
import subprocess
import sys
import threading
import time
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
PORT = "8000"

if sys.version_info < (3, 9):
    sys.exit("Qrafted needs Python 3.9 or newer. Install it from https://www.python.org/downloads/ and try again.")

# 1. helper packages (the app runs without them, but reading PDFs and compressing pictures needs them)
for module, package in (("pypdf", "pypdf"), ("PIL", "pillow")):
    try:
        __import__(module)
    except ImportError:
        print(f"Installing {package} ...")
        subprocess.call([sys.executable, "-m", "pip", "install", "--quiet", package])

# 2. the .env file for the Gemini key
if not os.path.isfile(".env"):
    with open(".env.example", encoding="utf-8") as src, open(".env", "w", encoding="utf-8") as dst:
        dst.write(src.read())
    print("Made the file .env. Open it in a text editor and paste your Gemini key after GEMINI_API_KEY=")

# 3. a demo institute, the first time only (fixed passwords so you can sign in)
os.environ.setdefault("QRAFTED_ADMIN_PASSWORD", "admin-pass-1")
os.environ.setdefault("QRAFTED_OWNER_PASSWORD", "owner-pass-1")
def has_institute():
    import sqlite3
    path = os.path.join(os.environ.get("QRAFTED_DATA") or "data", "control.db")
    if not os.path.isfile(path):
        return False
    try:
        conn = sqlite3.connect(path)
        try:
            return bool(conn.execute("SELECT 1 FROM institutes LIMIT 1").fetchone())
        finally:
            conn.close()
    except sqlite3.Error:
        return False


if not has_institute():  # no institute yet (also when an earlier run made only the empty data folder)
    print("Creating the demo institute with sample staff and practice questions ...")
    subprocess.call([sys.executable, "seed_demo.py", "--institute", "demo", "--name", "Demo Institute"])

print("""
============================================================
 Qrafted is starting at  http://127.0.0.1:%s
 Sign in as:  admin    password: admin-pass-1   (head admin)
 Sample staff: phys.a, maths.a, phys.b  password: demo-pass-1
 Close this window or press Ctrl+C to stop.
============================================================
""" % PORT)
SHARE = "--share" in sys.argv[1:]


def share_link():
    """A free Cloudflare quick tunnel (no account, no card): a public https link to this computer for a pilot.
    The link changes each time it starts, and works only while this computer is on and the app is running."""
    import re
    import shutil
    exe = shutil.which("cloudflared")
    if not exe:
        print("""
To share the app with others, install cloudflared once, then run  python3 start.py --share  again:
  Ubuntu/Debian:  wget https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
                  sudo dpkg -i cloudflared-linux-amd64.deb
  Windows/Mac:    https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
The app still runs here at http://127.0.0.1:%s for you.""" % PORT)
        return
    proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:" + PORT],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def watch():
        for line in proc.stdout:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m:
                print("\n" + "=" * 60 + "\n Share this link for the pilot:  " + m.group(0) +
                      "\n It works while this window stays open and the computer is on (and awake)."
                      "\n It changes every time you start with --share.\n" + "=" * 60 + "\n", flush=True)
    threading.Thread(target=watch, daemon=True).start()
    return proc


tunnel = None
if SHARE:
    os.environ["QRAFTED_TRUST_PROXY"] = "1"  # count sign-in limits per visitor, not per tunnel
    os.environ["QRAFTED_SECURE"] = "1"  # the link is https
    tunnel = share_link()
else:
    threading.Thread(target=lambda: (time.sleep(2), webbrowser.open("http://127.0.0.1:" + PORT)), daemon=True).start()
os.environ.setdefault("QRAFTED_REMINDER_MINUTES", "15")
try:
    subprocess.call([sys.executable, "server.py", "--port", PORT])
except KeyboardInterrupt:
    pass
finally:
    if tunnel:
        tunnel.terminate()
