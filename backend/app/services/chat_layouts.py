"""Google Chat layouts for status reports. Pick one in chat with `layout <name>`; `layout` lists them.

    classic   the original card: text lines per section
    people    scoreboard: one row per person with counts and an Open button that drills into their tasks
    rows      one card row per task: project · owner on top, task name, progress · date · hours below
    triage    grouped by urgency: overdue, blocked / at risk, due soon; on-track people as one line
    table     aligned monospace table of people (or projects), plus the most overdue tasks

All of them are built from records (status_report.structured): no AI, no tokens.
The choice is kept per person in memory (resets when the server restarts); STATUS_LAYOUT sets the default.
"""
import html
import os
from datetime import timedelta
from backend.app.services.status_report import _bar, _date, _icon, counts
from backend.app.services.work import today

LAYOUTS = {
    'classic': 'the original card, text lines per section',
    'people': 'one row per person with counts; tap Open to see their tasks',
    'rows': 'one tidy row per task (project · owner, name, progress · date · hours)',
    'triage': 'grouped by urgency: overdue, blocked / at risk, due soon',
    'table': 'an aligned table of people or projects, plus the most overdue tasks',
}
_chosen: dict[int, str] = {}
ROW_LIMIT = 25


def current(employee_id: int) -> str:
    return _chosen.get(employee_id) or (os.getenv('STATUS_LAYOUT', '').strip().lower() if os.getenv('STATUS_LAYOUT', '').strip().lower() in LAYOUTS else 'classic')


def command(employee_id: int, cmd: str) -> str | None:
    """`layout` lists the layouts, `layout <name>` picks one. None when the message is not a layout command."""
    parts = cmd.split()
    if not parts or parts[0] != 'layout':
        return None
    if len(parts) == 2 and parts[1] in LAYOUTS:
        _chosen[employee_id] = parts[1]
        return f'Status layout set to `{parts[1]}`. Send `status` or `team status` to see it.'
    now = current(employee_id)
    lines = [f'- `{name}`: {about}' + (' (current)' if name == now else '') for name, about in LAYOUTS.items()]
    return 'Status layouts. Pick one with `layout <name>`, e.g. `layout people`.\n\n' + '\n'.join(lines)


# ---- Pieces ----------------------------------------------------------------------------------------

def _esc(text) -> str:
    return html.escape(str(text), quote=False)


def _counts_line(c: dict) -> str:
    bits = [f'{_bar(c["pct"])} {c["pct"]}%']
    if c['late']:
        bits.append(f'🔴 {c["late"]} overdue')
    if c['blocked']:
        bits.append(f'⛔ {c["blocked"]} blocked')
    if c['risk']:
        bits.append(f'🟠 {c["risk"]} at risk')
    bits.append(f'🟡 {c["open"]} open')
    if c['done']:
        bits.append(f'✅ {c["done"]} done')
    return ' · '.join(bits)


def _task_details(r) -> str:
    w = r['work']
    if r['done']:
        return '✅ Completed'
    state = f'Overdue {r["late"]}d' if r['late'] else w.status
    bits = [state, f'{_bar(w.progress)} {w.progress}%']
    if r['due']:
        bits.append(f'📅 {_date(r["due"])}')
    if w.remaining_hours:
        bits.append(f'⏱️ {w.remaining_hours:g}h')
    return ' · '.join(bits)


def _task_row(data, r, owner=True, project=True) -> dict:
    w = r['work']
    top = ' · '.join(x for x in ((f'{data["project_name"](w.project_id)} #{data["project_code"](w.project_id)}' if project else ''),
                                (data['person_name'](w.owner_id) if owner else '')) if x)
    widget = {'text': f'{_icon(r)} <b>{_esc(w.title)}</b> <font color="#80868b">#{w.id}</font>',
              'bottomLabel': _task_details(r), 'wrapText': True}
    if top:
        widget['topLabel'] = top
    return {'decoratedText': widget}


