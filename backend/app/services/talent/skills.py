"""Skills of a person: level, years, who stated them and whether a manager confirmed them (docs/TALENT_POOL.md).

`Employee.skills` stays the comma-separated text other screens and the assistant read. It is rewritten from the rows here
after every change, and names someone typed into it directly get a row (without a level) the next time they are needed.
Nothing here commits.
"""
import math
import re
from collections import defaultdict
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from backend.app.core import permissions as perms
from backend.app.models import Employee, EmployeeSkill, Skill, SkillSuggestion, WorkItem, now
from backend.app.services.work import audit

NAME_LENGTH = 80
TEXT_LENGTH = 500  # of Employee.skills, as the employee forms allow
MAX_YEARS = 60
STATED = ('employee', 'manager')  # typed in by someone, as opposed to read from somewhere
SOURCES = STATED + ('cv', 'hr', 'chat')


# ---- Names --------------------------------------------------------------------------------------------

def _tidy(name) -> str:
    return ' '.join(str(name or '').split())


def skill_key(name) -> str:
    """'Spatial  SQL' -> 'spatial sql'. The scoring model sees this key."""
    return _tidy(name).lower()[:NAME_LENGTH].strip()


def split_names(text) -> list[str]:
    """The names in a comma-separated text such as Employee.skills or WorkItem.required_skills."""
    return [name for part in re.split(r'[,;\n]', text or '') if (name := _tidy(part))]


def _checked_name(name) -> str:
    name = _tidy(name)
    if not name:
        raise HTTPException(422, 'Enter the name of the skill.')
    if len(name) > NAME_LENGTH:
        raise HTTPException(422, f'Keep the skill name under {NAME_LENGTH} characters.')
    if split_names(name) != [name]:
        raise HTTPException(422, 'Add one skill at a time, without commas.')
    return name


def _check(level, years):
    if level is not None and (isinstance(level, bool) or level not in (1, 2, 3, 4, 5)):
        raise HTTPException(422, 'Choose a level from 1 (beginner) to 5 (expert).')
    if years is not None and (isinstance(years, bool) or not math.isfinite(years) or not 0 <= years <= MAX_YEARS):
        raise HTTPException(422, f'Enter years of experience between 0 and {MAX_YEARS}.')


def get_skill(db, name, create=False):
    """The entry of the shared skill list with this name, whatever its case or spacing."""
    key = skill_key(name)
    if not key:
        return None
    skill = db.scalar(select(Skill).where(Skill.key == key))
    if skill is None and create:
        skill = Skill(key=key, name=_tidy(name)[:NAME_LENGTH].strip())
        try:
            with db.begin_nested():
                db.add(skill)
        except IntegrityError:  # someone else added it a moment ago
            skill = db.scalar(select(Skill).where(Skill.key == key))
    return skill


def list_skills(db) -> list[dict]:
    return [{'id': s.id, 'key': s.key, 'name': s.name} for s in db.scalars(select(Skill).order_by(Skill.name))]


# ---- Who may do what ----------------------------------------------------------------------------------

def can_view(db, viewer, employee_id) -> bool:
    return perms.allows(db, viewer, 'skills', 'view', employee_id)


def can_edit(db, actor, employee_id) -> bool:
    return perms.allows(db, actor, 'skills', 'edit', employee_id)


def can_confirm(db, actor, employee_id) -> bool:
    """Someone else's skills only: nobody confirms their own, administrators included."""
    return employee_id != actor.id and perms.manages(db, actor, 'skills', 'approve', employee_id)


def _person(db, employee_id):
    person = db.get(Employee, employee_id)
    if not person:
        raise HTTPException(404, 'Employee not found.')
    return person


# ---- The text column ----------------------------------------------------------------------------------

def _ordered(rows):
    """[(EmployeeSkill, Skill)], strongest first."""
    return sorted(rows, key=lambda r: (-(r[0].level or 0), r[1].name.lower()))


def _rows(db, employee_ids):
    out = defaultdict(list)
    for row, skill in db.execute(select(EmployeeSkill, Skill).join(Skill, Skill.id == EmployeeSkill.skill_id)
                                 .where(EmployeeSkill.employee_id.in_(employee_ids))):
        out[row.employee_id].append((row, skill))
    return out


def _add_from_text(db, people, again=True) -> int:
    """A row, without a level, for each name in Employee.skills that has none. Deletes and changes nothing."""
    wanted = {p.id: {skill_key(n): n for n in split_names(p.skills)} for p in people if (p.skills or '').strip()}
    if not wanted:
        return 0
    have = {pid: {skill.key for _, skill in rows} for pid, rows in _rows(db, list(wanted)).items()}
    missing = [(pid, key, name) for pid, names in wanted.items() for key, name in names.items() if key not in have.get(pid, ())]
    if not missing:
        return 0
    try:
        with db.begin_nested():  # another request may be adding the same names right now
            skills = {s.key: s for s in db.scalars(select(Skill).where(Skill.key.in_({key for _, key, _ in missing})))}
            for _, key, name in missing:
                if key not in skills:
                    skills[key] = Skill(key=key, name=name[:NAME_LENGTH].strip())
                    db.add(skills[key])
            db.flush()
            db.add_all([EmployeeSkill(employee_id=pid, skill_id=skills[key].id, source='legacy') for pid, key, _ in missing])
    except IntegrityError:  # it was: look again, once
        return _add_from_text(db, people, again=False) if again else 0
    return len(missing)


