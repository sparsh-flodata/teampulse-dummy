"""One small markdown subset for every message TeamPulse writes.

Canonical subset (what templates and model output may use):
    paragraphs (blank line), **bold**, _italic_, `code`, "- " bullets,
    "1. " numbered items, and [text](https://...) links.

to_google_chat renders the subset in Google Chat's own syntax:
    **bold** -> *bold*, "- " -> "• ", [text](url) -> <url|text>.
    Example: "**Atlas**: 40%\n\n- item\n[docs](https://x.y)"
        -> "*Atlas*: 40%\n\n• item\n<https://x.y|docs>"
to_plain removes the markers, for notifications: "docs (https://x.y)".

Nothing outside the subset survives sanitize: HTML tags are removed, headings become bold
lines, tables become semicolon-separated lines, and links other than https are replaced by
their text. Output is capped at MAX_CHARS.
"""
import re

MAX_CHARS = 4000
LINK_ANY = re.compile(r'\[([^\]\n]{1,200})\]\(([^)\s]+)\)')
IMAGE = re.compile(r'!\[([^\]\n]*)\]\([^)\s]*\)')
HTML_TAG = re.compile(r'</?[a-zA-Z][^>\n]*>')
HEADING = re.compile(r'^\s{0,3}#{1,6}\s+(.*)$')
TABLE_RULE = re.compile(r'^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$')
BOLD = re.compile(r'\*\*([^\n]+?)\*\*')
CODE = re.compile(r'`([^`\n]+)`')
ITALIC = re.compile(r'(?<!\w)_([^_\n]+?)_(?!\w)')


def sanitize(md: str) -> str:
    text = IMAGE.sub(r'\1', (md or '').replace('\r', ''))
    text = HTML_TAG.sub('', text)
    out = []
    for line in text.split('\n'):
        stripped = line.strip()
        if '|' in stripped and TABLE_RULE.match(stripped):
            continue  # a table's header rule carries no content
        if stripped.startswith('|') and stripped.endswith('|'):
            cells = [c.strip() for c in stripped.strip('|').split('|')]
            line = '; '.join(c for c in cells if c)
        heading = HEADING.match(line)
        if heading:
            line = f'**{heading.group(1).strip()}**'
        line = re.sub(r'^(\s*)[*•] ', r'\1- ', line)
        # Models sometimes run a list together on one line ("a • b • c"): put each item on its own line.
        if line.count(' • ') >= 1:
            line = re.sub(r'\s+•\s+', '\n- ', line)
        out.append(line)
    text = LINK_ANY.sub(
        lambda m: m.group(0) if m.group(2).startswith('https://') else m.group(1),
        '\n'.join(out),
    )
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()[:MAX_CHARS]


def to_google_chat(md: str) -> str:
    text = mark_times(sanitize(md))
    text = LINK_ANY.sub(lambda m: f'<{m.group(2)}|{m.group(1)}>', text)
    text = BOLD.sub(lambda m: f'*{m.group(1)}*', text)
    text = re.sub(r'^(\s*)- ', r'\1• ', text, flags=re.M)
    return text[:MAX_CHARS]


def to_plain(md: str) -> str:
    text = sanitize(md)
    text = LINK_ANY.sub(lambda m: f'{m.group(1)} ({m.group(2)})', text)
    text = BOLD.sub(r'\1', text)
    text = CODE.sub(r'\1', text)
    text = ITALIC.sub(r'\1', text)
    return text


# ---- Google Chat cards: colored status words -------------------------------------------
# Plain Chat text cannot be colored; card text can (a small HTML subset). Used only for replies
# that list work statuses, where color helps scanning. Google's own palette.
GREEN, AMBER, RED = '#188038', '#e37400', '#d93025'
STATUS_COLORS = (
    (re.compile(r'\b(Completed|Done|On track|Approved|Confirmed)\b'), GREEN),
    (re.compile(r'\b(In progress|In Progress|Planned|Pending|Waiting|Due soon|Not started|Not Started)\b'), AMBER),
    (re.compile(r'\b(Overdue|Blocked|At risk|At Risk|Behind|Failed|Late)\b'), RED),
)


