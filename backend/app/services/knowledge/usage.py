"""Cost per space (docs/KNOWLEDGE_BASE_PLAN.md, step 6): every model call the knowledge base makes adds its tokens to
one row per (org-local day, space, kind). space_id None = direct messages and work not tied to one space (embeddings).

    tracker(db, space_id, kind)   an on_usage callback for core.llm.chat_json / embed
    totals(db, days=30)           {space_id: {'calls', 'tokens_in', 'tokens_out'}} for the admin page
"""
from datetime import datetime, timedelta
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from backend.app.models import KbUsage
from backend.app.services.work import today

KINDS = ('summarize', 'answer', 'query', 'digest', 'embed')


def _day() -> datetime:
    return datetime.combine(today(), datetime.min.time())


def add(db, space_id: int | None, kind: str, usage: dict) -> None:
    """Count one call, in a short transaction of its own: the caller may wait for a model next, and a row left locked
    meanwhile would stop every other question in the space. The database adds, so two calls at once both count."""
    day = _day()
    tokens_in = int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0)
    tokens_out = int(usage.get('completion_tokens') or usage.get('output_tokens') or 0)
    same = (KbUsage.day == day, KbUsage.kind == kind, KbUsage.space_id.is_(None) if space_id is None else KbUsage.space_id == space_id)
    more = update(KbUsage).where(*same).values(calls=KbUsage.calls + 1, tokens_in=KbUsage.tokens_in + tokens_in,
                                               tokens_out=KbUsage.tokens_out + tokens_out).execution_options(synchronize_session=False)
    with Session(bind=db.get_bind()) as own:
        if not own.execute(more).rowcount:
            own.add(KbUsage(day=day, space_id=space_id, kind=kind, calls=1, tokens_in=tokens_in, tokens_out=tokens_out))
            try:
                own.commit()
                return
            except IntegrityError:  # the first two calls of the day at once
                own.rollback()
                own.execute(more)
        own.commit()


def tracker(db, space_id: int | None, kind: str):
    """A callback that counts one call. Commit (or do not write) before the model call: this needs the database too."""
    return lambda usage: add(db, space_id, kind, usage or {})


def totals(db, days: int = 30) -> dict:
    since = _day() - timedelta(days=days - 1)
    rows = db.execute(select(KbUsage.space_id, func.sum(KbUsage.calls), func.sum(KbUsage.tokens_in), func.sum(KbUsage.tokens_out))
                      .where(KbUsage.day >= since).group_by(KbUsage.space_id)).all()
    return {space_id: {'calls': int(c or 0), 'tokens_in': int(i or 0), 'tokens_out': int(o or 0)} for space_id, c, i, o in rows}