def backfill(db) -> int:
    """Rows for everyone's Employee.skills text; the number added. Safe to repeat (runs at every start)."""
    return _add_from_text(db, list(db.scalars(select(Employee))))


def _sync_text(db, person):
    db.flush()
    text = ''
    for _, skill in _ordered(_rows(db, [person.id])[person.id]):
        longer = f'{text}, {skill.name}' if text else skill.name
        if len(longer) > TEXT_LENGTH:
            break
        text = longer
    person.skills = text
    db.flush()


# ---- Reading ------------------------------------------------------------------------------------------

def skills_of(db, employee_ids) -> dict[int, list[dict]]:
    """{employee id: [EmployeeSkillView]} for many people, in a fixed number of queries."""
    ids = list(dict.fromkeys(employee_ids))
    if not ids:
        return {}
    _add_from_text(db, list(db.scalars(select(Employee).where(Employee.id.in_(ids)))))
    used = defaultdict(list)  # (employee id, skill key) -> when each completed task that needed it was done
    for owner_id, needed, done_at in db.execute(select(WorkItem.owner_id, WorkItem.required_skills, WorkItem.completed_at).where(
            WorkItem.owner_id.in_(ids), WorkItem.status == 'Completed', WorkItem.required_skills != '')):
        for key in {skill_key(n) for n in split_names(needed)}:
            used[(owner_id, key)].append(done_at)
    rows = _rows(db, ids)
    return {pid: [_view(row, skill, used.get((pid, skill.key), [])) for row, skill in _ordered(rows.get(pid, []))] for pid in ids}


def _view(row, skill, done) -> dict:
    dates = [d for d in done if d]  # work completed before completion dates were recorded has none
    return {'skill_id': skill.id, 'key': skill.key, 'name': skill.name, 'level': row.level, 'years': row.years, 'source': row.source,
            'manager_confirmed': row.manager_confirmed, 'last_used': str(max(dates).date()) if dates else None, 'completed_tasks': len(done)}


def employee_skills(db, employee_id) -> list[dict]:
    return skills_of(db, [employee_id]).get(employee_id, [])


def skills_page(db, viewer, employee_id) -> dict:
    """What GET /people/{id}/skills returns. Open suggestions are shown to the person themself only."""
    _person(db, employee_id)
    if not can_view(db, viewer, employee_id):
        raise HTTPException(403, 'Skills are visible to the person and to the managers above them.')
    suggestions = db.execute(select(SkillSuggestion, Skill).join(Skill, Skill.id == SkillSuggestion.skill_id).where(
        SkillSuggestion.employee_id == employee_id, SkillSuggestion.status == 'Open').order_by(SkillSuggestion.id)) if viewer.id == employee_id else ()
    return {'employee_id': employee_id, 'skills': employee_skills(db, employee_id),
            'suggestions': [{'id': s.id, 'skill_id': skill.id, 'name': skill.name} for s, skill in suggestions],
            'can_edit': can_edit(db, viewer, employee_id), 'can_confirm': can_confirm(db, viewer, employee_id)}


# ---- Changing -----------------------------------------------------------------------------------------

def _apply(db, actor, person, row, level, years, source) -> bool:
    """Set the values on a row; True when something changed. A manager's own entry counts as confirming it."""
    before = (row.level, row.years, row.manager_confirmed)
    if (row.level, row.years) != (level, years):
        row.level, row.years, row.updated_at = level, years, now()
        row.source = 'manager' if source == 'employee' and actor.id != person.id else source
        row.manager_confirmed, row.confirmed_by, row.confirmed_at = False, None, None
    if source in STATED and level is not None and not row.manager_confirmed and can_confirm(db, actor, person.id):
        row.manager_confirmed, row.confirmed_by, row.confirmed_at = True, actor.id, now()
    return (row.level, row.years, row.manager_confirmed) != before


def write_skill(db, actor, employee_id, name, level=None, years=None, source='employee'):
    """(row, 'added' | 'updated' | None). set_skill without the audit line, for callers that write one for many skills."""
    name = _checked_name(name)
    _check(level, years)
    if source not in SOURCES:
        raise HTTPException(422, 'Unknown source for a skill.')
    person = _person(db, employee_id)
    if not (can_edit(db, actor, employee_id) or (source == 'cv' and can_confirm(db, actor, employee_id))):
        raise HTTPException(403, 'You do not have permission to change this person’s skills.')
    _add_from_text(db, [person])
    skill = get_skill(db, name, create=True)
    row = db.scalar(select(EmployeeSkill).where(EmployeeSkill.employee_id == employee_id, EmployeeSkill.skill_id == skill.id))
    if row and row.manager_confirmed and source not in STATED:
        return row, None  # a CV, HR data or a chat message never overrules what a manager confirmed
    added = row is None
    if added:
        row = EmployeeSkill(employee_id=employee_id, skill_id=skill.id, manager_confirmed=False,
                            source='manager' if source == 'employee' and actor.id != employee_id else source)
        db.add(row)
    changed = _apply(db, actor, person, row, row.level if level is None else level, row.years if years is None else years, source)
    if added or changed:
        _sync_text(db, person)
    return row, 'added' if added else 'updated' if changed else None


