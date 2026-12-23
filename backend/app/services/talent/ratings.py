"""Employee ratings: who may see them, when they are calculated, and how they are shown (docs/TALENT_POOL.md).

A rating is calculated when someone opens it and saved. It is reused while what the model is told about the person and the
model version stay the same; as_of and request_id are not compared, but a task leaving the 12-month window changes the task
list and so counts. When the model can't answer, the last saved rating is shown with its date.

The person themself normally sees only their skills and skill scores. Their row must carry nothing else from the model.
"""
import hashlib
import json
import logging
import time
import uuid
from sqlalchemy import func, select
from backend.app.core import permissions as perms
from backend.app.models import Employee, TalentRating
from backend.app.services.talent import model
from backend.app.services.talent.availability import availabilities
from backend.app.services.talent.contract import CONTRACT_VERSION, RateRequest
from backend.app.services.talent.inputs import employees_input
from backend.app.services.work import today

log = logging.getLogger('teampulse.talent')

MIN_DELIVERY_TASKS = 5  # completed in the last 12 months, before delivery is scored
NOT_ENOUGH = 'Not enough data'
RETRY_SECONDS = 60  # after a failure, pages use saved ratings instead of each waiting for the model again
_failed = {'at': None}


def can_see_rating(db, viewer, employee_id) -> bool:
    """Factors and the overall rating. Seeing your own needs reach `own` or `everyone`: a manager's reach over their
    reports does not include themself."""
    if viewer.id == employee_id:
        return perms.reach(viewer, 'ratings', 'view', db) in ('own', 'everyone')
    return employee_id in perms.reach_ids(db, viewer, 'ratings', 'view')


def can_see_skills(db, viewer, employee_id) -> bool:
    return perms.allows(db, viewer, 'skills', 'view', employee_id)


def label(key: str) -> str:
    return key.replace('_', ' ').replace('-', ' ').strip().capitalize()


def _hash(employee) -> str:
    return hashlib.sha256(json.dumps([CONTRACT_VERSION, employee.model_dump(mode='json')], sort_keys=True).encode()).hexdigest()


def _newest(db, ids) -> dict[int, TalentRating]:
    last = select(func.max(TalentRating.id)).where(TalentRating.employee_id.in_(ids)).group_by(TalentRating.employee_id)
    return {row.employee_id: row for row in db.scalars(select(TalentRating).where(TalentRating.id.in_(last)))}


def _current(row, input_hash, version) -> bool:
    if row is None or row.input_hash != input_hash or row.contract_version != CONTRACT_VERSION:
        return False
    # Version not known yet: keep what the real model said, but never the placeholder's numbers once a model is connected.
    return row.model_version == version if version else not row.model_version.startswith('placeholder')


def _rate(db, people, force=False) -> tuple[dict[int, TalentRating], dict[int, int], set[int]]:
    """({employee_id: newest rating}, {employee_id: completed tasks counted}, ids whose rating is out of date). Commits new ratings."""
    inputs = {e.employee_id: e for e in employees_input(db, people)}
    hashes = {i: _hash(e) for i, e in inputs.items()}
    saved, version = _newest(db, list(inputs)), model.current_version()
    todo = {i for i in inputs if force or not _current(saved.get(i), hashes[i], version)}
    waiting = _failed['at'] is not None and time.monotonic() - _failed['at'] < RETRY_SECONDS
    if todo and (force or not waiting):
        db.commit()  # nothing is held, and nobody waits, while the model works
        try:
            response = model.rate(RateRequest(request_id=f'rate-{uuid.uuid4().hex}', as_of=today(), employees=[inputs[i] for i in inputs if i in todo]))
        except model.ModelUnavailable:
            _failed['at'] = time.monotonic()  # already logged by the adapter
        else:
            _failed['at'] = None
            for result in response.results:
                if result.status == 'error':  # keep the last good rating; asked again next time
                    log.warning('The scoring model reported an error for employee %s.', result.employee_id)
                    continue
                row = TalentRating(employee_id=result.employee_id, input_hash=hashes[result.employee_id], contract_version=CONTRACT_VERSION,
                                   model_version=response.model_version, status=result.status, overall_score=result.overall.score,
                                   overall_confidence=result.overall.confidence, result_json=result.model_dump_json())
                db.add(row)
                saved[result.employee_id] = row
                todo.discard(result.employee_id)
            db.commit()
    return saved, {i: len(e.completed_tasks) for i, e in inputs.items()}, todo


def _factor(factor, tasks) -> dict:
    shown = {'key': factor['key'], 'label': label(factor['key']), 'group': factor['group']}
    if factor['group'] == 'delivery' and tasks < MIN_DELIVERY_TASKS:
        return shown | {'score': None, 'confidence': None, 'reasons': [NOT_ENOUGH], 'enough_data': False}
    return shown | {'score': factor['score'], 'confidence': factor['confidence'], 'reasons': factor['reasons'], 'enough_data': factor['score'] is not None}


def _rating(row, tasks, outdated) -> dict:
    return {'overall': row.overall_score, 'confidence': row.overall_confidence, 'limited': tasks < MIN_DELIVERY_TASKS or row.status != 'ok',
            'rated_at': row.created_at.isoformat() + 'Z', 'model_version': row.model_version, 'completed_tasks': tasks, 'outdated': outdated,
            'factors': [_factor(f, tasks) for f in json.loads(row.result_json).get('factors', [])]}


def visible_people(db, viewer) -> list[Employee]:
    """Active people whose rating the viewer may see, and the viewer."""
    return [p for p in db.scalars(select(Employee).where(Employee.active.is_(True)).order_by(Employee.name, Employee.id))
            if p.id == viewer.id or can_see_rating(db, viewer, p.id)]


def talent_rows(db, viewer, people=None, force=False) -> list[dict]:
    """TalentRow for each person, in order. Without `people`: everyone in visible_people(). With it: those of them the
    viewer may see something about, the rest are left out. Commits new ratings."""
    from backend.app.services.talent.skills import skills_of
    if people is None:
        people = visible_people(db, viewer)
    else:
        people = [p for p in people if p.id == viewer.id or can_see_rating(db, viewer, p.id) or can_see_skills(db, viewer, p.id)]
    if not people:
        return []
    skills = skills_of(db, [p.id for p in people])  # first: it may add rows from older skill text, which the model should be told about
    saved, tasks, outdated = _rate(db, people, force)
    room = availabilities(db, people)
    rows = []
    for person in people:
        row = saved.get(person.id)
        scores = {s['skill']: s['score'] for s in json.loads(row.result_json).get('skills', [])} if row else {}
        rows.append({'employee_id': person.id, 'name': person.name, 'title': person.title, 'team_id': person.team_id, 'availability': room[person.id],
                     'skills': [s | {'score': scores.get(s['key'])} for s in skills[person.id]] if can_see_skills(db, viewer, person.id) else [],
                     'rating': _rating(row, tasks[person.id], person.id in outdated) if row and can_see_rating(db, viewer, person.id) else None})
    return rows


def factor_list(rows) -> list[dict]:
    """Every factor in the rows' visible ratings, once each: what a manager can filter and sort by."""
    found = {}
    for row in rows:
        for f in (row['rating'] or {}).get('factors', []):
            found.setdefault(f['key'], {'key': f['key'], 'label': f['label'], 'group': f['group']})
    return list(found.values())
