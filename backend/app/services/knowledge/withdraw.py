"""Taking back what was learned from a message: it was edited, deleted, or its sender asked to be forgotten.

    withdraw(db, messages)   removes every event that cites one of them, whatever else it cites: its sentence may repeat
                             what is gone. Other messages those events cited are read again (their own facts come back),
                             so the events from THEM go too, or they would be written twice.
    drop(db, events)         removes events with their links, makes what they replaced current again, and empties the
                             digests that may quote them (digests.run writes those again from what is left)

Everything happens in the caller's transaction, at once: nothing waits for the next summary, and it works in a space whose
recording has stopped too.
"""
import json
from sqlalchemy import delete, select, update
from backend.app.models import ChatMessage, KbEvent, KbLink
from backend.app.services.knowledge import digests


def _sources(event: KbEvent) -> set[int]:
    try:
        return {i for i in json.loads(event.source_ids or '[]') if isinstance(i, int)}
    except ValueError:
        return set()


def drop(db, events) -> int:
    events = {e.id: e for e in events}
    if not events:
        return 0
    db.flush()
    revived = list(db.scalars(select(KbEvent).where(KbEvent.superseded_by.in_(events), KbEvent.id.not_in(events))))
    for older in revived:
        newer = events[older.superseded_by].superseded_by
        while newer in events:  # the replacement goes as well: look further along the chain
            newer = events[newer].superseded_by
        older.superseded_by = newer
    digests.invalidate(db, list(events.values()) + revived)
    db.flush()
    db.execute(update(KbEvent).where(KbEvent.id.in_(events)).values(superseded_by=None))
    db.execute(delete(KbLink).where(KbLink.event_id.in_(events)))
    db.execute(delete(KbEvent).where(KbEvent.id.in_(events)))
    db.flush()
    return len(events)


def citing(db, message_ids: set[int], space_ids: set[int]) -> list[KbEvent]:
    """Chat events that rest on any of these messages."""
    if not message_ids or not space_ids:
        return []
    return [e for e in db.scalars(select(KbEvent).where(KbEvent.source == 'chat', KbEvent.space_id.in_(space_ids)))
            if _sources(e) & message_ids]


def withdraw(db, messages: list[ChatMessage], events=()) -> int:
    """Remove what rests on these messages (and `events` given directly). Returns the number of events removed."""
    db.flush()
    spaces = {m.space_id for m in messages} | {e.space_id for e in events if e.space_id}
    everything = {e.id: (e, _sources(e)) for e in
                  db.scalars(select(KbEvent).where(KbEvent.source == 'chat', KbEvent.space_id.in_(spaces)))} if spaces else {}
    gone = {e.id: e for e in events}
    seen = {m.id for m in messages}
    frontier = set(seen)
    for e in events:
        frontier |= _readable(db, _sources(e) - seen)
    seen |= frontier
    while frontier:
        hit = {i: e for i, (e, sources) in everything.items() if i not in gone and sources & frontier}
        gone.update(hit)
        siblings = set().union(*(everything[i][1] for i in hit)) - seen if hit else set()
        frontier = _readable(db, siblings)
        seen |= siblings
    return drop(db, gone.values())


def _readable(db, ids: set[int]) -> set[int]:
    """Of these messages, the ones that still have text: marked to be read again."""
    if not ids:
        return set()
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.id.in_(ids), ChatMessage.text != '', ChatMessage.deleted_at.is_(None))))
    for m in rows:
        m.summarized = False
    return {m.id for m in rows}