def set_skill(db, actor, employee_id, name, level=None, years=None, source='employee'):
    """Add a skill, or change it. A level or years left out keeps what is there; update_skill can clear them."""
    row, change = write_skill(db, actor, employee_id, name, level, years, source)
    if change:
        audit(db, actor, f'{change.capitalize()} the skill “{db.get(Skill, row.skill_id).name}” for {_person(db, employee_id).name}.')
    return row


def _own_row(db, employee_id, skill_id):
    """The row, held until the transaction ends, with the values it has now."""
    person = _person(db, employee_id)
    _add_from_text(db, [person])
    row = db.scalar(select(EmployeeSkill).where(EmployeeSkill.employee_id == employee_id, EmployeeSkill.skill_id == skill_id)
                    .with_for_update().execution_options(populate_existing=True))
    if not row:
        raise HTTPException(404, f'{person.name} does not have this skill.')
    return person, row, db.get(Skill, skill_id)


def update_skill(db, actor, employee_id, skill_id, **changes):
    """Set exactly the given `level` and/or `years`; None clears one."""
    if not can_edit(db, actor, employee_id):
        raise HTTPException(403, 'You do not have permission to change this person’s skills.')
    person, row, skill = _own_row(db, employee_id, skill_id)
    level, years = changes.get('level', row.level), changes.get('years', row.years)
    _check(level, years)
    if _apply(db, actor, person, row, level, years, 'employee'):
        _sync_text(db, person)
        audit(db, actor, f'Updated the skill “{skill.name}” for {person.name}.')
    return row


def remove_skill(db, actor, employee_id, skill_id) -> None:
    if not can_edit(db, actor, employee_id):
        raise HTTPException(403, 'You do not have permission to change this person’s skills.')
    person, row, skill = _own_row(db, employee_id, skill_id)
    db.delete(row)
    _sync_text(db, person)
    audit(db, actor, f'Removed the skill “{skill.name}” from {person.name}.')


def confirm_skill(db, actor, employee_id, skill_id, level=None, years=None, seen=None):
    """A manager agrees with a skill, with their own level or years when they see it differently. `seen` is the (level,
    years) on their screen: when the person has changed it since, nothing is confirmed."""
    if employee_id == actor.id:
        raise HTTPException(403, 'Someone else has to confirm your skills.')
    if not can_confirm(db, actor, employee_id):
        raise HTTPException(403, 'Only a manager above this person can confirm their skills.')
    _check(level, years)
    person, row, skill = _own_row(db, employee_id, skill_id)
    if seen is not None and tuple(seen) != (row.level, row.years):
        raise HTTPException(409, f'{person.name} changed “{skill.name}” since you opened it. Check the new level and years, then confirm.')
    level, years = row.level if level is None else level, row.years if years is None else years
    if level is None:
        raise HTTPException(422, 'Choose a level from 1 to 5 to confirm this skill.')
    if _apply(db, actor, person, row, level, years, 'employee'):
        _sync_text(db, person)
        audit(db, actor, f'Confirmed the skill “{skill.name}” for {person.name}.')
    return row


# ---- Suggestions --------------------------------------------------------------------------------------

def suggest_skill(db, employee_id, name, source='chat', source_ref=''):
    """Ask the person, in their own DM, whether to add a skill noticed elsewhere. None when they have it, were asked
    before (whatever they answered), or are not active."""
    name = _checked_name(name)
    person = db.get(Employee, employee_id)
    if not person or not person.active:
        return None
    _add_from_text(db, [person])
    skill = get_skill(db, name)
    if skill and any(db.scalar(select(table.id).where(table.employee_id == employee_id, table.skill_id == skill.id))
                     for table in (EmployeeSkill, SkillSuggestion)):
        return None
    suggestion = SkillSuggestion(employee_id=employee_id, skill_id=(skill or get_skill(db, name, create=True)).id,
                                 source=source, source_ref=(source_ref or '')[:255])
    db.add(suggestion)
    db.flush()
    from backend.app.services.talent import chat
    chat.queue_suggestion(db, suggestion)
    return suggestion


def decide_suggestion(db, user, suggestion_id, accept, level=None, years=None):
    suggestion = db.get(SkillSuggestion, suggestion_id)
    if not suggestion or suggestion.employee_id != user.id:
        raise HTTPException(404, 'Suggestion not found.')
    if suggestion.status != 'Open':
        raise HTTPException(409, 'You already answered this suggestion.')
    name = db.get(Skill, suggestion.skill_id).name
    if accept:
        set_skill(db, user, user.id, name, level, years, source='chat')
    else:
        audit(db, user, f'Dismissed the suggested skill “{name}”.')
    suggestion.status, suggestion.decided_at = 'Accepted' if accept else 'Dismissed', now()
    db.flush()
    return suggestion
