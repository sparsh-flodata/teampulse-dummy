"""Workspace setup, invitations, onboarding checklists and offboarding (docs/ACCESS_AND_ONBOARDING.md).

The person's lifecycle status (Awaiting approval, Invited, Onboarding, Active, On leave, Left) lives in the employee
database (EmployeeRecord.status, written only through services/employee_db.set_status). Account access follows
Employee.active: people awaiting approval, invited or gone have active = False.
"""
from datetime import date, datetime
from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.db.session import Base
from .base import now


class WorkspaceSetting(Base):
    """One company setting (see services/workspace_settings.py for the keys)."""
    __tablename__ = 'workspace_settings'
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    value: Mapped[str] = mapped_column(Text, default='')


class Invitation(Base):
    """An invite link (kind 'invite') or a self-registration waiting for approval (kind 'registration')."""
    __tablename__ = 'invitations'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), index=True)
    kind: Mapped[str] = mapped_column(String(20), default='invite')
    token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    template_id: Mapped[int | None] = mapped_column(ForeignKey('checklist_templates.id', ondelete='SET NULL'), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_error: Mapped[str] = mapped_column(String(300), default='')
    status: Mapped[str] = mapped_column(String(20), default='Pending')  # Pending, Accepted, Revoked, Declined


class ChecklistTemplate(Base):
    __tablename__ = 'checklist_templates'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default='')
    team_ids_json: Mapped[str] = mapped_column(Text, default='[]')  # suggested for these teams …
    role_keys_json: Mapped[str] = mapped_column(Text, default='[]')  # … and/or these roles
    archived: Mapped[bool] = mapped_column(Boolean, default=False)


class ChecklistTemplateItem(Base):
    __tablename__ = 'checklist_template_items'
    id: Mapped[int] = mapped_column(primary_key=True)
    template_id: Mapped[int] = mapped_column(ForeignKey('checklist_templates.id', ondelete='CASCADE'), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(200))
    owner_kind: Mapped[str] = mapped_column(String(20), default='new_hire')  # new_hire, manager, person, role
    owner_ref: Mapped[str] = mapped_column(String(40), default='')  # employee id (person) or role key (role)
    due_offset_days: Mapped[int] = mapped_column(Integer, default=0)  # workdays after the start


class Checklist(Base):
    """One new hire's onboarding, copied from a template so later template edits do not change it."""
    __tablename__ = 'checklists'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), index=True)
    template_id: Mapped[int | None] = mapped_column(ForeignKey('checklist_templates.id', ondelete='SET NULL'), nullable=True)
    name: Mapped[str] = mapped_column(String(120))
    started_on: Mapped[date | None] = mapped_column(Date, nullable=True)  # set when the person activates their account
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)
    ended_early: Mapped[bool] = mapped_column(Boolean, default=False)


class ChecklistItem(Base):
    __tablename__ = 'checklist_items'
    id: Mapped[int] = mapped_column(primary_key=True)
    checklist_id: Mapped[int] = mapped_column(ForeignKey('checklists.id', ondelete='CASCADE'), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(200))
    owner_kind: Mapped[str] = mapped_column(String(20), default='new_hire')
    owner_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)  # resolved person
    owner_role: Mapped[str] = mapped_column(String(20), default='')  # role key, for kind 'role'
    due_offset_days: Mapped[int] = mapped_column(Integer, default=0)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_by: Mapped[int | None] = mapped_column(ForeignKey('employees.id'), nullable=True)


class OffboardingRecord(Base):
    __tablename__ = 'offboarding_records'
    id: Mapped[int] = mapped_column(primary_key=True)
    organisation_id: Mapped[int] = mapped_column(Integer, default=1)
    employee_id: Mapped[int] = mapped_column(ForeignKey('employees.id', ondelete='CASCADE'), index=True)
    end_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(300), default='')
    by_id: Mapped[int] = mapped_column(ForeignKey('employees.id'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    summary: Mapped[str] = mapped_column(Text, default='')  # what was reassigned
