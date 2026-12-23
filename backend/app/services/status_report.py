"""Status reports from records, no AI involved: quick, free, and always accurate.

    "status" / "my projects"      -> needs attention, your projects and tasks, your team (managers)
    "team status" / "my team"     -> your team only
    "status of <project>"         -> one project: overall progress, every open task with its owner
    "overdue" / "what's late"     -> needs attention only

Each report is a list of sections {'header', 'lines'} in the markdown subset, so the in-app chat shows
markdown and Google Chat shows a card with one section per heading (long ones collapse).
Visibility is the same as the dashboard: visible_work / visible_projects.
"""
import re
from collections import defaultdict
from backend.app.core.access import descendants
from backend.app.core.permissions import leads
from backend.app.models import Employee
from backend.app.services.references import project_codes
from backend.app.services.work import latest_commitment, today, visible_projects, visible_work

ASK = re.compile(r'\b(status|statuses|progress report|overview|brief|summary|recap|snapshot|update me|where (are|do) (we|i) stand|how (is|are) .+ going|'
                 r'my projects|my tasks|my work|my team|team status|overdue|late|behind|at risk)\b', re.I)
NOT_A_QUESTION = re.compile(r'\d+\s*%|\b\d+(\.\d+)?\s*(h|hrs?|hours?)\b|\b(done|finished|completed|mark|set|change|move|update (the|my) )', re.I)
# Only what was asked for: "status team" / "team status" / "how is the team" is the team alone; "my status" / "my tasks" is the
# person alone; plain "status" is both.
TEAM_ONLY = re.compile(r'\b(team|team\'?s|subordinates|reports|reportees|direct reports)\b', re.I)
MINE_ONLY = re.compile(r'\bmy (own )?(status|tasks?|work|projects?)\b', re.I)
ATTENTION_ONLY = re.compile(r'\b(overdue|late|behind|at risk)\b', re.I)
TEAM_LIMIT, TASK_LIMIT = 12, 8


def wants_report(text: str) -> bool:
    text = (text or '').strip()
    return bool(text) and len(text) <= 200 and bool(ASK.search(text)) and not NOT_A_QUESTION.search(text)


# ---- One task as a line -------------------------------------------------------------------

def _bar(progress: int) -> str:
    filled = max(0, min(5, round((progress or 0) / 20)))
    return '▰' * filled + '▱' * (5 - filled)


def _date(d) -> str:
    return f'{d.day} {d.strftime("%b")}'


def _row(db, work):
    c = latest_commitment(db, work.id)
    due = c.due_date if c else None
    done = work.status == 'Completed'
    late_days = (today() - due).days if due and not done and due < today() else 0
    return {'work': work, 'due': due, 'done': done, 'late': late_days,
            'blocked': work.status in ('Blocked', 'Partially Blocked'), 'risk': bool(work.risk)}


def _icon(r) -> str:
    if r['done']:
        return '✅'
    if r['late'] or r['blocked']:
        return '🔴'
    if r['risk']:
        return '🟠'
    return '🟡' if r['work'].progress else '⚪'


def _line(r, project=None, owner=None) -> str:
    w = r['work']
    parts = [f'{_icon(r)} `{w.title}` #{w.id}' + (f' in {project}' if project else '') + (f' · `{owner}`' if owner else '')]
    if r['done']:
        parts.append('Completed')
    else:
        state = f'Overdue by {r["late"]} day{"s" if r["late"] != 1 else ""}' if r['late'] else w.status
        parts.append(state)
        parts.append(f'{_bar(w.progress)} {w.progress}%')
        if r['due']:
            parts.append(f'📅 {_date(r["due"])}')
        if w.remaining_hours:
            parts.append(f'⏱️ {w.remaining_hours:g}h left')
    return '- ' + ' · '.join(parts)


def _sort(rows):
    return sorted(rows, key=lambda r: (r['done'], -r['late'], not r['blocked'], r['due'] or today().replace(year=9999)))


