"""The one look every Google Chat card (cardsV2) shares.

    Red (#D93025) only on late counts. No coloured dots, emoji or progress blocks.
    "late", never "overdue". No project codes, open counts or done counts in rows.
    Bold the project, person or thing needed; supporting detail goes on the line below.
    One button per row; the filled style only for the reader's own most urgent item.
    Parts that are zero are left out ("0 blocked" is never shown).
    Long lists fold with collapsible + uncollapsibleWidgetsCount (Chat's own "Show more").

Builders pass names and titles through esc() before they go inside `text`.
"""
import html
import re
from backend.app.core.config import app_link

RED = '#D93025'
WIDGET_LIMIT = 100  # Google ignores the section that crosses 100 widgets and every section after it
_SYMBOLS = re.compile('[\U0001F000-\U0001FAFF\u2300-\u23FF\u25A0-\u25FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]')
_OVERDUE = re.compile(r'\boverdue\b', re.I)


def esc(text) -> str:
    return html.escape(str(text), quote=False)


def red(text) -> str:
    return f'<font color="{RED}">{text}</font>'


def plural(n: int, word: str) -> str:
    return f'{n} {word}' if n == 1 else f'{n} {word}s'


def days_late(n: int) -> str:
    return f'{plural(n, "day")} late'


def plain(text: str) -> str:
    """Text written for the web chat (emoji, progress blocks, "overdue") in the card style."""
    text = _OVERDUE.sub(lambda m: 'Late' if m.group(0)[0] == 'O' else 'late', _SYMBOLS.sub('', text or ''))
    text = re.sub(r'[ \t]{2,}', ' ', text)
    text = re.sub(r'(?: ·)+ (?=·)', ' ', text)  # a part that was only a symbol
    return re.sub(r'^(\s*(?:- )?)· ', r'\1', text, flags=re.M).strip()


def counts_line(c: dict) -> str:
    """{late} late · {blocked} blocked · {percent}% done, for a project or a person. `c` is status_report.counts()."""
    bits = []
    if c['late']:
        bits.append(red(f'{c["late"]} late'))
    if c['blocked']:
        bits.append(f'{c["blocked"]} blocked')
    bits.append(f'{c["pct"]}% done')
    return ' · '.join(bits)


def short_names(names: list[str]) -> dict[str, str]:
    """A short form for each project name: its first words, as few as tell it apart from the others
    ("Atlas Retail Intelligence" -> "Atlas")."""
    out = {}
    for name in names:
        words = name.split()
        for n in range(1, len(words) + 1):
            head = ' '.join(words[:n])
            if not any(other != name and (other + ' ').startswith(head + ' ') for other in names):
                break
        out[name] = ' '.join(words[:n]) if words else name
    return out


def join_and(items: list[str]) -> str:
    return ' and '.join(x for x in (', '.join(items[:-1]), items[-1]) if x) if items else ''


# ---- Widgets -----------------------------------------------------------------------------------

def row(text: str, bottom: str = '', top: str = '', icon: str = '', button: dict | None = None) -> dict:
    """One decoratedText row. `text` is card HTML (already escaped); labels are plain text."""
    widget = {'text': text, 'wrapText': True}
    if icon:
        widget['startIcon'] = {'materialIcon': {'name': icon}}
    if top:
        widget['topLabel'] = top
    if bottom:
        widget['bottomLabel'] = bottom
    if button:
        widget['button'] = button
    return {'decoratedText': widget}


def note(text: str) -> dict:
    return {'textParagraph': {'text': text}}


def link_button(label: str, path: str, filled: bool = False) -> dict | None:
    """A button that opens TeamPulse; None when the public address does not serve the app."""
    url = app_link(path)
    if not url:
        return None
    button = {'text': label, 'onClick': {'openLink': {'url': url}}}
    if filled:
        button['type'] = 'FILLED'
    return button


def section(header: str | None, widgets: list[dict], keep: int | None = None, empty: str = '') -> dict | None:
    """A card section. `keep` rows stay visible and the rest fold; `empty` is the one line shown when there are no rows
    (without it an empty section is dropped)."""
    if not widgets:
        if not empty:
            return None
        widgets = [note(empty)]
    out = {'widgets': widgets}
    if header:
        out['header'] = plain(header)
    if keep is not None and len(widgets) > keep:
        out |= {'collapsible': True, 'uncollapsibleWidgetsCount': keep}
    return out


def card(card_id: str, title: str, subtitle: str, sections: list[dict | None], fallback: str = '') -> dict:
    """A Chat app message with one card. Sections that would cross the widget limit are cut to fit."""
    kept, used = [], 0
    for s in sections:
        if not s:
            continue
        room = WIDGET_LIMIT - used
        if room <= 0:
            break
        if len(s['widgets']) > room:
            s = s | {'widgets': s['widgets'][:room]}
        used += len(s['widgets'])
        kept.append(s | ({'header': plain(s['header'])} if s.get('header') else {}))
    header = {'title': plain(title)}
    if subtitle:
        header['subtitle'] = plain(subtitle)
    return {'fallbackText': plain(fallback or title)[:500], 'cardsV2': [{'cardId': card_id, 'card': {'header': header, 'sections': kept}}]}


def task_row(names: dict, r: dict, owner: bool = True, project: bool = True, button: dict | None = None) -> dict:
    """One task: project and owner above, the task in bold, then its number, how late it is, the date and what is left.
    `names` has project_name(id) and person_name(id); `r` is a row from status_report._rows."""
    w = r['work']
    top = ' · '.join(x for x in (names['project_name'](w.project_id) if project else '',
                                names['person_name'](w.owner_id) if owner else '') if x)
    bits = [f'#{w.id}']
    if r['done']:
        bits.append('Completed')
    else:
        bits.append(days_late(r['late']) if r['late'] else w.status)
        if r['blocked'] and r['late']:
            bits.append('Blocked')
        if r['due'] and not r['late']:
            bits.append(f'due {r["due"].day} {r["due"].strftime("%b")}')
        bits.append(f'{w.progress or 0}% done')
        if w.remaining_hours:
            bits.append(f'{w.remaining_hours:g}h left')
    return row(f'<b>{esc(w.title)}</b>', bottom=' · '.join(bits), top=top, button=button)
