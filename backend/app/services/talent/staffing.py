"""Approval for putting someone from outside your reporting line on a project (docs/TALENT_POOL.md, decision 11).

Every way onto a project goes through add_or_request: matching, adding a member, assigning or creating a task.
The person's own manager decides. The approval is about joining the project, so one decision settles every open request
for that person on that project, and their later tasks there need none.

Nothing here commits.
"""
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import or_, select, update
from backend.app.core import permissions as perms
from backend.app.core.access import descendants
from backend.app.models import Employee, Project, StaffingRequest, WorkItem, now

HISTORY_DAYS = 30


# ---- Who decides ----------------------------------------------------------------------------------------

def administrator(db, user) -> bool:
    return perms.everyone(user, 'projects', 'edit', db)


def needs_approval(db, actor, person, project) -> bool:
    """`project` may be None for one that is not created yet."""
    from backend.app.services.work import participates_in_project
    if person.id == actor.id or administrator(db, actor) or person.id in descendants(db, actor.id):
        return False
    return not participates_in_project(db, person, project)


def approver_for(db, person) -> Employee | None:
    """The person's manager, or the next active one up the line. None: any administrator decides."""
    seen, current = {person.id}, person
    while current and current.manager_id and current.manager_id not in seen:
        seen.add(current.manager_id)
        current = db.get(Employee, current.manager_id)
        if current and current.active:
            return current
    return None


def deciders(db, request) -> list[Employee]:
    """Who is asked: the approver, or every administrator when there is none (or they have left)."""
    approver = db.get(Employee, request.approver_id) if request.approver_id else None
    if approver and approver.active:
        return [approver]
    return [p for p in db.scalars(select(Employee).where(Employee.active.is_(True)).order_by(Employee.id)) if administrator(db, p)]


def sync_approvers(db, employee_id=None) -> None:
    """Open requests follow the person to their current manager, who is then asked. Called when someone's manager changes,
    and before a request is shown or decided, so no other way of changing the reporting line can leave one behind."""
    for request in sorted(_pending(db, *([StaffingRequest.employee_id == employee_id] if employee_id else [])), key=lambda r: r.employee_id):
        approver = approver_for(db, db.get(Employee, request.employee_id))
        current = approver.id if approver else None
        if current != request.approver_id:
            _one_at_a_time(db, request.employee_id)
            db.refresh(request)
            if request.status != 'Pending' or request.approver_id == current:
                continue
            request.approver_id = current
            db.flush()
            _ask(db, request, f'{request.id}:to{current or 0}', card=True)


def can_decide(db, user, request) -> bool:
    return request.status == 'Pending' and (request.approver_id == user.id or administrator(db, user))


# ---- Asking -----------------------------------------------------------------------------------------------

def _one_at_a_time(db, employee_id):
    """Hold this person's staffing until the transaction ends, so two people acting on it at once take turns. Taken before
    any request is read; when several people are staffed together, in the order of their ids. (SQLite has one writer anyway.)"""
    db.execute(select(Employee.id).where(Employee.id == employee_id).with_for_update(key_share=True))


def _pending(db, *where) -> list[StaffingRequest]:
    return list(db.scalars(select(StaffingRequest).where(StaffingRequest.status == 'Pending', *where).order_by(StaffingRequest.id)))


def _describe(db, request) -> str:
    """'Sara Khan on “AI Automation” for “Workflow analytics”'"""
    work = db.get(WorkItem, request.work_item_id) if request.work_item_id else None
    what = f' for “{work.title}”' if work else f' as {request.role_title}' if request.role_title else ''
    return f'{db.get(Employee, request.employee_id).name} on “{db.get(Project, request.project_id).name}”{what}'


def _ask(db, request, key, card):
    from backend.app.services.work import notify
    requester = db.get(Employee, request.requester_id)
    for decider in deciders(db, request):
        # No work_item_id: the approver may not have access to the task, and the inbox hides notices about those.
        notify(db, decider.id, f'staffing-request:{key}:{decider.id}',
               f'{requester.name} would like {_describe(db, request)}. Approve or decline it.')
    if card:
        from backend.app.services.talent.chat import queue_approval
        queue_approval(db, request)