def _summary(rows) -> str:
    open_rows = [r for r in rows if not r['done']]
    late = sum(1 for r in open_rows if r['late'])
    blocked = sum(1 for r in open_rows if r['blocked'])
    done = len(rows) - len(open_rows)
    effort = [(r['work'].progress or 0, max(r.get('effort') or 1, 1)) for r in rows]
    overall = round(sum(p * e for p, e in effort) / sum(e for _, e in effort)) if effort else 0
    bits = [f'{_bar(overall)} {overall}% complete', f'{len(open_rows)} open']
    if done:
        bits.append(f'✅ {done} done')
    if late:
        bits.append(f'🔴 {late} overdue')
    if blocked:
        bits.append(f'🔴 {blocked} blocked')
    if not late and not blocked and open_rows:
        bits.append('🟢 On track')
    return ' · '.join(bits)


# ---- Reports ---------------------------------------------------------------------------------

def _rows(db, works):
    rows = []
    for w in works:
        r = _row(db, w)
        c = latest_commitment(db, w.id)
        r['effort'] = c.effort_hours if c else 1
        rows.append(r)
    return rows


def _attention(rows, names, projects, limit=TASK_LIMIT):
    urgent = [r for r in _sort(rows) if not r['done'] and (r['late'] or r['blocked'] or r['risk'])]
    lines = [_line(r, projects(r['work'].project_id), names.get(r['work'].owner_id)) for r in urgent[:limit]]
    if len(urgent) > limit:
        lines.append(f'…and {len(urgent) - limit} more')
    return lines


def _by_project(rows, projects, owner_names=None):
    lines = []
    grouped = defaultdict(list)
    for r in rows:
        grouped[r['work'].project_id].append(r)
    finished = sorted(projects(pid) for pid, items in grouped.items() if all(r['done'] for r in items))
    for pid, items in sorted(grouped.items(), key=lambda kv: projects(kv[0])):
        if all(r['done'] for r in items):
            continue
        lines.append(f'{projects(pid)} — {_summary(items)}')
        open_items = [r for r in _sort(items) if not r['done']]
        for r in open_items[:TASK_LIMIT]:
            lines.append(_line(r, owner=owner_names.get(r['work'].owner_id) if owner_names else None))
        if len(open_items) > TASK_LIMIT:
            lines.append(f'…and {len(open_items) - TASK_LIMIT} more open')
        lines.append('')
    if finished:
        lines.append('✅ All done: ' + ', '.join(finished))
    return lines[:-1] if lines and not lines[-1] else lines


def _labels(db, user):
    """project id -> "`Atlas Retail Intelligence` #ARI", for the projects the user can see."""
    names, codes = {p.id: p.name for p in visible_projects(db, user)}, project_codes(db)
    return lambda pid: f'`{names.get(pid, "Project")}` #{codes.get(pid, "")}'


def personal(db, user, text: str = '') -> list[dict]:
    visible = visible_work(db, user)
    projects = _labels(db, user)
    people = {p.id: p for p in db.query(Employee).all()}
    names = {pid: p.name for pid, p in people.items()}
    team_ids = descendants(db, user.id) if leads(user) else set()
    mine = _rows(db, [w for w in visible if w.owner_id == user.id])
    team = _rows(db, [w for w in visible if w.owner_id in team_ids])
    team_only, attention_only = bool(TEAM_ONLY.search(text)), bool(ATTENTION_ONLY.search(text))
    if team_only:
        mine = []
    elif MINE_ONLY.search(text):
        team, team_ids = [], set()

    sections = []
    attention = _attention(mine + team, names, projects)
    sections.append({'header': '⚠️ Needs attention', 'lines': attention or ['- ✅ Nothing overdue or blocked.']})
    if attention_only:
        return sections

    if not team_only:
        sections.append({'header': '📁 Your projects', 'lines': _by_project(mine, projects) or ['You have no tasks right now.']})

    if team_ids and (team or team_only):
        lines, by_person = [], defaultdict(list)
        for r in team:
            by_person[r['work'].owner_id].append(r)
        team_projects = sorted({projects(r['work'].project_id) for r in team if not r['done']})
        if team_projects:
            lines.append('Projects: ' + ', '.join(team_projects))
            lines.append('')
        ordered = sorted(by_person.items(), key=lambda kv: (-sum(1 for r in kv[1] if r['late'] and not r['done']), names.get(kv[0], '')))
        for pid, items in ordered[:TEAM_LIMIT]:
            lines.append(f'`{names.get(pid, "Someone")}` — {_summary(items)}')
            open_items = [r for r in _sort(items) if not r['done']]
            for r in open_items[:5]:
                lines.append(_line(r, project=projects(r['work'].project_id)))
            if len(open_items) > 5:
                lines.append(f'…and {len(open_items) - 5} more open')
            lines.append('')
        if len(ordered) > TEAM_LIMIT:
            lines.append(f'…and {len(ordered) - TEAM_LIMIT} more people')
        idle = [names[i] for i in team_ids if i in names and people[i].active and i not in by_person]
        if idle:
            lines.append('No open tasks: ' + ', '.join(f'`{n}`' for n in sorted(idle)[:10]))
        sections.append({'header': '👥 Your team', 'lines': lines or ['No tasks in your team right now.']})
    elif team_only:
        sections.append({'header': '👥 Your team', 'lines': ['Nobody reports to you in TeamPulse.']})
    return sections


