"""The morning brief (plan items 1-10): sent to admins and managers on weekdays, or on demand with `brief`.

    Summary line · Projects (progress, overdue, Ping button) · People with pending tasks · Since yesterday ·
    Due today / tomorrow · Blocked · Last week (Mondays)

Built from records, no AI. Admins see every project; managers their reporting line and the projects it works in.
run() is called every workflow tick and sends each person's brief once per weekday, within 3 hours of their
brief time (Employee.brief_time, organisation time), if they have connected Google Chat.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from sqlalchemy import select
from backend.app.models import ChatLink, Dependency, Employee, WorkItem, now
from backend.app.services.manager_chat import (_button, _card, _counts_line, _ctx, _esc, _section, _task_widget, _project_summaries,
                                               can_ping_groups, scope_ids, scoped_rows)
from backend.app.services.status_report import _date, _line, counts
from backend.app.services.work import OPEN_DEP, today

BRIEF_WINDOW_HOURS = 3


def compose(db, user) -> dict:
    ctx, t = _ctx(db), today()
    rows = scoped_rows(db, user)
    open_rows = [r for r in rows if not r['done']]
    summaries = [s for s in _project_summaries(db, user) if s[2]['open']]
    first = user.name.split()[0]
    sections, md = [], []

    c = counts(rows)
    since = now() - timedelta(hours=24)
    done_today = [r for r in rows if r['done'] and r['work'].completed_at and r['work'].completed_at >= since]
    summary = (f'📊 {len(summaries)} active projects · 🟡 {c["open"]} open · 🔴 {c["late"]} overdue · ⛔ {c["blocked"]} blocked'
               + (f' · ✅ {len(done_today)} done since yesterday' if done_today else ''))
    sections.append({'widgets': [{'textParagraph': {'text': summary}}]})
    md.append(summary)

    # 1-3. Projects, worst first, with a Ping button each.
    if summaries:
        widgets = []
        for project, items, pc in summaries:
            code = ctx['project_code'](project.id)
            pending = defaultdict(lambda: [0, 0])
            for r in items:
                if not r['done'] and r['work'].owner_id:
                    pending[r['work'].owner_id][0] += 1
                    pending[r['work'].owner_id][1] += 1 if r['late'] else 0
            who = ', '.join(f'{ctx["person_name"](pid).split()[0]}{" 🔴" + str(late) if late else ""}'
                            for pid, (n, late) in sorted(pending.items(), key=lambda kv: -kv[1][1])[:6])
            widget = {'text': ('🔴 ' if pc['late'] or pc['blocked'] else '🟢 ') + f'<b>{_esc(project.name)}</b> <font color="#80868b">#{code}</font>',
                      'bottomLabel': _counts_line(pc), 'wrapText': True}
            if who:
                widget['topLabel'] = f'Pending: {who}'
            if can_ping_groups(user):
                widget['button'] = _button('Ping', 'ping_preview', kind='project', target=project.id)
            widgets.append({'decoratedText': widget})
            md.append(f'- `{project.name}` #{code} — {_counts_line(pc)}' + (f' · pending: {who}' if who else ''))
        sections.append(_section('📁 Projects', widgets, keep=6))

    # 2. People with pending tasks (team only).
    team = scope_ids(db, user) - {user.id}
    by_person = defaultdict(list)
    for r in open_rows:
        if r['work'].owner_id in team:
            by_person[r['work'].owner_id].append(r)
    if by_person:
        lines = []
        for pid, items in sorted(by_person.items(), key=lambda kv: (-counts(kv[1])['late'], ctx['person_name'](kv[0]))):
            pc = counts(items)
            lines.append(('🔴 ' if pc['late'] else '🟢 ') + f'<b>{_esc(ctx["person_name"](pid))}</b> — {pc["open"]} pending'
                         + (f' · {pc["late"]} overdue' if pc['late'] else ' · on time'))
        chunks = [lines[i:i + 6] for i in range(0, len(lines), 6)]
        sections.append(_section(f'👥 People with pending tasks ({len(by_person)})',
                                 [{'textParagraph': {'text': '<br>'.join(chunk)}} for chunk in chunks], keep=1))

    # 4. Since yesterday.
    newly_late = [r for r in open_rows if r['due'] == t - timedelta(days=1)]
    deps = list(db.scalars(select(Dependency).where(Dependency.status.in_(OPEN_DEP), Dependency.created_at >= since)))
    mine = {r['work'].id for r in rows}
    new_blockers = [d for d in deps if d.work_item_id in mine]
    if done_today or newly_late or new_blockers:
        widgets = [_task_widget(ctx, r) for r in done_today[:8]] + [_task_widget(ctx, r) for r in newly_late[:8]]
        widgets += [{'decoratedText': {'text': f'⛔ <b>{_esc(db.get(WorkItem, d.work_item_id).title)}</b> #{d.work_item_id}',
                                       'bottomLabel': f'waits on {ctx["person_name"](d.owner_id)}: {d.deliverable[:60]}', 'wrapText': True}}
                    for d in new_blockers[:8]]
        sections.append(_section('🌅 Since yesterday', widgets, keep=4))

    # 5. Due today / tomorrow.
    due_today = [r for r in open_rows if r['due'] == t]
    due_tomorrow = [r for r in open_rows if r['due'] == t + timedelta(days=1)]
    if due_today:
        sections.append(_section(f'📅 Due today ({len(due_today)})', [_task_widget(ctx, r) for r in due_today[:15]], keep=4))
        md.append('**📅 Due today**\n' + '\n'.join(_line(r, owner=ctx['person_name'](r['work'].owner_id)) for r in due_today[:15]))
    if due_tomorrow:
        sections.append(_section(f'📅 Due tomorrow ({len(due_tomorrow)})', [_task_widget(ctx, r) for r in due_tomorrow[:15]], keep=4))
        md.append('**📅 Due tomorrow**\n' + '\n'.join(_line(r, owner=ctx['person_name'](r['work'].owner_id)) for r in due_tomorrow[:15]))

    # 6. Blocked: open dependencies on work in view, oldest first.
    open_ids = {r['work'].id for r in open_rows}
    blocking = sorted((d for d in db.scalars(select(Dependency).where(Dependency.status.in_(OPEN_DEP))) if d.work_item_id in open_ids
                       and d.status in ('Blocked', 'At Risk', 'Requested', 'Accepted', 'In Progress')), key=lambda d: d.created_at)
    if blocking:
        widgets = []
        for d in blocking[:12]:
            work = db.get(WorkItem, d.work_item_id)
            waited = (now() - d.created_at).days
            late = f' · 🔴 due {_date(d.due_date)}' if d.due_date < t else f' · 📅 {_date(d.due_date)}'
            widgets.append({'decoratedText': {'topLabel': f'{ctx["person_name"](work.owner_id)} waits on {ctx["person_name"](d.owner_id)}',
                                              'text': f'⛔ <b>{_esc(work.title)}</b> #{work.id}',
                                              'bottomLabel': f'{d.deliverable[:60]} · {d.status} · {waited}d waiting{late}', 'wrapText': True}})
        sections.append(_section(f'⛔ Waiting on others ({len(blocking)})', widgets, keep=3))

    # 10. Mondays: last week.
    if t.weekday() == 0:
        week_ago = now() - timedelta(days=7)
        completed = [r for r in rows if r['done'] and r['work'].completed_at and r['work'].completed_at >= week_ago]
        planned = [r for r in rows if r['due'] and t - timedelta(days=7) <= r['due'] < t]
        on_time = [r for r in planned if r['done']]
        hours = sum(r.get('effort') or 0 for r in completed)
        text = (f'✅ {len(completed)} tasks completed ({hours:g}h of planned effort) · '
                f'📅 {len(on_time)} of {len(planned)} tasks due last week are done')
        sections.append(_section('📈 Last week', [{'textParagraph': {'text': text}}]))
        md.append(text)

    title = f'☀️ Good morning, {first}'
    subtitle = f'{t.strftime("%A")} {t.day} {t.strftime("%b")} · morning brief'
    return {'reply': f'**{title}**\n\n' + '\n\n'.join(md), 'chat': _card(title, subtitle, sections, f'{title}: {summary}', card_id='brief')}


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
