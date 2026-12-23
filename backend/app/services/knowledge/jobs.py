"""The knowledge base's minute tick (main.knowledge_loop, beside the workflow tick; each part is cheap when idle).

Order matters: summaries run before retention, so text close to KB_RAW_RETENTION_DAYS is summarized before it is
emptied; embeddings follow the summaries that created new events; digests read the events.
Steps that call a model are paced (EVERY), so a provider that is down or out of credits costs one failed call per
interval, not one per minute. Questions never wait for the pace: answering catches up the space first.
"""
import logging
import time
from sqlalchemy import select
from backend.app.models import ChatSpace, KbEvent
from backend.app.services.knowledge import capture, digests, embeddings, recording, summarize

log = logging.getLogger('teampulse.knowledge')

EVERY = {'summaries': 120, 'embeddings': 300, 'digests': 900}  # seconds between runs of the model-backed steps
_last_run: dict[str, float] = {}


def _due(name: str) -> bool:
    every = EVERY.get(name)
    if not every:
        return True
    now = time.monotonic()
    if now - _last_run.get(name, float('-inf')) < every:
        return False
    _last_run[name] = now
    return True


def run(db) -> None:
    spaces = db.scalar(select(ChatSpace.id).limit(1)) is not None
    events = db.scalar(select(KbEvent.id).limit(1)) is not None  # record events exist without any group space
    if not spaces and not events:
        return
    steps = []
    if spaces:
        steps += [('subscriptions', recording.sync_subscriptions), ('summaries', summarize.run)]
    steps += [('embeddings', embeddings.backfill), ('digests', digests.run)]
    if spaces:
        steps += [('retention', capture.purge_expired), ('reminders', recording.remind)]
    for name, step in steps:
        if not _due(name):
            continue
        try:
            step(db)
        except Exception:  # one failing part must not stop the others, or the rest of the tick
            db.rollback()
            log.exception('Knowledge base %s step failed; it runs again on the next tick.', name)