def _request(db, actor, person, project, work, match_id, role_title, note) -> StaffingRequest:
    """The actor's open request for this person on this project, or a new one.

    A request without a task takes the task on. A second task gets its own row, because a row holds one task, but the
    approver gets no second Chat card: deciding one row decides them all.
    """
    from backend.app.services.work import audit
    if work:  # the manager chose someone else for this task: the earlier choice is no longer wanted
        for earlier in _pending(db, StaffingRequest.work_item_id == work.id, StaffingRequest.requester_id == actor.id,
                                StaffingRequest.employee_id != person.id):
            _task_gone(db, earlier, f'You asked for {person.name} instead.', tell=False)
    open_here = _pending(db, StaffingRequest.employee_id == person.id, StaffingRequest.project_id == project.id)
    mine = [r for r in open_here if r.requester_id == actor.id]
    same = next((r for r in mine if not work or r.work_item_id == work.id), None)
    if same:
        same.match_id, same.role_title = same.match_id or match_id, same.role_title or role_title[:120]
        same.note = note[:300] or same.note
        db.flush()
        return same
    waiting = next((r for r in mine if r.work_item_id is None), None)
    if waiting:
        waiting.work_item_id = work.id
        db.flush()
        _ask(db, waiting, f'{waiting.id}:{work.id}', card=False)
        return waiting
    approver = approver_for(db, person)
    request = StaffingRequest(requester_id=actor.id, employee_id=person.id, approver_id=approver.id if approver else None,
                              project_id=project.id, work_item_id=work.id if work else None, match_id=match_id,
                              role_title=role_title[:120], note=note[:300])
    db.add(request)
    db.flush()
    audit(db, actor, f'Asked {approver.name if approver else "an administrator"} to approve {_describe(db, request)}.', request.work_item_id)
    _ask(db, request, request.id, card=not open_here)
    return request


def add_or_request(db, actor, person, project, work=None, match_id=None, role_title='', note='') -> dict:
    """Put the person on the project (and give them `work`), or ask their manager when that is needed.

    {'status': 'added' | 'requested' | 'already', 'request_id'}. 'already' means they were on the project before;
    a task passed with it is still assigned. Whether the actor may add people here at all is checked by the caller.
    """
    from backend.app.services.projects import add_project_member
    from backend.app.services.work import assign_work, participates_in_project
    if not person or not person.active:
        raise HTTPException(422, 'Choose an active teammate.')
    if project.archived:
        raise HTTPException(409, 'That project is archived.')
    _one_at_a_time(db, person.id)
    if needs_approval(db, actor, person, project):
        return {'status': 'requested', 'request_id': _request(db, actor, person, project, work, match_id, role_title or '', note or '').id}
    already = participates_in_project(db, person, project)
    if work:
        assign_work(db, actor, work, person.id)
    elif not already:
        add_project_member(db, actor, person, project)
    return {'status': 'already' if already else 'added', 'request_id': None}


# ---- Deciding ---------------------------------------------------------------------------------------------

def _claim(db, request, status, user=None, note='') -> bool:
    """Close a Pending request. Only the first of two simultaneous clicks gets True."""
    claimed = db.execute(update(StaffingRequest).where(StaffingRequest.id == request.id, StaffingRequest.status == 'Pending')
                         .values(status=status, decided_by=user.id if user else None, decided_at=now(), decision_note=note[:300])).rowcount
    db.refresh(request)
    return bool(claimed)


def _tell_requester(db, request, message):
    from backend.app.services.work import notify
    notify(db, request.requester_id, f'staffing-result:{request.id}', message, request.work_item_id)


def _task_gone(db, request, reason, tell=True):
    """The task no longer needs this person. A request from project matching stays: they are wanted on the project anyway."""
    if request.match_id:
        request.work_item_id = None
        db.flush()
    elif _claim(db, request, 'Cancelled', note=reason) and tell:
        _tell_requester(db, request, f'Your request for {_describe(db, request)} was closed. {reason}')


