"""textcheck.py: dashes, placeholders, double spaces, quotes, HTML, sourced channel limits, exit codes.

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
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def checks(findings, level=None):
    return [(f.level, f.check) for f in findings if level is None or f.level == level]


def gen(text, channel='generic', lang='en', **kw):
    return textcheck.check_text(text, 's', channel, lang, **kw)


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
        f = gen(f'One {EM} two {BAR} three')
        self.assertEqual(checks(f), [('FAIL', 'dash'), ('FAIL', 'dash')])
        self.assertEqual([x.col for x in f], [5, 11])

    def test_en_dash_warns_unless_strict(self):
        text = f'Open 10{EN}12 and 3{FIG}4'
        self.assertEqual(checks(gen(text, lang='cs')), [('WARN', 'dash')] * 2)
        self.assertEqual(checks(gen(text, lang='cs', strict_dashes=True)), [('FAIL', 'dash')] * 2)

    def test_double_hyphen_is_a_dash_but_not_a_flag_or_comment(self):
        self.assertEqual(checks(gen('Fast -- and cheap')), [('FAIL', 'dash')])
        self.assertEqual(gen('Run it with --verbose'), [])
        self.assertEqual(gen('---'), [])
        self.assertEqual(textcheck.check_text('<!-- note --> Text', 's.html', 'generic', 'en', html=True), [])

    def test_double_hyphen_in_urls_code_and_quoted_flags_is_not_a_dash(self):
        for text in ('See https://example.com/a--b?x=--y', 'www.example.com/a--b', 'Run `make --quiet` now',
                     'Use (--quiet) or "--dry-run" or \'--force\''):
            with self.subTest(text=text):
                self.assertEqual(gen(text), [])

    def test_double_hyphen_between_words(self):
        for text in ('Fast--and cheap', 'Fast-- and cheap'):
            with self.subTest(text=text):
                self.assertEqual(checks(gen(text)), [('FAIL', 'dash')])


class PlaceholderTest(unittest.TestCase):
    def test_placeholders(self):
        for text in ('Save [X] %', 'Hi {{name}}', 'TODO price', 'Call XXX', 'TBD', 'Lorem ipsum dolor'):
            with self.subTest(text=text):
                self.assertEqual(checks(gen(text)), [('FAIL', 'placeholder')])

    def test_markdown_brackets_are_not_placeholders(self):
        text = ('See [our shop](https://example.com), [docs][ref] and [docs][].\n'
                '[ref]: https://example.com\nA note[^1]\n- [ ] open\n- [x] done\n1. [ ] first')
        self.assertEqual(gen(text), [])

    def test_bracket_before_a_colon_mid_line_is_a_placeholder(self):
        self.assertEqual(checks(gen('Price [AMOUNT]: 100')), [('FAIL', 'placeholder')])


class SpaceTest(unittest.TestCase):
    def test_double_space_inside_a_line(self):
        f = gen('Two  spaces')
        self.assertEqual((checks(f), f[0].col), ([('FAIL', 'double space')], 4))

    def test_indent_and_html_tags_do_not_count(self):
        self.assertEqual(gen('    indented line'), [])
        self.assertEqual(textcheck.check_text('<p>One <b>two</b></p>', 's.html', 'generic', 'en', html=True), [])
        f = textcheck.check_text('<p>One  <b>two</b></p>', 's.html', 'generic', 'en', html=True)
        self.assertEqual((checks(f), f[0].col), ([('FAIL', 'double space')], 7))
        f = textcheck.check_text('<p>One <b> two</b></p>', 's.html', 'generic', 'en', html=True)
        self.assertEqual(checks(f), [('FAIL', 'double space')])


class QuoteTest(unittest.TestCase):
    def test_czech_slovak_german_style(self):
        for lang in ('cs', 'sk', 'de'):
            with self.subTest(lang=lang):
                self.assertEqual(gen(f'Say {LOW}yes{HL} now', lang=lang), [])
                bad = gen(f'Say "yes" or {HL}no{HR}', lang=lang)
                self.assertEqual(checks(bad), [('FAIL', 'quotes')] * 4)

    def test_quotation_may_wrap_but_must_close(self):
        self.assertEqual(gen(f'She said {LOW}yes,\nof course{HL}.', lang='cs'), [])
        f = gen(f'She said {LOW}yes.', lang='cs')
        self.assertEqual((checks(f), f[0].col), ([('FAIL', 'quotes')], 10))

    def test_polish_closes_with_right_quote(self):
        self.assertEqual(gen(f'{LOW}tak{HR}', lang='pl'), [])
        f = gen(f'{LOW}tak{HL}', lang='pl')
        self.assertEqual([x.message.split(';')[0] for x in f],
                         ['quote U+201C does not belong to the pl style', 'opening quote U+201E is never closed'])

    def test_english_quotes_not_checked(self):
        self.assertEqual(gen('Say "yes"'), [])


class HtmlTest(unittest.TestCase):
    def html(self, page, channel='generic', lang='cs'):
        return textcheck.check_text(page, 's.html', channel, lang, html=True)

    def test_multiline_tag_script_style_comment_are_not_copy(self):
        page = ('<a\n  href="/x" class="b">Shop</a>\n<script>var a = "x"; // TODO</script>\n'
                '<style>p{font:"Arial"}</style><!-- [draft]\n -->\n<p>Hotovo</p>')
        self.assertEqual(self.html(page), [])

    def test_entities_are_read_as_characters(self):
        f = self.html('<p>One &mdash; two &#8212; &quot;three&quot;</p>')
        self.assertEqual(checks(f), [('FAIL', 'dash'), ('FAIL', 'dash'), ('FAIL', 'quotes'), ('FAIL', 'quotes')])
        self.assertEqual([x.col for x in f][:2], [8, 20])

    def test_tags_do_not_count_toward_length_or_hashtags(self):
        page = '<p style="color:#fff"><a href="#top">' + 'x' * 2200 + '</a></p>'
        self.assertEqual(self.html(page, 'instagram', 'en'), [])

    def test_html_flag_for_stdin(self):
        code, out, _ = run(['--channel', 'generic', '--lang', 'cs', '--html', '-'],
                           stdin=f'<p class="x">Řekla {LOW}ano{HL}</p>')
        self.assertEqual(code, 0, out)


class LimitTest(unittest.TestCase):
    def test_rsa_fields_by_label_and_shorthand(self):
        text = 'H1: ' + 'a' * 30 + '\nH2: ' + 'a' * 31 + '\nD1: ' + 'b' * 91 + '\nPath: ' + 'c' * 16
        f = gen(text, 'google-rsa')
        self.assertEqual(checks(f), [('FAIL', 'length (headline)'), ('FAIL', 'length (description)'),
                                     ('FAIL', 'length (path)')])
        self.assertEqual([x.line for x in f], [2, 3, 4])
        self.assertIn('support.google.com', f[0].message)

    def test_rsa_long_label_forms(self):
        f = gen('Headline 1: ' + 'a' * 31 + '\nDescription 2: ok\nPath 1: ok', 'google-rsa')
        self.assertEqual(checks(f), [('FAIL', 'length (headline)')])

    def test_rsa_field_option_and_double_width(self):
        self.assertEqual(gen('Short one\nAnother', 'google-rsa', field='headline'), [])
        wide = chr(0x65E5) * 16  # 16 double-width characters count as 32
        self.assertEqual(checks(gen(wide, 'google-rsa', field='headline')), [('FAIL', 'length (headline)')])

    def test_rsa_without_fields_is_unknown(self):
        self.assertEqual(checks(gen('Just copy', 'google-rsa')), [('UNKNOWN', 'field'), ('UNKNOWN', 'length')])

    def test_rsa_unlabelled_or_out_of_range_line_is_never_a_silent_pass(self):
        self.assertEqual(checks(gen('H1: ok\nSome line ' + 'x' * 40, 'google-rsa')), [('UNKNOWN', 'field')])
        f = gen('H16: ok\nD5: ok\nP3: ok', 'google-rsa')
        self.assertEqual(checks(f), [('UNKNOWN', 'field')] * 3 + [('UNKNOWN', 'length')])

    def test_ebay_first_line_is_the_title(self):
        self.assertEqual(checks(gen('t' * 81 + '\nBody text that can be long', 'ebay')), [('FAIL', 'length (title)')])
        f = gen('Title: Great vase!\nSubtitle: ' + 's' * 56, 'ebay')
        self.assertEqual(checks(f), [('WARN', 'exclamation mark'), ('FAIL', 'length (subtitle)')])

    def test_labels_of_other_channels_are_plain_copy(self):
        text = 'Vintage vase\nDescription: ' + 'Lovely vase. ' * 20 + '\nPath: shop'
        self.assertEqual(gen(text, 'ebay'), [])

    def test_field_option_maps_like_labels(self):
        self.assertEqual(checks(gen('h' * 81, 'ebay', field='headline')), [('FAIL', 'length (title)')])
        self.assertEqual(checks(gen('h' * 31, 'google-rsa', field='title')), [('FAIL', 'length (headline)')])

    def test_instagram_caption_hashtags_mentions(self):
        self.assertEqual(gen('Nice #tag @someone', 'instagram'), [])
        self.assertEqual(checks(gen('x' * 2201, 'instagram')), [('FAIL', 'length (caption)')])
        tags = ' '.join(f'#t{i}' for i in range(31))
        self.assertEqual(checks(gen(tags, 'instagram')), [('FAIL', 'hashtags')])
        ats = ' '.join(f'@u{i}' for i in range(21))
        self.assertEqual(checks(gen(ats, 'instagram')), [('FAIL', '@ tags')])
        self.assertEqual(gen('mail me at a@b.cz', 'instagram'), [])

    def test_instagram_label_does_not_shorten_the_caption(self):
        f = gen('Caption: first line\n' + 'x' * 2300, 'instagram')
        self.assertEqual(checks(f), [('FAIL', 'length (caption)')])
        self.assertNotIn('\n', f[0].message)

    def test_rsa_comment_lines_are_skipped(self):
        self.assertEqual(gen('# spring campaign\nH1: ok\n  # note', 'google-rsa'), [])

    def test_meta_ads_length_is_unknown(self):
        self.assertEqual(checks(gen('Ad text', 'meta-ads')), [('UNKNOWN', 'length')])

    def test_generic_has_no_limits(self):
        self.assertEqual(gen('Title: ' + 'x' * 500), [])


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
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(ROOT)
        code, out, _ = run(['--channel', 'google-rsa', '--lang', 'cs', 'examples/rsa-cs.txt'])
        with open(os.path.join('examples', 'output', 'rsa-cs.txt.txt'), encoding='utf-8') as fh:
            captured = [x for x in fh.read().splitlines() if not x.startswith(('#', '$', '(exit'))]
        self.assertEqual((code, out.splitlines()), (1, captured))

    def test_empty_text_is_unknown(self):
        self.assertEqual(run(['--channel', 'generic', '--lang', 'en', '--text', '  '])[0], 3)


if __name__ == '__main__':
    unittest.main()
