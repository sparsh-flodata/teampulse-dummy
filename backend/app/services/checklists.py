"""Onboarding checklists: templates, a copy per new hire, ticking items, finishing onboarding.

A template is suggested by team and role. At invite or approval time the template is copied into a Checklist for the
new hire; its items get owners and due dates when the person activates their account (start). When every item is done,
or someone with `onboarding.approve` ends it early, the person's status becomes Active.
"""
import json
from fastapi import HTTPException
from sqlalchemy import select
from backend.app.core import permissions as perms
from backend.app.models import Employee, now
from backend.app.models.onboarding import Checklist, ChecklistItem, ChecklistTemplate, ChecklistTemplateItem

OWNER_KINDS = ('new_hire', 'manager', 'person', 'role')
OWNER_LABELS = {'new_hire': 'The new hire', 'manager': 'Their manager'}


# ---- Templates --------------------------------------------------------------------------------------

def template_items(db, template_id):
    return list(db.scalars(select(ChecklistTemplateItem).where(ChecklistTemplateItem.template_id == template_id)
                           .order_by(ChecklistTemplateItem.position, ChecklistTemplateItem.id)))


def serialize_template(db, t: ChecklistTemplate) -> dict:
    return {'id': t.id, 'name': t.name, 'description': t.description, 'archived': t.archived,
            'team_ids': json.loads(t.team_ids_json or '[]'), 'role_keys': json.loads(t.role_keys_json or '[]'),
            'items': [{'id': i.id, 'title': i.title, 'owner_kind': i.owner_kind, 'owner_ref': i.owner_ref,
                       'due_offset_days': i.due_offset_days} for i in template_items(db, t.id)]}


def save_template(db, template: ChecklistTemplate | None, name, description, team_ids, role_keys, items) -> ChecklistTemplate:
    """Create or replace a template. items: [{title, owner_kind, owner_ref, due_offset_days}]."""
    from backend.app.models import Team
    if not items:
        raise HTTPException(422, 'Add at least one item to the checklist.')
    for team_id in team_ids:
        if not db.get(Team, team_id):
            raise HTTPException(422, 'Choose existing teams.')
    for key in role_keys:
        if not perms.role_exists(db, key):
            raise HTTPException(422, 'Choose existing roles.')
    for item in items:
        if item['owner_kind'] not in OWNER_KINDS:
            raise HTTPException(422, 'Each item is owned by the new hire, their manager, a named person or a role.')
        if item['owner_kind'] == 'person':
            person = db.get(Employee, int(item['owner_ref'])) if str(item['owner_ref']).isdigit() else None
            if not person or not person.active:
                raise HTTPException(422, f'Choose an active person for “{item["title"]}”.')
        if item['owner_kind'] == 'role' and not perms.role_exists(db, item['owner_ref']):
            raise HTTPException(422, f'Choose an existing role for “{item["title"]}”.')
    if template is None:
        template = ChecklistTemplate(name=name)
        db.add(template)
    template.name, template.description = name, description
    template.team_ids_json, template.role_keys_json = json.dumps(sorted(set(team_ids))), json.dumps(sorted(set(role_keys)))
    db.flush()
    for old in template_items(db, template.id):
        db.delete(old)
    for position, item in enumerate(items):
        db.add(ChecklistTemplateItem(template_id=template.id, position=position, title=item['title'].strip(),
                                     owner_kind=item['owner_kind'], owner_ref=str(item.get('owner_ref') or ''),
                                     due_offset_days=int(item.get('due_offset_days') or 0)))
    db.flush()
    return template


def suggest_template(db, team_id, role_key) -> ChecklistTemplate | None:
    """The best template for a team and role: both match, then team, then role, then a template for everyone."""
    best, best_score = None, -1
    for t in db.scalars(select(ChecklistTemplate).where(ChecklistTemplate.archived.is_(False)).order_by(ChecklistTemplate.id)):
        teams, roles = json.loads(t.team_ids_json or '[]'), json.loads(t.role_keys_json or '[]')
        if (teams and team_id not in teams) or (roles and role_key not in roles):
            continue
        score = 2 * bool(teams) + bool(roles)
        if score > best_score:
            best, best_score = t, score
    return best


# ---- One new hire's checklist ------------------------------------------------------------------------

def open_checklist(db, employee_id) -> Checklist | None:
    return db.scalar(select(Checklist).where(Checklist.employee_id == employee_id, Checklist.completed_at.is_(None))
                     .order_by(Checklist.id.desc()))


def create_checklist(db, employee, template: ChecklistTemplate) -> Checklist:
    """Copy a template for a new hire. Owners and dates are set when they start (start())."""
    if template.archived:
        raise HTTPException(422, 'This checklist template is archived.')
    checklist = Checklist(employee_id=employee.id, template_id=template.id, name=template.name)
    db.add(checklist)
    db.flush()
    for item in template_items(db, template.id):
        db.add(ChecklistItem(checklist_id=checklist.id, position=item.position, title=item.title, owner_kind=item.owner_kind,
                             owner_id=int(item.owner_ref) if item.owner_kind == 'person' and item.owner_ref.isdigit() else None,
                             owner_role=item.owner_ref if item.owner_kind == 'role' else '',
                             due_offset_days=item.due_offset_days))
    db.flush()
    return checklist


def items(db, checklist_id):
    return list(db.scalars(select(ChecklistItem).where(ChecklistItem.checklist_id == checklist_id)
                           .order_by(ChecklistItem.position, ChecklistItem.id)))


def _role_holders(db, key):
    return list(db.scalars(select(Employee).where(Employee.role == key, Employee.active.is_(True)).order_by(Employee.id).limit(20)))


