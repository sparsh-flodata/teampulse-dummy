"""The talent pool in Google Chat (docs/TALENT_POOL.md): ratings, skills, matching a new project, and approvals.

handle() answers a routed command, click() a button press, and queue_*() send the cards other talent services ask for.
Permissions are checked by the services on every call; ids and names that come back from a card are never trusted.

What stays private: the conversation history is later sent to the AI model, so handle() returns a neutral `note` for it and
puts names, scores and needs only in the card. Messages that may carry a project document are not traced (tracing_for).
"""
import asyncio
import hashlib
import json
import logging
import re
from contextlib import nullcontext
from datetime import timedelta
import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from backend.app.channels import google_chat
from backend.app.core import permissions as perms
from backend.app.models import (
    ChatLink, Employee, Project, ProjectMatch, SkillSuggestion, StaffingRequest, TalentRating, Team, WorkItem, now,
)
from backend.app.services import chat_style, manager_chat
from backend.app.services.chat_style import esc, note, plural, row
from backend.app.services.talent import documents
from backend.app.services.talent.contract import ProjectNeeds

log = logging.getLogger('teampulse.talent')

PEOPLE_LIMIT = 25   # rows on a talent pool or skill card
PAGE = 10           # candidates per role before "Show more"
MOST = 40           # candidates or skills on one card: Google refuses a message over 32 KB
OPEN_DAYS = 7       # how long a typed "needs:" still means the last project
LONG = 150          # from here on a message may be a pasted project: never traced, and accepted as its text
VERY_LONG = 700     # from here on the router reads only its first sentence and the one that asks
MESSAGE_LIMIT = 4000  # what proactive.handle_inbound keeps of a message
MIN_SCORES = (50, 60, 70, 80, 90)
LEVELS = ('1 beginner', '2 basic', '3 works independently', '4 advanced', '5 expert')
NEEDS_EXAMPLE = 'Data engineer x2: python 4, sql 3 optional'
OUTDATED = 'That button is out of date.'
PLACEHOLDER = 'These scores come from a simple placeholder, not from the ML team’s model yet.'

# ---- What a message asks for -------------------------------------------------------------------------------
# With a model configured, `command` is one of intent.COMMANDS. Without one it is the message itself, and only these match.

POOL = re.compile(r'(?:show (?:me )?)?(?:the |my )?talent pool(?:\s+(?:of |for |in )?(?P<team>.+))?', re.I)
BEST = re.compile(r"who(?: is|'s|’s)(?: the)? best (?:at|in|with) (?P<skill>.{1,80})", re.I)
RATING = re.compile(r'rating (?:of|for) (?P<person>.{1,80})', re.I)
MINE = re.compile(r'my skills', re.I)
ADD = re.compile(r'add (?:the )?skill:?\s+(?P<name>.{1,80}?)[\s,]+(?:level\s*)?(?P<level>[1-5])(?:/5)?'
                 r'(?:[\s,]+(?:for\s+)?(?P<years>\d{1,2}(?:\.\d+)?)\s*(?:years?|yrs?|y))?', re.I)
ADD_HOW = 'Tell me the skill, your level from 1 (beginner) to 5 (expert) and the years, for example `add skill Python 4 3 years`.'
NEEDS = re.compile(r'\s*needs\s*:\s*(?P<roles>.+)', re.I | re.S)
_MATCH_WORDS = (r'\s*(?:please\s+|can you\s+|could you\s+)?(?:match\s+(?:(?:a|the|this|my|our)\s+)?(?:new\s+)?project|'
                r'(?:find|suggest|recommend)\s+(?:me\s+)?(?:the\s+)?(?:best\s+)?(?:people|candidates|a team|employees)\s+for\s+'
                r'(?:(?:a|the|this|my|our)\s+)?(?:new\s+)?project)')
MATCH_OPENING = re.compile(_MATCH_WORDS, re.I)
# A command only when nothing else follows on the line: "Match the project dates with the contract" is not one.
MATCH = re.compile(_MATCH_WORDS + r'(?:\s+please)?[ \t]*[.!?]*[ \t]*(?::|\r?\n|\Z)\s*', re.I)
ASKS = re.compile(r'\b(?:match|find|suggest|recommend|staff\w*|who|suits?|fits?)\b.*\b(?:projects?|people|teams?|roles?|candidates?|this|these|it)\b'
                  r'|\bneed\b.*[:?]$', re.I)


def _documents(attachments) -> list[dict]:
    """Files that could be a project document: everything except pictures, sound and video."""
    return [a for a in attachments or [] if isinstance(a, dict)
            and not str(a.get('contentType') or '').lower().startswith(('image/', 'audio/', 'video/'))]


def tracing_for(text: str, attachments):
    """The context a chat turn runs in: untraced whenever the message may carry a project's text. This asks nothing about
    its meaning, because the router may read any wording as a match, and _start_match takes any text from LONG on."""
    text = text or ''
    private = len(text) >= LONG or bool(MATCH_OPENING.match(text) or NEEDS.match(text)) or bool(text.strip() and _documents(attachments))
    return documents.private() if private else nullcontext()


def _open_match(db, user) -> int | None:
    """The newest project of theirs that nobody was put on yet, from the last days."""
    return db.scalar(select(ProjectMatch.id).where(ProjectMatch.created_by == user.id, ProjectMatch.project_id.is_(None),
                                                   ProjectMatch.created_at >= now() - timedelta(days=OPEN_DAYS)).order_by(ProjectMatch.id.desc()))


def _is_correction(text: str) -> bool:
    """"needs:" followed by a list, not by a sentence such as "a review by Priya before Friday"."""
    typed = NEEDS.match(text)
    roles = typed['roles'] if typed else text
    return bool(re.search(r'[^\W\d][^:;\n]*:(?:\s|$)', roles)) or any(_level_of(item) for item in re.split(r'[,;\n]', roles))


def exact(db, user, text: str) -> str | None:
    """The command of a message that opens with the exact words, so a project's text after them never reaches the router.
    Any other wording is the router's to read."""
    if NEEDS.match(text):
        return 'needs' if _is_correction(text) and _open_match(db, user) else None
    return 'match project' if MATCH.match(text) else None


