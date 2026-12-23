"""Phase 1 of docs/CHAT_ACTIONS_PLAN.md: projects, deadlines, pings, reminders, brief settings.

Everything here is answered from records (no AI, no tokens). handle() returns None when a message is
not one of these, so it falls through to status reports, check-ins and the assistant.

Each answer is {'reply': markdown (web chat, fallback), 'chat': Google Chat message (card or text) or None}.
Buttons send events back to the same endpoint; click() handles them.

Who may ping whom (decisions in the plan):
    project / overdue / due-day pings    managers and admins; reach every member with pending tasks in scope
    one person / one task                anyone, within allowed_recipients (reporting line, dependency owners)
"""
import difflib
import html
import re
from collections import defaultdict
from datetime import datetime, time, timedelta
from sqlalchemy import select
from backend.app.core.access import descendants
from backend.app.models import ChatLink, Employee, Project, Reminder, UpdateRequest, WorkItem, now
from backend.app.services import chat_style
from backend.app.services.references import project_codes
from backend.app.services.status_report import _bar, _date, _icon, _line, _project_named, _rows, _sort, counts
from backend.app.services.work import audit, today, visible_projects, visible_work

PING_COOLDOWN_HOURS = 4
LIST_LIMIT = 25

# ---- Text helpers -------------------------------------------------------------------------------------

KEYWORDS = ['status', 'overdue', 'brief', 'projects', 'project', 'update', 'updates', 'deadline', 'deadlines', 'tomorrow',
            'today', 'blocked', 'nudge', 'summary', 'remind', 'pending', 'unassigned', 'finish', 'compare', 'behind', 'morning']


def normalize(text: str) -> str:
    """Fix common typos in command words ("staus", "overdu", "breif"), for matching only."""
    def fix(m):
        word = m.group(0)
        low = word.lower()
        if len(low) < 4 or low in KEYWORDS:
            return word
        close = difflib.get_close_matches(low, KEYWORDS, n=1, cutoff=0.8)
        return close[0] if close else word
    return re.sub(r'[A-Za-z]+', fix, text or '')


SMALL_TALK = re.compile(r'^\s*(thanks|thank you|thank u|thx|ty|cool|great|nice|awesome|got it|noted|👍|🙏|👌|✅)[\s.!]*$', re.I)
PING_VERB = re.compile(r'\b(ping|nudge|chase|follow up|followup|ask|get|request|collect)\b', re.I)
HARD_PING = re.compile(r'\b(ping|nudge|chase|follow up|followup)\b', re.I)
GROUP_WORDS = re.compile(r'\b(team|project|everyone|everybody|all|members|people|folks|update|updates|status)\b', re.I)


def _esc(text) -> str:
    return html.escape(str(text), quote=False)


def _ctx(db):
    people = {p.id: p.name for p in db.scalars(select(Employee))}
    projects = {p.id: p.name for p in db.scalars(select(Project))}
    codes = project_codes(db)
    return {'project_name': lambda pid: projects.get(pid, 'Project'), 'project_code': lambda pid: codes.get(pid, ''),
            'person_name': lambda pid: people.get(pid, 'Unassigned'), 'people': people}


def _endpoint():
    from backend.app.channels import google_chat
    return google_chat.GOOGLE_CHAT_ENDPOINT or 'tp_action'


def _action(op: str, **params) -> dict:
    return {'action': {'function': _endpoint(),
                       'parameters': [{'key': 'op', 'value': op}] + [{'key': k, 'value': str(v)} for k, v in params.items()]}}


def _button(label: str, op: str, filled=False, **params) -> dict:
    button = {'text': label, 'onClick': _action(op, **params)}
    if filled:
        button['type'] = 'FILLED'
    return button


def _card(title: str, subtitle: str, sections: list[dict], fallback: str, card_id='tp') -> dict:
    """A card in the shared look (chat_style.py): titles and section headers lose their emoji there, and "overdue" reads "late"."""
    return chat_style.card(card_id, title, subtitle, sections, fallback)


def _section(header, widgets, keep=5) -> dict | None:
    if not widgets:
        return None
    section = {'widgets': widgets}
    if header:
        section['header'] = header
    if len(widgets) > keep + 1:
        section |= {'collapsible': True, 'uncollapsibleWidgetsCount': keep}
    return section


def _today_label() -> str:
    d = today()
    return f'{d.strftime("%a")} {d.day} {d.strftime("%b %Y")}'


def _text(md: str) -> dict:
    return {'reply': md, 'chat': None}


# ---- Scope and rows -----------------------------------------------------------------------------------

def scope_ids(db, user) -> set[int]:
    """Whose work a person's team questions cover: admins everyone, managers their reporting line, others themselves."""
    from backend.app.core import permissions as perms
    ids = perms.reach_ids(db, user, 'reports', 'view')
    if ids is perms.EVERYONE:
        return {p.id for p in db.scalars(select(Employee).where(Employee.active.is_(True)))}
    return {user.id} | set(ids)


