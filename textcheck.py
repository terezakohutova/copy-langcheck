"""Mechanical copy check: dashes, placeholders, double spaces, quotes and channel character limits.

The companion to langcheck.py. langcheck finds spelling and grammar mistakes; this finds
what a machine can always find the same way and a spellchecker never reports: a dash where
the style forbids one, a forgotten [placeholder], two spaces, straight or English quotes in
Czech, and copy that is longer than the platform accepts. Read-only, standard library only.

    python textcheck.py --channel google-rsa --lang cs --field headline headlines.txt
    python textcheck.py --channel ebay --lang en listing.txt
    python textcheck.py --channel instagram --lang sk --text "Caption with #tags"
    cat page.html | python textcheck.py --channel generic --lang de --html -

Every character limit comes from the platform's own documentation (see LIMITS). Where the
platform publishes no hard limit, the length is reported as UNKNOWN, never as passed.

Exit codes: 0 PASS, 1 FAIL, 2 bad input, 3 UNKNOWN (something could not be checked).
3 wins over 1, as in langcheck.py: the findings are still listed, but fixing them would not
make the copy verified.
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass

__version__ = '1.5.0'

EXIT_PASS, EXIT_FAIL, EXIT_USAGE, EXIT_UNKNOWN = 0, 1, 2, 3
LANGS = ('cs', 'sk', 'pl', 'de', 'en')

# --- character limits: channel -> field -> (limit, source) ----------------------------------
RSA_SRC = 'Google Ads Help, About responsive search ads, https://support.google.com/google-ads/answer/7684791'
EBAY_SRC = ('eBay Trading API user guide, Listing title, '
            'https://developer.ebay.com/api-docs/user-guides/static/trading-user-guide/listing-title.html')
IG_SRC = ('Instagram Graph API reference, IG User Media, caption parameter, '
          'https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/media')
LIMITS: dict[str, dict[str, tuple[int, str]]] = {
    'google-rsa': {'headline': (30, RSA_SRC), 'description': (90, RSA_SRC), 'path': (15, RSA_SRC)},
    'ebay': {'title': (80, EBAY_SRC), 'subtitle': (55, EBAY_SRC)},
    'instagram': {'caption': (2200, IG_SRC)},
}
RSA_MAX = {'headline': 15, 'description': 4, 'path': 2}  # numbered assets, same source
IG_MAX_HASHTAGS, IG_MAX_MENTIONS = 30, 20                # same source as the caption limit
# channels whose platform publishes recommended lengths but no hard limit we could source
NO_SOURCED_LIMIT = {'meta-ads': 'Meta ads (primary text, headline, description)'}
CHANNELS = ('generic', 'ebay', 'google-rsa', 'instagram', 'meta-ads')
FIELDS = ('title', 'subtitle', 'headline', 'description', 'path', 'caption')

# "Field: value" lines. Only google-rsa and ebay read labels; on other channels, and for labels
# that do not belong to the channel, the line is ordinary copy.
LABEL_RE = re.compile(r'^\s*(title|subtitle|headline|description|path|[hdp])\s*(\d{0,2})\s*:\s?(.*)$', re.I)
SHORT = {'h': 'headline', 'd': 'description', 'p': 'path'}
CHANNEL_FIELDS = {
    'google-rsa': {'headline': 'headline', 'title': 'headline', 'description': 'description', 'path': 'path'},
    'ebay': {'title': 'title', 'headline': 'title', 'subtitle': 'subtitle'},
}

# --- characters, written as code points so no editor or hook rewrites them --------------------
FIGURE_DASH, EN_DASH, EM_DASH, BAR = chr(0x2012), chr(0x2013), chr(0x2014), chr(0x2015)
LOW_OPEN, HIGH_LEFT, HIGH_RIGHT = chr(0x201E), chr(0x201C), chr(0x201D)
# language -> (opening, closing) double quotes; others (en) are not checked
QUOTE_STYLE = {'cs': (LOW_OPEN, HIGH_LEFT), 'sk': (LOW_OPEN, HIGH_LEFT), 'de': (LOW_OPEN, HIGH_LEFT),
               'pl': (LOW_OPEN, HIGH_RIGHT)}
QUOTE_RE = re.compile('[' + re.escape('"' + LOW_OPEN + HIGH_LEFT + HIGH_RIGHT) + ']')
BRACKET_RE = re.compile(r'\[([^\]\n]*)\]')
PLACEHOLDERS = [
    ('{{...}}', re.compile(r'\{\{[^}\n]*\}\}')),
    ('TODO', re.compile(r'\b(TODO|TBD|FIXME)\b')),
    ('XXX', re.compile(r'\bXXX+\b')),
    ('lorem ipsum', re.compile(r'\blorem ipsum\b', re.I)),
]
DOUBLE_DASH_RE = re.compile(r'(?<![-<!])--(?![->])')  # not ---, <!-- or -->
# where '--' is not prose: URLs and inline code
NOT_PROSE_RE = re.compile(r'\b[a-zA-Z][\w+.-]*://\S+|\bwww\.\S+|`[^`\n]*`')
FLAG_BEFORE = ' \t`("\'['  # --flag after one of these is a command-line option
DOUBLE_SPACE_RE = re.compile(r'(?<=\S) {2,}(?=\S)')
HASHTAG_RE = re.compile(r'(?<![\w&])#\w+')
MENTION_RE = re.compile(r'(?<![\w.])@[\w.]+')

# HTML: hidden parts and tags become FILL, an entity becomes its character plus FILL, so every
# position keeps its column and line. FILL is removed before lengths and counts are taken.
FILL = '\x00'
HIDDEN_RE = re.compile(r'<!--.*?-->|<(script|style)\b.*?</\1\s*>', re.I | re.S)
TAG_RE = re.compile(r'<[a-zA-Z/!][^>]*>', re.S)
ENTITY_RE = re.compile(r'&(#\d+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);')


class UsageError(Exception):
    pass


@dataclass
class Finding:
    level: str      # FAIL, UNKNOWN, WARN
    check: str
    message: str
    source: str
    line: int = 0   # 0 = the text as a whole
    col: int = 0


def norm_lang(raw: str) -> str:
    """BCP 47 tag -> primary language this tool knows (de-AT -> de, en-US -> en)."""
    primary = raw.strip().replace('_', '-').split('-')[0].lower()
    if primary not in LANGS:
        hint = ' (Czech is cs)' if primary == 'cz' else ''
        raise UsageError(f'unsupported language {raw!r}{hint}; use one of {", ".join(LANGS)}')
    return primary


def html_visible(text: str) -> str:
    """Same length and line breaks as `text`; markup and hidden parts replaced by FILL."""
    def blank(m: re.Match[str]) -> str:
        return re.sub(r'[^\n]', FILL, m.group(0))

    def entity(m: re.Match[str]) -> str:
        ch = htmllib.unescape(m.group(0))
        return ch + FILL * (len(m.group(0)) - 1) if len(ch) == 1 else m.group(0)

    return ENTITY_RE.sub(entity, TAG_RE.sub(blank, HIDDEN_RE.sub(blank, text)))


def display_len(s: str, channel: str) -> int:
    """Google Ads counts every double-width character (Chinese, Japanese, Korean) as 2."""
    s = s.replace(FILL, '')
    if channel == 'google-rsa':
        return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in s)
    return len(s)


def channel_field(name: str, channel: str) -> str | None:
    return CHANNEL_FIELDS.get(channel, {}).get(name)


def label_field(line: str, channel: str) -> tuple[str | None, str, str]:
    """(field, value, problem). problem is set for a label of the channel's kind that is out of range."""
    if channel not in CHANNEL_FIELDS:
        return None, '', ''
    m = LABEL_RE.match(line)
    if not m:
        return None, '', ''
    name, num, value = m.group(1).lower(), m.group(2), m.group(3).strip()
    if name in SHORT:
        if not num:
            return None, '', ''  # a line that starts with "d:" is not a label
        name = SHORT[name]
    field = channel_field(name, channel)
    if field is None:
        return None, '', ''
    if channel == 'google-rsa' and num and not 1 <= int(num) <= RSA_MAX[field]:
        return field, value, f'{field} {int(num)}: responsive search ads have {field} 1 to {RSA_MAX[field]}'
    return field, value, ''