def for_router(text: str) -> str:
    """What the router reads. A long text, or one below or above a line that asks for people, is cut to that line and the
    first sentence, where a command such as "ping" would be."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if len(text) < LONG or not lines:
        return text
    asks = next((x for x in (lines[0], lines[-1]) if len(lines) > 1 and len(x) <= 160 and ASKS.search(x)), None)
    if not asks and len(text) <= VERY_LONG:
        return text
    sentences = [re.split(r'(?<=[.!?])\s', lines[0])[0][:300], re.split(r'(?<=[.!?])\s', lines[-1])[-1]]
    asks = asks or (sentences[1] if len(sentences[1]) <= 160 and ASKS.search(sentences[1]) else sentences[0])
    return '\n'.join(dict.fromkeys([sentences[0], asks])) + '\n[The rest of this message is left out.]'


def may_match_file(db, user, text: str, attachments) -> bool:
    """A document sent with words, by someone who may match people: the words decide what the file is for."""
    return bool(text) and bool(_documents(attachments)) and perms.everyone(user, 'matching', 'create', db)


def is_match(command: str | None) -> bool:
    return bool(command and MATCH.match(command))


def _teams_named(db, name: str) -> list[Team]:
    teams = list(db.scalars(select(Team).where(Team.archived.is_(False)).order_by(Team.name)))
    return [t for t in teams if t.name.lower() == name.lower()] or [t for t in teams if name.lower() in t.name.lower()]


async def handle(db, user, command: str, text: str, attachments=(), channel='google_chat', offline=False) -> dict | None:
    """The answer to a talent command, or None when the message is something else. `offline`: no model read the message, so
    `command` is the message itself, and a report such as "Rating of the vendors is 80% done" must not be taken for a command.
    {'note': what the history keeps (also the reply when there is no card), 'chat': the card or None, 'asked': what the
    history keeps instead of the message, or None to keep the message}."""
    asked = command.strip().rstrip('.!?').strip()
    matching = is_match(asked)
    needs = asked.lower() == 'needs' or bool(NEEDS.fullmatch(command)) and _is_correction(command) and bool(_open_match(db, user))
    if offline and not matching and not needs:
        from backend.app.services.proactive import PROGRESS_WORDS
        if PROGRESS_WORDS.search(text):
            return None
    add = ADD.fullmatch(text.strip().rstrip('.!?')) or ADD.fullmatch(asked)
    patterns = {'pool': POOL.fullmatch(asked), 'best': BEST.fullmatch(asked), 'rating': RATING.fullmatch(asked), 'mine': MINE.fullmatch(asked)}
    team = re.sub(r'\bteam\b', '', (patterns['pool'] and patterns['pool']['team']) or '', flags=re.I).strip()
    if offline and team and not _teams_named(db, team):  # "talent pool page needs a filter"
        patterns['pool'] = None
    if not (matching or needs or add or any(patterns.values()) or re.match(r'add (?:the )?skill\b', asked, re.I)):
        return None
    quiet = 'Asked me to find people for a new project.' if matching or needs else None
    try:
        if matching or needs or any(patterns.values()):
            if channel != 'google_chat':
                return _answer(_web_pointer(patterns['mine']), asked=quiet)
        if matching:
            return _answer('Showed what the new project needs.', await _start_match(db, user, text, attachments), quiet)
        if needs:
            return _answer('Showed the corrected project needs.', await _correct_needs(db, user, text), quiet)
        if patterns['pool']:
            return _answer('Showed the talent pool.', await _pool(db, user, team))
        if patterns['best']:
            return _answer('Showed who is strongest in that skill.', await _best(db, user, patterns['best']['skill']))
        if patterns['rating']:
            return _answer('Showed the rating.', await _rating(db, user, patterns['rating']['person']))
        if patterns['mine']:
            return _answer('Showed your skills.', await _my_skills(db, user))
        return _answer(_add_skill(db, user, add) if add else ADD_HOW)
    except Exception as exc:
        return _answer(_sorry(db, exc), asked=quiet)


def _answer(note_: str, chat: dict | str | None = None, asked: str | None = None) -> dict:
    """`chat` is a card, or a plain sentence that replaces the note."""
    return {'note': chat, 'chat': None, 'asked': asked} if isinstance(chat, str) else {'note': note_, 'chat': chat, 'asked': asked}


def _web_pointer(mine) -> str:
    return ('Your skills are on your profile page.' if mine else
            'Open **Talent pool** in the menu to see ratings and availability, or **Match people** to find people for a new project. '
            'In Google Chat I can show them right here.')


def _sorry(db, exc: Exception) -> str:
    """One sentence for a refused or failed step. Anything unexpected is raised again."""
    from backend.app.services.talent.model import ModelUnavailable
    if not isinstance(exc, (HTTPException, ModelUnavailable)):
        raise exc
    db.rollback()
    return str(exc.detail) if isinstance(exc, HTTPException) else (str(exc) or 'The scoring model is not answering. Please try again in a few minutes.')


# ---- Small pieces ---------------------------------------------------------------------------------------------

def _button(label, op, filled=False, **params) -> dict:
    return manager_chat._button(label, 'talent_' + op, filled, **params)


def _buttons(*buttons) -> dict:
    return {'buttonList': {'buttons': [b for b in buttons if b]}}


def _card(title, subtitle, sections) -> dict:
    return chat_style.card('talent', title, subtitle, sections)


def _placeholder(*versions) -> dict | None:
    """The line that says a placeholder made these scores. It goes by the model version saved with them, because they can
    outlive the switch to the real model."""
    made = any((v or '').startswith('placeholder') for v in versions)
    return chat_style.section(None, [note(f'<i>{PLACEHOLDER}</i>')]) if made else None


def _dropdown(name, label, options, selected='') -> dict:
    return {'selectionInput': {'name': name, 'label': label, 'type': 'DROPDOWN',
                               'items': [{'text': str(t)[:80], 'value': str(v), 'selected': str(v) == str(selected)} for v, t in options]}}


def _score(value) -> str:
    return 'not rated' if value is None else f'{value:.0f}'


def _people(n: int) -> str:
    return '1 person' if n == 1 else f'{n} people'


def _room(a: dict | None) -> str:
    """Availability and number of projects, as words."""
    a = a or {}
    hours = a.get('available_hours')
    state = 'availability not confirmed' if not a.get('confirmed') else str(a.get('state') or '').lower() + (f', {hours:g}h free this week' if hours else '')
    return ' · '.join(x for x in (state, plural(a.get('projects') or 0, 'project')) if x)


def _level(skill: dict) -> str:
    bits = [f'level {skill["level"]}' if skill.get('level') else 'level not stated']
    if skill.get('years') is not None:
        bits.append(plural(int(skill['years']), 'year') if float(skill['years']).is_integer() else f'{skill["years"]:g} years')
    return ', '.join(bits)


def _id(params: dict, key: str) -> int:
    try:
        return int(params.get(key, ''))
    except ValueError:
        raise HTTPException(422, OUTDATED)


def _approver(db, person) -> str:
    from backend.app.services.talent.staffing import approver_for
    manager = approver_for(db, person)
    return manager.name if manager else 'an administrator'


# ---- Ratings and skills -----------------------------------------------------------------------------------------

NO_RATINGS = 'Ratings are visible to managers, for the people in their reporting line. Say `my skills` to see your own skills.'


async def _rated(db, user) -> list[dict]:
    from backend.app.services.talent import ratings
    if not perms.reach(user, 'ratings', 'view', db):
        raise HTTPException(403, NO_RATINGS)
    rows = [r for r in await asyncio.to_thread(ratings.talent_rows, db, user) if ratings.can_see_rating(db, user, r['employee_id'])]
    if rows and not any(r['rating'] for r in rows):
        raise HTTPException(503, 'Ratings are not available right now. Please try again in a few minutes.')
    return [r for r in rows if r['rating']]


def _best_first(rows, score) -> list[dict]:
    return sorted(rows, key=lambda r: (score(r) is None, -(score(r) or 0), r['name']))


def _person_row(r, line: str) -> dict:
    return row(f'<b>{esc(r["name"])}</b><br>{line}', bottom=_room(r.get('availability')), top=r.get('title') or '',
               button=_button('Open', 'person', person_id=r['employee_id']))


def _people_card(title, subtitle, rows, line) -> dict:
    widgets = [_person_row(r, line(r)) for r in rows[:PEOPLE_LIMIT]]
    if len(rows) > PEOPLE_LIMIT:
        widgets.append(note(f'{len(rows) - PEOPLE_LIMIT} more. Name a team to narrow this down, for example <b>talent pool Data Science</b>.'))
    return _card(title, subtitle, [chat_style.section(None, widgets, keep=8), _placeholder(*(r['rating']['model_version'] for r in rows))])


async def _pool(db, user, team_name: str) -> dict | str:
    rows, title = await _rated(db, user), 'Talent pool'
    if team_name:
        found = _teams_named(db, team_name)
        if len(found) != 1:
            return ('Which team: ' + ', '.join(f'`{t.name}`' for t in found) + '? Say `talent pool` and its full name.') if found \
                else 'I don’t know that team. Its name has to match the one in TeamPulse.'
        inside, title = perms.team_tree(db, found[0].id), f'Talent pool: {found[0].name}'
        rows = [r for r in rows if r['team_id'] in inside]
    if not rows:
        return 'Nobody in that team is in your reporting line.' if team_name else 'Nobody is in your reporting line yet.'
    overall = lambda r: r['rating'].get('overall')
    return _people_card(title, f'{_people(len(rows))}, highest overall rating first', _best_first(rows, overall),
                        lambda r: f'Overall {_score(overall(r))}' + (' · limited data' if r['rating'].get('limited') else ''))


async def _best(db, user, skill_name: str) -> dict | str:
    from backend.app.services.talent import skills
    key, rows = skills.skill_key(skill_name), await _rated(db, user)
    def held(r, exact):
        return next((s for s in r['skills'] if s['key'] == key or not exact and key in s['key']), None)
    # "sql" finds "spatial sql" only when nobody has plain "sql".
    exact = any(held(r, True) for r in rows)
    found = [(r, s) for r in rows if key and (s := held(r, exact))]
    if not found:
        return f'Nobody in your reporting line has `{skill_name.strip()}` in their skills yet.'
    found.sort(key=lambda x: (x[1].get('score') is None, -(x[1].get('score') or 0), -(x[1].get('level') or 0), x[0]['name']))
    by_id = {r['employee_id']: s for r, s in found}
    def line(r):
        s = by_id[r['employee_id']]
        return f'{esc(s["name"])} {_score(s.get("score"))} · {_level(s)}' + ('' if s.get('manager_confirmed') else ' · not confirmed')
    everyone = perms.everyone(user, 'ratings', 'view', db)
    return _people_card(f'Best at {found[0][1]["name"]}', _people(len(found)) + ('' if everyone else ', only from your reporting line'),
                        [r for r, _ in found], line)


async def _rating(db, user, name: str) -> dict | str:
    if name.strip().lower() in ('me', 'myself', user.name.lower()):
        return await _my_skills(db, user)
    person, unclear = manager_chat._person_named(db, user, name)
    if not person:
        if unclear and user.id in manager_chat._asked:  # the answer ("singh") must complete the whole command, not just the name
            _, *rest = manager_chat._asked[user.id]
            manager_chat._asked[user.id] = (f'rating of {name}', *rest)
        return unclear or 'I don’t know that person. Use their full name.'
    return await _person_card(db, user, person)


async def _person_card(db, user, person, notice: str = '') -> dict:
    from backend.app.services.talent import ratings, skills
    if not ratings.can_see_rating(db, user, person.id):
        raise HTTPException(403, NO_RATINGS)
    [r] = await asyncio.to_thread(ratings.talent_rows, db, user, [person])
    rating = r.get('rating')
    about = ['Based on limited data' if rating and rating.get('limited') else '',
             'Could not be refreshed just now' if rating and rating.get('outdated') else '']
    top = [row(f'<b>Overall {_score(rating["overall"])}</b>' if rating else '<b>Not rated yet</b>', bottom=' · '.join(x for x in about if x)),
           row(esc(_room(r.get('availability')).capitalize()), icon='event_available')]
    sections = [chat_style.section(None, ([note(notice)] if notice else []) + top)]
    few = rating and rating['completed_tasks'] < ratings.MIN_DELIVERY_TASKS
    def factor(f):
        reasons = f'Shown after {ratings.MIN_DELIVERY_TASKS} completed tasks in 12 months' if few and f['group'] == 'delivery' else '; '.join(f['reasons'] or [])
        return row(f'<b>{esc(f["label"])}</b> ' + (_score(f['score']) if f['enough_data'] else 'not enough data' if f['group'] == 'delivery' else 'not scored'), bottom=reasons[:200])
    for group, header in (('capability', 'Capability'), ('delivery', 'Delivery')):
        sections.append(chat_style.section(header, [factor(f) for f in (rating or {}).get('factors', []) if f['group'] == group], keep=5))
    approve = skills.can_confirm(db, user, person.id)
    sections.append(chat_style.section('Skills', _skill_rows(r['skills'], person.id if approve else None), keep=6, empty='No skills recorded yet.'))
    return _card(r['name'], r.get('title') or '', sections + [_placeholder(rating and rating['model_version'])])


async def _confirm(db, user, params) -> dict:
    """Confirms the level and years the card showed. When they changed since, the card is shown again and nothing is confirmed."""
    from backend.app.services.talent import skills
    person_id, skill_id, level, years = _id(params, 'person_id'), _id(params, 'skill_id'), _id(params, 'level'), params.get('years') or '-'
    changed = ''
    try:
        skills.confirm_skill(db, user, person_id, skill_id, seen=(level, None if years == '-' else float(years)))
        db.commit()
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        db.rollback()
        changed = str(exc.detail)
    return await _person_card(db, user, db.get(Employee, person_id), changed)


def _skill_row(s, confirm_for: int | None = None) -> dict:
    unconfirmed = not s.get('manager_confirmed')
    bits = [_level(s), 'not confirmed by the manager' if unconfirmed else 'confirmed']
    if s.get('completed_tasks'):
        bits.append(f'used in {plural(s["completed_tasks"], "completed task")}')
    button = _button('Confirm', 'confirm', person_id=confirm_for, skill_id=s['skill_id'], level=s['level'],
                     years='-' if s['years'] is None else s['years']) if confirm_for and unconfirmed and s.get('level') else None
    return row(f'<b>{esc(s["name"])}</b>' + ('' if s.get('score') is None else f' {_score(s["score"])}'), bottom=' · '.join(bits), button=button)


def _skill_rows(held: list[dict], confirm_for: int | None = None) -> list[dict]:
    """Strongest first, as the service sorts them; a full list could make the card larger than Google accepts."""
    more = [note(f'{len(held) - MOST} more are on the profile page in TeamPulse.')] if len(held) > MOST else []
    return [_skill_row(s, confirm_for) for s in held[:MOST]] + more


async def _my_skills(db, user) -> dict:
    """Skills and their scores only. Factors and the overall rating are never shown here, whatever the role allows."""
    from backend.app.services.talent import ratings
    [r] = await asyncio.to_thread(ratings.talent_rows, db, user, [user])
    made_by = db.scalar(select(TalentRating.model_version).where(TalentRating.employee_id == user.id).order_by(TalentRating.id.desc()))
    scored = any(s.get('score') is not None for s in r['skills'])
    how = note('Add or change one by typing, for example <b>add skill Python 4 3 years</b>. Your manager confirms it.')
    return _card('Your skills', '', [chat_style.section(None, _skill_rows(r['skills']), keep=10, empty='No skills recorded yet.'),
                                     chat_style.section(None, [how]), _placeholder(made_by if scored else None)])


def _add_skill(db, user, m) -> str:
    from backend.app.services.talent import skills
    name, level, years = m['name'].strip(' ,'), int(m['level']), float(m['years']) if m['years'] else None
    skills.set_skill(db, user, user.id, name, level=level, years=years)
    db.commit()
    return f'Saved: `{name}`, {_level({"level": level, "years": years})}. {_approver(db, user)} can now confirm it.'


# ---- A new project: its needs --------------------------------------------------------------------------------------

def needs_text(needs: ProjectNeeds) -> str:
    """The needs as the lines a manager edits. parse_needs reads them back."""
    clean = lambda value: ' '.join(re.sub(r'[:;,]+', ' ', value).split())
    return '\n'.join(f'{clean(r.title)} x{r.people_needed}: ' + ', '.join(
        f'{clean(s.skill)} {s.min_level}' + (' optional' if s.importance == 'preferred' else '') for s in r.skills) for r in needs.roles)


_PEOPLE = r'\bx\s*(\d{1,4})\b|\b(\d{1,4})\s*x\b|\b(\d{1,4})\s*(?:people|persons?)\b'
_SPLITS = re.compile(_PEOPLE, re.I)                                       # "Data engineer x2 python 4", the colon forgotten
_COUNT = re.compile(_PEOPLE + r'|\((\d{1,4})\)|^\s*(\d{1,4})\s+(?=\D)', re.I)
_LAST_COUNT = re.compile(r'\bx\s*(\d{1,4})\s*$', re.I)                   # as needs_text writes it, so it wins over "2 people" in a title
_OPTIONAL = re.compile(r'\(?\b(?:optional|preferred|nice to have|good to have)\b\)?|\?\s*$', re.I)
_REQUIRED = re.compile(r'\s*\(?\b(?:required|must have)\b\)?\s*$', re.I)
# The number an item ends with. It needs a space, bracket or colon before it: "html5" and "aws s3" are names.
_NUMBER = re.compile(r'(?:^|[\s(:])\s*(?:(?:level|lvl|l)\s*)?(\d[\d.,/+–-]*)\s*(?:years?|yrs?)?\s*\)?$', re.I)
_LEVEL = re.compile(r'(?:^|[\s(:])\s*(?:(?:level|lvl|l)\s*)?([1-5])(?:/5)?\+?\s*\)?$', re.I)


def _plain_item(item: str) -> str:
    item = _REQUIRED.sub('', _OPTIONAL.sub('', item))
    return re.sub(r'\s*/\s*(?=\d)', '/', ' '.join(item.split()))


def _level_of(item: str):
    """The level at the end of "python 4", with a name before it, or None."""
    level = _LEVEL.search(_plain_item(item))
    return level if level and level.start() > 0 else None


def _unreadable(what: str = '') -> HTTPException:
    return HTTPException(422, (f'I couldn’t read “{what.strip()[:60]}”. ' if what.strip() else 'I couldn’t read that list. ')
                         + f'Write one role per line, and a level from 1 to 5 after each skill, for example: {NEEDS_EXAMPLE}')


def _skill_need(item: str) -> dict | None:
    """"SQL 3 optional" as a contract SkillNeed. A number that is not a level is refused, never guessed at."""
    plain, level = _plain_item(item), _level_of(item)
    if not plain:
        return None
    if not level and (_NUMBER.search(plain) or re.search(r'\b(?:level|lvl)\s+(?:one|two|three|four|five)$', plain, re.I)):
        raise _unreadable(item)
    name = (plain[:level.start()] if level else plain).lower().rstrip(' .-').strip()
    return {'skill': name, 'min_level': int(level[1]) if level else 3, 'importance': 'preferred' if _OPTIONAL.search(item) else 'required'} if re.search(r'\w', name) else None


def _role_line(line: str) -> tuple[str, str]:
    """(title with its count, the skills) of one line. Without a colon it is split at the count, or refused when unclear."""
    title, colon, skills = line.partition(':')
    if colon and not re.fullmatch(r'[\s(]*\d[\d./+-]*\)?\s*', skills.split(',')[0]):  # "python: 4, sql: 3" has no title
        return title, skills
    count = _SPLITS.search(line)
    if count:
        return line[:count.end()], line[count.end():].strip(' -,.')
    lists = ',' in line or bool(_NUMBER.search(_plain_item(line))) or bool(_OPTIONAL.search(line))
    if lists and _COUNT.search(line) and not _LEVEL.search(line.split(',')[0]):  # "2 data engineers sql, python": where does the title end?
        raise _unreadable(line)
    if lists and re.search(r'^\s*\d+\s+\D|\(\d+\)\s*\w', line):
        raise _unreadable(line)
    return ('Team member', line) if lists else (line, '')


def parse_needs(text: str, summary: str = '') -> ProjectNeeds:
    """"Data engineer x2: python 4, sql 3 optional", one role per line (or separated by ";").
    Without a number a role needs one person and a skill needs level 3."""
    typed = NEEDS.match(text or '')
    roles = []
    for line in re.split(r'[\n;]+', typed['roles'] if typed else text or ''):
        line = re.sub(r'^\d{1,2}[.)]\s+', '', line.strip().lstrip('-*•').strip())
        if not line:
            continue
        title, tail = _role_line(line)
        count = _LAST_COUNT.search(title) or _COUNT.search(title)
        people = int(next(g for g in count.groups() if g)) if count else 1
        title = ' '.join((title[:count.start()] + ' ' + title[count.end():] if count else title).split()).strip(' ,-')
        skills = {}
        for item in tail.split(','):
            if need := _skill_need(item):
                skills.setdefault(need['skill'], need)
        roles.append({'role_id': f'r{len(roles) + 1}', 'title': title or 'Team member', 'people_needed': people, 'skills': list(skills.values())})
    try:
        if not roles:
            raise ValueError
        return ProjectNeeds(summary=summary, roles=roles)
    except (ValidationError, ValueError):
        raise _unreadable()


def _needs(view) -> ProjectNeeds:
    return ProjectNeeds.model_validate(view['needs'])


def needs_card(view, extra: str = '') -> dict:
    needs = _needs(view)
    roles = []
    for r in needs.roles:
        required = [f'{esc(s.skill)} {s.min_level}' for s in r.skills if s.importance == 'required']
        optional = [f'{esc(s.skill)} {s.min_level}' for s in r.skills if s.importance != 'required']
        lines = [f'<b>{esc(r.title)}</b>, {_people(r.people_needed)}', 'Needs ' + ', '.join(required) if required else '',
                 'Good to have ' + ', '.join(optional) if optional else '']
        roles.append(row('<br>'.join(x for x in lines if x)))
    edit = [{'textInput': {'name': 'needs', 'label': 'Correct the list here', 'type': 'MULTIPLE_LINE', 'value': needs_text(needs),
                           'hintText': f'One role per line: {NEEDS_EXAMPLE}'}},
            note(f'Skill levels go from 1 to 5. You can also type it to me: <b>needs: {NEEDS_EXAMPLE}</b>'),
            _buttons(_button('Find people', 'find', filled=True, match_id=view['id']), _button('Check my changes', 'check', match_id=view['id']))]
    summary = [note(esc(x[:600])) for x in (needs.summary, view.get('note'), extra) if x]
    return _card(view['title'] or 'New project', f'What I read in {view["source_name"]}' if view.get('source_name') else 'What this project needs',
                 [chat_style.section(None, summary), chat_style.section('People and skills', roles, empty='I found no roles. Please add them below.'),
                  chat_style.section('Is this right?', edit)])


async def _download(item: dict) -> bytes:
    """An uploaded Chat file, in memory only."""
    try:
        url, headers = await asyncio.to_thread(google_chat.media_request, item['attachmentDataRef']['resourceName'])
        data = bytearray()
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client, client.stream('GET', url, headers=headers) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > documents.MAX_BYTES:
                    raise HTTPException(413, 'That file is larger than 10 MB.')
        return bytes(data)
    except HTTPException:
        raise
    except Exception as exc:  # the token, the network or Google; never the file's name or content
        log.warning('A project document could not be downloaded (%s).', type(exc).__name__)
        raise HTTPException(502, 'Google Chat did not give me that file. Please send it again.')


async def _start_match(db, user, text: str, attachments) -> dict:
    from backend.app.services.talent import matching
    if not perms.everyone(user, 'matching', 'create', db):
        raise HTTPException(403, 'Finding people for a new project is for managers.')
    files, opening = _documents(attachments), MATCH.match(text)
    if files:
        item = next((f for f in files if (f.get('attachmentDataRef') or {}).get('resourceName')), None)
        if not item:
            raise HTTPException(422, 'I can’t open files from Google Drive. Please upload the PDF or Word file from your computer, or paste its text.')
        name, kind = str(item.get('contentName') or 'document'), str(item.get('contentType') or '')
        if not documents.kind_of(name, kind):
            raise HTTPException(415, documents.UNSUPPORTED)
        remark = text[opening.end():].strip() if opening else ''  # "match project: only two people this time"
        match = await matching.create_match(db, user, text=remark, filename=name[:255], content_type=kind, data=await _download(item))
    else:
        document = text[opening.end():].strip() if opening else text.strip()
        if len(document) < (40 if opening else LONG):  # without the exact words a short message is only the question
            raise HTTPException(422, 'Send me the project’s PDF or Word file with the words `match project`, or type `match project:` and paste its text.')
        match = await matching.create_match(db, user, text=document)
    db.commit()
    cut = '' if files or len(text) < MESSAGE_LIMIT else f'I read only the first {MESSAGE_LIMIT:,} characters of your message. Send a file for longer text.'
    return needs_card(await asyncio.to_thread(matching.match_view, db, user, match.id), cut)


async def _correct_needs(db, user, text: str) -> dict:
    """A typed correction. It applies to the newest project the person has not staffed yet."""
    match_id = _open_match(db, user)
    if not match_id:
        raise HTTPException(404, 'There is no new project to correct. Send me its document with the words `match project` first.')
    if not _is_correction(text):
        raise _unreadable(text)
    return needs_card(await _save_needs(db, user, match_id, text))


async def _save_needs(db, user, match_id: int, text: str | None) -> dict:
    """Store the edited list when it differs from the saved one. Returns the match view."""
    from backend.app.services.talent import matching
    view = await asyncio.to_thread(matching.match_view, db, user, match_id)
    current = _needs(view)
    if text is not None and text.strip() != needs_text(current):
        matching.update_needs(db, user, match_id, view['title'], parse_needs(text, current.summary))
        db.commit()
        view = await asyncio.to_thread(matching.match_view, db, user, match_id)
    return view


# ---- A new project: who fits ------------------------------------------------------------------------------------------

def _filters(form: dict) -> dict:
    number = lambda name: int(form[name]) if (form.get(name) or '').isdecimal() else None
    return {'team_ids': [number('team')] if number('team') else None, 'available_only': form.get('available') == 'yes',
            'factor': form.get('factor') or None, 'min_score': number('min_score')}


NEEDS_CHANGED = 'The needs of this project changed. Tap Find people again.'


def _mark(needs: ProjectNeeds, role_id: str) -> str:
    """Identifies a role as a card showed it. Role ids are given out again whenever the needs are saved, so an id alone
    could turn an old "Data engineer" card into one for testers."""
    role = next((r for r in needs.roles if r.role_id == role_id), None)
    return hashlib.sha256(role.model_dump_json().encode()).hexdigest()[:12] if role else ''


def _gets_dms(db, user) -> bool:
    return google_chat.outbound_enabled() and bool(db.get(ChatLink, user.id))


def _other_roles(view, role_id: str) -> dict | None:
    """Used when the bot cannot post a message per role: the other roles, each with a button."""
    needs = _needs(view)
    return chat_style.section('Other roles', [
        row(f'<b>{esc(r.title)}</b>', bottom=f'{_people(r.people_needed)} needed',
            button=_button('Open', 'role', match_id=view['id'], role_id=r.role_id, mark=_mark(needs, r.role_id)))
        for r in needs.roles if r.role_id != role_id and r.skills])


def role_card(db, user, view, role, filters: dict | None = None, limit: int = PAGE, ticked=frozenset()) -> dict:
    f = filters or _filters({})
    teams = [(t.id, t.name) for t in db.scalars(select(Team).where(Team.archived.is_(False)).order_by(Team.name))]
    chosen = [name for tid, name in teams if tid in (f['team_ids'] or [])] + (['available only'] if f['available_only'] else [])
    labels = {x['key']: x['label'] for x in view['factors']}
    if f['factor'] or f['min_score']:
        chosen.append(labels.get(f['factor'], 'Fit') + (f' at least {f["min_score"]}' if f['min_score'] else ' first'))
    controls = [_dropdown('team', 'Team', [('', 'All teams')] + teams, (f['team_ids'] or [''])[0]),
                {'selectionInput': {'name': 'available', 'label': 'Availability', 'type': 'CHECK_BOX',
                                    'items': [{'text': 'Available people only', 'value': 'yes', 'selected': f['available_only']}]}}]
    if view['factors']:
        controls += [_dropdown('factor', 'Strongest in', [('', 'Fit for the role')] + list(labels.items()), f['factor'] or ''),
                     note('Choosing one skill or factor covers only people whose rating you may see. Everyone else is left out.')]
    controls.append(_dropdown('min_score', 'Lowest score', [('', 'Any')] + [(n, n) for n in MIN_SCORES], f['min_score'] or ''))
    people = role['candidates']
    hidden = sorted(set(ticked) - {c['employee_id'] for c in people[:limit]})  # ticked before a filter left them out: carried by the buttons
    ids = {'match_id': view['id'], 'role_id': role['role_id'], 'mark': _mark(_needs(view), role['role_id'])}
    ids |= {'kept': ','.join(map(str, hidden))} if hidden else {}
    controls.append(_buttons(_button('Apply filters', 'filter', **ids)))
    widgets = [_candidate(db, user, c, labels.get(f['factor'], ''), c['employee_id'] in ticked) for c in people[:limit]]
    if len(people) > MOST <= limit:
        widgets.append(note(f'{len(people) - MOST} more. Use the filters to narrow this down.'))
    if hidden:
        widgets.append(note(f'{_people(len(hidden))} you ticked {"is" if len(hidden) == 1 else "are"} not in this list and will still be added.'))
    buttons = [_button('Add selected people', 'pick', filled=True, **ids)] if people or hidden else []
    if len(people) > limit < MOST:
        buttons.append(_button(f'Show {min(PAGE, len(people) - limit)} more', 'filter', limit=limit + PAGE, **ids))
    sections = [chat_style.section('Filters', controls),
                chat_style.section(f'{esc(labels[f["factor"]]) if f["factor"] else "Best fit"} first ({len(people)})', widgets, empty='Nobody matches these filters.'),
                chat_style.section(None, [_buttons(*buttons)] if buttons else []),
                None if _gets_dms(db, user) else _other_roles(view, role['role_id']), _placeholder(view['model_version'])]
    sections[0] |= {'collapsible': True, 'uncollapsibleWidgetsCount': 0}
    subtitle = f'{view["title"] or "New project"} · {_people(role["people_needed"])} needed' + (f' · {", ".join(chosen)}' if chosen else '')
    return _card(role['title'], subtitle, sections)


def _candidate(db, user, c, factor: str = '', ticked: bool = False) -> dict:
    """One person with a checkbox. Someone outside the viewer's line comes from the service without skills and reasons."""
    bottom = [f'Needs approval by {_approver(db, db.get(Employee, c["employee_id"]))}'] if c.get('needs_approval') else []
    gaps = [f'{s["skill"]} {s["match"]}' for s in c.get('skills') or [] if s.get('match') in ('below', 'missing')]
    bottom += [', '.join(gaps[:4]) if gaps else (c.get('reasons') or [''])[0]] if c.get('skills') or c.get('reasons') else []
    own = c['employee_id'] == user.id and c.get('fit_score') is None
    scores = ('Your own score is not shown to you' if own else f'Fit {_score(c.get("fit_score"))}') + (f' · {esc(factor)} {_score(c["factor_score"])}' if factor else '')
    widget = row(f'<b>{esc(c["name"])}</b><br>{scores} · {esc(_room(c.get("availability")))}',
                 bottom=' · '.join(x for x in bottom if x)[:200], top=c.get('title') or '')
    widget['decoratedText']['switchControl'] = {'name': f'pick_{c["employee_id"]}', 'value': str(c['employee_id']), 'selected': ticked, 'controlType': 'CHECKBOX'}
    return widget