def scoped_rows(db, user, project_id=None):
    ids = scope_ids(db, user)
    works = [w for w in visible_work(db, user) if w.owner_id in ids and (project_id is None or w.project_id == project_id)]
    return _rows(db, works)


def project_rows(db, user, project_id):
    """All work in a project the person can see (any owner)."""
    return _rows(db, [w for w in visible_work(db, user) if w.project_id == project_id])


def _task_widget(ctx, r, owner=True, project=True) -> dict:
    return chat_style.task_row(ctx, r, owner, project)


def _counts_line(c: dict) -> str:
    bits = [f'{_bar(c["pct"])} {c["pct"]}%', f'🟡 {c["open"]} open']
    if c['late']:
        bits.append(f'🔴 {c["late"]} overdue')
    if c['blocked']:
        bits.append(f'⛔ {c["blocked"]} blocked')
    if c['done']:
        bits.append(f'✅ {c["done"]} done')
    return ' · '.join(bits)


def task_list(ctx, title: str, groups: list[tuple[str, list]], empty: str, owner=True, project=True, extra=None) -> dict:
    """A list answer: markdown for the web, a card with one section per group for Google Chat."""
    md_parts, sections = [], []
    for header, rows in groups:
        if not rows:
            continue
        md_parts.append(f'**{header}**\n' + '\n'.join(
            _line(r, project=f'`{ctx["project_name"](r["work"].project_id)}` #{ctx["project_code"](r["work"].project_id)}' if project else None,
                  owner=ctx['person_name'](r['work'].owner_id) if owner else None) for r in rows[:LIST_LIMIT]))
        sections.append(_section(header, [_task_widget(ctx, r, owner, project) for r in rows[:LIST_LIMIT]]))
    if not sections:
        return _text(empty)
    if extra:
        sections.append(extra)
    return {'reply': f'**{title}**\n\n' + '\n\n'.join(md_parts), 'chat': _card(title, _today_label(), sections, title)}


# ---- Projects ------------------------------------------------------------------------------------------

def _project_summaries(db, user, only_behind=False):
    """[(project, rows, counts)] for projects with work in the person's view, worst first."""
    from backend.app.core.permissions import everyone
    org_wide = everyone(user, 'reports', 'view', db)
    rows = _rows(db, visible_work(db, user)) if org_wide else scoped_rows(db, user)
    if not org_wide:
        # Managers and employees see whole projects their people work in.
        pids = {r['work'].project_id for r in rows}
        rows = [r for pid in pids for r in project_rows(db, user, pid)]
    by_project = defaultdict(list)
    for r in rows:
        by_project[r['work'].project_id].append(r)
    projects = {p.id: p for p in visible_projects(db, user)}
    out = [(projects[pid], items, counts(items)) for pid, items in by_project.items() if pid in projects]
    if only_behind:
        out = [x for x in out if x[2]['late'] or x[2]['blocked']]
    return sorted(out, key=lambda x: (-x[2]['late'], -x[2]['blocked'], x[2]['pct'], x[0].name))


def can_ping_groups(user) -> bool:
    from backend.app.core.permissions import leads
    return leads(user)


def projects_overview(db, user, only_behind=False) -> dict:
    ctx, summaries = _ctx(db), _project_summaries(db, user, only_behind)
    if not summaries:
        return _text('✅ No project is behind right now.' if only_behind else 'No projects with tasks in your view.')
    title = '⚠️ Projects behind' if only_behind else '📊 Projects'
    widgets, md = [], []
    for project, items, c in summaries:
        code = ctx['project_code'](project.id)
        mark = '🔴' if c['late'] or c['blocked'] else '🟢' if c['open'] else '✅'
        widgets.append(chat_style.row(f'<b>{_esc(project.name)}</b><br>{chat_style.counts_line(c)}',
                                      button=_button('Ping', 'ping_preview', kind='project', target=project.id)
                                      if c['open'] and can_ping_groups(user) else None))
        md.append(f'- {mark} `{project.name}` #{code} — {_counts_line(c)}')
    return {'reply': f'**{title}**\n' + '\n'.join(md),
            'chat': _card('Projects behind' if only_behind else 'Projects, most late first', _today_label(),
                          [_section(None, widgets, keep=8)], title)}


def compare_projects(db, user) -> dict:
    summaries = _project_summaries(db, user)
    if not summaries:
        return _text('No projects with tasks in your view.')
    lines = [f'{"Project":<16}  %  Open Late', '─' * 30]
    for project, _, c in summaries:
        name = project.name if len(project.name) <= 15 else project.name[:14] + '…'
        lines.append(f'{name:<16}{c["pct"]:>3}{c["open"]:>6}{c["late"]:>5}')
    text = '*Projects compared*\n```\n' + '\n'.join(lines) + '\n```'
    return {'reply': text, 'chat': {'text': text}}


