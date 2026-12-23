"""Guided offboarding: before someone is marked Left, their open work, open dependencies and direct reports move to
other people. Their sign-in stops and check-ins end; their record and history stay (nothing is deleted).
"""
from fastapi import HTTPException
from sqlalchemy import select
from backend.app.core import permissions as perms
from backend.app.models import Dependency, Employee, Project, Team, WorkItem
from backend.app.models.onboarding import Checklist, ChecklistItem, Invitation, OffboardingRecord

OPEN_DEPENDENCY = ('Requested', 'Accepted', 'In Progress', 'At Risk', 'Blocked', 'Delivered')


def _person(db, actor, employee_id) -> Employee:
    person = db.get(Employee, employee_id)
    if not person:
        raise HTTPException(404, 'Employee not found.')
    if not perms.manages(db, actor, 'employees', 'delete', person.id):
        raise HTTPException(403, 'You do not have permission to offboard this person.')
    if person.id == actor.id:
        raise HTTPException(409, 'Ask someone else to offboard you.')
    if perms.is_super_admin(person) and not perms.is_super_admin(actor):
        raise HTTPException(403, 'Only a super-admin can offboard a super-admin.')
    return person


def _open_work(db, person_id):
    return list(db.scalars(select(WorkItem).where(WorkItem.owner_id == person_id, WorkItem.status != 'Completed').order_by(WorkItem.id)))


def _open_dependencies(db, person_id):
    return list(db.scalars(select(Dependency).where(Dependency.owner_id == person_id, Dependency.status.in_(OPEN_DEPENDENCY))))


def _reports(db, person_id):
    return list(db.scalars(select(Employee).where(Employee.manager_id == person_id, Employee.active.is_(True)).order_by(Employee.name)))


def preview(db, actor, employee_id) -> dict:
    """What must move before this person can leave, with their manager suggested as the new owner."""
    person = _person(db, actor, employee_id)
    projects = {p.id: p.name for p in db.scalars(select(Project))}
    return {'employee_id': person.id, 'name': person.name, 'active': person.active,
            'suggested_owner_id': person.manager_id,
            'open_work': [{'id': w.id, 'title': w.title, 'project': projects.get(w.project_id, ''), 'status': w.status}
                          for w in _open_work(db, person.id)],
            'open_dependencies': [{'id': d.id, 'deliverable': d.deliverable, 'status': d.status} for d in _open_dependencies(db, person.id)],
            'direct_reports': [{'id': r.id, 'name': r.name, 'title': r.title} for r in _reports(db, person.id)]}


def offboard(db, actor, employee_id, *, end_date, reason='', work_owner_id=None, work_owners=None, reports_manager_id=None) -> dict:
    """Move everything, then mark the person Left. work_owners ({work_id: owner_id}) overrides work_owner_id per task.
    Does not commit."""
    from backend.app.core.access import validate_manager
    from backend.app.core.security import revoke_employee_tokens
    from backend.app.models import now
    from backend.app.services.lifecycle import set_status
    from backend.app.services.work import audit, notify
    person = _person(db, actor, employee_id)
    if not person.active and not db.scalar(select(Invitation.id).where(Invitation.employee_id == person.id, Invitation.status == 'Pending')):
        raise HTTPException(409, f'{person.name} has already left.')
    perms.ensure_not_last_super_admin(db, person)
    work_owners = {int(k): v for k, v in (work_owners or {}).items()}

    def receiver(owner_id, what):
        owner = db.get(Employee, owner_id) if owner_id else None
        if not owner or not owner.active or owner.id == person.id:
            raise HTTPException(422, f'Choose an active person to take over {what}.')
        return owner

    moved = []
    for work in _open_work(db, person.id):
        owner = receiver(work_owners.get(work.id, work_owner_id), f'“{work.title}”')
        work.owner_id, work.confirmed_at = owner.id, None  # the new owner confirms the commitment again
        moved.append(f'“{work.title}” → {owner.name}')
        notify(db, owner.id, f'handover:{work.id}:{owner.id}', f'{person.name} is leaving. “{work.title}” is now yours: please review and confirm it.', work.id)
    for dep in _open_dependencies(db, person.id):
        owner = receiver(work_owner_id or person.manager_id, f'the dependency “{dep.deliverable}”')
        dep.owner_id = owner.id
        moved.append(f'dependency “{dep.deliverable}” → {owner.name}')
    reports = _reports(db, person.id)
    if reports:
        new_manager = receiver(reports_manager_id, 'their direct reports')
        for report in reports:
            # The new manager may be one of these reports: they move up to the leaver's own manager.
            target = person.manager_id if report.id == new_manager.id else new_manager.id
            validate_manager(db, report.id, target)
            report.manager_id = target
        moved.append(f'{len(reports)} direct report(s) → {new_manager.name}')
        db.flush()
        from backend.app.services.lifecycle import manager_changed
        manager_changed(db, [r.id for r in reports])
    fallback = reports_manager_id or person.manager_id or work_owner_id
    for team in db.scalars(select(Team).where(Team.lead_id == person.id)):
        team.lead_id = fallback if fallback and perms.leads(db.get(Employee, fallback), db) else None
    for item in db.scalars(select(ChecklistItem).where(ChecklistItem.owner_id == person.id, ChecklistItem.done_at.is_(None))):
        item.owner_id = fallback
    for checklist in db.scalars(select(Checklist).where(Checklist.employee_id == person.id, Checklist.completed_at.is_(None))):
        checklist.completed_at, checklist.completed_by, checklist.ended_early = now(), actor.id, True
    for invitation in db.scalars(select(Invitation).where(Invitation.employee_id == person.id, Invitation.status == 'Pending')):
        invitation.status, invitation.token_hash = 'Revoked', None
    person.active = False
    revoke_employee_tokens(db, person.id)
    summary = '; '.join(moved) or 'nothing to move'
    db.add(OffboardingRecord(employee_id=person.id, end_date=end_date, reason=reason.strip(), by_id=actor.id, summary=summary))
    set_status(db, person.id, 'Left', end_date=end_date)
    audit(db, actor, f'Offboarded {person.name} (last day {end_date:%d %b %Y}): {summary}.')
    db.info.pop('organization_people', None)
    perms.forget(db)
    db.flush()
    return {'employee_id': person.id, 'moved': moved}
