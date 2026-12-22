"""Server-side access rules. The directory never grants operational profile access."""
from fastapi import HTTPException
from sqlalchemy import select
from backend.app.models import Employee, Team
from backend.app.core import permissions as perms


def people_snapshot(db):
    if 'organization_people' not in db.info:
        db.info['organization_people']=list(db.scalars(select(Employee)))
    return db.info['organization_people']


def descendants(db, employee_id):
    people = people_snapshot(db)
    seen, queue = {employee_id}, [employee_id]
    while queue:
        current = queue.pop()
        for person in people:
            if person.manager_id == current and person.id not in seen:
                seen.add(person.id)
                queue.append(person.id)
    return seen - {employee_id}


def profile_ids(db, user):
    """Whose full work profile this person can open (the `profiles.view` permission)."""
    ids = perms.reach_ids(db, user, 'profiles', 'view')
    if ids is perms.EVERYONE:
        return {p.id for p in people_snapshot(db)}
    return set(ids)


def can_manage_person(db, user, employee_id):
    """Can manage someone else's work (the `tasks.edit` permission, beyond themselves)."""
    return perms.manages(db, user, 'tasks', 'edit', employee_id)


def require_profile(db, user, employee_id):
    if employee_id not in profile_ids(db, user):
        raise HTTPException(403, 'Full work profiles are limited to yourself and your reporting team.')
    person = db.get(Employee, employee_id)
    if not person:
        raise HTTPException(404, 'Employee not found.')
    return person


def require_permission(db, user, resource, action, message='Workspace administrator access is required.'):
    """Organisation-wide actions: the permission at reach everyone."""
    if not perms.everyone(user, resource, action, db):
        raise HTTPException(403, message)


def validate_manager(db, person_id, manager_id):
    if manager_id is None:
        return
    parent = db.get(Employee, manager_id)
    if not parent or not parent.active or not perms.leads(parent, db):
        raise HTTPException(422, 'Choose an active person whose role can lead a team.')
    if manager_id == person_id or manager_id in descendants(db, person_id):
        raise HTTPException(409, 'This change would create a circular reporting relationship.')


def validate_team_parent(db, team_id, parent_id):
    seen = {team_id} if team_id else set()
    while parent_id is not None:
        if parent_id in seen:
            raise HTTPException(409, 'This change would create a circular team structure.')
        seen.add(parent_id)
        team = db.get(Team, parent_id)
        if not team:
            raise HTTPException(422, 'Parent team not found.')
        parent_id = team.parent_id


def directory_person(db, user, person):
    return {key: getattr(person, key) for key in ('id', 'name', 'title', 'role', 'team_id', 'manager_id', 'color', 'active')} | {
        'can_lead': perms.leads(person, db),
        'can_view_profile': person.id in profile_ids(db, user),
        'direct_reports': sum(1 for p in people_snapshot(db) if p.manager_id==person.id and p.active)
    }