def is_markdown_bracket(line: str, m: re.Match[str]) -> bool:
    """Markdown that uses square brackets: links, references, footnotes, task boxes."""
    inner, after = m.group(1), line[m.end():m.end() + 1]
    before = line[:m.start()]
    if after in ('(', '['):                       # [text](url), [text][ref]
        return True
    if before.endswith(']'):                      # the [ref] of [text][ref]
        return True
    if not before.strip() and after == ':':       # [ref]: https://... at the start of a line
        return True
    if inner.startswith('^'):                     # footnote [^1]
        return True
    return inner in (' ', 'x', 'X') and re.fullmatch(r'\s*([-*+]|\d+[.)])\s+', before) is not None  # - [ ] task


def check_quotes(lines: list[str], lang: str, source: str, out: list[Finding]) -> None:
    """Pairs across line breaks, so a quotation may wrap."""
    opening, closing = QUOTE_STYLE[lang]
    style = f'{lang} uses U+{ord(opening):04X} ... U+{ord(closing):04X}'
    stack: list[tuple[int, int]] = []
    for n, line in enumerate(lines, 1):
        for m in QUOTE_RE.finditer(line):
            ch = m.group(0)
            if ch == opening:
                stack.append((n, m.start() + 1))
                continue
            if ch == closing and stack:
                stack.pop()
                continue
            if ch == '"':
                what = 'straight quote'
            elif ch == closing:
                what = f'closing quote U+{ord(ch):04X} without an opening one'
            else:
                what = f'quote U+{ord(ch):04X} does not belong to the {lang} style'
            out.append(Finding('FAIL', 'quotes', f'{what}; {style}', source, n, m.start() + 1))
    for n, col in stack:
        out.append(Finding('FAIL', 'quotes', f'opening quote U+{ord(opening):04X} is never closed; {style}',
                           source, n, col))