def _tell(db, recipient_id, key, message):
    """In TeamPulse, and in Google Chat for people who connected it."""
    from backend.app.channels.google_chat import queue_message
    from backend.app.core.config import app_link
    from backend.app.services.work import notify
    notify(db, recipient_id, key, message)
    queue_message(db, recipient_id, f'{message}\n{app_link("/organization")}'.rstrip())


def start(db, checklist: Checklist):
    """The new hire activated their account: give each item its owner and due date, and tell the owners."""
    from backend.app.services.work import business_day, today
    if checklist.started_on:
        return
    person = db.get(Employee, checklist.employee_id)
    checklist.started_on = today()
    for item in items(db, checklist.id):
        item.due_date = business_day(checklist.started_on, item.due_offset_days) if item.due_offset_days else checklist.started_on
        if item.owner_kind == 'new_hire':
            item.owner_id = person.id
        elif item.owner_kind == 'manager':
            item.owner_id = person.manager_id
        elif item.owner_kind == 'person' and item.owner_id:
            owner = db.get(Employee, item.owner_id)
            if not owner or not owner.active:
                item.owner_id = person.manager_id  # the named person left: their manager takes it
        recipients = [h.id for h in _role_holders(db, item.owner_role)] if item.owner_kind == 'role' else [item.owner_id]
        for recipient in recipients:
            if recipient:
                who = 'Your onboarding' if recipient == person.id else f'Onboarding for {person.name}'
                _tell(db, recipient, f'onboarding:{item.id}:{recipient}', f'{who}: “{item.title}” is yours, due {item.due_date:%d %b}.')
    db.flush()


def can_tick(db, user, checklist, item) -> bool:
    return (item.owner_id == user.id or (item.owner_role and user.role == item.owner_role)
            or perms.allows(db, user, 'onboarding', 'edit', checklist.employee_id))


def tick(db, user, item_id, done: bool) -> Checklist:
    item = db.get(ChecklistItem, item_id)
    checklist = db.get(Checklist, item.checklist_id) if item else None
    if not item or not checklist:
        raise HTTPException(404, 'Checklist item not found.')
    if not can_tick(db, user, checklist, item):
        raise HTTPException(403, 'Only the owner of this item, or someone who manages onboarding, can tick it.')
    if checklist.completed_at:
        raise HTTPException(409, 'This onboarding is already finished.')
    item.done_at, item.done_by = (now(), user.id) if done else (None, None)
    db.flush()
    if checklist.started_on and all(i.done_at for i in items(db, checklist.id)):
        finish(db, user, checklist, early=False)
    return checklist


def finish(db, user, checklist: Checklist, early: bool):
    from backend.app.services.lifecycle import set_status
    from backend.app.services.work import audit
    if checklist.completed_at:
        return
    if early and not perms.allows(db, user, 'onboarding', 'approve', checklist.employee_id):
        raise HTTPException(403, 'You do not have permission to end this onboarding.')
    checklist.completed_at, checklist.completed_by, checklist.ended_early = now(), user.id, early
    person = db.get(Employee, checklist.employee_id)
    set_status(db, person.id, 'Active')
    audit(db, user, f'Onboarding of {person.name} ' + ('ended early.' if early else 'completed: every item is done.'))
    if person.manager_id and person.manager_id != user.id:
        _tell(db, person.manager_id, f'onboarding-done:{checklist.id}', f'{person.name} finished onboarding.')
    db.flush()


def serialize(db, user, checklist: Checklist) -> dict:
    people = {p.id: p for p in db.scalars(select(Employee))}
    person = people.get(checklist.employee_id)
    rows = items(db, checklist.id)
    return {'id': checklist.id, 'employee_id': checklist.employee_id, 'employee_name': person.name if person else '',
            'name': checklist.name, 'started_on': str(checklist.started_on) if checklist.started_on else None,
            'completed_at': checklist.completed_at.isoformat() + 'Z' if checklist.completed_at else None,
            'ended_early': checklist.ended_early, 'done': sum(1 for i in rows if i.done_at), 'total': len(rows),
            'can_end': not checklist.completed_at and perms.allows(db, user, 'onboarding', 'approve', checklist.employee_id),
            'items': [{'id': i.id, 'title': i.title, 'owner_kind': i.owner_kind,
                       'owner': (people[i.owner_id].name if i.owner_id in people
                                 else perms.role_name(db, i.owner_role) if i.owner_role else OWNER_LABELS.get(i.owner_kind, '')),
                       'due_date': str(i.due_date) if i.due_date else None, 'done': bool(i.done_at),
                       'can_tick': not checklist.completed_at and bool(checklist.started_on) and can_tick(db, user, checklist, i)}
                      for i in rows]}


def overview(db, user) -> dict:
    """What this person sees: items they must do, and the onboardings within their `onboarding.view` reach."""
    reach = perms.reach_ids(db, user, 'onboarding', 'view')
    mine, people = [], []
    for c in db.scalars(select(Checklist).order_by(Checklist.completed_at.is_not(None), Checklist.id.desc()).limit(200)):
        view = None
        if c.started_on and not c.completed_at:
            for i in items(db, c.id):
                if not i.done_at and (i.owner_id == user.id or (i.owner_role and i.owner_role == user.role)):
                    view = view or serialize(db, user, c)
                    mine.append({'checklist_id': c.id, 'item_id': i.id, 'title': i.title, 'employee_name': view['employee_name'],
                                 'due_date': str(i.due_date) if i.due_date else None})
        if c.employee_id in reach:
            people.append(view or serialize(db, user, c))
    return {'mine': sorted(mine, key=lambda x: x['due_date'] or ''), 'checklists': people}
