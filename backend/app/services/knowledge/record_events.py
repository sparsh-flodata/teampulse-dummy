"""Timeline events from TeamPulse's own records (docs/KNOWLEDGE_BASE_PLAN.md, step 3: "events from TeamPulse records").

Free and exact: no model reads anything. Each hook is called once, from the place the change already happens:

    work_patched()            services/work.py patch_work      task_completed, status_changed, due_date_changed
    dependency_added()        services/dependencies.py         dependency_added
    dependencies_resolved()   services/work.py sync_blocked    dependency_resolved (every path that verifies one)
    update_requested()        services/coordination.py         update_requested (requests and knocks)
    update_answered()         services/coordination.py         update_answered
    checkin_saved()           services/checkin_reply.py        checkin_answered (a daily check-in finished)

Rules: a hook never breaks the change it records. It first flushes the business state (so a business error surfaces
unchanged, as it would a moment later anyway), then writes inside a savepoint and swallows its own failures.
Idempotent through KbEvent.record_key. Texts carry record data only, never what anyone wrote in a reply or a chat.
"""
import json
import logging
from sqlalchemy import inspect, select, update
from sqlalchemy.orm import object_session
from backend.app.models import Dependency, Employee, KbEvent, KbLink, WorkItem, now

log = logging.getLogger('teampulse.knowledge')


def _name(db, employee_id) -> str:
    person = db.get(Employee, employee_id) if employee_id else None
    return person.name if person else 'Someone'


def _date(d) -> str:
    return f'{d.day} {d.strftime("%b %Y")}' if d else 'no date'


def _stamp() -> str:
    return now().isoformat(timespec='seconds')


def _exists(db, key: str) -> bool:
    if any(isinstance(o, KbEvent) and o.record_key == key for o in db.new):
        return True
    return db.scalar(select(KbEvent.id).where(KbEvent.record_key == key).limit(1)) is not None


def _record(db, kind: str, key: str, text: str, *, actor=None, work=None, project_id=None, about=(), occurred_at=None,
            refs=()) -> KbEvent | None:
    """Write one record event with its links. Returns it, or None when it already exists or could not be written."""
    db.flush()  # business state first: its errors are the caller's, unchanged
    try:
        project_id = project_id or (work.project_id if work else None)
        with db.begin_nested():  # the lookup too: on Postgres a failed one would end the caller's transaction
            if _exists(db, key):
                return None
            event = KbEvent(kind=kind, source='record', occurred_at=occurred_at or now(), actor_employee_id=actor,
                            project_id=project_id, work_item_id=work.id if work else None, text=text[:500], confidence=1.0,
                            source_ids=json.dumps(list(refs)), record_key=key[:120])
            db.add(event)
            db.flush()
            links = set()
            if actor:
                links.add(('employee', actor, 'actor'))
            for person in about:
                if person and person != actor:
                    links.add(('employee', person, 'about'))
            if project_id:
                links.add(('project', project_id, 'about'))
            if work:
                links.add(('work_item', work.id, 'about'))
            db.add_all([KbLink(event_id=event.id, entity_type=t, entity_id=i, role=r) for t, i, r in sorted(links)])
            db.flush()
        return event
    except Exception:
        log.exception('Knowledge base record event %s could not be written; the change itself is saved.', kind)
        return None


# ---- Hooks -------------------------------------------------------------------------------------------------------

def work_patched(db, user, work, previous_commitment, body) -> None:
    """Call in patch_work before its first flush: the old status is still in the attribute history then."""
    try:
        history = inspect(work).attrs.status.history
        old = history.deleted[0] if history.deleted else None
        new = work.status
        new_due = getattr(body, 'due_date', None)
        old_due = previous_commitment.due_date if previous_commitment else None
        revision = (previous_commitment.revision if previous_commitment else 0) + 1
    except Exception:
        log.exception('Knowledge base: could not read the task change.')
        return
    title = work.title
    if old and old != new:
        if new == 'Completed':
            _record(db, 'task_completed', f'task_completed:{work.id}:{_stamp()}', f'{user.name} completed “{title}”.',
                    actor=user.id, work=work, about=(work.owner_id,), refs=(f'work_item:{work.id}',))
        else:
            event = _record(db, 'status_changed', f'status_changed:{work.id}:{old}>{new}:{_stamp()}',
                            f'{user.name} moved “{title}” from {old} to {new}.', actor=user.id, work=work, about=(work.owner_id,),
                            refs=(f'work_item:{work.id}',))
            if old == 'Completed' and event:
                _not_completed_after_all(db, work, event)
    if new_due and old_due and new_due != old_due:
        reason = (getattr(body, 'note', '') or '').strip().replace('\n', ' ')
        reason = f' Reason: {reason[:160]}' if reason else ''
        _record(db, 'due_date_changed', f'due_date_changed:{work.id}:rev{revision}',
                f'{user.name} moved the due date of “{title}” from {_date(old_due)} to {_date(new_due)}.{reason}',
                actor=user.id, work=work, about=(work.owner_id,), refs=(f'work_item:{work.id}', f'commitment_revision:{revision}'))