async def _find(db, user, params, form) -> dict:
    from backend.app.services.talent import matching
    match_id = _id(params, 'match_id')
    view = await _save_needs(db, user, match_id, form.get('needs'))
    if not any(r.skills for r in _needs(view).roles):
        raise HTTPException(422, f'Add at least one role with one skill first, for example: {NEEDS_EXAMPLE}')
    await asyncio.to_thread(matching.run_match, db, user, match_id)
    db.commit()
    view = await asyncio.to_thread(matching.match_view, db, user, match_id)
    first, *others = [role_card(db, user, view, role) for role in view['roles'] if role['candidates']] or [needs_card(view)]
    if _gets_dms(db, user):  # one message per role, so filtering one leaves the others as they are; else see _other_roles
        for card in others:
            google_chat.queue_card(db, user.id, card)
        db.commit()
    return first


async def _role_view(db, user, params, filters=None) -> tuple[dict, dict]:
    """The role a card is about, as this person may see it now. Refused when its needs are not the ones the card showed."""
    from backend.app.services.talent import matching
    role_id, match = params.get('role_id') or '', matching.get_match(db, user, _id(params, 'match_id'))
    needs = ProjectNeeds(roles=json.loads(match.roles_json or '[]'))
    if match.status == 'Draft' or not params.get('mark') or params['mark'] != _mark(needs, role_id):
        raise HTTPException(409, NEEDS_CHANGED)
    view = await asyncio.to_thread(lambda: matching.match_view(db, user, match.id, role_id=role_id, **(filters or {})))
    return view, view['roles'][0]


