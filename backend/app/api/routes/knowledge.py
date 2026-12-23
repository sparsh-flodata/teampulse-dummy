"""Group chat recording for the company knowledge base (docs/KNOWLEDGE_BASE_PLAN.md, steps 1–2 and 6).

POST   /api/integrations/google-chat/pubsub        Pub/Sub push: recorded spaces' messages (Google-signed, no app header)
GET    /api/knowledge/status                       setup state and settings                       knowledge.approve
GET    /api/knowledge/spaces                       every space, its recording and subscription    knowledge.approve
POST   /api/knowledge/spaces/{id}/decision         approve or reject a request                    knowledge.approve
POST   /api/knowledge/spaces/{id}/stop             stop recording                                 knowledge.approve
GET    /api/knowledge/people/{employee_id}         their recorded messages and the notes from them knowledge.approve
POST   /api/knowledge/people/{employee_id}/forget  remove those messages and notes (rule 6)       knowledge.approve
"""
import logging
import jwt
from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from backend.app.channels import workspace_events as events
from backend.app.core import config, permissions as perms
from backend.app.core.security import current_user
from backend.app.db.session import get_db
from backend.app.models import ChatMessage, ChatSpace, ChatSpaceMember, ChatUser, Employee
from backend.app.schemas import Input
from backend.app.services.knowledge import capture, recording, usage
from backend.app.services.work import audit

router = APIRouter()
log = logging.getLogger('teampulse.knowledge')


# ---- Pub/Sub push ---------------------------------------------------------------------------------------

@router.post(config.KB_PUSH_PATH, include_in_schema=False, status_code=204)
def pubsub_push(envelope: dict = Body(...), authorization: str = Header(''), db: Session = Depends(get_db)):
    """Any 2xx tells Pub/Sub the event is handled; anything else makes it deliver the event again later."""
    if not events.enabled():
        raise HTTPException(404, 'Group chat recording is not configured.')
    try:
        events.verify_push(authorization)
    except (jwt.PyJWTError, jwt.PyJWKClientError):
        raise HTTPException(401, 'Invalid Pub/Sub token.')
    try:
        event = events.decode_push(envelope)
    except ValueError as exc:
        log.warning('Ignored a Pub/Sub push that is not a Workspace event (%s).', exc)
        return Response(status_code=204)  # delivering it again would not help
    try:
        outcome = capture.handle_push(db, event)
    except capture.Retry:
        db.rollback()
        raise HTTPException(503, 'Try again later.')
    log.info('Knowledge base event %s: %s', event.type.rsplit('.', 1)[-1], outcome)
    return Response(status_code=204)


# ---- Administration (the website is for observability; deciding also works in Google Chat) ------------------

def _require(db, user):
    perms.require(db, user, 'knowledge', 'approve', message='Only administrators can manage group chat recording.')


def _name(db, employee_id):
    person = db.get(Employee, employee_id) if employee_id else None
    return person.name if person else None


def _iso(dt):
    return dt.isoformat() + 'Z' if dt else None


def _view(db, space: ChatSpace, spend: dict | None = None) -> dict:
    return {
        'id': space.id, 'name': space.name or 'Group space', 'google_space': space.google_space, 'app_member': space.app_member,
        'recording': space.recording,
        'requested_by': _name(db, space.requested_by), 'requested_at': _iso(space.requested_at), 'request_reason': space.request_reason,
        'decided_by': _name(db, space.decided_by), 'decided_at': _iso(space.decided_at), 'decision_note': space.decision_note,
        'recording_since': _iso(space.recording_since),
        'subscription': {'state': space.subscription_state, 'expires_at': _iso(space.subscription_expires_at),
                         'error': space.subscription_error, 'retry_at': _iso(space.subscription_retry_at)},
        'members': db.scalar(select(func.count(ChatSpaceMember.id)).where(ChatSpaceMember.space_id == space.id, ChatSpaceMember.left_at.is_(None))) or 0,
        'messages_kept': db.scalar(select(func.count(ChatMessage.id)).where(ChatMessage.space_id == space.id, ChatMessage.text != '')) or 0,
        'last_message_at': _iso(space.last_message_at),
        # Model use for this space over the last 30 days (summaries, questions, digests, embeddings): the cost per space.
        'usage_30d': (spend if spend is not None else usage.totals(db)).get(space.id) or {'calls': 0, 'tokens_in': 0, 'tokens_out': 0},
    }


@router.get('/api/knowledge/status')
def knowledge_status(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user)
    # How senders were recognised so far: many "unknown" with none found through the directory means the lookup is refused.
    senders = dict(db.execute(select(ChatUser.source, func.count()).group_by(ChatUser.source)).all())
    return {'enabled': events.enabled(), 'missing': events.missing_setup(), 'retention_days': config.KB_RAW_RETENTION_DAYS,
            'include_resource': config.KB_INCLUDE_RESOURCE, 'directory_lookup': config.KB_DIRECTORY_LOOKUP,
            'embeddings': config.KB_EMBEDDINGS, 'push_path': config.KB_PUSH_PATH, 'push_audience': config.KB_PUSH_AUDIENCE,
            'senders': {'chat_link': senders.get('chat_link', 0), 'event': senders.get('event', 0),
                        'directory': senders.get('directory', 0), 'unknown': senders.get('unknown', 0) + senders.get('failed', 0)},
            # Model use over the last 30 days not tied to one space: questions in direct messages, embeddings, project digests.
            'usage_30d_unassigned': usage.totals(db).get(None) or {'calls': 0, 'tokens_in': 0, 'tokens_out': 0}}


@router.get('/api/knowledge/spaces')
def knowledge_spaces(user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user)
    spend = usage.totals(db)
    return [_view(db, s, spend) for s in db.scalars(select(ChatSpace).order_by(ChatSpace.id))]


class Decision(Input):
    approve: bool
    note: str = Field(default='', max_length=300)


class Note(Input):
    note: str = Field(default='', max_length=300)


@router.post('/api/knowledge/spaces/{space_id}/decision')
def knowledge_decide(space_id: int, body: Decision, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    space = recording.decide(db, user, space_id, body.approve, body.note)
    db.commit()
    return _view(db, space)


@router.post('/api/knowledge/spaces/{space_id}/stop')
def knowledge_stop(space_id: int, body: Note, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    space = recording.stop(db, user, space_id, body.note)
    db.commit()
    return _view(db, space)


@router.get('/api/knowledge/people/{employee_id}')
def knowledge_person(employee_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    """What deleting one person's messages removes: messages that still have text, and notes made from their messages
    (those outlive the text). Shown before deleting."""
    _require(db, user)
    if not db.get(Employee, employee_id):
        raise HTTPException(404, 'That person was not found.')
    return {'employee_id': employee_id, **capture.person_counts(db, employee_id)}


@router.post('/api/knowledge/people/{employee_id}/forget')
def knowledge_forget(employee_id: int, user: Employee = Depends(current_user), db: Session = Depends(get_db)):
    _require(db, user)
    person = db.get(Employee, employee_id)
    if not person:
        raise HTTPException(404, 'That person was not found.')
    removed = capture.forget_person(db, person.id)
    audit(db, user, f'Deleted the recorded group chat messages of {person.name} ({removed["emptied"]}) and the notes made from them ({removed["notes"]}).')
    db.commit()
    return removed
