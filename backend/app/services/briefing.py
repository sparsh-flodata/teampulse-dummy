"""The morning brief: sent to admins and managers on weekdays, or on demand with `brief`.

Three card templates share one data object (brief_data), so the brief can switch between them:

    you        what the reader must act on, two lines on the team, projects folded      `brief you` (default)
    projects   three totals, one short row and one Ping per project, who is waiting      `brief projects`
    people     one row and one Ping per person, for a lead running standup               `brief people`

Every number comes from the same rows: the open tasks of the projects in the reader's view. So the totals equal
the sum of the project rows and the sum of the people rows (tasks without an owner are their own row).
The look is chat_style.py: red only on late counts, "late" not "overdue", no emoji, zero parts left out.

Built from records, no AI. run() is called every workflow tick and sends each person's brief once per weekday,
within 3 hours of their brief time (Employee.brief_time, organisation time), if they have connected Google Chat.
The brief is a direct message, so names beside late counts never reach a shared space.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from sqlalchemy import select
from backend.app.models import ChatLink, Dependency, Employee, WorkItem
from backend.app.services.chat_style import (card, counts_line, days_late, esc, join_and, link_button, note, plural, red, row, section,
                                             short_names)
from backend.app.services.manager_chat import _button, _ctx, _project_summaries, can_ping_groups
from backend.app.services.work import today

BRIEF_WINDOW_HOURS = 3
LAYOUTS = ('you', 'projects', 'people')
WAITING = ('Requested', 'Accepted', 'In Progress', 'At Risk', 'Blocked')  # a dependency somebody still waits for
ROW_LIMIT = 30  # rows per list, so a card stays well inside Google's 100 widgets
WAITING_SHOWN = 5


# ---- The data object -------------------------------------------------------------------------------

def brief_data(db, user) -> dict:
    """Everything the three templates show.

    projects   [{id, name, short, counts}]              most late first, then most blocked
    totals     {open, late, blocked, blocked_projects}  sums of the project rows
    people     [{id, name, first, late, by_project: [(short name, late)], owes}]   everyone with late work, most late
               first; id None is the row for tasks without an owner
    me         the reader's entry (late 0 when nothing is late)
    waiting    [{thing, needer, owner, late, due, work_id}]   open dependencies on that work, most days late first
    on_me      the same, for dependencies the reader owes
    """
    ctx, t = _ctx(db), today()
    summaries = [s for s in _project_summaries(db, user) if s[2]['open']]
    short = short_names([p.name for p, _, _ in summaries])
    projects = [{'id': p.id, 'name': p.name, 'short': short[p.name], 'counts': c} for p, _, c in summaries]
    short_by_id = {p['id']: p['short'] for p in projects}
    open_rows = [r for _, items, _ in summaries for r in items if not r['done']]
    totals = {'open': sum(p['counts']['open'] for p in projects), 'late': sum(p['counts']['late'] for p in projects),
              'blocked': sum(p['counts']['blocked'] for p in projects),
              'blocked_projects': sum(1 for p in projects if p['counts']['blocked'])}

    def first(pid):
        return 'you' if pid == user.id else ctx['person_name'](pid).split()[0]

    def item(d, work):
        return {'thing': d.deliverable.strip() or 'Something', 'needer': work.owner_id or d.requester_id, 'owner': d.owner_id,
                'late': max(0, (t - d.due_date).days), 'due': d.due_date, 'work_id': work.id}

    in_view = {r['work'].id: r['work'] for r in open_rows}
    waiting, on_me = [], []
    for d in db.scalars(select(Dependency).where(Dependency.status.in_(WAITING))):
        work = in_view.get(d.work_item_id)
        if work:
            waiting.append(item(d, work))
        if d.owner_id == user.id:
            work = work or db.get(WorkItem, d.work_item_id)
            if work and work.status != 'Completed':
                on_me.append(item(d, work))
    order = lambda i: (-i['late'], i['due'], i['work_id'])
    waiting.sort(key=order)
    on_me.sort(key=order)

    late_by_owner = defaultdict(lambda: defaultdict(int))
    for r in open_rows:
        if r['late']:
            late_by_owner[r['work'].owner_id][r['work'].project_id] += 1

    def person(pid):
        by_project = sorted(late_by_owner.get(pid, {}).items(), key=lambda kv: (-kv[1], short_by_id[kv[0]]))
        name = ctx['person_name'](pid) if pid else 'Unassigned'
        return {'id': pid, 'name': name, 'first': name.split()[0], 'late': sum(n for _, n in by_project),
                'by_project': [(short_by_id[p], n) for p, n in by_project], 'project_ids': [p for p, _ in by_project],
                'owes': on_me if pid == user.id else [i for i in waiting if pid and i['owner'] == pid]}
    people = sorted((person(pid) for pid in late_by_owner), key=lambda p: (-p['late'], p['id'] is None, p['name']))
    return {'user': user, 'first_name': user.name.split()[0], 'date': f'{t.strftime("%A")} {t.day} {t.strftime("%b")}',
            'projects': projects, 'totals': totals, 'people': people, 'me': person(user.id), 'waiting': waiting, 'on_me': on_me,
            'first': first, 'project_name': {p['id']: p['name'] for p in projects}, 'can_ping_groups': can_ping_groups(user)}


# ---- Shared rows -----------------------------------------------------------------------------------

def _when(i) -> str:
    return days_late(i['late']) if i['late'] else f'due {i["due"].day} {i["due"].strftime("%b")}'


def _thing(text: str) -> str:
    """A deliverable inside a sentence: "Client sign-off data" -> "client sign-off data", "API contract" stays."""
    return text[0].lower() + text[1:] if len(text) > 1 and text[1].islower() else text


def _owes(data, p) -> str:
    """What a person owes a teammate; if nothing, where most of their late tasks are."""
    if p['owes']:
        i = p['owes'][0]
        who = 'You owe' if p['id'] == data['user'].id else 'Owes'
        more = f', and {len(p["owes"]) - 1} more' if len(p['owes']) > 1 else ''
        return f'{who} {data["first"](i["needer"])} {_thing(i["thing"])}{more}'
    if p['id'] is None:
        return 'No owner yet'
    top = [x for x in p['by_project'] if x[1] == p['by_project'][0][1]][:2] if p['by_project'] else []
    return 'Mostly ' + join_and([f'{name} {n}' for name, n in top]) if top else ''


def _ping_person(p) -> dict | None:
    return _button('Ping', 'ping_preview', kind='person', target=p['id']) if p['id'] else None


def _project_rows(data, ping=False) -> list[dict]:
    return [row(f'<b>{esc(p["name"])}</b><br>{counts_line(p["counts"])}',
                button=_button('Ping', 'ping_preview', kind='project', target=p['id']) if ping and data['can_ping_groups'] else None)
            for p in data['projects'][:ROW_LIMIT]]


def _all_projects(data) -> dict:
    n = len(data['projects'])
    return section(f'All {n} projects' if n != 1 else '1 project', _project_rows(data), keep=0, empty='No open tasks in your projects.')


def _card(data, layout: str, subtitle: str, sections: list) -> dict:
    t = data['totals']
    parts = [f'{t["late"]} late of {t["open"]} open' if t['late'] else f'{plural(t["open"], "task")} open, none late',
             f'{t["blocked"]} blocked' if t['blocked'] else '', f'{len(data["waiting"])} waiting' if data['waiting'] else '']
    fallback = f'Good morning, {data["first_name"]}: ' + ', '.join(x for x in parts if x)
    return card(f'morning-brief-{layout}', f'Good morning, {data["first_name"]}', ' · '.join(x for x in (data['date'], subtitle) if x),
                sections, fallback)


# ---- Template 1: You first -------------------------------------------------------------------------

def you_first(data) -> dict:
    """What the reader must act on, then two lines on the team. Projects stay folded."""
    needs = []
    for i in data['on_me'][:ROW_LIMIT]:  # people waiting on the reader come first
        needs.append(dict(text=f'<b>{esc(i["thing"])}</b>', top=f'{data["first"](i["needer"]).capitalize()} is waiting on you',
                          bottom=f'#{i["work_id"]} · {_when(i)}', icon='hourglass_top', path='/dependencies'))
    for pid, (_, n) in zip(data['me']['project_ids'], data['me']['by_project']):  # then the reader's late tasks, by project
        needs.append(dict(text=f'<b>{plural(n, "late task")}</b>', bottom=data['project_name'][pid], icon='assignment_late',
                          path=f'/projects/{pid}'))
    widgets = [row(x['text'], top=x.get('top', ''), bottom=x['bottom'], icon=x['icon'],
                   button=link_button('Open', x['path'], filled=n == 0)) for n, x in enumerate(needs)]  # filled: the most urgent only
    subtitle = '' if not needs else '1 thing needs you' if len(needs) == 1 else f'{len(needs)} things need you'

    team = []
    others = [p for p in data['people'] if p['id'] not in (None, data['user'].id)]
    if others:
        then = [f'{p["first"]} {p["late"]}' for p in others[1:5]]
        unassigned = next((p for p in data['people'] if p['id'] is None), None)
        if unassigned:
            then.append(f'unassigned {unassigned["late"]}')
        team.append(row(f'<b>{esc(others[0]["first"])}</b> has the most late work: {red(plural(others[0]["late"], "task"))}',
                        bottom='Then ' + ', '.join(then) if then else '', button=_ping_person(others[0])))
    blocked = [(p['short'], p['counts']['blocked']) for p in data['projects'] if p['counts']['blocked']]
    if blocked:
        total = data['totals']['blocked']
        team.append(row(f'<b>{plural(total, "task")} {"is" if total == 1 else "are"} blocked</b>',
                        bottom=', '.join(f'{name} {n}' for name, n in sorted(blocked, key=lambda x: -x[1]))))
    return _card(data, 'you', subtitle, [
        section('Needs you', widgets, empty='Nothing needs you today: none of your tasks is late and nobody is waiting on you.'),
        section('Team', team, empty='Nobody else has late work and nothing is blocked.'),
        _all_projects(data)])


# ---- Template 2: Projects --------------------------------------------------------------------------

def projects(data) -> dict:
    """Three totals, then one short row per project. Three projects show at first and the rest fold away."""
    t, waiting = data['totals'], data['waiting']
    items = []
    if t['late']:
        items.append({'id': 'late', 'title': f'{t["late"]} late', 'subtitle': f'of {t["open"]} open'})
    if t['blocked']:
        items.append({'id': 'blocked', 'title': f'{t["blocked"]} blocked', 'subtitle': f'in {plural(t["blocked_projects"], "project")}'})
    if waiting:
        items.append({'id': 'waiting', 'title': f'{len(waiting)} waiting', 'subtitle': 'on others'})
    totals = ({'grid': {'columnCount': len(items), 'borderStyle': {'type': 'STROKE', 'cornerRadius': 8}, 'items': items}} if items
              else note(f'Nothing is late, blocked or waiting. {plural(t["open"], "task")} open.'))

    def who(i):
        needer = data['first'](i['needer'])
        return f'{needer.capitalize()} {"need" if needer == "you" else "needs"} it from {data["first"](i["owner"])} · {_when(i)}'
    rows = [row(f'<b>{esc(i["thing"])}</b>', bottom=who(i)) for i in waiting[:WAITING_SHOWN]]
    see_all = link_button(f'See all {len(waiting)}', '/dependencies')
    if see_all and len(waiting) > 1:
        rows.append({'buttonList': {'buttons': [see_all]}})
    return _card(data, 'projects', '', [
        {'widgets': [totals]},
        section('Projects, most late first', _project_rows(data, ping=True), keep=3, empty='No open tasks in your projects.'),
        section('Waiting on someone', rows, keep=1)])


# ---- Template 3: People ----------------------------------------------------------------------------

def people(data) -> dict:
    """One row and one Ping per person, for a lead running standup."""
    t, me = data['totals'], data['me']
    subtitle = (f'{t["late"]} of {plural(t["open"], "open task")} are late' if t['late'] and t['open'] != 1 else
                'The 1 open task is late' if t['late'] else f'{plural(t["open"], "open task")}, none late')
    you = []
    if me['late'] or me['owes']:
        where = join_and([name for name, _ in me['by_project']]) if len(me['by_project']) <= 3 else plural(len(me['by_project']), 'project')
        text = red('<b>{} late</b>'.format(me['late'])) + f' in {esc(where)}' if me['late'] else '<b>Nothing late</b>'
        you.append(row(text, bottom=_owes(data, me) if me['owes'] else '', icon='person', button=link_button('Open', '/my-work', filled=True)))
    team = [row(f'<b>{esc(p["name"])}</b><br>' + red('{} late'.format(p['late'])) + f' in {plural(len(p["by_project"]), "project")}',
                bottom=_owes(data, p), icon='person', button=_ping_person(p))
            for p in data['people'][:ROW_LIMIT] if p['id'] != data['user'].id]
    return _card(data, 'people', subtitle, [
        section('You', you, empty='Nothing late and nobody is waiting on you.'),
        section('Team, most late first', team, keep=8, empty='Nobody else has late work.'),
        _all_projects(data)])


RENDER = {'you': you_first, 'projects': projects, 'people': people}


# ---- The brief -------------------------------------------------------------------------------------

def _markdown(data) -> str:
    """The same brief for the web chat (markdown subset)."""
    t = data['totals']
    top = [f'{t["late"]} late of {t["open"]} open'] if t['late'] else [f'{plural(t["open"], "task")} open, none late']
    if t['blocked']:
        top.append(f'{t["blocked"]} blocked')
    if data['waiting']:
        top.append(f'{len(data["waiting"])} waiting on others')
    parts = [f'**Good morning, {data["first_name"]}**', ' · '.join(top)]
    needs = [f'- {data["first"](i["needer"]).capitalize()} is waiting on you: {i["thing"]} (#{i["work_id"]}) · {_when(i)}' for i in data['on_me']]
    needs += [f'- {plural(n, "late task")} in `{data["project_name"][pid]}`' for pid, (_, n) in zip(data['me']['project_ids'], data['me']['by_project'])]
    parts.append('**Needs you**\n' + ('\n'.join(needs) if needs else 'Nothing needs you today.'))
    if data['projects']:
        parts.append('**Projects**\n' + '\n'.join(
            '- `{}`: '.format(p['name']) + ' · '.join(x for x in (f'{p["counts"]["late"]} late' if p['counts']['late'] else '',
                                                                  f'{p["counts"]["blocked"]} blocked' if p['counts']['blocked'] else '',
                                                                  f'{p["counts"]["pct"]}% done') if x) for p in data['projects']))
    others = [p for p in data['people'] if p['id'] != data['user'].id]
    if others:
        parts.append('**People with late work**\n' + '\n'.join(f'- `{p["name"]}`: {p["late"]} late' for p in others))
    return '\n\n'.join(parts)


def compose(db, user, layout: str | None = None) -> dict:
    layout = layout if layout in RENDER else (user.brief_layout if user.brief_layout in RENDER else 'you')
    data = brief_data(db, user)
    return {'reply': _markdown(data), 'chat': RENDER[layout](data)}


def run(db, local: datetime | None = None) -> int:
    """Send due morning briefs. Returns how many were queued."""
    from backend.app.channels import google_chat
    from backend.app.services.proactive import org_now
    local = local or org_now()
    if local.weekday() >= 5 or not google_chat.outbound_enabled():
        return 0
    linked = {link.employee_id for link in db.scalars(select(ChatLink))}
    sent = 0
    from backend.app.core.permissions import leads
    for person in db.scalars(select(Employee).where(Employee.active.is_(True),
                                                    Employee.brief_enabled.is_(True))):
        if not leads(person, db) or person.id not in linked or person.brief_sent_on == local.date():
            continue
        try:
            hour, minute = (int(x) for x in (person.brief_time or '09:30').split(':'))
        except ValueError:
            hour, minute = 9, 30
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if not (start <= local < start + timedelta(hours=BRIEF_WINDOW_HOURS)):
            continue
        brief = compose(db, person)
        if google_chat.queue_card(db, person.id, brief['chat']):
            person.brief_sent_on = local.date()
            sent += 1
    if sent:
        db.commit()
    return sent