def has_status(md: str) -> bool:
    """True only for a list that shows statuses: a status word on a bullet line, not in an ordinary sentence."""
    lines = [l for l in sanitize(md).split('\n') if re.match(r'\s*(- |\d+\. )', l)]
    return any(pattern.search(l) for l in lines for pattern, _ in STATUS_COLORS)


LATE_ONLY = ((re.compile(r'(\bLate(?= by \d)|(?<=\d )late\b)'), RED),)  # "Late by 3 days", "2 late": never a word inside a task title


def to_chat_html(md: str, calm: bool = False) -> str:
    """The markdown subset as Google Chat card HTML, with status words colored.
    calm is the card look of chat_style.py: no emoji or progress blocks, "late" for "overdue", red only on late,
    names in bold instead of blue."""
    import html
    if calm:
        from backend.app.services.chat_style import plain
        text = html.escape(plain(sanitize(md)), quote=False)
    else:
        text = html.escape(mark_times(sanitize(md)), quote=False)
    for pattern, color in (LATE_ONLY if calm else STATUS_COLORS):
        text = pattern.sub(lambda m: f'<font color="{color}">{m.group(1)}</font>' if calm else f'<font color="{color}"><b>{m.group(1)}</b></font>', text)
    text = LINK_ANY.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)
    text = BOLD.sub(r'<b>\1</b>', text)
    text = ITALIC.sub(r'<i>\1</i>', text)
    text = CODE.sub(r'<b>\1</b>' if calm else r'<font color="#1a73e8"><b>\1</b></font>', text)  # names; cards have no code style
    text = re.sub(r'^(\s*)- ', r'\1• ', text, flags=re.M)
    return text.replace('\n', '<br>')[:MAX_CHARS * 2]


# ---- Markers: 📅 before dates, ⏱️ before hours, names as `code` ------------------------------
_MONTH = r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?'
_DAY = r'(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+)?'
DATE = re.compile(r'\b(?:\d{4}-\d{2}-\d{2}|' + _DAY + r'\d{1,2}(?:st|nd|rd|th)?\s+' + _MONTH + r'(?:\s+\d{4})?|'
                  + _DAY + _MONTH + r'\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?)\b')
HOURS = re.compile(r'\b\d+(?:\.\d+)?\s?(?:h|hrs?|hours?)\b')
CODE_SPAN = re.compile(r'(`[^`\n]+`)')


def _outside_code(text: str, fn) -> str:
    parts = CODE_SPAN.split(text)
    return ''.join(p if i % 2 else fn(p) for i, p in enumerate(parts))


def _mark(pattern, emoji):
    def apply(segment):
        return pattern.sub(lambda m: m.group(0) if emoji in m.string[max(0, m.start() - 4):m.start()] else f'{emoji} {m.group(0)}', segment)
    return apply


def mark_times(md: str) -> str:
    """📅 before every date and ⏱️ before every hour count, outside code spans; never twice."""
    return _outside_code(_outside_code(md or '', _mark(DATE, '📅')), _mark(HOURS, '⏱️'))


def mark_names(md: str, names) -> str:
    """Known names (projects, tasks, people) as `code`, including ones the model wrote in **bold**."""
    text = md or ''
    for name in sorted({n.strip() for n in names if n and len(n.strip()) >= 3 and '`' not in n}, key=len, reverse=True):
        bold = re.compile(r'\*\*' + re.escape(name) + r'\*\*')
        plain = re.compile(r'(?<![\w`*])' + re.escape(name) + r'(?![\w`*])')
        text = _outside_code(text, lambda seg: plain.sub(lambda m: f'`{m.group(0)}`', bold.sub(f'`{name}`', seg)))
    return text
