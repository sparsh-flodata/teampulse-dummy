"""Test cases for status reports, dependencies and update-request permissions.

Run inside the app container (safe to rerun: a task whose "[Test]" title already exists is skipped):
    docker compose exec -T app python - < scripts/seed_test_cases.py

Covers every work status, on-time / due-soon / overdue / no-due-date tasks, risk flags, unconfirmed
tasks, and every dependency status, with upstream links. People: Ujjwal 8, Pratham 30, Sparsh 34,
Rohit Singh 39, Nitish Kumar 27 (manager). Shubhankit 64 and inactive Nitish Kumar 1 are dependency
owners for permission tests.
"""
from datetime import timedelta
from backend.app.db.session import SessionLocal
from backend.app.models import Commitment, Dependency, Employee, Project, WorkItem, now
from backend.app.services.work import today

UJJWAL, PRATHAM, SPARSH, ROHIT, NITISH, SHUBHANKIT, INACTIVE_NITISH = 8, 30, 34, 39, 27, 64, 1

# key, owner, project, title, status, progress, remaining_hours, risk, due offset in days (None = no commitment), effort, confirmed
TASKS = [
    ('p1', PRATHAM, 'Atlas Retail Intelligence', 'Planned, due in 10 days', 'Planned', 0, 8, False, 10, 8, False),
    ('p2', PRATHAM, 'Atlas Retail Intelligence', 'In progress, on time', 'In Progress', 40, 6, False, 5, 10, True),
    ('p3', PRATHAM, 'FlowOps Client Portal', 'In progress, overdue 5 days', 'In Progress', 50, 3, False, -5, 6, True),
    ('p4', PRATHAM, 'Atlas Retail Intelligence', 'Completed on time', 'Completed', 100, 0, False, -2, 4, True),
    ('p5', PRATHAM, 'Terra Network Coverage', 'Partially blocked, due tomorrow', 'Partially Blocked', 60, 2, False, 1, 5, True),
    ('p6', PRATHAM, 'InsightLake Data Platform', 'Blocked, overdue 12 days, risk flag', 'Blocked', 30, 7, True, -12, 9, True),
    ('p7', PRATHAM, 'Client Launch Readiness', 'Awaiting verification, overdue 1 day', 'Awaiting Verification', 90, 1, False, -1, 6, True),
    ('p8', PRATHAM, 'FlowOps Client Portal', 'No due date yet', 'Planned', 0, 4, False, None, 4, False),
    ('p9', PRATHAM, 'InsightLake Data Platform', 'At risk, due in 2 days', 'In Progress', 20, 8, True, 2, 10, True),
    ('r1', ROHIT, 'Client Launch Readiness', 'In progress, due in 3 days', 'In Progress', 70, 2, False, 3, 6, True),
    ('r2', ROHIT, 'FlowOps Client Portal', 'Overdue 20 days, not confirmed', 'In Progress', 35, 4, False, -20, 8, False),
    ('r3', ROHIT, 'Terra Network Coverage', 'Planned, due in 20 days', 'Planned', 0, 10, False, 20, 10, True),
    ('r4', ROHIT, 'Atlas Retail Intelligence', 'Completed late', 'Completed', 100, 0, False, -3, 5, True),
    ('n1', NITISH, 'Terra Network Coverage', 'Blocked, due in 4 days', 'Blocked', 25, 6, True, 4, 8, True),
    ('n2', NITISH, 'InsightLake Data Platform', 'Awaiting verification, on time', 'Awaiting Verification', 95, 0, False, 6, 4, True),
    ('n3', NITISH, 'Atlas Retail Intelligence', 'Partially blocked, overdue 8 days', 'Partially Blocked', 55, 3, False, -8, 6, True),
    ('s1', SPARSH, 'Atlas Retail Intelligence', 'In progress, due in 7 days', 'In Progress', 45, 5, False, 7, 8, True),
    ('s2', SPARSH, 'Client Launch Readiness', 'Planned, overdue 2 days', 'Planned', 0, 6, False, -2, 6, True),
    ('s3', SPARSH, 'Terra Network Coverage', 'Completed on time', 'Completed', 100, 0, False, -10, 3, True),
    ('u1', UJJWAL, 'FlowOps Client Portal', 'In progress, due in 14 days', 'In Progress', 30, 7, False, 14, 10, True),
    ('u2', UJJWAL, 'InsightLake Data Platform', 'Blocked, overdue 3 days', 'Blocked', 40, 5, True, -3, 8, True),
    ('u3', UJJWAL, 'Client Launch Readiness', 'Planned, no due date', 'Planned', 0, 3, False, None, 3, False),
]

