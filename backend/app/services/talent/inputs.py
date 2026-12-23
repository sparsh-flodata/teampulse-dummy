"""What the scoring model is told about people, built from TeamPulse records (docs/TALENT_MODEL_CONTRACT.md).

Never a name, email, age or gender. A fixed number of queries, however many people are asked for.
"""
import os
from collections import defaultdict
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from backend.app.models import Commitment, Dependency, EmployeeRecord, EmployeeSkill, Skill, Team, WorkItem
from backend.app.services.talent.contract import EmployeeIn, SkillIn, TaskIn
from backend.app.services.work import today

WINDOW_DAYS = 365


def _local_date(moment):
    """The organisation's calendar day of a stored (UTC) time."""
    return moment.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(os.getenv('APP_TIMEZONE', 'Asia/Kolkata'))).date()


def _skill_keys(text) -> list[str]:
    from backend.app.services.talent.skills import skill_key, split_names
    return list(dict.fromkeys(skill_key(name) for name in split_names(text)))


def finished_at(work):
    """When the person was done: handed in for verification, or completed. Waiting for a reviewer is not their delay."""
    return min(work.ready_at or work.completed_at, work.completed_at)


def blocked_days(work, dependencies) -> float | None:
    """Days the task waited on someone else, counting overlapping waits once. None when a wait has no recorded end."""
    waits = []
    for dep in dependencies:
        if dep.owner_id == work.owner_id:
            continue
        if dep.resolved_at is None and dep.status in ('Verified', 'Cancelled'):
            return None  # resolved before TeamPulse recorded when
        start, end = dep.created_at, min(dep.resolved_at or finished_at(work), finished_at(work))
        if end > start:
            waits.append((start, end))
    total, reached = timedelta(), None
    for start, end in sorted(waits):
        if reached is None or start > reached:
            total, reached = total + (end - start), end
        elif end > reached:
            total, reached = total + (end - reached), end
    return round(total / timedelta(days=1), 1)


def _from_first_confirmed(revisions):
    return revisions[next((n for n, c in enumerate(revisions) if c.confirmed_by), 0):]


def agreed_with_owner(work, revisions):
    """The dates agreed since this owner took the task: the one in force then, and later changes. Empty when it was
    already late on that day and no new date was agreed, because that delay is not theirs. A date someone else proposed
    does not count when the owner confirmed only a later one."""
    if not revisions or work.owner_since is None:
        return _from_first_confirmed(revisions)
    earlier = [c for c in revisions if c.created_at <= work.owner_since]
    theirs = earlier[-1:] + [c for c in revisions if c.created_at > work.owner_since]
    taken = _local_date(work.owner_since)
    return _from_first_confirmed([c for c in theirs if c.due_date >= taken] if theirs[0].due_date < taken else theirs)


def employees_input(db, people) -> list[EmployeeIn]:
    """One EmployeeIn per person, in the order given."""
    ids = [p.id for p in people]
    teams = {t.id: t.name for t in db.scalars(select(Team))}
    records = {r.employee_id: r for r in db.scalars(select(EmployeeRecord).where(EmployeeRecord.employee_id.in_(ids)))}
    skills = defaultdict(list)
    for row, key in db.execute(select(EmployeeSkill, Skill.key).join(Skill, Skill.id == EmployeeSkill.skill_id)
                               .where(EmployeeSkill.employee_id.in_(ids)).order_by(Skill.key)):
        skills[row.employee_id].append((key, row))

    # Every completed task says when a skill was last used; only the last 12 months are listed as tasks.
    since = today() - timedelta(days=WINDOW_DAYS)
    last_used, recent = {}, []
    for work in db.scalars(select(WorkItem).where(WorkItem.owner_id.in_(ids), WorkItem.status == 'Completed', WorkItem.completed_at.is_not(None))
                           .order_by(WorkItem.completed_at, WorkItem.id)):
        done, keys = _local_date(work.completed_at), _skill_keys(work.required_skills)
        last_used.update({(work.owner_id, key): done for key in keys})
        if done >= since:
            recent.append((work, done, keys))
    recent_ids = [work.id for work, _, _ in recent]
    agreed, waiting = defaultdict(list), defaultdict(list)
    for c in db.scalars(select(Commitment).where(Commitment.work_item_id.in_(recent_ids)).order_by(Commitment.revision)):
        agreed[c.work_item_id].append(c)
    for d in db.scalars(select(Dependency).where(Dependency.work_item_id.in_(recent_ids))):
        waiting[d.work_item_id].append(d)
    tasks = defaultdict(list)
    for work, done, keys in recent:
        if not (revisions := agreed_with_owner(work, agreed[work.id])):
            continue  # no date was ever agreed with this owner, so there is nothing to be on time for
        tasks[work.owner_id].append(TaskIn(
            task_id=work.id, project_id=work.project_id, skills=keys, priority=work.priority, estimated_hours=revisions[-1].effort_hours,
            first_due_date=revisions[0].due_date, final_due_date=revisions[-1].due_date, completed_on=_local_date(finished_at(work)),
            days_blocked_by_others=blocked_days(work, waiting[work.id])))

    out = []
    for person in people:
        record = records.get(person.id)
        out.append(EmployeeIn(
            employee_id=person.id, title=person.title, department=(record and record.department) or teams.get(person.team_id, ''),
            total_experience_years=record.total_experience_years if record else None,
            skills=[SkillIn(skill=key, level=row.level, years=row.years, last_used=last_used.get((person.id, key)),
                            manager_confirmed=row.manager_confirmed) for key, row in skills[person.id]],
            completed_tasks=tasks[person.id]))
    return out