def task_moved(db, work):
    """The task has a new owner (called by assign_work): open requests to give it to anyone are settled."""
    owner = db.get(Employee, work.owner_id)
    for request in _pending(db, StaffingRequest.work_item_id == work.id):
        _task_gone(db, request, f'The task went to {owner.name}.')


def _obstacle(db, request) -> str:
    """Why an approved request can no longer be carried out, or ''. Things may have changed since it was sent."""
    from backend.app.services.projects import can_manage_members
    from backend.app.services.work import manager
    person, requester = db.get(Employee, request.employee_id), db.get(Employee, request.requester_id)
    project = db.get(Project, request.project_id)
    if not person.active:
        return f'{person.name} no longer has an active account.'
    if project.archived:
        return 'The project was archived.'
    if not requester.active:
        return f'{requester.name} no longer has an active account.'
    work = db.get(WorkItem, request.work_item_id) if request.work_item_id else None
    if work and (work.status == 'Completed' or not manager(requester)):
        if not request.match_id:
            return 'The task is already completed.' if work.status == 'Completed' else f'{requester.name} can no longer assign work.'
        request.work_item_id = work = None
    if not work and not can_manage_members(db, requester, project):
        return f'{requester.name} can no longer add people to this project.'
    return ''


def _carry_out(db, request):
    """Add the person and assign the task, as the requester: the same path and notices as without approval."""
    from backend.app.services.projects import add_project_member
    from backend.app.services.work import assign_work, ensure_participant, participates_in_project
    person, requester = db.get(Employee, request.employee_id), db.get(Employee, request.requester_id)
    project = db.get(Project, request.project_id)
    if request.work_item_id:
        ensure_participant(db, requester, person, project)
        assign_work(db, requester, db.get(WorkItem, request.work_item_id), person.id)
    elif not participates_in_project(db, person, project):
        add_project_member(db, requester, person, project)


def _get(db, user, request_id) -> StaffingRequest:
    if person_id := db.scalar(select(StaffingRequest.employee_id).where(StaffingRequest.id == request_id)):
        _one_at_a_time(db, person_id)
        # Then their waiting tasks: someone else may be wanted for the same task and be decided on right now.
        tasks = select(StaffingRequest.work_item_id).where(StaffingRequest.employee_id == person_id, StaffingRequest.status == 'Pending',
                                                           StaffingRequest.work_item_id.is_not(None))
        db.execute(select(WorkItem.id).where(WorkItem.id.in_(tasks)).order_by(WorkItem.id).with_for_update(key_share=True)).all()
    request = db.get(StaffingRequest, request_id, populate_existing=True)
    if request and request.status == 'Pending':
        sync_approvers(db, request.employee_id)
    if not request or not (user.id in (request.requester_id, request.approver_id) or administrator(db, user)):
        raise HTTPException(404, 'Request not found.')
    return request


def _refuse_settled(request):
    if request.status != 'Pending':
        raise HTTPException(409, f'This request was already {request.status.lower()}.')


def decide(db, user, request_id, approve, note='') -> StaffingRequest:
    """Approve or decline. The returned request is Cancelled, with the reason in decision_note, when it was approved but
    can no longer be carried out (the person left, the project was archived, the task is done)."""
    from backend.app.services.work import audit
    request, note = _get(db, user, request_id), (note or '').strip()
    db.refresh(request)
    _refuse_settled(request)
    if not can_decide(db, user, request):
        raise HTTPException(403, 'Only their manager or an administrator can decide this.')
    same_person = (StaffingRequest.employee_id == request.employee_id, StaffingRequest.project_id == request.project_id, StaffingRequest.id != request.id)
    if not approve:  # another manager's decision is not taken from them
        same_person += (StaffingRequest.approver_id.is_(None) if request.approver_id is None else StaffingRequest.approver_id == request.approver_id,)
    settled = []
    for r in [request, *_pending(db, *same_person)]:  # all are closed first: carrying one out settles others for the same task
        obstacle = _obstacle(db, r) if approve else ''
        if _claim(db, r, 'Cancelled' if obstacle else 'Approved' if approve else 'Declined', user, obstacle or note):
            settled.append((r, obstacle))
        elif r is request:
            _refuse_settled(request)
    for r, obstacle in settled:
        what, reason = _describe(db, r), f' “{note}”' if note else ''
        if obstacle:
            _tell_requester(db, r, f'{user.name} approved {what}, but it could not be done. {obstacle}')
            continue
        audit(db, user, f'{r.status} {what}.', r.work_item_id)
        if approve:
            _carry_out(db, r)
        _tell_requester(db, r, f'{user.name} {r.status.lower()} your request for {what}.{reason}')
    db.flush()
    return request


