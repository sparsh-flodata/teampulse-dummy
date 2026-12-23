from datetime import datetime, date
from sqlalchemy import String, Text, Float, Boolean, ForeignKey, Date, DateTime
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.db.session import Base

class Team(Base):
    __tablename__ = 'teams'
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey('teams.id'), nullable=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)

class Employee(Base):
    __tablename__ = 'employees'
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20), default='employee')
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    agent_auto_updates: Mapped[bool] = mapped_column(Boolean, default=True)  # direct status/progress updates from chat, with undo
    title: Mapped[str] = mapped_column(String(120), default='Team member')
    team_id: Mapped[int] = mapped_column(ForeignKey('teams.id'))
    manager_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    skills: Mapped[str] = mapped_column(Text, default='')
    weekly_hours: Mapped[float] = mapped_column(Float, default=40)
    reserved_hours: Mapped[float] = mapped_column(Float, default=8)
    capacity_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    capacity_confirmed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    planning: Mapped[str] = mapped_column(String(20), default='Hybrid')
    color: Mapped[str] = mapped_column(String(20), default='#5b6f8f')
    proactive_checkins: Mapped[bool] = mapped_column(Boolean, default=True)
    checkins_paused_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    brief_enabled: Mapped[bool] = mapped_column(Boolean, default=True)  # morning brief in Google Chat (managers, admins)
    brief_time: Mapped[str] = mapped_column(String(5), default='09:30')  # HH:MM, organisation time
    brief_sent_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    brief_layout: Mapped[str] = mapped_column(String(10), default='you')  # card template: you | projects | people (services/briefing.py)

class RefreshToken(Base):
    """One rotating refresh token. Tokens of one sign-in share a family_id;
    presenting a token that was already rotated revokes the whole family."""
    __tablename__ = 'refresh_tokens'
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id'), index=True)
    family_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