def _section(header, widgets, keep=4) -> dict:
    section = {'header': header, 'widgets': widgets or [{'textParagraph': {'text': 'Nothing here.'}}]}
    if len(widgets) > keep + 1:
        section |= {'collapsible': True, 'uncollapsibleWidgetsCount': keep}
    return section


def _open_button(person_id: int, endpoint: str | None) -> dict:
    return {'text': 'Open', 'onClick': {'action': {'function': endpoint or 'tp_person',
                                                   'parameters': [{'key': 'op', 'value': 'person'}, {'key': 'person_id', 'value': str(person_id)}]}}}


def _card(title: str, sections: list[dict], fallback: str) -> dict:
    d = today()
    return {'fallbackText': fallback[:500], 'cardsV2': [{'cardId': 'status', 'card': {
        'header': {'title': title, 'subtitle': f'{d.strftime("%a")} {d.day} {d.strftime("%b %Y")}'}, 'sections': sections}}]}


def _urgent(rows):
    return [r for r in rows if not r['done'] and (r['late'] or r['blocked'] or r['risk'])]


def _all_rows(data):
    if 'rows' in data:
        return data['rows']
    return data['mine'] + [r for _, items in data['people'] for r in items]


# ---- Layouts ---------------------------------------------------------------------------------------

def people(data, endpoint=None) -> dict:
    sections = []
    if data['kind'] == 'person':
        return rows(data, endpoint)
    if data['kind'] == 'project':
        c = counts(data['rows'])
        sections.append({'widgets': [{'textParagraph': {'text': _counts_line(c)}}]})
    elif data['kind'] != 'team' and data['mine']:
        mine = [r for r in data['mine'] if not r['done']]
        sections.append(_section('🙋 You', [_task_row(data, r, owner=False) for r in mine[:ROW_LIMIT]], keep=3))
    widgets = []
    for pid, items in data['people']:
        c = counts(items)
        worst = next((r for r in items if not r['done']), None)
        widgets.append({'decoratedText': {
            'text': ('🔴 ' if c['late'] or c['blocked'] else '🟢 ' if c['open'] else '✅ ') + f'<b>{_esc(data["person_name"](pid))}</b>',
            'bottomLabel': _counts_line(c), 'wrapText': True,
            **({'topLabel': f'Next: {worst["work"].title[:60]}'} if worst else {}),
            'button': _open_button(pid, endpoint)}})
    if widgets:
        sections.append(_section('👥 People', widgets, keep=8))
    elif data['kind'] == 'team':
        sections.append(_section('👥 People', [{'textParagraph': {'text': 'Nobody reports to you in TeamPulse.'}}]))
    return _card(data['title'], sections, f'{data["title"]}: {len(widgets)} people')


def rows(data, endpoint=None) -> dict:
    sections = []
    if data['kind'] in ('project', 'person'):
        all_rows = data['rows']
        sections.append({'widgets': [{'textParagraph': {'text': _counts_line(counts(all_rows))}}]})
        urgent = _urgent(all_rows)
        if urgent:
            sections.append(_section('⚠️ Needs attention', [_task_row(data, r, owner=data['kind'] == 'project') for r in urgent[:ROW_LIMIT]]))
        rest = [r for r in all_rows if not r['done'] and r not in urgent]
        if rest:
            sections.append(_section('🟡 Open', [_task_row(data, r, owner=data['kind'] == 'project') for r in rest[:ROW_LIMIT]]))
        done = [r for r in all_rows if r['done']]
        if done:
            sections.append(_section(f'✅ Done ({len(done)})', [_task_row(data, r, owner=data['kind'] == 'project') for r in done[:10]], keep=0))
        return _card(data['title'], sections, data['title'])
    if data['kind'] != 'team':
        mine = [r for r in data['mine'] if not r['done']]
        if data['kind'] == 'attention':
            mine = _urgent(mine)
        if mine:
            sections.append(_section('🙋 You', [_task_row(data, r, owner=False) for r in mine[:ROW_LIMIT]]))
    for pid, items in data['people']:
        open_items = [r for r in items if not r['done']]
        if data['kind'] == 'attention':
            open_items = _urgent(open_items)
        if not open_items:
            continue
        name = data['person_name'](pid)
        sections.append(_section(f'{name} — {_counts_line(counts(items))}', [_task_row(data, r, owner=False) for r in open_items[:10]], keep=2))
    if not sections:
        sections.append({'widgets': [{'textParagraph': {'text': '✅ Nothing open.'}}]})
    return _card(data['title'], sections[:20], data['title'])


