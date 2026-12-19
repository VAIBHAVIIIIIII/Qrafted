"""Upload review: which questions are clean (Save all clean takes them) and which need a look.

The rule is reviewConcerns in static/app.js. It is run here in node, on its own, with the NO_OPTIONS list from
common.js, so the definition she agreed stays true: a missing answer needs a look, a missing level does not."""
import json
import os
import re
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = open(os.path.join(ROOT, 'static', 'app.js'), encoding='utf-8').read()
COMMON = open(os.path.join(ROOT, 'static', 'common.js'), encoding='utf-8').read()


def _source():
    no_opts = re.search(r"^const NO_OPTIONS = \[.*?\];", COMMON, re.M).group(0)
    start = APP.index('function reviewConcerns(v) {')
    end = APP.index('\n}\n', start) + 3
    return no_opts + '\n' + APP[start:end]


CLEAN = {'text': 'Ratio of partial pressures equals the ratio of their', 'topic': '12', 'qtype': 'mcq_single',
         'options': ['Weight percent', 'Volume percent', 'Mole fraction', 'Critical pressure'], 'answer': 'C'}


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class ReviewConcernsTests(unittest.TestCase):
    def concerns(self, **change):
        v = dict(CLEAN, **change)
        script = _source() + '\nprocess.stdout.write(JSON.stringify(reviewConcerns(' + json.dumps(v) + ')));'
        out = subprocess.run(['node', '-e', script], capture_output=True, text=True, check=True).stdout
        return json.loads(out)

    def test_clean_question_has_nothing_to_check(self):
        self.assertEqual(self.concerns(), [])

    def test_missing_answer_needs_a_look(self):
        self.assertIn('no answer', self.concerns(answer='  '))

    def test_missing_level_is_still_clean(self):
        self.assertEqual(self.concerns(level=0), [])

    def test_guessed_or_missing_topic(self):
        self.assertIn('topic guessed', self.concerns(topicGuessed=True))
        self.assertIn('no topic', self.concerns(topic=''))

    def test_options_missing_only_for_option_types(self):
        self.assertIn('options missing', self.concerns(options=['a', 'b', '', '']))
        self.assertEqual(self.concerns(qtype='numerical', options=[], answer='4.5'), [])

    def test_diagram_and_ai_crop(self):
        self.assertIn('diagram to crop', self.concerns(needsCrop=True))
        self.assertIn('AI crop to check', self.concerns(cropCheck=True))

    def test_answer_worked_out_by_ai(self):
        self.assertIn('answer worked out by AI', self.concerns(answerByAI=True))

    def test_subject_and_failed_save(self):
        self.assertIn('no subject', self.concerns(routed=True, subject=''))
        self.assertIn('save failed', self.concerns(error=True))

    def test_matrix_needs_both_lists(self):
        self.assertIn('matching lists missing', self.concerns(qtype='matrix', options=[], left=['p'], right=[]))
        self.assertEqual(self.concerns(qtype='matrix', options=[], left=['p'], right=['q'], answer='A-q'), [])


class ReviewToolbarTests(unittest.TestCase):
    def test_buttons_are_on_the_review_toolbar(self):
        self.assertIn('saveBtn, cleanBtn, lookBtn, skipBtn', APP)
        self.assertIn('Needs a look', APP)
        self.assertRegex(APP, r"cleanBtn\.textContent = `Save \$\{clean\.length\} clean`")


if __name__ == '__main__':
    unittest.main()