def _not_completed_after_all(db, work, event) -> None:
    """The task was reopened or the completion undone: "completed" becomes history, replaced by this change."""
    try:
        with db.begin_nested():
            db.execute(update(KbEvent).where(KbEvent.kind == 'task_completed', KbEvent.work_item_id == work.id, KbEvent.superseded_by.is_(None))
                       .values(superseded_by=event.id))
    except Exception:
        log.exception('Knowledge base: could not mark the completion of task %s as replaced.', work.id)


def dependency_added(db, user, dep, work) -> None:
    owner = _name(db, dep.owner_id)
    upstream = db.get(WorkItem, dep.upstream_work_id) if dep.upstream_work_id else None
    _record(db, 'dependency_added', f'dependency_added:{dep.id}',
            f'{user.name} recorded that “{work.title}” waits on {owner} for “{dep.deliverable}” by {_date(dep.due_date)}.',
            actor=user.id, work=work, about=(dep.owner_id, work.owner_id, upstream.owner_id if upstream else None),
            refs=(f'dependency:{dep.id}',) + ((f'work_item:{upstream.id}',) if upstream else ()))


def dependencies_resolved(db, work) -> None:
    """Every verified dependency of this task that has no event yet (called from sync_blocked, which every path that
    changes a dependency's status runs). Dependencies resolved before resolution times were stored are skipped."""
    try:
        with db.begin_nested():
            deps = list(db.scalars(select(Dependency).where(Dependency.work_item_id == work.id, Dependency.status == 'Verified',
                                                            Dependency.resolved_at.is_not(None))))
            keys = {f'dependency_resolved:{d.id}' for d in deps}
            done = set(db.scalars(select(KbEvent.record_key).where(KbEvent.record_key.in_(keys)))) if keys else set()
    except Exception:
        log.exception('Knowledge base: could not read dependencies.')
        return
    for dep in deps:
        key = f'dependency_resolved:{dep.id}'
        if key in done:
            continue
        _record(db, 'dependency_resolved', key,
                f'{_name(db, dep.owner_id)} delivered “{dep.deliverable}”, which “{work.title}” was waiting on.',
                actor=dep.owner_id, work=work, about=(dep.requester_id, work.owner_id), occurred_at=dep.resolved_at,
                refs=(f'dependency:{dep.id}',))


def update_requested(db, user, request) -> None:
    work = db.get(WorkItem, request.work_item_id) if request.work_item_id else None
    tail = f' about “{work.title}”' if work else ''
    who = _name(db, request.recipient_id)
    text = f'{user.name} knocked on {who}{tail}.' if request.kind == 'knock' else f'{user.name} asked {who} for a work update{tail}.'
    _record(db, 'update_requested', f'update_requested:{request.id}', text, actor=user.id, work=work,
            about=(request.recipient_id,), refs=(f'update_request:{request.id}',))


def update_answered(db, user, request) -> None:
    work = db.get(WorkItem, request.work_item_id) if request.work_item_id else None
    tail = f' about “{work.title}”' if work else ''
    _record(db, 'update_answered', f'update_answered:{request.id}',
            f'{user.name} replied to {_name(db, request.requester_id)}’s update request{tail}.',
            actor=user.id, work=work, about=(request.requester_id,), refs=(f'update_request:{request.id}',))


def checkin_saved(check_in) -> None:
    """A daily check-in that just reached Done. Requests are covered by update_answered (their replies go through it)."""
    try:
        if check_in.status != 'Done' or check_in.kind != 'daily':
            return
        db = object_session(check_in)
        if db is None:
            return
        items = [i for i in json.loads(check_in.items_json or '[]') if isinstance(i, dict) and i.get('work_item_id')]
    except Exception:
        log.exception('Knowledge base: could not read the check-in.')
        return
    works = [w for w in (db.get(WorkItem, i['work_item_id']) for i in items) if w]
    projects = {w.project_id for w in works}
    titles = ', '.join(f'“{w.title}”' for w in works[:3]) + (f' and {len(works) - 3} more' if len(works) > 3 else '')
    text = f'{_name(db, check_in.employee_id)} answered their daily check-in' + (f' on {titles}.' if titles else '.')
    event = _record(db, 'checkin_answered', f'checkin_answered:{check_in.id}', text, actor=check_in.employee_id,
                    work=works[0] if len(works) == 1 else None, project_id=projects.pop() if len(projects) == 1 else None,
                    refs=(f'check_in:{check_in.id}',) + tuple(f'work_item:{w.id}' for w in works))
    if event and len(works) > 1:  # several tasks: link each so any of them finds it
        try:
            with db.begin_nested():
                db.add_all([KbLink(event_id=event.id, entity_type='work_item', entity_id=w.id, role='about') for w in works])
                db.flush()
        except Exception:
            log.exception('Knowledge base: could not link the check-in to its tasks.')