def triage(data, endpoint=None) -> dict:
    all_rows = _all_rows(data)
    soon = today() + timedelta(days=3)
    late = sorted((r for r in all_rows if not r['done'] and r['late']), key=lambda r: -r['late'])
    stuck = [r for r in all_rows if not r['done'] and not r['late'] and (r['blocked'] or r['risk'])]
    due_soon = [r for r in all_rows if not r['done'] and not r['late'] and not r['blocked'] and not r['risk'] and r['due'] and r['due'] <= soon]
    owner = data['kind'] != 'person'
    sections = [{'widgets': [{'textParagraph': {'text': _counts_line(counts(all_rows))}}]}]
    if late:
        sections.append(_section(f'🔴 Overdue ({len(late)})', [_task_row(data, r, owner=owner) for r in late[:ROW_LIMIT]]))
    if stuck:
        sections.append(_section(f'🟠 Blocked or at risk ({len(stuck)})', [_task_row(data, r, owner=owner) for r in stuck[:ROW_LIMIT]]))
    if due_soon:
        sections.append(_section(f'📅 Due in 3 days ({len(due_soon)})', [_task_row(data, r, owner=owner) for r in due_soon[:ROW_LIMIT]]))
    if data.get('people'):
        fine = [data['person_name'](pid) for pid, items in data['people']
                if not any(not r['done'] and (r['late'] or r['blocked'] or r['risk']) for r in items)]
        if fine:
            sections.append(_section('🟢 On track', [{'textParagraph': {'text': ', '.join(f'<b>{_esc(n)}</b>' for n in fine)}}]))
    if len(sections) == 1:
        sections.append({'widgets': [{'textParagraph': {'text': '✅ Nothing overdue, blocked or due soon.'}}]})
    return _card(data['title'], sections, f'{data["title"]}: {len(late)} overdue')


def table(data, endpoint=None) -> dict:
    """A plain text message with a monospace table: narrow enough for phones (about 32 characters)."""
    if data['kind'] in ('project',) or data.get('people'):
        groups = [(data['person_name'](pid), items) for pid, items in data['people']]
        head = 'Person'
    else:
        by_project = {}
        for r in _all_rows(data):
            by_project.setdefault(data['project_name'](r['work'].project_id), []).append(r)
        groups = sorted(by_project.items())
        head = 'Project'
    lines = [f'{head:<14}Open Late Done   %', '─' * 32]
    for name, items in groups[:30]:
        c = counts(items)
        label = name if len(name) <= 13 else name[:12] + '…'
        lines.append(f'{label:<14}{c["open"]:>4}{c["late"]:>5}{c["done"]:>5}{c["pct"]:>4}')
    worst = sorted((r for r in _all_rows(data) if not r['done'] and r['late']), key=lambda r: -r['late'])[:5]
    text = f'*{data["title"]}*\n```\n' + '\n'.join(lines) + '\n```'
    if worst:
        text += '\n*Most overdue*\n' + '\n'.join(
            f'🔴 `{r["work"].title[:50]}` #{r["work"].id} · {data["person_name"](r["work"].owner_id)} · {r["late"]}d late' for r in worst)
    return {'text': text}


RENDER = {'people': people, 'rows': rows, 'triage': triage, 'table': table}
