"""Returned questions: the count sits on Banks and on each bank, not on Add questions; and no page prints the
word "null" where an optional part is left out (a bare el.append writes null out as text)."""
import json
import os
import re
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = open(os.path.join(ROOT, 'static', 'app.js'), encoding='utf-8').read()
COMMON = open(os.path.join(ROOT, 'static', 'common.js'), encoding='utf-8').read()


def append_calls_with_null(src):
    """Native .append( calls whose top-level arguments can be null (a `? x : null` or `: null`)."""
    found = []
    for m in re.finditer(r'\b([\w.]+)\.append\(', src):
        i = j = m.end()
        depth = 1
        while depth and j < len(src):
            depth += src[j] in '([{'
            depth -= src[j] in ')]}'
            j += 1
        d, top = 0, []
        for ch in src[i:j - 1]:
            d += ch in '([{'
            d -= ch in ')]}'
            top.append(ch if d == 0 else ' ')
        if re.search(r'[?:] null\b', ''.join(top)):
            found.append(src[:m.start()].count('\n') + 1)
    return found


class NullTextTests(unittest.TestCase):
    def test_no_bare_append_with_optional_parts(self):
        self.assertEqual(append_calls_with_null(APP), [], 'use addTo(el, ...) where a part may be null')

    def test_addto_skips_null_and_false(self):
        self.assertIn('function addTo(el, ...nodes)', COMMON)
        self.assertRegex(COMMON, r"function addTo\(el, \.\.\.nodes\) \{ el\.append\(\.\.\.nodes\.flat\(Infinity\)\.filter\(\(n\) => n != null && n !== false\)\); \}")

    def test_returned_page_uses_it(self):
        start = APP.index("returned ? 'No questions were returned.'")
        self.assertGreater(APP.rindex('addTo(body,', 0, start), APP.rfind('body.append(', 0, start))


class ReturnedBadgeTests(unittest.TestCase):
    def test_add_questions_has_no_returned_badge(self):
        line = next(l for l in APP.splitlines() if "navLink('#/add', 'Add questions'" in l)
        self.assertNotIn('returned', line)
        self.assertRegex(line, r"navLink\('#/add', 'Add questions', 'plus', at\('add'\)\)")

    def test_banks_link_and_each_bank_show_it(self):
        self.assertRegex(APP, r"navLink\('#/banks', 'Banks', 'layers', .*returnedIn\(state\.workspaces\)\)")
        self.assertRegex(APP, r"returnedIn\(homeBanks\(\)\) \? navLink\('#/banks', 'Banks'")
        self.assertGreaterEqual(APP.count('sent back to fix`, \'warn\')'), 2)  # bank rows and bank cards
        self.assertIn("badge: key === 'check' ? (ws.counts.pending || 0) + returnedIn([ws]) : 0", APP)

    @unittest.skipUnless(shutil.which('node'), 'node is not installed')
    def test_count_only_where_they_add_questions(self):
        can = "const state = { licence: null };\n" + "\n".join(
            re.search(r"^const %s = .*$" % name, APP, re.M).group(0) for name in ("feature", "FEATURE_OF_PERM", "can"))
        fn = re.search(r"^function returnedIn\(banks\) \{.*\}$", APP, re.M).group(0)
        banks = [{'perms': ['questions'], 'counts': {'returned': 3}},
                 {'perms': ['generate'], 'counts': {'returned': 5}},
                 {'perms': ['questions'], 'counts': {}}]
        out = subprocess.run(['node', '-e', f"{can}\n{fn}\nprocess.stdout.write(String(returnedIn({json.dumps(banks)})));"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, '3')


if __name__ == '__main__':
    unittest.main()