def project_people(db, user, project) -> dict:
    ctx, rows = _ctx(db), project_rows(db, user, project.id)
    by_owner = defaultdict(list)
    for r in rows:
        by_owner[r['work'].owner_id].append(r)
    if not by_owner:
        return _text(f'Nobody has tasks in `{project.name}` yet.')
    ordered = sorted(by_owner.items(), key=lambda kv: (-counts(kv[1])['late'], -counts(kv[1])['open'], ctx['person_name'](kv[0])))
    widgets = [chat_style.row(f'<b>{_esc(ctx["person_name"](pid))}</b><br>{chat_style.counts_line(counts(items))}', icon='person')
               for pid, items in ordered]
    title = f'👥 {project.name}'
    md = '\n'.join(f'- `{ctx["person_name"](pid)}` — {_counts_line(counts(items))}' for pid, items in ordered)
    return {'reply': f'**{title}**\n{md}', 'chat': _card(title, f'People, most late first · {_today_label()}',
                                                       [_section(None, widgets, keep=8), project_buttons(user, project, people=False)], title)}


def project_buttons(user, project, people=True, overdue=True) -> dict | None:
    """Buttons under a project card: Ping (managers/admins), Late only, People."""
    buttons = []
    if can_ping_groups(user):
        buttons.append(_button(f'Ping {project.name[:20]}{"…" if len(project.name) > 20 else ""}', 'ping_preview',
                               kind='project', target=project.id))
    if overdue:
        buttons.append(_button('Late only', 'project_overdue', project_id=project.id))
    if people:
        buttons.append(_button('People', 'project_people', project_id=project.id))
    return {'widgets': [{'buttonList': {'buttons': buttons}}]} if buttons else None


def project_question(db, user, project, text) -> dict | None:
    """Questions about one project. None when the message is a plain status request (status_report answers it)."""
    ctx, rows = _ctx(db), project_rows(db, user, project.id)
    low = text.lower()
    name = f'{project.name} #{ctx["project_code"](project.id)}'
    open_rows = [r for r in _sort(rows) if not r['done']]
    if re.search(r'\bwho\b.*\b(working|on|assigned|involved)\b', low):
        return project_people(db, user, project)
    if re.search(r'\bunassigned\b|\bno owner\b|\bwithout (an )?owner\b', low):
        return task_list(ctx, f'Unassigned in {name}', [('🙋 Unassigned', [r for r in open_rows if not r['work'].owner_id])],
                         f'Every open task in `{project.name}` has an owner.', owner=False, project=False)
    if re.search(r'\bblock', low):
        return task_list(ctx, f'Blocked in {name}', [('⛔ Blocked', [r for r in open_rows if r['blocked']])],
                         f'Nothing is blocked in `{project.name}`. ✅', project=False)
    if re.search(r'\bwhen\b.*\b(finish|done|complete|end|wrap|deliver)', low):
        if not open_rows:
            return _text(f'✅ Everything in `{project.name}` is completed.')
        dues = [r['due'] for r in open_rows if r['due']]
        hours = sum(r['work'].remaining_hours or 0 for r in open_rows)
        c = counts(rows)
        last = max(dues) if dues else None
        md = (f'**{name}**\n- Last open task is due 📅 {_date(last)}\n' if last else f'**{name}**\n') + \
             f'- ⏱️ {hours:g}h of work remaining across {c["open"]} open tasks\n' + \
             (f'- 🔴 {c["late"]} tasks are already overdue, so the real finish is likely later\n' if c['late'] else '') + \
             '- This is an estimate from current dates and hours, not a promise.'
        return {'reply': md, 'chat': None}
    if re.search(r'\boverdue\b|\blate\b', low):
        return task_list(ctx, f'Overdue in {name}', [('🔴 Overdue', sorted((r for r in open_rows if r['late']), key=lambda r: -r['late']))],
                         f'Nothing is overdue in `{project.name}`. ✅', project=False)
    if re.search(r'\b(done|completed|finished)\b', low) and re.search(r'\b(this week|today|recently|last 7 days|so far)\b', low):
        days = 1 if 'today' in low else 7
        since = now() - timedelta(days=days)
        done = [r for r in rows if r['done'] and r['work'].completed_at and r['work'].completed_at >= since]
        return task_list(ctx, f'Completed in {name}', [('✅ Completed ' + ('today' if days == 1 else 'in the last 7 days'), done)],
                         f'Nothing was completed in `{project.name}` ' + ('today.' if days == 1 else 'in the last 7 days.'), project=False)
    window = _due_window(low)
    if window:
        start, end, label = window
        due = [r for r in open_rows if r['due'] and start <= r['due'] <= end]
        return task_list(ctx, f'Due {label} in {name}', [(f'📅 Due {label}', due)], f'Nothing in `{project.name}` is due {label}.', project=False)
    if re.search(r"\b(what'?s left|what is left|remaining|left in|open tasks|pending tasks|pending in|open in|to do)\b", low):
        return task_list(ctx, f'Open in {name}', [('🔴 Overdue', [r for r in open_rows if r['late']]),
                                                  ('🟡 Open', [r for r in open_rows if not r['late']])],
                         f'✅ Nothing left in `{project.name}`.', project=False)
    return None


