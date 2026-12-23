"""The shared parts of the talent pool: the contract, the upgrade of stored roles, documents and blocked time."""
import io
import json
import re
from pathlib import Path
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from test_permissions import ctx, NITISH, RAHUL, ANANYA, PRIYA  # sets the test environment first
from backend.app.core import permissions as perms
from backend.app.db.migrations import migrate
from backend.app.models import Dependency, Employee
from backend.app.services.talent import contract, documents


def test_the_ml_teams_document_matches_the_contract():
    doc = (Path(__file__).parents[2] / 'docs/TALENT_MODEL_CONTRACT.md').read_text(encoding='utf-8')
    rate_in, rate_out, match_in, match_out, failure = [json.loads(b) for b in re.findall(r'```json\n(.*?)```', doc, re.S)]
    # Dumping gives back exactly the documented JSON: no field is missing from, or unknown to, either side.
    for model, example in ((contract.RateRequest, rate_in), (contract.RateResponse, rate_out),
                           (contract.MatchRequest, match_in), (contract.MatchResponse, match_out)):
        assert model.model_validate(example).model_dump(mode='json', exclude={'error'}) == example
    assert contract.MatchResponse.model_validate(failure).error.code == 'invalid_input'


def test_a_score_out_of_range_fails_the_response():
    with pytest.raises(ValueError):
        contract.Candidate.model_validate({'employee_id': 1, 'status': 'ok', 'fit_score': 140})


def test_stored_roles_gain_the_new_permissions_once():
    engine = create_engine('sqlite://')
    migrate(engine)
    with Session(engine) as db:
        perms.ensure_default_roles(db)
        db.commit()
    with engine.begin() as conn:  # as an installation from before the talent pool
        conn.execute(text("DELETE FROM role_permissions WHERE resource IN ('skills', 'ratings', 'matching')"))
        conn.execute(text('DELETE FROM schema_migrations WHERE version = 11'))
    migrate(engine)
    migrate(engine)
    with Session(engine) as db:
        for key in ('admin', 'manager', 'employee'):
            assert perms.role_permissions(db, key) == perms.DEFAULT_ROLES[key]['permissions']
    engine.dispose()


def test_only_managers_and_administrators_get_ratings(ctx):
    _, sessions = ctx
    with sessions() as db:
        assert perms.reach(db.get(Employee, NITISH), 'ratings', 'view', db) == 'everyone'
        assert perms.reach(db.get(Employee, RAHUL), 'ratings', 'view', db) == 'reports'
        assert perms.reach(db.get(Employee, ANANYA), 'ratings', 'view', db) is None
        assert perms.reach(db.get(Employee, PRIYA), 'skills', 'edit', db) == 'own'


def test_a_dependency_remembers_when_it_was_resolved(ctx):
    _, sessions = ctx
    with sessions() as db:
        dep = db.scalar(select(Dependency).where(Dependency.status.not_in(('Verified', 'Cancelled'))))
        assert dep.resolved_at is None
        dep.status = 'Delivered'
        assert dep.resolved_at is None
        dep.status = 'Verified'
        assert dep.resolved_at is not None
        dep.status = 'In Progress'
        assert dep.resolved_at is None


def test_a_task_taken_over_late_does_not_count_against_the_new_owner(ctx):
    from datetime import timedelta
    from backend.app.models import Commitment, WorkItem, now
    from backend.app.services.talent.inputs import employees_input
    from backend.app.services.work import latest_commitment, today
    _, sessions = ctx
    with sessions() as db:
        priya = db.get(Employee, PRIYA)
        work = db.scalar(select(WorkItem).where(WorkItem.owner_id != PRIYA, WorkItem.owner_id.is_not(None), WorkItem.status != 'Completed'))
        assert work.owner_since is None  # owned from the start
        first = latest_commitment(db, work.id)
        first.due_date, first.created_at = today() - timedelta(days=9), now() - timedelta(days=30)
        sent = lambda: [t for t in employees_input(db, [priya])[0].completed_tasks if t.task_id == work.id]
        work.owner_id = PRIYA
        assert work.owner_since is not None
        work.status, work.completed_at = 'Completed', now()
        db.flush()
        assert sent() == []
        # A date agreed after the handover is theirs, and only that one.
        db.add(Commitment(work_item_id=work.id, revision=first.revision + 1, start_date=today(), due_date=today(), effort_hours=4,
                          created_at=now() + timedelta(seconds=1)))
        db.flush()
        assert (sent()[0].first_due_date, sent()[0].final_due_date) == (today(), today())
        # Owned from the start: the original date counts.
        work.owner_since = None
        db.flush()
        assert sent()[0].first_due_date == today() - timedelta(days=9)


def test_documents_are_read_and_bad_files_are_explained():
    from docx import Document
    word = Document()
    word.add_paragraph('We need a data engineer who knows Python well.')
    table = word.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = 'SQL', 'Level 3'
    buffer = io.BytesIO()
    word.save(buffer)
    read = documents.extract_text('needs.docx', '', buffer.getvalue())
    assert 'data engineer' in read and 'SQL | Level 3' in read
    for name, data, status in (('a.exe', b'x' * 99, 415), ('a.pdf', b'not a pdf' * 9, 422), ('a.docx', b'PK broken' * 9, 422), ('a.txt', b'short', 422)):
        with pytest.raises(HTTPException) as error:
            documents.extract_text(name, '', data)
        assert error.value.status_code == status, name
    with pytest.raises(HTTPException):
        documents.decode('not base64!')
