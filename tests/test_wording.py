"""What the site says never names the AI vendor or its settings: it says "we" (her rule, Dec 19 2026)."""
import ast
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = re.compile(r"gemini|GEMINI_|google ai", re.I)
# owner-only setup message: the owner needs the setting's name to fix the server
OWNER_ONLY = {("library_import.py", "Reading is not set up yet: put GEMINI_API_KEY in /etc/qrafted/env and restart.")}


def js_strings(src):
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = "\n".join(re.sub(r"(^|\s)//.*$", "", ln) for ln in src.splitlines())
    return re.findall(r"'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`|\"((?:[^\"\\\n]|\\.)*)\"", src)


class WordingTests(unittest.TestCase):
    def test_screens_never_name_the_vendor(self):
        for name in sorted(os.listdir(os.path.join(ROOT, "static"))):
            if not name.endswith((".js", ".html")):
                continue
            src = open(os.path.join(ROOT, "static", name), encoding="utf-8").read()
            for parts in js_strings(src):
                text = next((p for p in parts if p), "")
                self.assertIsNone(VENDOR.search(text), f"{name}: {text[:80]}")

    def test_server_messages_never_name_the_vendor(self):
        for name in sorted(os.listdir(ROOT)):
            if not name.endswith(".py"):
                continue
            tree = ast.parse(open(os.path.join(ROOT, name), encoding="utf-8").read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) \
                        and getattr(node.exc.func, "id", "") != "_setup_error":  # that one writes only to the server log
                    for arg in node.exc.args:
                        for c in ast.walk(arg):
                            if isinstance(c, ast.Constant) and isinstance(c.value, str) and VENDOR.search(c.value) \
                                    and (name, c.value) not in OWNER_ONLY:
                                self.fail(f"{name}:{node.lineno}: {c.value[:80]}")


if __name__ == "__main__":
    unittest.main()