# ---- Deadlines -----------------------------------------------------------------------------------------

def _due_window(low: str):
    t = today()
    if re.search(r'\bdue today\b|\btoday\'?s deadlines?\b|\bdeadlines? today\b', low):
        return t, t, 'today'
    if re.search(r'\bdue tomorrow\b|\btomorrow\'?s deadlines?\b|\bdeadlines? tomorrow\b', low):
        return t + timedelta(days=1), t + timedelta(days=1), 'tomorrow'
    if re.search(r'\b(due|deadlines?)\b.*\bnext week\b', low):
        start = t + timedelta(days=7 - t.weekday())
        return start, start + timedelta(days=6), 'next week'
    if re.search(r'\b(due|deadlines?)\b.*\bthis week\b|\bdue in the next 7 days\b', low):
        return t, t + timedelta(days=6 - t.weekday()), 'this week'
    if re.search(r'\b(due|deadlines?)\b.*\bthis month\b', low):
        nxt = (t.replace(day=28) + timedelta(days=4)).replace(day=1)
        return t, nxt - timedelta(days=1), 'this month'
    return None


def deadlines(db, user, low) -> dict | None:
    ctx = _ctx(db)
    from backend.app.core.permissions import leads
    team = leads(user)
    if re.search(r'\b(most overdue|worst overdue|longest overdue)\b', low):
        late = sorted((r for r in scoped_rows(db, user) if not r['done'] and r['late']), key=lambda r: -r['late'])
        return task_list(ctx, 'Most overdue', [('🔴 Most overdue', late[:1])], 'Nothing is overdue. ✅')
    window = _due_window(low)
    if not window:
        return None
    start, end, label = window
    rows = [r for r in scoped_rows(db, user) if not r['done'] and r['due'] and start <= r['due'] <= end]
    if label == 'this month':
        groups = defaultdict(list)
        for r in sorted(rows, key=lambda r: r['due']):
            week_start = r['due'] - timedelta(days=r['due'].weekday())
            groups[f'📅 Week of {_date(week_start)}'].append(r)
        return task_list(ctx, 'Deadlines this month', list(groups.items()), 'No open deadlines this month.', owner=team)
    if team and re.search(r'\bteam\b', low) or label == 'next week' and team:
        by_person = defaultdict(list)
        for r in sorted(rows, key=lambda r: r['due']):
            by_person[ctx['person_name'](r['work'].owner_id)].append(r)
        return task_list(ctx, f'Due {label}', sorted(by_person.items()), f'Nothing is due {label}.', owner=False)
    return task_list(ctx, f'Due {label}', [(f'📅 Due {label}', sorted(rows, key=lambda r: r['due']))], f'Nothing is due {label}. ✅', owner=team)


# ---- Pings ---------------------------------------------------------------------------------------------

def _recently_asked(db, user, person_id) -> bool:
    since = now() - timedelta(hours=PING_COOLDOWN_HOURS)
    return bool(db.scalar(select(UpdateRequest.id).where(UpdateRequest.requester_id == user.id, UpdateRequest.recipient_id == person_id,
                                                         UpdateRequest.created_at >= since, UpdateRequest.status != 'Responded')))


def ping_targets(db, user, kind: str, target: str):
    """(title, {person_id: [rows]}, skipped [(name, reason)], error) for a ping."""
    ctx = _ctx(db)
    rows, title = [], ''
    if kind == 'project':
        project = db.get(Project, int(target))
        if not project:
            return '', {}, [], 'That project no longer exists.'
        # Decision: every member with pending tasks in the project, whatever their reporting line.
        rows = [r for r in _rows(db, list(db.scalars(select(WorkItem).where(WorkItem.project_id == project.id)))) if not r['done']]
        title = f'{project.name} #{ctx["project_code"](project.id)}'
    elif kind == 'overdue':
        rows = [r for r in scoped_rows(db, user) if not r['done'] and r['late']]
        title = 'late tasks'
    elif kind == 'due':
        day = today() + timedelta(days=1 if target == 'tomorrow' else 0)
        rows = [r for r in scoped_rows(db, user) if not r['done'] and r['due'] == day]
        title = f'tasks due {target}'
    elif kind in ('person', 'task'):
        if kind == 'task':
            work = db.get(WorkItem, int(target))
            if not work or work.id not in {w.id for w in visible_work(db, user)}:
                return '', {}, [], 'I can’t find that task in your view.'
            rows = [r for r in _rows(db, [work]) if not r['done']]
            title = f'“{work.title}” #{work.id}'
            if not rows:
                return title, {}, [], f'{title} is already completed.'
        else:
            rows = [r for r in _rows(db, [w for w in visible_work(db, user) if w.owner_id == int(target)]) if not r['done']]
            title = f'{ctx["person_name"](int(target))}’s pending tasks'
        from backend.app.services.coordination import allowed_recipients
        owner_id = rows[0]['work'].owner_id if rows else int(target)
        from backend.app.core.permissions import everyone
        if not everyone(user, 'reports', 'view', db) and owner_id not in {p.id for p in allowed_recipients(db, user)}:
            return title, {}, [], ('You can ask for updates from people in your reporting team and from people your own tasks '
                                   'depend on. Ask their manager, or record a dependency first.')
    by_person, skipped = defaultdict(list), []
    people = {p.id: p for p in db.scalars(select(Employee))}
    for r in rows:
        owner = r['work'].owner_id
        if not owner or owner == user.id:
            continue
        by_person[owner].append(r)
    if kind == 'person' and not rows and int(target) != user.id:
        by_person[int(target)] = []  # nothing open: still ask them, a ping is a message, not only about tasks
    for pid in list(by_person):
        person = people.get(pid)
        if not person or not person.active:
            skipped.append((ctx['person_name'](pid), 'inactive'))
            del by_person[pid]
        elif _recently_asked(db, user, pid):
            skipped.append((person.name, f'already asked in the last {PING_COOLDOWN_HOURS}h'))
            del by_person[pid]
    return title, dict(by_person), skipped, None


