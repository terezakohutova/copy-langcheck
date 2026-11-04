"""Mechanical copy check: dashes, placeholders, double spaces, quotes and channel character limits.

The companion to langcheck.py. langcheck finds spelling and grammar mistakes; this finds
what a machine can always find the same way and a spellchecker never reports: a dash where
the style forbids one, a forgotten [placeholder], two spaces, straight or English quotes in
Czech, and copy that is longer than the platform accepts. Read-only, standard library only.

    python textcheck.py --channel google-rsa --lang cs --field headline headlines.txt
    python textcheck.py --channel ebay --lang en listing.txt
    python textcheck.py --channel instagram --lang sk --text "Caption with #tags"
    cat draft.md | python textcheck.py --channel generic --lang de -

Every character limit comes from the platform's own documentation (see LIMITS). Where the
platform publishes no hard limit, the length is reported as UNKNOWN, never as passed.

Exit codes: 0 PASS, 1 FAIL, 2 bad input, 3 UNKNOWN (something could not be checked).
3 wins over 1, as in langcheck.py: the findings are still listed, but fixing them would not
make the copy verified.
"""
from __future__ import annotations

import argparse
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
IG_MAX_HASHTAGS, IG_MAX_MENTIONS = 30, 20  # same source as the caption limit
# channels whose platform publishes recommended lengths but no hard limit we could source
NO_SOURCED_LIMIT = {'meta-ads': 'Meta ads (primary text, headline, description)'}
CHANNELS = ('generic', 'ebay', 'google-rsa', 'instagram', 'meta-ads')
FIELDS = ('title', 'subtitle', 'headline', 'description', 'path', 'caption')

# "Field: value" lines; H1:, D2:, P1: are the usual shorthand for RSA assets
LABEL_RE = re.compile(r'^\s*(title|subtitle|headline|description|path|caption|h\d{1,2}|d\d|p\d)\s*:\s?(.*)$', re.I)
SHORTHAND = {'h': 'headline', 'd': 'description', 'p': 'path'}

# --- characters, written as code points so no editor or hook rewrites them --------------------
FIGURE_DASH, EN_DASH, EM_DASH, BAR = chr(0x2012), chr(0x2013), chr(0x2014), chr(0x2015)
LOW_OPEN, HIGH_LEFT, HIGH_RIGHT = chr(0x201E), chr(0x201C), chr(0x201D)
# language -> (opening, closing) double quotes; others (en) are not checked
QUOTE_STYLE = {'cs': (LOW_OPEN, HIGH_LEFT), 'sk': (LOW_OPEN, HIGH_LEFT), 'de': (LOW_OPEN, HIGH_LEFT),
               'pl': (LOW_OPEN, HIGH_RIGHT)}
QUOTE_RE = re.compile('[' + re.escape('"' + LOW_OPEN + HIGH_LEFT + HIGH_RIGHT) + ']')
PLACEHOLDERS = [
    ('square brackets', re.compile(r'\[[^\]\n]*\](?![(\[:])')),  # not a Markdown link [text](url) or [ref]
    ('{{...}}', re.compile(r'\{\{[^}\n]*\}\}')),
    ('TODO', re.compile(r'\b(TODO|TBD|FIXME)\b')),
    ('XXX', re.compile(r'\bXXX+\b')),
    ('lorem ipsum', re.compile(r'\blorem ipsum\b', re.I)),
]
DOUBLE_DASH_RE = re.compile(r'(?<![-<!\w])--(?![->\w])')  # not --flag, <!-- or -->
DOUBLE_SPACE_RE = re.compile(r'(?<=\S) {2,}(?=\S)')
TAG_RE = re.compile(r'<[^>\n]*>')
HASHTAG_RE = re.compile(r'(?<![\w&])#\w+')
MENTION_RE = re.compile(r'(?<![\w.])@[\w.]+')


class UsageError(Exception):
    pass


@dataclass
class Finding:
    level: str      # FAIL, UNKNOWN, WARN, INFO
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


def display_len(s: str, channel: str) -> int:
    """Google Ads counts every double-width character (Chinese, Japanese, Korean) as 2."""
    if channel == 'google-rsa':
        return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in s)
    return len(s)


def label_field(line: str, channel: str) -> tuple[str | None, str]:
    m = LABEL_RE.match(line)
    if not m or channel not in LIMITS:
        return None, ''
    lab = m.group(1).lower()
    field = SHORTHAND[lab[0]] if lab[0] in SHORTHAND and lab[1:].isdigit() else lab
    if channel == 'google-rsa' and field == 'title':
        field = 'headline'
    if channel == 'ebay' and field == 'headline':
        field = 'title'
    return field, m.group(2).strip()


def _blank_tags(line: str) -> str:
    """Replace HTML tags with spaces of the same length, so columns stay right."""
    return TAG_RE.sub(lambda m: ' ' * len(m.group(0)), line)


def check_quotes(line: str, lang: str, source: str, n: int, out: list[Finding]) -> None:
    opening, closing = QUOTE_STYLE[lang]
    depth = 0
    for m in QUOTE_RE.finditer(line):
        ch = m.group(0)
        if ch == opening:
            depth += 1
            continue
        if ch == closing and depth:
            depth -= 1
            continue
        if ch == '"':
            what = 'straight quote'
        elif ch == closing:
            what = f'closing quote U+{ord(ch):04X} without an opening one'
        else:
            what = f'quote U+{ord(ch):04X} does not belong to the {lang} style'
        out.append(Finding('FAIL', 'quotes', f'{what}; {lang} uses U+{ord(opening):04X} ... U+{ord(closing):04X}',
                           source, n, m.start() + 1))


