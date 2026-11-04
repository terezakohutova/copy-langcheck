"""textcheck.py: dashes, placeholders, double spaces, quotes, sourced channel limits, exit codes.

Dash and quote characters are built with chr() so the test file itself stays plain ASCII
around them and no editor substitutes them.
"""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest

import textcheck

EM, EN, FIG, BAR = chr(0x2014), chr(0x2013), chr(0x2012), chr(0x2015)
LOW, HL, HR = chr(0x201E), chr(0x201C), chr(0x201D)


def checks(findings, level=None):
    return [(f.level, f.check) for f in findings if level is None or f.level == level]


def run(argv, stdin=''):
    out, err = io.StringIO(), io.StringIO()
    old = textcheck.sys.stdin
    textcheck.sys.stdin = io.TextIOWrapper(io.BytesIO(stdin.encode('utf-8')), encoding='utf-8')
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = textcheck.main(argv)
    finally:
        textcheck.sys.stdin = old
    return code, out.getvalue(), err.getvalue()


class DashTest(unittest.TestCase):
    def test_em_dash_and_bar_fail(self):
        f = textcheck.check_text(f'One {EM} two {BAR} three', 's', 'generic', 'en')
        self.assertEqual(checks(f), [('FAIL', 'dash'), ('FAIL', 'dash')])
        self.assertEqual([x.col for x in f], [5, 11])

    def test_en_dash_warns_unless_strict(self):
        text = f'Open 10{EN}12 and 3{FIG}4'
        self.assertEqual(checks(textcheck.check_text(text, 's', 'generic', 'cs')), [('WARN', 'dash')] * 2)
        strict = textcheck.check_text(text, 's', 'generic', 'cs', strict_dashes=True)
        self.assertEqual(checks(strict), [('FAIL', 'dash')] * 2)

    def test_double_hyphen_is_a_dash_but_not_a_flag_or_comment(self):
        self.assertEqual(checks(textcheck.check_text('Fast -- and cheap', 's', 'generic', 'en')), [('FAIL', 'dash')])
        self.assertEqual(textcheck.check_text('Run it with --verbose', 's', 'generic', 'en'), [])
        self.assertEqual(textcheck.check_text('<!-- note --> Text', 's.html', 'generic', 'en', html=True), [])


class PlaceholderTest(unittest.TestCase):
    def test_placeholders(self):
        for text in ('Save [X] %', 'Hi {{name}}', 'TODO price', 'Call XXX', 'TBD', 'Lorem ipsum dolor'):
            with self.subTest(text=text):
                self.assertEqual(checks(textcheck.check_text(text, 's', 'generic', 'en')), [('FAIL', 'placeholder')])

    def test_markdown_link_is_not_a_placeholder(self):
        self.assertEqual(textcheck.check_text('See [our shop](https://example.com)', 's', 'generic', 'en'), [])


class SpaceTest(unittest.TestCase):
    def test_double_space_inside_a_line(self):
        f = textcheck.check_text('Two  spaces', 's', 'generic', 'en')
        self.assertEqual((checks(f), f[0].col), ([('FAIL', 'double space')], 4))

    def test_indent_and_html_tags_do_not_count(self):
        self.assertEqual(textcheck.check_text('    indented line', 's', 'generic', 'en'), [])
        self.assertEqual(textcheck.check_text('<p>One <b>two</b></p>', 's.html', 'generic', 'en', html=True), [])
        f = textcheck.check_text('<p>One  <b>two</b></p>', 's.html', 'generic', 'en', html=True)
        self.assertEqual(checks(f), [('FAIL', 'double space')])


class QuoteTest(unittest.TestCase):
    def test_czech_slovak_german_style(self):
        for lang in ('cs', 'sk', 'de'):
            with self.subTest(lang=lang):
                self.assertEqual(textcheck.check_text(f'Say {LOW}yes{HL} now', 's', 'generic', lang), [])
                bad = textcheck.check_text(f'Say "yes" or {HL}no{HR}', 's', 'generic', lang)
                self.assertEqual(checks(bad), [('FAIL', 'quotes')] * 4)

    def test_polish_closes_with_right_quote(self):
        self.assertEqual(textcheck.check_text(f'{LOW}tak{HR}', 's', 'generic', 'pl'), [])
        self.assertEqual(checks(textcheck.check_text(f'{LOW}tak{HL}', 's', 'generic', 'pl')), [('FAIL', 'quotes')])

    def test_english_quotes_not_checked(self):
        self.assertEqual(textcheck.check_text('Say "yes"', 's', 'generic', 'en'), [])