def _prompt(kind, title, note) -> str:
    base = {'project': f'Update on {title}: please share progress on your pending tasks there.',
            'overdue': 'Some of your tasks are late: please share where they stand, and a new date if one is needed.',
            'due': f'You have {title}: are they on track?',
            'person': 'Please share an update on your work.',
            'task': f'Please share an update on {title}.'}[kind]
    return base + (f'\n“{note}”' if note else '')


def ping_preview(db, user, kind: str, target: str, note: str = '') -> dict:
    if kind in ('project', 'overdue', 'due') and not can_ping_groups(user):
        return _text('Only managers and admins can ask a whole project or team for updates. You can ask the people your own '
                     'tasks depend on, e.g. “ask Pratham about the analytics mapping”.')
    title, targets, skipped, error = ping_targets(db, user, kind, target)
    if error:
        return _text(error)
    links = {link.employee_id for link in db.scalars(select(ChatLink))}
    ctx = _ctx(db)
    if not targets:
        reason = ('; '.join(f'{n} ({why})' for n, why in skipped)) if skipped else 'nobody has pending tasks there'
        return _text(f'Nobody new to ask about {title}: {reason}.')
    widgets, md = [], []
    for pid, items in sorted(targets.items(), key=lambda kv: (-counts(kv[1])['late'], ctx['person_name'](kv[0]))):
        c = counts(items)
        where = '' if pid in links else ' · inbox only (not on Google Chat yet)'
        widgets.append(chat_style.row(f'<b>{_esc(ctx["person_name"](pid))}</b><br>'
                                      + (chat_style.red(f'{c["late"]} late') + ' · ' if c['late'] else '') + f'{c["open"]} pending',
                                      bottom=where.lstrip(' ·'), icon='person'))
        md.append(f'- `{ctx["person_name"](pid)}`: {c["open"]} pending' + (f', {c["late"]} overdue' if c['late'] else '') + where)
    prompt = _prompt(kind, title, note)
    sections = [{'widgets': [{'textParagraph': {'text': f'<i>{_esc(prompt)}</i>'}}]},
                _section(f'Will ask {len(targets)} {"person" if len(targets) == 1 else "people"}', widgets, keep=8)]
    if skipped:
        sections.append(_section('Skipped', [{'textParagraph': {'text': '<br>'.join(f'{_esc(n)}: {_esc(why)}' for n, why in skipped)}}]))
    sections.append({'widgets': [{'buttonList': {'buttons': [
        _button('Send', 'ping_send', filled=True, kind=kind, target=target, note=note[:300]),
        _button('Cancel', 'ping_cancel')]}}]})
    head = f'📣 Ask for updates: {title}'
    return {'reply': f'**{head}**\n_{prompt}_\n\n' + '\n'.join(md) +
                     ('\n\nSkipped: ' + ', '.join(f'{n} ({why})' for n, why in skipped) if skipped else '') +
                     '\n\nConfirm with **Send** in Google Chat.',
            'chat': _card(head, 'Nothing is sent until you tap Send', sections, head, card_id='ping')}