def check_text(text: str, source: str, channel: str, lang: str, field: str | None = None,
               html: bool = False, strict_dashes: bool = False) -> list[Finding]:
    """All findings for one text. `field` reads every non-empty line as that field."""
    out: list[Finding] = []
    text = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n'))
    if not text.strip():
        out.append(Finding('UNKNOWN', 'input', 'empty text, nothing was checked', source))
        return out
    lines = text.split('\n')
    first = next((i for i, x in enumerate(lines) if x.strip()), 0)
    fields: list[tuple[int, str, str]] = []
    en_level = 'FAIL' if strict_dashes else 'WARN'
    for i, raw in enumerate(lines):
        n = i + 1
        visible = _blank_tags(raw) if html else raw
        for ch, level, name in ((EM_DASH, 'FAIL', 'em dash U+2014'), (BAR, 'FAIL', 'horizontal bar U+2015'),
                                (EN_DASH, en_level, 'en dash U+2013'), (FIGURE_DASH, en_level, 'figure dash U+2012')):
            for m in re.finditer(ch, visible):
                out.append(Finding(level, 'dash', name, source, n, m.start() + 1))
        for m in DOUBLE_DASH_RE.finditer(visible):
            out.append(Finding('FAIL', 'dash', "'--' used as a dash", source, n, m.start() + 1))
        for name, rx in PLACEHOLDERS:
            for m in rx.finditer(visible):
                out.append(Finding('FAIL', 'placeholder', f'{name}: {m.group(0)}', source, n, m.start() + 1))
        plain = TAG_RE.sub('', raw) if html else raw  # removed, not blanked: tags must not create spaces
        for m in DOUBLE_SPACE_RE.finditer(plain):
            col = m.start() + 1 if not html else 0
            out.append(Finding('FAIL', 'double space', f'{len(m.group(0))} spaces in a row', source, n, col))
        if lang in QUOTE_STYLE:
            check_quotes(visible, lang, source, n, out)

        f, val = label_field(raw, channel)
        if f is None and field and raw.strip():
            f, val = field, raw.strip()
        if f is None and channel == 'ebay' and i == first and not field:
            f, val = 'title', raw.strip()
        if f is not None:
            fields.append((n, f, val))

    if channel == 'ebay':
        for n, f, val in fields:
            if f == 'title' and '!' in val:
                out.append(Finding('WARN', 'exclamation mark', 'exclamation mark in a listing title', source, n))

    if channel == 'instagram':
        body = text.strip()
        if not any(f == 'caption' for _, f, _ in fields):
            fields.append((0, 'caption', body))
        tags, mentions = len(HASHTAG_RE.findall(body)), len(MENTION_RE.findall(body))
        if tags > IG_MAX_HASHTAGS:
            out.append(Finding('FAIL', 'hashtags', f'{tags} > {IG_MAX_HASHTAGS} (source: {IG_SRC})', source))
        if mentions > IG_MAX_MENTIONS:
            out.append(Finding('FAIL', '@ tags', f'{mentions} > {IG_MAX_MENTIONS} (source: {IG_SRC})', source))

    if channel in NO_SOURCED_LIMIT:
        out.append(Finding('UNKNOWN', 'length', f'{NO_SOURCED_LIMIT[channel]}: no hard limit in the platform '
                           f'documentation, length not checked ({len(text.strip())} characters)', source))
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
                out.append(Finding('FAIL', f'length ({f})', f'{ln} > {lim} (source: {src}): {val}', source, n))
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
    order = {'FAIL': 0, 'UNKNOWN': 1, 'WARN': 2, 'INFO': 3}
    lines = []
    for f in sorted(findings, key=lambda f: (f.source, f.line, f.col, order[f.level])):
        where = f.source + (f':{f.line}' if f.line else '') + (f':{f.col}' if f.line and f.col else '')
        lines.append(f'{where}: [{f.level} {f.check}] {f.message}')
    counts = ', '.join(f'{sum(1 for f in findings if f.level == k)} {k}' for k in order)
    lines.append(counts)
    lines.append(status)
    return '\n'.join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='Mechanical copy check (PASS / FAIL / UNKNOWN).')
    p.add_argument('inputs', nargs='*', metavar='FILE', help="files, or '-' for stdin")
    p.add_argument('--text', action='append', default=[], metavar='COPY', help='the copy itself (repeatable)')
    p.add_argument('--channel', required=True, choices=CHANNELS)
    p.add_argument('--lang', required=True, help=f'BCP 47 tag; checked by its language: {", ".join(LANGS)}')
    p.add_argument('--field', choices=FIELDS, help='every non-empty line is this field (e.g. a list of headlines)')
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
                items.append(('<stdin>', sys.stdin.buffer.read().decode('utf-8-sig'), False))
            else:
                with open(arg, encoding='utf-8-sig') as fh:
                    items.append((arg, fh.read(), arg.lower().endswith(('.html', '.htm'))))
        items += [(f'<text{i}>', t, False) for i, t in enumerate(args.text, 1)]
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
