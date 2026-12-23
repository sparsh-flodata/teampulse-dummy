"""The company knowledge base, steps 1–2 of docs/KNOWLEDGE_BASE_PLAN.md: group spaces, who is in them, and their messages.

A space is recorded only after someone in it asked and an administrator approved (`ChatSpace.recording`).
Raw message text is kept for KB_RAW_RETENTION_DAYS, then emptied; the row stays so later summaries can cite it.
"""
from datetime import datetime
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.db.session import Base
from .base import now

# off -> requested -> on | rejected;  on | requested -> stopped;  rejected | stopped -> requested
RECORDING_STATES = ('off', 'requested', 'on', 'rejected', 'stopped')


class ChatSpace(Base):
    """A Google Chat group space the TeamPulse app is (or was) a member of. Direct messages are never stored here."""
    __tablename__ = 'chat_spaces'
    id: Mapped[int] = mapped_column(primary_key=True)
    google_space: Mapped[str] = mapped_column(String(120), unique=True)  # spaces/{id}
    name: Mapped[str] = mapped_column(String(200), default='')
    project_id: Mapped[int | None] = mapped_column(ForeignKey('projects.id'), nullable=True)
    app_member: Mapped[bool] = mapped_column(Boolean, default=True)  # false once the app is removed from the space
    recording: Mapped[str] = mapped_column(String(12), default='off')
    requested_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    request_reason: Mapped[str] = mapped_column(String(300), default='')
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_note: Mapped[str] = mapped_column(String(300), default='')
    recording_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # messages before this are never kept
    # The Workspace Events API subscription that delivers this space's messages (subscriptions/{id}).
    subscription: Mapped[str] = mapped_column(String(200), default='')
    subscription_state: Mapped[str] = mapped_column(String(12), default='')  # '', pending, active, suspended, failed, deleting
    subscription_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    subscription_error: Mapped[str] = mapped_column(String(200), default='')
    subscription_attempts: Mapped[int] = mapped_column(Integer, default=0)
    subscription_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notice_sent: Mapped[bool] = mapped_column(Boolean, default=False)  # "I now read this space" posted for this approval
    members_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    summarized_upto_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # step 3: last message summarized
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ChatUser(Base):
    """Who a Google Chat user (users/{id}) is in TeamPulse, looked up once and cached (decision D5)."""
    __tablename__ = 'chat_users'
    google_user: Mapped[str] = mapped_column(String(120), primary_key=True)  # users/{id}
    employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    email: Mapped[str] = mapped_column(String(200), default='')
    display_name: Mapped[str] = mapped_column(String(200), default='')
    source: Mapped[str] = mapped_column(String(20), default='')  # chat_link, event, directory, unknown, failed (the lookup)
    checked_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ChatSpaceMember(Base):
    __tablename__ = 'chat_space_members'
    __table_args__ = (UniqueConstraint('space_id', 'google_user', name='uq_chat_space_member'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    space_id: Mapped[int] = mapped_column(ForeignKey('chat_spaces.id'), index=True)
    google_user: Mapped[str] = mapped_column(String(120))
    employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True, index=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    left_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ChatMessage(Base):
    """One message from a recorded space. `text` is emptied after the retention period (`purged_at`)."""
    __tablename__ = 'chat_messages'
    id: Mapped[int] = mapped_column(primary_key=True)
    space_id: Mapped[int] = mapped_column(ForeignKey('chat_spaces.id'), index=True)
    google_message: Mapped[str] = mapped_column(String(200), unique=True)  # spaces/{id}/messages/{id}
    thread_key: Mapped[str] = mapped_column(String(200), default='')  # spaces/{id}/threads/{id}
    sender_google_user: Mapped[str] = mapped_column(String(120), default='')
    sender_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True, index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    source_updated_at: Mapped[datetime] = mapped_column(DateTime)  # Google's last change; an older delivery never overwrites a newer one
    text: Mapped[str] = mapped_column(Text, default='')
    mentions: Mapped[str] = mapped_column(Text, default='[]')  # JSON list of users/{id} mentioned
    edited_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    summarized: Mapped[bool] = mapped_column(Boolean, default=False)  # step 3
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ---- Steps 3–5: the timeline, its links, and digests (the contract the summarizer, record hooks and search share) ----

EVENT_KINDS = ('completion_claim', 'progress', 'blocker', 'decision', 'deadline_change', 'request', 'question_open', 'answer',
               'risk', 'handover',
               # from TeamPulse records (source='record'), no model involved
               'task_completed', 'status_changed', 'due_date_changed', 'dependency_added', 'dependency_resolved',
               'checkin_answered', 'update_requested', 'update_answered')


class KbEvent(Base):
    """One fact on the company timeline: something said in a recorded space (source 'chat') or a change in TeamPulse
    (source 'record'). Who may read it: chat events, members of their space; record events, whoever may see the task
    or project (services/knowledge/retrieve.py applies both in SQL before any model reads them)."""
    __tablename__ = 'kb_events'
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), index=True)
    source: Mapped[str] = mapped_column(String(10), default='chat')  # chat | record
    occurred_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    actor_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True, index=True)
    space_id: Mapped[int | None] = mapped_column(ForeignKey('chat_spaces.id'), nullable=True, index=True)
    thread_key: Mapped[str] = mapped_column(String(200), default='')
    project_id: Mapped[int | None] = mapped_column(ForeignKey('projects.id'), nullable=True, index=True)
    work_item_id: Mapped[int | None] = mapped_column(ForeignKey('work_items.id'), nullable=True, index=True)
    text: Mapped[str] = mapped_column(String(500))  # one short sentence
    confidence: Mapped[float] = mapped_column(default=1.0)
    source_ids: Mapped[str] = mapped_column(Text, default='[]')  # chat: JSON list of chat_messages.id; record: e.g. ["work_item:12"]
    record_key: Mapped[str] = mapped_column(String(120), default='', index=True)  # record events: idempotency key
    superseded_by: Mapped[int | None] = mapped_column(ForeignKey('kb_events.id'), nullable=True)
    embedding: Mapped[str] = mapped_column(Text, default='')  # JSON list of floats ('' until embedded)
    embedding_model: Mapped[str] = mapped_column(String(80), default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class KbLink(Base):
    """An entity an event involves, so any of them can be queried: who did or said it, and what it is about."""
    __tablename__ = 'kb_links'
    __table_args__ = (UniqueConstraint('event_id', 'entity_type', 'entity_id', 'role', name='uq_kb_link'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('kb_events.id', ondelete='CASCADE'), index=True)
    entity_type: Mapped[str] = mapped_column(String(12))  # employee | project | work_item | team | space
    entity_id: Mapped[int] = mapped_column(Integer, index=True)
    role: Mapped[str] = mapped_column(String(10), default='about')  # actor | about | mentioned


class KbDigest(Base):
    """A summary of one space or project for one day or month (questions about a long period read these)."""
    __tablename__ = 'kb_digests'
    __table_args__ = (UniqueConstraint('scope_type', 'scope_id', 'period', 'period_start', name='uq_kb_digest'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(10))  # space | project
    scope_id: Mapped[int] = mapped_column(Integer, index=True)
    period: Mapped[str] = mapped_column(String(5))  # day | month
    period_start: Mapped[datetime] = mapped_column(DateTime, index=True)
    text: Mapped[str] = mapped_column(Text, default='')
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    embedding: Mapped[str] = mapped_column(Text, default='')
    embedding_model: Mapped[str] = mapped_column(String(80), default='')
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class KbUsage(Base):
    """Model use by the knowledge base, per space (NULL: direct messages and shared work like embeddings), kind and day —
    the cost per space of plan step 6. Kinds: summarize, answer, query, digest, embed."""
    __tablename__ = 'kb_usage'
    __table_args__ = (UniqueConstraint('day', 'space_id', 'kind', name='uq_kb_usage'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[datetime] = mapped_column(DateTime, index=True)  # org-local day, at midnight
    space_id: Mapped[int | None] = mapped_column(ForeignKey('chat_spaces.id'), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(12))
    calls: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