def ping_send(db, user, kind: str, target: str, note: str = '') -> str:
    """Send the update requests. Returns the outcome line. Safe to call twice (the cooldown skips repeats)."""
    if kind in ('project', 'overdue', 'due') and not can_ping_groups(user):
        return 'Only managers and admins can ask a whole project or team for updates.'
    title, targets, skipped, error = ping_targets(db, user, kind, target)
    if error:
        return error
    if not targets:
        return '✅ Already sent: nobody new to ask.'
    from backend.app.channels.delivery import CHANNELS
    from backend.app.services.proactive import open_request_check_in, record_request_message
    prompt = _prompt(kind, title, note)
    people = {p.id: p for p in db.scalars(select(Employee))}
    links = {link.employee_id for link in db.scalars(select(ChatLink))}
    for pid, items in targets.items():
        person = people[pid]
        request = UpdateRequest(requester_id=user.id, recipient_id=pid, prompt=prompt, channel='google_chat', kind='request',
                                work_item_id=items[0]['work'].id if len(items) == 1 else None)
        db.add(request)
        db.flush()
        check_in = open_request_check_in(db, request, person, work_ids=[r['work'].id for r in items])
        if check_in:
            record_request_message(db, check_in, user, request)
        result = CHANNELS['google_chat'].prepare(db, request, user, person)
        request.status, request.delivery_detail = result.state, result.detail
        audit(db, user, f'Asked {person.name} for an update ({title}) through Google Chat.')
    db.commit()
    names = [people[pid].name for pid in targets]
    inbox_only = [people[pid].name for pid in targets if pid not in links]
    line = f'✅ Asked {len(names)} {"person" if len(names) == 1 else "people"}: ' + ', '.join(names) + '.'
    if inbox_only:
        line += ' Inbox only (not on Google Chat yet): ' + ', '.join(inbox_only) + '.'
    if skipped:
        line += ' Skipped: ' + ', '.join(f'{n} ({why})' for n, why in skipped) + '.'
    return line + ' Replies come back to you here.'


def ping_status(db, user) -> dict:
    since = now() - timedelta(days=3)
    requests = list(db.scalars(select(UpdateRequest).where(UpdateRequest.requester_id == user.id, UpdateRequest.created_at >= since)
                               .order_by(UpdateRequest.created_at.desc()).limit(30)))
    if not requests:
        return _text('You haven’t asked anyone for an update in the last 3 days.')
    ctx = _ctx(db)

    def ago(t):
        mins = int((now() - t).total_seconds() // 60)
        return f'{mins}m ago' if mins < 60 else f'{mins // 60}h ago' if mins < 1440 else f'{mins // 1440}d ago'
    replied = [r for r in requests if r.status == 'Responded']
    waiting = [r for r in requests if r.status != 'Responded']
    md = []
    if replied:
        md.append('**✅ Replied**\n' + '\n'.join(f'- `{ctx["person_name"](r.recipient_id)}` {ago(r.responded_at or r.created_at)}: '
                                                f'{(r.response or "").strip()[:140]}' for r in replied))
    if waiting:
        md.append('**⏳ Waiting**\n' + '\n'.join(f'- `{ctx["person_name"](r.recipient_id)}`: asked {ago(r.created_at)}' for r in waiting))
    sections = []
    if replied:
        sections.append(_section(f'Replied ({len(replied)})', [chat_style.row(
            f'<b>{_esc(ctx["person_name"](r.recipient_id))}</b><br>{_esc((r.response or "").strip()[:140])}',
            bottom=f'replied {ago(r.responded_at or r.created_at)}') for r in replied]))
    if waiting:
        sections.append(_section(f'Waiting ({len(waiting)})', [chat_style.row(
            f'<b>{_esc(ctx["person_name"](r.recipient_id))}</b>', bottom=f'asked {ago(r.created_at)} · {r.prompt[:80]}') for r in waiting]))
    return {'reply': '\n\n'.join(md), 'chat': _card('📣 Your update requests', 'Last 3 days', sections, 'Ping status')}


# A "which one?" question waits here for its answer: employee id -> (the message, the first name it used, the candidates' full
# names, when it lapses). Without this the answer ("singh") arrived as a new, unrelated message and the assistant guessed.
CHOICE_MINUTES = 10
_asked: dict[int, tuple[str, str, list[str], datetime]] = {}


def resolve_choice(employee_id: int, reply: str) -> str | None:
    """The earlier message with the full name filled in, when `reply` answers a pending "which one?" question
    ("singh", "Rohit Singh", "2"). None otherwise; any other message drops the question."""
    pending = _asked.pop(employee_id, None)
    reply = (reply or '').strip().strip('.!?').lower()
    if not pending or pending[3] < now() or not reply or len(reply) > 60:
        return None
    command, first, names, _ = pending
    words = set(reply.split())
    picked = [n for n in names if words <= set(n.lower().split())]
    if reply.isdigit() and 1 <= int(reply) <= len(names):
        picked = [names[int(reply) - 1]]
    if len(picked) != 1:
        if picked:  # still unclear ("rohit"): keep waiting
            _asked[employee_id] = pending
        return None
    return re.sub(r'(?<!\w)' + re.escape(first) + r'(?!\w)', lambda m: picked[0], command, count=1, flags=re.I)


def _person_named(db, user, text):
    """(person, error): an active person named in the text, within everyone the user can see by name."""
    low = text.lower()
    people = [p for p in db.scalars(select(Employee).where(Employee.active.is_(True))) if p.id != user.id]
    full = [p for p in people if p.name.lower() in low]
    if len(full) == 1:
        return full[0], None
    first = [p for p in people if re.search(r'(?<!\w)' + re.escape(p.name.split()[0].lower()) + r'(?!\w)', low)]
    if len(first) == 1:
        return first[0], None
    if len(first) > 1:
        names = sorted(p.name for p in first)
        said = next(n.split()[0].lower() for n in names if re.search(r'(?<!\w)' + re.escape(n.split()[0].lower()) + r'(?!\w)', low))
        _asked[user.id] = (text, said, names, now() + timedelta(minutes=CHOICE_MINUTES))
        return None, 'Which one: ' + ', '.join(f'`{n}`' for n in names) + '? Reply with the surname or the full name.'
    return None, None


def ping_intent(db, user, text) -> dict | None:
    low = text.lower()
    if not PING_VERB.search(low):
        return None
    note = text.split(':', 1)[1].strip() if ':' in text and HARD_PING.search(text.split(':', 1)[0]) else ''
    head = text.split(':', 1)[0] if note else text
    hlow = head.lower()
    if re.search(r'\b(overdue|late)\b', hlow) and re.search(r'\b(everyone|everybody|all|team|people)\b', hlow):
        return ping_preview(db, user, 'overdue', '-', note)
    if re.search(r'\bdue (today|tomorrow)\b', hlow) and GROUP_WORDS.search(hlow):
        return ping_preview(db, user, 'due', re.search(r'\bdue (today|tomorrow)\b', hlow).group(1), note)
    project = _project_named(visible_projects(db, user), head)
    task = re.search(r'\(#(\d+)\)', head)
    person, ambiguous = _person_named(db, user, head) if HARD_PING.search(hlow) or task else (None, None)
    if ambiguous and HARD_PING.search(hlow):
        return _text(ambiguous)
    if person and task:
        return ping_preview(db, user, 'task', task.group(1), note)
    if project and not person and (GROUP_WORDS.search(hlow) or HARD_PING.search(hlow)) and re.search(r'\bupdates?\b|\bping\b|\bnudge\b|\bchase\b|\bfollow', hlow):
        return ping_preview(db, user, 'project', str(project.id), note)
    if person and HARD_PING.search(hlow):
        return ping_preview(db, user, 'person', str(person.id), note)
    return None


# ---- Reminders -------------------------------------------------------------------------------------------

WEEKDAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec']


def _clock(low, default=time(9, 30)) -> time:
    m = re.search(r'\bat (\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b', low)
    if not m:
        return time(18, 0) if re.search(r'\beod\b|end of (the )?day', low) else default
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3) == 'pm' and hour < 12:
        hour += 12
    if m.group(3) == 'am' and hour == 12:
        hour = 0
    return time(min(hour, 23), min(minute, 59))