def _ticked(form: dict, params: dict) -> set[int]:
    """The ticked people: those on the card, and those a filter had hidden from it."""
    values = [v for k, v in form.items() if k.startswith('pick_')] + (params.get('kept') or '').split(',')
    return {int(v) for v in values if v.isdecimal()}


def _names(names: list[str]) -> str:
    return esc(chat_style.join_and(names))


async def _choose_project(db, user, params, form) -> dict:
    """The people are ticked; now the project they join."""
    from backend.app.services.projects import can_manage_members
    from backend.app.services.work import visible_projects
    picked = _ticked(form, params)
    view, role = await _role_view(db, user, params)
    chosen = [c for c in role['candidates'] if c['employee_id'] in picked]
    if not chosen:
        raise HTTPException(422, 'Tick at least one person first.')
    ask = [f'{c["name"]} ({_approver(db, db.get(Employee, c["employee_id"]))} decides)' for c in chosen if c.get('needs_approval')]
    projects = [(p.id, p.name) for p in visible_projects(db, user) if can_manage_members(db, user, p)][:80]
    team = db.get(Team, user.team_id)
    widgets = [note(f'<b>{esc(role["title"])}</b>: {_names([c["name"] for c in chosen])}')]
    if ask:
        widgets.append(note(f'Needs approval first: {_names(ask)}'))
    form_section = [_dropdown('project', 'Add them to', [('new', 'A new project')] + projects, view.get('project_id') or 'new'),
                    {'textInput': {'name': 'project_name', 'label': 'Name of the new project', 'type': 'SINGLE_LINE', 'value': (view['title'] or '')[:120],
                                   'hintText': f'Only for a new project. It is created in {team.name if team else "your team"}.'}},
                    _buttons(_button('Add to project', 'add', filled=True, match_id=view['id'], role_id=role['role_id'], mark=params['mark'],
                                     picks=','.join(str(c['employee_id']) for c in chosen)), _button('Cancel', 'cancel'))]
    return _card('Which project?', view['title'] or '', [chat_style.section(None, widgets), chat_style.section(None, form_section)])


