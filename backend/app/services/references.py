"""Short references, so nobody has to type a full task or project name.

    #190  -> task 190            ("#190 is 60% done")
    #ARI  -> Atlas Retail Intelligence  (a project's initials; "status of #ari")

Codes are shown next to names in reports and replies. expand() rewrites them into full names
before a message is read, so every later step (status, check-ins, the AI) sees the real name.
Only work and projects the person can see are expanded; anything else is left as typed.
"""
import re
from sqlalchemy import select
from backend.app.models import Project

REF = re.compile(r'(?<![\w#])#([A-Za-z][A-Za-z0-9]{1,7}|\d{1,7})\b')


def project_codes(db) -> dict[int, str]:
    """Stable, unique initials for every project: "Atlas Retail Intelligence" -> "ARI".
    Clashes get a number ("ARI2"), in project id order, so codes never change for existing projects."""
    if 'project_codes' in db.info:
        return db.info['project_codes']
    codes, used = {}, set()
    for p in db.scalars(select(Project).order_by(Project.id)):
        words = re.findall(r'[A-Za-z0-9]+', p.name)
        base = (''.join(w[0] for w in words) if len(words) > 1 else (words[0][:3] if words else 'P')).upper()[:6]
        code, n = base, 2
        while code in used:
            code, n = f'{base}{n}', n + 1
        used.add(code)
        codes[p.id] = code
    db.info['project_codes'] = codes
    return codes


def expand(db, user, text: str) -> str:
    """Replace #<task id> and #<project code> with the full name, keeping the code for reference."""
    if '#' not in (text or ''):
        return text
    from backend.app.services.work import visible_projects, visible_work
    works = {w.id: w for w in visible_work(db, user)}
    projects = {p.id: p for p in visible_projects(db, user)}
    by_code = {code: projects[pid] for pid, code in project_codes(db).items() if pid in projects}

    def swap(m):
        ref = m.group(1)
        if ref.isdigit():
            work = works.get(int(ref))
            return f'"{work.title}" (#{ref})' if work else m.group(0)
        project = by_code.get(ref.upper())
        return f'"{project.name}" (#{ref.upper()})' if project else m.group(0)

    return REF.sub(swap, text)