def parse_when(low: str, local: datetime) -> datetime:
    """When a reminder is due, in organisation time. Defaults to tomorrow 9:30."""
    m = re.search(r'\bin (\d+)\s*(minutes?|mins?|hours?|hrs?|h|days?)\b', low)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return local + (timedelta(minutes=n) if unit.startswith('m') else timedelta(days=n) if unit.startswith('d') else timedelta(hours=n))
    day = None
    if re.search(r'\btoday\b|\beod\b|end of (the )?day|\btonight\b', low):
        day = local.date()
    elif re.search(r'\btomorrow\b', low):
        day = local.date() + timedelta(days=1)
    else:
        for i, name in enumerate(WEEKDAYS):
            if re.search(r'\b' + name[:3] + r'(' + name[3:] + r')?\b', low):
                ahead = (i - local.weekday()) % 7 or 7
                day = local.date() + timedelta(days=ahead)
                break
        m = re.search(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+(' + '|'.join(MONTHS) + r')[a-z]*\b', low)
        if m:
            month = MONTHS.index(m.group(2)) + 1
            candidate = local.date().replace(month=month, day=int(m.group(1)))
            day = candidate if candidate >= local.date() else candidate.replace(year=candidate.year + 1)
    if day is None:
        day = local.date() if re.search(r'\bat \d', low) else local.date() + timedelta(days=1)
    when = datetime.combine(day, _clock(low), tzinfo=local.tzinfo)
    return when if when > local else when + timedelta(days=1)


def remind(db, user, text) -> dict:
    from backend.app.services.proactive import org_now, to_utc
    low = text.lower()
    local = org_now()
    when = parse_when(low, local)
    about = re.split(r'\b(?:about|to|that|re)\b', text, maxsplit=1)
    subject = about[1].strip() if len(about) > 1 else re.sub(r'^\s*remind me\s*', '', text, flags=re.I).strip()
    task = re.search(r'\(#(\d+)\)', text)
    db.add(Reminder(employee_id=user.id, text=subject[:500] or 'your reminder', work_item_id=int(task.group(1)) if task else None,
                    due_at=to_utc(when)))
    db.commit()
    label = 'today' if when.date() == local.date() else 'tomorrow' if when.date() == local.date() + timedelta(days=1) else \
        f'{when.strftime("%a")} {when.day} {when.strftime("%b")}'
    return _text(f'⏰ I’ll remind you {label} at {when.strftime("%H:%M")}: {subject[:200]}')


def send_due_reminders(db) -> int:
    from backend.app.channels import google_chat
    due = list(db.scalars(select(Reminder).where(Reminder.sent_at.is_(None), Reminder.due_at <= now()).limit(50)))
    for reminder in due:
        google_chat.queue_message(db, reminder.employee_id, f'⏰ Reminder: {reminder.text}')
        reminder.sent_at = now()
    if due:
        db.commit()
    return len(due)


# ---- Brief settings ----------------------------------------------------------------------------------------

def brief_setting(db, user, low) -> dict | None:
    if (m := re.fullmatch(r'\s*brief (?:layout )?(you|projects|people)\s*', low)):
        from backend.app.services.briefing import compose
        user.brief_layout = m.group(1)  # the template the morning brief uses from now on
        db.commit()
        return compose(db, user)
    if re.fullmatch(r'\s*brief off\s*', low):
        user.brief_enabled = False
        db.commit()
        return _text('🔕 Morning brief off. Say `brief on` to get it again.')
    if re.fullmatch(r'\s*brief on\s*', low):
        user.brief_enabled = True
        db.commit()
        return _text(f'🔔 Morning brief on, weekdays at {user.brief_time}.')
    m = re.fullmatch(r'\s*brief at (\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*', low)
    if m:
        t = _clock('at ' + m.group(0).split('at', 1)[1].strip())
        user.brief_time, user.brief_enabled = t.strftime('%H:%M'), True
        db.commit()
        return _text(f'🔔 Morning brief at {user.brief_time} on weekdays.')
    return None


# ---- Entry points --------------------------------------------------------------------------------------------

BRIEF_ASK = re.compile(r'^\s*(brief|my brief|morning brief|daily brief|morning summary|daily summary|summary|give me (the|my|a) (summary|brief)|'
                       r'good morning)\s*[.!?]*\s*$', re.I)
ALL_PROJECTS = re.compile(r'\b(all projects|projects overview|overview of projects|project status(es)?|projects status|list (of )?projects|'
                          r'how are (the |my |our )?projects( doing| going)?)\b|^\s*projects\s*$', re.I)
BEHIND = re.compile(r'\b(projects?\b.*\b(behind|late|at risk|delayed|slipping|in trouble)|(behind|at risk|delayed|late) projects?)\b', re.I)
COMPARE = re.compile(r'\bcompare (the )?projects\b|\bprojects? comparison\b', re.I)
PING_STATUS = re.compile(r'\b(ping status|who (has )?(replied|responded)|any (replies|responses)|status of my (pings|requests))\b', re.I)


def handle(db, user, text: str, confirming: bool = False) -> dict | None:
    """The answer for a Phase 1 message, or None to let the normal flow handle it."""
    raw = (text or '').strip()
    if not raw:
        return None
    if SMALL_TALK.match(raw) and not confirming:
        return _text('👍')
    norm = normalize(raw)
    low = norm.lower()
    if (setting := brief_setting(db, user, low)) is not None:
        return setting
    if BRIEF_ASK.match(norm):
        from backend.app.services.briefing import compose
        return compose(db, user)
    if PING_STATUS.search(low):
        return ping_status(db, user)
    if re.match(r'^\s*remind me\b', low):
        return remind(db, user, raw)
    if (ping := ping_intent(db, user, norm)) is not None:
        return ping
    if COMPARE.search(low):
        return compare_projects(db, user)
    if BEHIND.search(low):
        return projects_overview(db, user, only_behind=True)
    if ALL_PROJECTS.search(low):
        return projects_overview(db, user)
    project = _project_named(visible_projects(db, user), norm)
    if project and (answer := project_question(db, user, project, norm)) is not None:
        return answer
    if (answer := deadlines(db, user, low)) is not None:
        return answer
    return None


def click(db, user, params: dict) -> tuple[dict, bool] | None:
    """A button press: (message, replace_the_clicked_message). None when the op is not ours."""
    op = params.get('op')
    if op == 'ping_preview':
        result = ping_preview(db, user, params.get('kind', ''), params.get('target', ''), params.get('note', ''))
        return (result['chat'] or {'text': result['reply']}), False
    if op == 'ping_send':
        line = ping_send(db, user, params.get('kind', ''), params.get('target', ''), params.get('note', ''))
        return _card('Update requests', _today_label(), [{'widgets': [{'textParagraph': {'text': _esc(chat_style.plain(line))}}]}], line, card_id='ping'), True
    if op == 'ping_cancel':
        return _card('Update requests', _today_label(), [{'widgets': [{'textParagraph': {'text': 'Cancelled. Nobody was asked.'}}]}],
                     'Cancelled', card_id='ping'), True
    if op in ('project_overdue', 'project_people'):
        try:
            project = db.get(Project, int(params.get('project_id', '')))
        except ValueError:
            project = None
        if not project or project.id not in {p.id for p in visible_projects(db, user)}:
            return {'text': 'That project is not in your view.'}, False
        result = project_people(db, user, project) if op == 'project_people' else project_question(db, user, project, 'overdue')
        return (result['chat'] or {'text': result['reply']}), False
    return None