async def _add_people(db, user, params, form) -> dict:
    from backend.app.services.talent import matching
    match_id, role_id = _id(params, 'match_id'), params.get('role_id') or ''
    picked = [int(x) for x in (params.get('picks') or '').split(',') if x.isdecimal()]
    if not picked:
        raise HTTPException(422, OUTDATED)
    view, _ = await _role_view(db, user, params)
    target = form.get('project') or 'new'
    if target.isdecimal():
        where = {'project_id': int(target)}
    else:
        name = (form.get('project_name') or '').strip()
        if len(name) < 2:
            raise HTTPException(422, 'Give the new project a name first.')
        where = {'project': {'name': name[:120], 'description': _needs(view).summary[:2000], 'team_id': user.team_id}}
    result = await asyncio.to_thread(lambda: matching.select_people(db, user, match_id, [{'role_id': role_id, 'employee_id': p} for p in picked], **where))
    db.commit()
    people, project = {p: db.get(Employee, p) for p in picked}, db.get(Project, result['project_id'])
    waiting = [f'{people[p].name} ({_approver(db, people[p])} decides)' for p in picked if p in result['requested']]
    groups = (('On the project now', [people[p].name for p in picked if p in result['added']]), ('Waiting for approval', waiting))
    return _card(project.name, 'People for this project', [chat_style.section(header, [note(_names(names))]) for header, names in groups if names]
                 + [chat_style.section(None, [note('I’ll tell you here when a manager decides.')] if waiting else [])])