def check_text(text: str, source: str, channel: str, lang: str, field: str | None = None,
               html: bool = False, strict_dashes: bool = False) -> list[Finding]:
    """All findings for one text. `field` reads every non-empty line as that field."""
    out: list[Finding] = []
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if not unicodedata.is_normalized('NFC', text):
        text = unicodedata.normalize('NFC', text)
    visible = html_visible(text) if html else text
    if not visible.replace(FILL, '').strip():
        out.append(Finding('UNKNOWN', 'input', 'empty text, nothing was checked', source))
        return out
    lines = visible.split('\n')
    first = next((i for i, x in enumerate(lines) if x.replace(FILL, '').strip()), 0)
    forced = None
    if field:
        forced = channel_field(field, channel) or field
    fields: list[tuple[int, str, str]] = []
    en_level = 'FAIL' if strict_dashes else 'WARN'
    for i, line in enumerate(lines):
        n = i + 1
        for ch, level, name in ((EM_DASH, 'FAIL', 'em dash U+2014'), (BAR, 'FAIL', 'horizontal bar U+2015'),
                                (EN_DASH, en_level, 'en dash U+2013'), (FIGURE_DASH, en_level, 'figure dash U+2012')):
            for m in re.finditer(ch, line):
                out.append(Finding(level, 'dash', name, source, n, m.start() + 1))
        not_prose = [s.span() for s in NOT_PROSE_RE.finditer(line)]
        for m in DOUBLE_DASH_RE.finditer(line):
            flag = (m.start() == 0 or line[m.start() - 1] in FLAG_BEFORE) and line[m.end():m.end() + 1].isalnum()
            if not flag and not any(a <= m.start() < b for a, b in not_prose):
                out.append(Finding('FAIL', 'dash', "'--' used as a dash", source, n, m.start() + 1))
        for m in BRACKET_RE.finditer(line):
            if not is_markdown_bracket(line, m):
                out.append(Finding('FAIL', 'placeholder', f'square brackets: {m.group(0)}', source, n, m.start() + 1))
        for name, rx in PLACEHOLDERS:
            for m in rx.finditer(line):
                out.append(Finding('FAIL', 'placeholder', f'{name}: {m.group(0)}', source, n, m.start() + 1))
        squeezed = line.replace(FILL, '')  # markup between two spaces must not hide them
        cols = [k for k, c in enumerate(line) if c != FILL]
        for m in DOUBLE_SPACE_RE.finditer(squeezed):
            out.append(Finding('FAIL', 'double space', f'{len(m.group(0))} spaces in a row', source, n,
                               cols[m.start()] + 1))

        if channel == 'instagram':
            continue
        f, val, problem = label_field(line.replace(FILL, ''), channel)
        if problem:
            out.append(Finding('UNKNOWN', 'field', problem, source, n))
        if f is None and line.replace(FILL, '').strip():
            if forced:
                f, val = forced, line.replace(FILL, '').strip()
            elif channel == 'ebay' and i == first:
                f, val = 'title', line.replace(FILL, '').strip()
            elif channel == 'google-rsa' and not line.lstrip(FILL + ' \t').startswith('#'):
                out.append(Finding('UNKNOWN', 'field', 'line is not a headline, description or path; '
                                   "label it 'H1:', 'D1:', 'P1:' or use --field", source, n))
        if f is not None and not problem:
            fields.append((n, f, val))

    if lang in QUOTE_STYLE:
        check_quotes(lines, lang, source, out)

    if channel == 'ebay':
        for n, f, val in fields:
            if f == 'title' and '!' in val:
                out.append(Finding('WARN', 'exclamation mark', 'exclamation mark in a listing title (style, '
                                   'not an eBay rule)', source, n))

    if channel == 'instagram':
        body = visible.replace(FILL, '').strip()
        fields.append((0, 'caption', body))
        tags, mentions = len(HASHTAG_RE.findall(body)), len(MENTION_RE.findall(body))
        if tags > IG_MAX_HASHTAGS:
            out.append(Finding('FAIL', 'hashtags', f'{tags} > {IG_MAX_HASHTAGS} (source: {IG_SRC})', source))
        if mentions > IG_MAX_MENTIONS:
            out.append(Finding('FAIL', '@ tags', f'{mentions} > {IG_MAX_MENTIONS} (source: {IG_SRC})', source))

    if channel in NO_SOURCED_LIMIT:
        length = len(visible.replace(FILL, '').strip())
        out.append(Finding('UNKNOWN', 'length', f'{NO_SOURCED_LIMIT[channel]}: no hard limit in the platform '
                           f'documentation, length not checked ({length} characters)', source))
    elif channel in LIMITS:
        limits = LIMITS[channel]
        checked = False
        for n, f, val in fields:
            if f not in limits:
                out.append(Finding('UNKNOWN', 'length', f"field '{f}' has no sourced limit for {channel}", source, n))
                continue
            checked = True
            lim, src = limits[f]
            ln = display_len(val, channel)
            if ln > lim:
                shown = ' '.join(val.split())
                shown = shown if len(shown) <= 120 else shown[:117] + '...'
                out.append(Finding('FAIL', f'length ({f})', f'{ln} > {lim} (source: {src}): {shown}', source, n))
        if not checked:
            need = ', '.join(sorted(limits))
            out.append(Finding('UNKNOWN', 'length', f'no field with a limit found ({need}); '
                               "label lines 'Field: text' or use --field", source))
    return out


