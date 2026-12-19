"""Read settings from a .env file next to the app (KEY=value lines), for running on your own computer.

Values already in the environment win, so a server's /etc/qrafted/env (systemd) is never overridden. The file is
in .gitignore: never commit it, it holds secrets such as GEMINI_API_KEY.
"""
import os

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load(path=PATH):
    """Set the variables of the .env file that are not set yet. Returns the names it set."""
    if not os.path.isfile(path):
        return []
    done = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip().removeprefix("export ").strip(), value.strip().strip('"').strip("'")
            if key and value and key not in os.environ:
                os.environ[key] = value
                done.append(key)
    return done