# ---- Approvals ------------------------------------------------------------------------------------------------------------

def approval_card(db, request) -> dict:
    """Who wants whom for what. With buttons while it is open, with the outcome after that."""
    from backend.app.services.talent.availability import availability
    person, requester = db.get(Employee, request.employee_id), db.get(Employee, request.requester_id)
    project, work = db.get(Project, request.project_id), db.get(WorkItem, request.work_item_id) if request.work_item_id else None
    facts = [note(f'<b>{esc(requester.name)}</b> asks for <b>{esc(person.name)}</b> on <b>{esc(project.name)}</b>.')]
    facts += [row(esc(value), top=label) for label, value in (('Role', request.role_title), ('Task', work.title if work else ''), ('Note', request.note)) if value]
    if request.status == 'Pending':
        facts.append(row(esc(_room(availability(db, person)).capitalize()), top=f'{person.name} now'))
        end = [{'textInput': {'name': 'note', 'label': 'Reason (optional)', 'type': 'SINGLE_LINE'}},
               _buttons(_button('Approve', 'decide', filled=True, request_id=request.id, approve='yes'),
                        _button('Decline', 'decide', request_id=request.id, approve='no'))]
    else:
        by = db.get(Employee, request.decided_by) if request.decided_by else None
        outcome = {'Approved': f'{person.name} is on the project.', 'Declined': f'{person.name} was not added.',
                   'Cancelled': 'Nothing changed.'}.get(request.status, '')
        end = [note(f'<b>{esc(request.status)}</b>' + (f' by {esc(by.name)}' if by else '') + f'. {esc(outcome)}')]
        if request.decision_note:
            end.append(row(esc(request.decision_note), top='Reason'))
    return _card('Request for a project', person.name, [chat_style.section(None, facts), chat_style.section(None, end)])