def project(db, user, project_id: int, name: str) -> list[dict]:
    people = {p.id: p.name for p in db.query(Employee).all()}
    rows = _rows(db, [w for w in visible_work(db, user) if w.project_id == project_id])
    if not rows:
        return [{'header': f'📁 {name} · #{project_codes(db).get(project_id, "")}', 'lines': ['No tasks in this project yet.']}]
    open_rows = [r for r in _sort(rows) if not r['done']]
    sections = [{'header': f'📁 {name} · #{project_codes(db).get(project_id, "")}', 'lines': [_summary(rows)]}]
    urgent = [r for r in open_rows if r['late'] or r['blocked'] or r['risk']]
    if urgent:
        sections.append({'header': '⚠️ Needs attention', 'lines': [_line(r, owner=people.get(r['work'].owner_id, 'Unassigned')) for r in urgent[:TASK_LIMIT]]})
    rest = [r for r in open_rows if r not in urgent]
    if rest:
        lines = [_line(r, owner=people.get(r['work'].owner_id, 'Unassigned')) for r in rest[:15]]
        if len(rest) > 15:
            lines.append(f'…and {len(rest) - 15} more open')
        sections.append({'header': '🟡 Open tasks', 'lines': lines})
    by_owner = defaultdict(list)
    for r in rows:
        by_owner[r['work'].owner_id].append(r)
    sections.append({'header': '👥 Who is on it', 'lines': [f'- `{people.get(pid, "Unassigned")}` — {_summary(items)}'
                                                          for pid, items in sorted(by_owner.items(), key=lambda kv: people.get(kv[0], ''))]})
    return sections


def _person_asked(db, user, text):
    """(person, question): a colleague the message names ("rohit status", "status of Rohit Singh"), or the question to
    ask back when a first name fits several people. The report is then about that person alone."""
    from backend.app.services.manager_chat import _person_named
    return _person_named(db, user, text)


def person(db, user, who) -> list[dict]:
    """One colleague's status, from the work the reader can already see."""
    rows = _rows(db, [w for w in visible_work(db, user) if w.owner_id == who.id])
    if not rows:
        return [{'header': who.name, 'lines': [f'No tasks of `{who.name}` in your view.']}]
    projects = _labels(db, user)
    sections = [{'header': who.name, 'lines': [_summary(rows)]}]
    urgent = _attention(rows, {}, projects)
    if urgent:
        sections.append({'header': '⚠️ Needs attention', 'lines': urgent})
    sections.append({'header': '📁 Projects', 'lines': _by_project(rows, projects) or ['No open tasks.']})
    return sections


def report(db, user, text: str) -> list[dict] | None:
    """The report the message asks for, or None when it is not a status question."""
    if not wants_report(text):
        return None
    match = _project_named(visible_projects(db, user), text)
    if match:
        return project(db, user, match.id, match.name)
    who, question = _person_asked(db, user, text)
    if question:
        return [{'header': 'Which person?', 'lines': [question]}]
    return person(db, user, who) if who else personal(db, user, text)