# task key, dependency owner, status, upstream task key (or None), due offset, impact, partial, deliverable
DEPENDENCIES = [
    ('p3', ROHIT, 'In Progress', 'r1', -2, 'High', True, 'Client sign-off data'),
    ('p6', NITISH, 'Blocked', None, -10, 'High', False, 'Vendor API access'),
    ('p5', SPARSH, 'Requested', 's1', 2, 'Medium', True, 'Pilot scope'),
    ('p2', UJJWAL, 'Accepted', 'u1', 4, 'Medium', True, 'Test data'),
    ('p9', ROHIT, 'At Risk', None, 1, 'High', False, 'Model review'),
    ('p7', SPARSH, 'Delivered', None, 0, 'Medium', True, 'Verification checklist'),
    ('p4', NITISH, 'Verified', None, -2, 'Low', False, 'Sign-off'),
    ('p1', UJJWAL, 'Cancelled', None, 5, 'Low', True, 'Old scope'),
    ('r2', PRATHAM, 'Accepted', 'p2', -4, 'High', True, 'Analytics mapping'),
    ('n3', INACTIVE_NITISH, 'In Progress', None, -6, 'Medium', False, 'Legal review'),
    ('u2', ROHIT, 'Requested', 'r4', 2, 'High', False, 'Hand-off document'),
    ('s2', NITISH, 'Accepted', 'n2', 1, 'Medium', True, 'Test sign-off'),
    ('p8', SHUBHANKIT, 'Requested', None, 30, 'Low', True, 'Vendor onboarding'),
]


def main():
    db = SessionLocal()
    t0 = today()
    projects = {p.name: p.id for p in db.query(Project).all()}
    missing = {p for _, _, p, *_ in TASKS} - set(projects)
    if missing:
        raise SystemExit(f'Missing projects: {sorted(missing)}')
    existing = {w.title for w in db.query(WorkItem).all()}
    created = {}
    for key, owner, project, title, status, progress, remaining, risk, due_in, effort, confirmed in TASKS:
        full = f'[Test] {title}'
        if full in existing:
            created[key] = db.query(WorkItem).filter(WorkItem.title == full).one().id
            continue
        work = WorkItem(title=full, description='Test case, safe to delete.', project_id=projects[project], owner_id=owner,
                        status=status, progress=progress, remaining_hours=remaining, risk=risk,
                        confirmed_at=now() if confirmed else None)
        db.add(work)
        db.flush()
        if due_in is not None:
            due = t0 + timedelta(days=due_in)
            db.add(Commitment(work_item_id=work.id, revision=1, start_date=t0 - timedelta(days=14), due_date=due,
                              effort_hours=effort, reason='Initial commitment', confirmed_by=owner if confirmed else None))
        created[key] = work.id
    for key, dep_owner, status, upstream, due_in, impact, partial, deliverable in DEPENDENCIES:
        task_id = created[key]
        title = f'[Test] {deliverable}'
        if db.query(Dependency).filter(Dependency.work_item_id == task_id, Dependency.deliverable == deliverable).first():
            continue
        owner = db.get(WorkItem, task_id).owner_id
        db.add(Dependency(work_item_id=task_id, upstream_work_id=created[upstream] if upstream else None, requester_id=owner,
                          owner_id=dep_owner, deliverable=deliverable, reason='Test case', due_date=t0 + timedelta(days=due_in),
                          impact=impact, partial=partial, status=status))
    db.commit()
    print('tasks', db.query(WorkItem).count(), 'dependencies', db.query(Dependency).count(), 'test tasks', len(created))


main()