def queue_approval(db, request) -> None:
    """DM whoever decides: the approver, or every administrator when there is none. The requester hears the outcome through
    the staffing-result notice."""
    from backend.app.services.talent.staffing import deciders
    card = approval_card(db, request)
    for person in deciders(db, request):
        google_chat.queue_card(db, person.id, card)


def _decide(db, user, params, form) -> tuple[dict, bool]:
    from backend.app.services.talent import staffing
    request = db.get(StaffingRequest, _id(params, 'request_id'))
    if not request:
        raise HTTPException(404, OUTDATED)
    if request.status == 'Pending':
        staffing.sync_approvers(db, request.employee_id)  # after a change of manager this asks the new one
        db.commit()
    if staffing.can_decide(db, user, request):
        try:
            request = staffing.decide(db, user, request.id, params.get('approve') == 'yes', note=(form.get('note') or '').strip()[:300])
            db.commit()
        except HTTPException:
            db.rollback()
            request = db.get(StaffingRequest, request.id)
            if request.status == 'Pending':
                raise
            # else someone decided a moment earlier: show that
    involved = user.id in (request.approver_id, request.requester_id, request.decided_by) or staffing.administrator(db, user)
    if request.status == 'Pending' or not involved:
        return _card('Request for a project', '', [chat_style.section(None, [note('This request moved to someone else, so there is nothing for you to decide.')])]), True
    return approval_card(db, request), True