class LimitTest(unittest.TestCase):
    def test_rsa_fields_by_label_and_shorthand(self):
        text = 'H1: ' + 'a' * 30 + '\nH2: ' + 'a' * 31 + '\nD1: ' + 'b' * 91 + '\nPath: ' + 'c' * 16
        f = textcheck.check_text(text, 's', 'google-rsa', 'en')
        self.assertEqual(checks(f), [('FAIL', 'length (headline)'), ('FAIL', 'length (description)'),
                                     ('FAIL', 'length (path)')])
        self.assertEqual([x.line for x in f], [2, 3, 4])
        self.assertIn('support.google.com', f[0].message)

    def test_rsa_field_option_and_double_width(self):
        self.assertEqual(textcheck.check_text('Short one\nAnother', 's', 'google-rsa', 'en', field='headline'), [])
        wide = chr(0x65E5) * 16  # 16 double-width characters count as 32
        self.assertEqual(checks(textcheck.check_text(wide, 's', 'google-rsa', 'en', field='headline')),
                         [('FAIL', 'length (headline)')])

    def test_rsa_without_fields_is_unknown(self):
        self.assertEqual(checks(textcheck.check_text('Just copy', 's', 'google-rsa', 'en')), [('UNKNOWN', 'length')])

    def test_ebay_first_line_is_the_title(self):
        f = textcheck.check_text('t' * 81 + '\nBody text that can be long', 's', 'ebay', 'en')
        self.assertEqual(checks(f), [('FAIL', 'length (title)')])
        f = textcheck.check_text('Title: Great vase!\nSubtitle: ' + 's' * 56, 's', 'ebay', 'en')
        self.assertEqual(checks(f), [('WARN', 'exclamation mark'), ('FAIL', 'length (subtitle)')])

    def test_field_without_limit_is_unknown(self):
        f = textcheck.check_text('Title: ok\nPath: shop', 's', 'ebay', 'en')
        self.assertEqual(checks(f), [('UNKNOWN', 'length')])

    def test_instagram_caption_hashtags_mentions(self):
        self.assertEqual(textcheck.check_text('Nice #tag @someone', 's', 'instagram', 'en'), [])
        self.assertEqual(checks(textcheck.check_text('x' * 2201, 's', 'instagram', 'en')),
                         [('FAIL', 'length (caption)')])
        tags = ' '.join(f'#t{i}' for i in range(31))
        self.assertEqual(checks(textcheck.check_text(tags, 's', 'instagram', 'en')), [('FAIL', 'hashtags')])
        ats = ' '.join(f'@u{i}' for i in range(21))
        self.assertEqual(checks(textcheck.check_text(ats, 's', 'instagram', 'en')), [('FAIL', '@ tags')])
        self.assertEqual(textcheck.check_text('mail me at a@b.cz', 's', 'instagram', 'en'), [])

    def test_meta_ads_length_is_unknown(self):
        self.assertEqual(checks(textcheck.check_text('Ad text', 's', 'meta-ads', 'en')), [('UNKNOWN', 'length')])

    def test_generic_has_no_limits(self):
        self.assertEqual(textcheck.check_text('Title: ' + 'x' * 500, 's', 'generic', 'en'), [])


class CliTest(unittest.TestCase):
    def test_exit_codes(self):
        self.assertEqual(run(['--channel', 'generic', '--lang', 'en', '--text', 'Clean copy'])[0], 0)
        code, out, _ = run(['--channel', 'generic', '--lang', 'en', '--text', f'A {EM} B'])
        self.assertEqual(code, 1)
        self.assertTrue(out.rstrip().endswith('FAIL'), out)
        self.assertEqual(run(['--channel', 'meta-ads', '--lang', 'en', '--text', 'Ad'])[0], 3)

    def test_unknown_wins_over_fail(self):
        code, out, _ = run(['--channel', 'meta-ads', '--lang', 'en', '--text', f'A {EM} B'])
        self.assertEqual(code, 3)
        self.assertIn('[FAIL dash]', out)

    def test_bad_input_is_2(self):
        self.assertEqual(run(['--channel', 'generic', '--lang', 'cz', '--text', 'x'])[0], 2)
        self.assertEqual(run(['--channel', 'generic', '--lang', 'en', 'no/such/file.txt'])[0], 2)
        self.assertEqual(run(['--channel', 'generic', '--lang', 'en'])[0], 2)

    def test_bcp47_tag_and_stdin(self):
        code, out, _ = run(['--channel', 'generic', '--lang', 'de-AT', '-'], stdin='Sag "ja"')
        self.assertEqual(code, 1)
        self.assertIn('<stdin>:1:5: [FAIL quotes]', out)

    def test_file_with_position_and_json(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'ads.txt')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('H1: Fine\nH2: ' + 'a' * 31 + '\n')
            code, out, _ = run(['--channel', 'google-rsa', '--lang', 'en', '--json', path])
        self.assertEqual(code, 1)
        rep = textcheck.json.loads(out)
        self.assertEqual((rep['status'], rep['findings'][0]['line']), ('FAIL', 2))

    def test_bundled_example_output_is_current(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(root)
        code, out, _ = run(['--channel', 'google-rsa', '--lang', 'cs', 'examples/rsa-cs.txt'])
        with open(os.path.join('examples', 'output', 'rsa-cs.txt.txt'), encoding='utf-8') as fh:
            captured = [x for x in fh.read().splitlines() if not x.startswith(('#', '$', '(exit'))]
        self.assertEqual((code, out.splitlines()), (1, captured))

    def test_empty_text_is_unknown(self):
        self.assertEqual(run(['--channel', 'generic', '--lang', 'en', '--text', '  '])[0], 3)


if __name__ == '__main__':
    unittest.main()
