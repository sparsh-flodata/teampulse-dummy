"""Whether someone has room now, and how much they are already part of. Shown beside scores, never part of one."""
from contextlib import contextmanager
from sqlalchemy import select
from backend.app.models import Project, ProjectMember, WorkItem
from backend.app.services.work import ACTIVE, capacity, prefetch_work_context

_CACHES = ('commitments_by_work', 'dependencies_by_work', 'active_work_by_owner')


@contextmanager
def _snapshot(db, works, ids):
    """Lets capacity() read everyone's work from a few queries. The caches are put back afterwards, because the same
    request may go on to change work."""
    saved = {key: db.info[key] for key in _CACHES if key in db.info}
    prefetch_work_context(db, works, ids)
    try:
        yield
    finally:
        for key in _CACHES:
            db.info.pop(key, None)
        db.info.update(saved)


def availabilities(db, people) -> dict[int, dict]:
    """{employee_id: availability} for several people, in a fixed number of queries."""
    ids = {p.id for p in people}
    works = list(db.scalars(select(WorkItem).join(Project).where(Project.archived.is_(False), WorkItem.owner_id.in_(ids), WorkItem.status.in_(ACTIVE))))
    projects, open_tasks = {i: set() for i in ids}, dict.fromkeys(ids, 0)
    for employee_id, project_id in db.execute(select(ProjectMember.employee_id, ProjectMember.project_id).join(Project, Project.id == ProjectMember.project_id)
                                              .where(Project.archived.is_(False), ProjectMember.employee_id.in_(ids))):
        projects[employee_id].add(project_id)
    for work in works:
        projects[work.owner_id].add(work.project_id)
        open_tasks[work.owner_id] += 1
    out = {}
    with _snapshot(db, works, ids):
        for person in people:
            room = capacity(db, person)
            out[person.id] = {'state': room['state'], 'available_hours': room['available'], 'confirmed': room['confirmed'],
                              'projects': len(projects[person.id]), 'open_tasks': open_tasks[person.id]}
    return out


def availability(db, person) -> dict:
    """{state, available_hours, confirmed, projects, open_tasks}. Hours cover the next five workdays and are None until
    the person confirmed their capacity in the last seven days."""
    return availabilities(db, [person])[person.id]
