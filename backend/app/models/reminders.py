from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.db.session import Base
from .base import now


class Reminder(Base):
    """"remind me tomorrow about #196": sent as a Google Chat DM when due (workflow tick)."""
    __tablename__ = 'reminders'
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id'))
    text: Mapped[str] = mapped_column(Text)
    work_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    due_at: Mapped[datetime] = mapped_column(DateTime)  # UTC
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