def cancel(db, user, request_id) -> StaffingRequest:
    from backend.app.services.work import audit, notify
    request = _get(db, user, request_id)
    if request.requester_id != user.id:
        raise HTTPException(403, 'Only the person who sent this request can cancel it.')
    if not _claim(db, request, 'Cancelled', user):
        _refuse_settled(request)
    audit(db, user, f'Cancelled the request for {_describe(db, request)}.', request.work_item_id)
    for decider in deciders(db, request):
        notify(db, decider.id, f'staffing-cancelled:{request.id}:{decider.id}', f'{user.name} no longer needs {_describe(db, request)}.')
    return request


# ---- Showing ------------------------------------------------------------------------------------------------

def view(db, request, user) -> dict:
    """StaffingView."""
    name = lambda pid: person.name if pid and (person := db.get(Employee, pid)) else None
    project, work = db.get(Project, request.project_id), db.get(WorkItem, request.work_item_id) if request.work_item_id else None
    stamp = lambda t: t.isoformat() + 'Z' if t else None
    return {'id': request.id, 'status': request.status, 'requester_id': request.requester_id, 'requester_name': name(request.requester_id),
            'employee_id': request.employee_id, 'employee_name': name(request.employee_id),
            'approver_id': request.approver_id, 'approver_name': name(request.approver_id),
            'project_id': request.project_id, 'project_name': project.name, 'work_item_id': request.work_item_id, 'work_title': work.title if work else None,
            'role_title': request.role_title, 'note': request.note, 'decision_note': request.decision_note,
            'created_at': stamp(request.created_at), 'decided_at': stamp(request.decided_at),
            'can_decide': can_decide(db, user, request), 'can_cancel': request.status == 'Pending' and request.requester_id == user.id}


def notice(db, request_id) -> dict | None:
    """What an assignment or add-member response says about the approval it is waiting for."""
    request = db.get(StaffingRequest, request_id) if request_id else None
    if not request:
        return None
    approver = db.get(Employee, request.approver_id) if request.approver_id else None
    return {'id': request.id, 'status': request.status, 'approver_name': approver.name if approver else None}


def work_notice(db, work, employee_id) -> dict | None:
    """The approval this task is waiting for before it can go to `employee_id`, or None."""
    if not employee_id or work.owner_id == employee_id:
        return None
    waiting = _pending(db, StaffingRequest.work_item_id == work.id, StaffingRequest.employee_id == employee_id)
    return notice(db, waiting[-1].id) if waiting else None


def inbox(db, user) -> dict:
    """Administrators see every open request, the ones only they can settle first."""
    sync_approvers(db)
    waiting = _pending(db) if administrator(db, user) else _pending(db, StaffingRequest.approver_id == user.id)
    waiting.sort(key=lambda r: (user.id not in {p.id for p in deciders(db, r)}, r.id))
    since = now() - timedelta(days=HISTORY_DAYS)
    mine = db.scalars(select(StaffingRequest).where(StaffingRequest.requester_id == user.id,
                                                    or_(StaffingRequest.status == 'Pending', StaffingRequest.created_at >= since))
                      .order_by(StaffingRequest.id.desc()).limit(50))
    return {'to_decide': [view(db, r, user) for r in waiting], 'mine': [view(db, r, user) for r in mine]}