# ---- A suggested skill -------------------------------------------------------------------------------------------------------

def suggestion_card(db, suggestion) -> dict:
    from backend.app.models import Skill
    name = db.get(Skill, suggestion.skill_id).name
    if suggestion.status != 'Open':
        done = {'Accepted': f'<b>{esc(name)}</b> is in your skills. Your manager can now confirm it.', 'Dismissed': f'<b>{esc(name)}</b> was not added.'}
        return _card('Skill suggestion', '', [chat_style.section(None, [note(done.get(suggestion.status, ''))])])
    ids = {'suggestion_id': suggestion.id}
    return _card('Skill suggestion', 'Only you see this', [chat_style.section(None, [
        note(f'It looks like you work with <b>{esc(name)}</b>. Add it to your skills? It counts only if you do.'),
        _dropdown('level', 'Your level', [('', 'Choose later')] + [(text[0], text) for text in LEVELS]),
        _buttons(_button('Add', 'suggestion', filled=True, accept='yes', **ids), _button('Dismiss', 'suggestion', accept='no', **ids))])])


def queue_suggestion(db, suggestion) -> None:
    """Ask the person in their own DM, never in the space the skill was noticed in."""
    google_chat.queue_card(db, suggestion.employee_id, suggestion_card(db, suggestion))


def _suggestion(db, user, params, form) -> tuple[dict, bool]:
    from backend.app.services.talent import skills
    suggestion = db.get(SkillSuggestion, _id(params, 'suggestion_id'))
    if not suggestion or suggestion.employee_id != user.id:
        raise HTTPException(404, OUTDATED)
    if suggestion.status == 'Open':
        level = int(form['level']) if (form.get('level') or '') in tuple('12345') else None
        suggestion = skills.decide_suggestion(db, user, suggestion.id, params.get('accept') == 'yes', level=level)
        db.commit()
    return suggestion_card(db, suggestion), True


# ---- Buttons ----------------------------------------------------------------------------------------------------------------------

def owns(params: dict) -> bool:
    return (params.get('op') or '').startswith('talent_')


def form_values(event: dict) -> dict:
    """{input name: its value} from a click, for both event formats. Unticked and empty inputs are missing."""
    inputs = (event.get('commonEventObject') or event.get('common') or {}).get('formInputs') or {}
    values = {}
    for name, data in inputs.items():
        found = ((data or {}).get('stringInputs') or {}).get('value') or []
        if found:
            values[str(name)] = str(found[0])
    return values


async def click(db, user, params: dict, form: dict) -> tuple[dict, bool]:
    """A button press: (message, replace_the_clicked_message)."""
    op = params['op'].removeprefix('talent_')
    try:
        if op == 'person':
            person = db.get(Employee, _id(params, 'person_id'))
            if not person:
                raise HTTPException(404, OUTDATED)
            return await _person_card(db, user, person), False
        if op == 'confirm':
            return await _confirm(db, user, params), True
        if op == 'check':
            return needs_card(await _save_needs(db, user, _id(params, 'match_id'), form.get('needs'))), True
        if op == 'find':
            return await _find(db, user, params, form), False
        if op == 'filter':
            filters = _filters(form)
            view, role = await _role_view(db, user, params, filters)
            limit = int(params['limit']) if (params.get('limit') or '').isdecimal() else PAGE
            return role_card(db, user, view, role, filters, min(limit, MOST), _ticked(form, params)), True
        if op == 'role':
            return role_card(db, user, *await _role_view(db, user, params)), False
        if op == 'pick':
            return await _choose_project(db, user, params, form), False
        if op == 'add':
            return await _add_people(db, user, params, form), True
        if op == 'cancel':
            return _card('Which project?', '', [chat_style.section(None, [note('Cancelled. Nobody was added.')])]), True
        if op == 'decide':
            return _decide(db, user, params, form)
        if op == 'suggestion':
            return _suggestion(db, user, params, form)
    except Exception as exc:
        return {'text': _sorry(db, exc)}, False
    return {'text': OUTDATED}, False