def result(findings: list[Finding]) -> tuple[str, int]:
    if any(f.level == 'UNKNOWN' for f in findings):
        return 'UNKNOWN', EXIT_UNKNOWN
    if any(f.level == 'FAIL' for f in findings):
        return 'FAIL', EXIT_FAIL
    return 'PASS', EXIT_PASS


def render(findings: list[Finding], status: str) -> str:
    order = {'FAIL': 0, 'UNKNOWN': 1, 'WARN': 2}
    lines = []
    for f in sorted(findings, key=lambda f: (f.source, f.line, f.col, order[f.level])):
        where = f.source + (f':{f.line}' if f.line else '') + (f':{f.col}' if f.line and f.col else '')
        lines.append(f'{where}: [{f.level} {f.check}] {f.message}')
    lines.append(', '.join(f'{sum(1 for f in findings if f.level == k)} {k}' for k in order))
    lines.append(status)
    return '\n'.join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='Mechanical copy check (PASS / FAIL / UNKNOWN).')
    p.add_argument('inputs', nargs='*', metavar='FILE', help="files, or '-' for stdin")
    p.add_argument('--text', action='append', default=[], metavar='COPY',
                   help='the copy itself (repeatable; copy starting with -- goes in as --text=--copy)')
    p.add_argument('--channel', required=True, choices=CHANNELS)
    p.add_argument('--lang', required=True, help=f'BCP 47 tag; checked by its language: {", ".join(LANGS)}')
    p.add_argument('--field', choices=FIELDS, help='every non-empty line is this field (e.g. a list of headlines)')
    p.add_argument('--html', action='store_true', help='read stdin and --text as HTML (.html/.htm files always are)')
    p.add_argument('--strict-dashes', action='store_true', help='en dash and figure dash are FAIL, not WARN')
    p.add_argument('--json', action='store_true', help='machine-readable output')
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8')  # type: ignore[union-attr]
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    if not args.inputs and not args.text:
        print('textcheck: nothing to check; give files, "-" for stdin or --text "copy"', file=sys.stderr)
        return EXIT_USAGE
    findings: list[Finding] = []
    try:
        lang = norm_lang(args.lang)
        items: list[tuple[str, str, bool]] = []
        for arg in args.inputs:
            if arg == '-':
                items.append(('<stdin>', sys.stdin.buffer.read().decode('utf-8-sig'), args.html))
            else:
                with open(arg, encoding='utf-8-sig') as fh:
                    items.append((arg, fh.read(), args.html or arg.lower().endswith(('.html', '.htm'))))
        items += [(f'<text{i}>', t, args.html) for i, t in enumerate(args.text, 1)]
    except (UsageError, OSError, UnicodeDecodeError) as e:
        print(f'textcheck: {e}', file=sys.stderr)
        return EXIT_USAGE
    for source, text, html in items:
        findings += check_text(text, source, args.channel, lang, args.field, html, args.strict_dashes)
    status, code = result(findings)
    if args.json:
        print(json.dumps({'version': __version__, 'status': status, 'exit_code': code, 'channel': args.channel,
                          'lang': lang, 'findings': [asdict(f) for f in findings]}, ensure_ascii=False, indent=1))
    else:
        print(render(findings, status))
    return code


if __name__ == '__main__':
    sys.exit(main())