def _project_named(projects, text):
    """The project the message names, also by part of its name ("atlas retail", "insightlake"); None if unclear."""
    lowered = text.lower()
    exact = [p for p in projects if p.name.lower() in lowered]
    if exact:
        return max(exact, key=lambda p: len(p.name))
    said = set(re.findall(r'[a-z0-9]{3,}', lowered)) - {'status', 'project', 'the', 'how', 'going', 'what', 'about', 'for'}
    scored = sorted(((len(said & set(re.findall(r'[a-z0-9]{3,}', p.name.lower()))), p) for p in projects), key=lambda x: -x[0])
    if scored and scored[0][0] and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return None


def to_markdown(sections: list[dict]) -> str:
    return '\n\n'.join(f'**{s["header"]}**\n' + '\n'.join(s['lines']) for s in sections)


# ---- Structured data, for the Google Chat layouts (chat_layouts.py) ---------------------------

def structured(db, user, text: str, person_id: int | None = None) -> dict | None:
    """The same report as data: rows (dicts from _row) with plain project/owner names, for card layouts.
    kind: 'project' | 'team' | 'attention' | 'personal' | 'person' (drill-down into one person)."""
    if person_id is None and not wants_report(text):
        return None
    projects = {p.id: p.name for p in visible_projects(db, user)}
    codes = project_codes(db)
    people = {p.id: p.name for p in db.query(Employee).all()}
    data = {'project_name': lambda pid: projects.get(pid, 'Project'), 'project_code': lambda pid: codes.get(pid, ''),
            'person_name': lambda pid: people.get(pid, 'Unassigned')}
    visible = visible_work(db, user)

    if person_id is not None:
        rows = _rows(db, [w for w in visible if w.owner_id == person_id])
        return data | {'kind': 'person', 'title': people.get(person_id, 'Someone'), 'rows': _sort(rows), 'person_id': person_id}

    match = _project_named(visible_projects(db, user), text)
    if match:
        rows = _rows(db, [w for w in visible if w.project_id == match.id])
        groups = defaultdict(list)
        for r in rows:
            groups[r['work'].owner_id].append(r)
        return data | {'kind': 'project', 'title': f'{match.name} #{codes.get(match.id, "")}', 'rows': _sort(rows),
                       'people': sorted(((pid, _sort(items)) for pid, items in groups.items()),
                                        key=lambda kv: (-sum(1 for r in kv[1] if r['late'] and not r['done']), people.get(kv[0], '')))}

    who, question = _person_asked(db, user, text)
    if question:
        return None  # the text report asks which person is meant
    if who:
        return structured(db, user, '', person_id=who.id)

    team_ids = descendants(db, user.id) if leads(user) else set()
    mine = _rows(db, [w for w in visible if w.owner_id == user.id])
    team = _rows(db, [w for w in visible if w.owner_id in team_ids])
    by_person = defaultdict(list)
    for r in team:
        by_person[r['work'].owner_id].append(r)
    kind = 'attention' if ATTENTION_ONLY.search(text) else 'team' if TEAM_ONLY.search(text) else 'personal'
    if TEAM_ONLY.search(text):
        mine = []  # the team was asked for: the reader's own tasks stay out, also from the counts
    elif MINE_ONLY.search(text):
        by_person.clear()
    return data | {'kind': kind, 'title': 'Your team' if kind == 'team' else 'Needs attention' if kind == 'attention' else 'Your status',
                   'mine': _sort(mine), 'team_ids': team_ids,
                   'people': sorted(((pid, _sort(items)) for pid, items in by_person.items()),
                                    key=lambda kv: (-sum(1 for r in kv[1] if r['late'] and not r['done']), people.get(kv[0], '')))}


def counts(rows) -> dict:
    open_rows = [r for r in rows if not r['done']]
    effort = [(r['work'].progress or 0, max(r.get('effort') or 1, 1)) for r in rows]
    return {'open': len(open_rows), 'done': len(rows) - len(open_rows),
            'late': sum(1 for r in open_rows if r['late']), 'blocked': sum(1 for r in open_rows if r['blocked']),
            'risk': sum(1 for r in open_rows if r['risk'] and not r['late'] and not r['blocked']),
            'pct': round(sum(p * e for p, e in effort) / sum(e for _, e in effort)) if effort else 0}
