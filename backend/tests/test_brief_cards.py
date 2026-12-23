"""The morning brief's three card templates (services/briefing.py) and the shared card look (services/chat_style.py)."""
import json
import re
from datetime import timedelta
import pytest
from sqlalchemy import select
from test_workflows import ctx
from backend.app.models import Commitment, Dependency, Employee, WorkItem
from backend.app.services import briefing, chat_layouts, chat_style, manager_chat, status_report
from backend.app.services.work import today

EMOJI = re.compile('[\U0001F000-\U0001FAFF\u2300-\u23FF\u25A0-\u25FF\u2600-\u27BF\u2B00-\u2BFF]')
COLOR = re.compile(r'<font color="([^"]+)">(.*?)</font>')


def make_late(db, count=6):
    """Push some open tasks past their date and add a dependency the admin owes, so every part of the brief has rows."""
    works = [w for w in db.scalars(select(WorkItem).where(WorkItem.status != 'Completed').order_by(WorkItem.id)) if w.owner_id][:count]
    for n, w in enumerate(works):
        c = db.scalar(select(Commitment).where(Commitment.work_item_id == w.id).order_by(Commitment.id.desc()))
        c.due_date = today() - timedelta(days=n + 2)
    works[0].status = 'Blocked'
    other = next(w for w in works if w.owner_id != 1)
    db.add(Dependency(work_item_id=other.id, requester_id=other.owner_id, owner_id=1, deliverable='Pilot <scope> & plan',
                      due_date=today() - timedelta(days=26), status='Requested'))
    db.commit()


def widgets(message):
    return [w for s in message['cardsV2'][0]['card']['sections'] for w in s['widgets']]


def check_style(message):
    text = re.sub(r'"parameters": \[.*?\]', '', json.dumps(message, ensure_ascii=False))  # button parameters are never shown
    assert not EMOJI.search(text), EMOJI.search(text).group(0)
    assert 'overdue' not in text.lower()
    for color, inner in COLOR.findall(text):  # red only, and only on late counts
        assert color == chat_style.RED and re.search(r'\d+ (late|tasks?)', inner), (color, inner)
    assert len(widgets(message)) <= chat_style.WIDGET_LIMIT
    for w in widgets(message):  # one button per row
        assert 'buttons' not in w.get('decoratedText', {})


@pytest.mark.parametrize('layout', briefing.LAYOUTS)
def test_each_template_follows_the_shared_style(ctx, layout):
    _, sessions = ctx
    with sessions() as db:
        make_late(db)
        brief = briefing.compose(db, db.get(Employee, 1), layout)
    card = brief['chat']['cardsV2'][0]
    assert card['cardId'] == f'morning-brief-{layout}' and card['card']['header']['title'].startswith('Good morning, ')
    check_style(brief['chat'])
    assert '&lt;scope&gt; &amp; plan' in json.dumps(brief['chat']) or layout == 'people'  # names and titles are escaped


def test_totals_equal_the_project_rows_and_the_people_rows(ctx):
    _, sessions = ctx
    with sessions() as db:
        make_late(db)
        unowned = db.scalar(select(WorkItem).where(WorkItem.status != 'Completed').order_by(WorkItem.id.desc()))
        unowned.owner_id = None  # a late task nobody owns still counts, as its own row
        db.scalar(select(Commitment).where(Commitment.work_item_id == unowned.id).order_by(Commitment.id.desc())).due_date = today() - timedelta(days=1)
        db.commit()
        data = briefing.brief_data(db, db.get(Employee, 1))
        t = data['totals']
        assert t['late'] >= 7 and t['blocked'] >= 1
        assert t['late'] == sum(p['counts']['late'] for p in data['projects']) == sum(p['late'] for p in data['people'])
        assert t['open'] == sum(p['counts']['open'] for p in data['projects'])
        assert [p['counts']['late'] for p in data['projects']] == sorted((p['counts']['late'] for p in data['projects']), reverse=True)
        grid = widgets(briefing.projects(data))[0]['grid']['items']
        assert grid[0] == {'id': 'late', 'title': f'{t["late"]} late', 'subtitle': f'of {t["open"]} open'}
        people = briefing.people(data)
        assert people['cardsV2'][0]['card']['header']['subtitle'].endswith(f'{t["late"]} of {t["open"]} open tasks are late')
        rows = [w['decoratedText']['text'] for w in widgets(people) if 'late</font> in' in w['decoratedText']['text'] or 'late</b></font> in' in w['decoratedText']['text']]
        assert sum(int(re.search(r'(\d+) late', r).group(1)) for r in rows) == t['late']


def test_you_first_counts_what_needs_the_reader_and_fills_only_the_first_button(ctx):
    _, sessions = ctx
    with sessions() as db:
        make_late(db)
        data = briefing.brief_data(db, db.get(Employee, 1))
        card = briefing.you_first(data)['cardsV2'][0]['card']
        needs = card['sections'][0]['widgets']
        assert card['sections'][0]['header'] == 'Needs you' and needs[0]['decoratedText']['topLabel'].endswith('is waiting on you')
        assert needs[0]['decoratedText']['bottomLabel'].endswith('26 days late')
        assert card['header']['subtitle'].endswith(f'{len(needs)} things need you' if len(needs) > 1 else '1 thing needs you')
        filled = [w for s in card['sections'] for w in s['widgets'] if w.get('decoratedText', {}).get('button', {}).get('type') == 'FILLED']
        assert len(filled) <= 1
        last = card['sections'][-1]
        assert last['collapsible'] and last['uncollapsibleWidgetsCount'] == 0 and last['header'].startswith('All ')


def test_a_reader_with_nothing_late_gets_one_line_instead_of_an_empty_section(ctx):
    _, sessions = ctx
    with sessions() as db:
        for c in db.scalars(select(Commitment)):
            c.due_date = today() + timedelta(days=5)
        for w in db.scalars(select(WorkItem).where(WorkItem.status.in_(('Blocked', 'Partially Blocked')))):
            w.status = 'In Progress'
        for d in db.scalars(select(Dependency)):
            db.delete(d)
        db.commit()
        user = db.get(Employee, 1)
        for layout in briefing.LAYOUTS:
            message = briefing.compose(db, user, layout)['chat']
            check_style(message)
            text = json.dumps(message)
            assert ' 0 ' not in text and '"0 ' not in text, layout  # zero parts are left out
            assert all(s['widgets'] for s in message['cardsV2'][0]['card']['sections'])
        assert 'Nothing needs you today' in json.dumps(briefing.compose(db, user, 'you')['chat'])
        assert 'Nothing is late, blocked or waiting' in json.dumps(briefing.compose(db, user, 'projects')['chat'])
        assert 'Nothing late and nobody is waiting on you' in json.dumps(briefing.compose(db, user, 'people')['chat'])


def test_brief_layout_command_switches_and_is_remembered(ctx):
    _, sessions = ctx
    with sessions() as db:
        user = db.get(Employee, 1)
        assert manager_chat.handle(db, user, 'brief')['chat']['cardsV2'][0]['cardId'] == 'morning-brief-you'
        assert manager_chat.handle(db, user, 'brief people')['chat']['cardsV2'][0]['cardId'] == 'morning-brief-people'
        assert manager_chat.handle(db, user, 'brief')['chat']['cardsV2'][0]['cardId'] == 'morning-brief-people'
        assert manager_chat.handle(db, user, 'brief projects')['chat']['cardsV2'][0]['cardId'] == 'morning-brief-projects'


def test_the_other_cards_share_the_look(ctx):
    _, sessions = ctx
    with sessions() as db:
        make_late(db)
        user = db.get(Employee, 1)
        project_id = db.scalar(select(WorkItem.project_id).where(WorkItem.status != 'Completed'))
        answers = [manager_chat.handle(db, user, command) for command in ('all projects', 'projects behind', 'most overdue', 'due this week')]
        answers.append(manager_chat.ping_preview(db, user, 'project', str(project_id)))
        answers.append(manager_chat.ping_preview(db, user, 'overdue', '-'))
        for kind in ('project_overdue', 'project_people'):
            answers.append({'chat': manager_chat.click(db, user, {'op': kind, 'project_id': str(project_id)})[0]})
        cards = [a['chat'] for a in answers if a and a.get('chat') and 'cardsV2' in a['chat']]
        assert len(cards) >= 5
        for text in ('status', 'team status', 'overdue'):
            data = status_report.structured(db, user, text)
            cards += [chat_layouts.RENDER[name](data) for name in ('summary', 'people', 'rows', 'triage')]
        for message in cards:
            check_style(message)


def test_plain_turns_web_chat_text_into_the_card_look():
    assert chat_style.plain('🔴 Overdue (3)') == 'Late (3)'
    assert chat_style.plain('- 🔴 `Ship it` #4 · Overdue by 3 days · ▰▰▱▱▱ 40% · 📅 26 Nov') == '- `Ship it` #4 · Late by 3 days · 40% · 26 Nov'
    assert chat_style.short_names(['Atlas Retail Intelligence', 'Client Launch Readiness', 'Client Portal']) == {
        'Atlas Retail Intelligence': 'Atlas', 'Client Launch Readiness': 'Client Launch', 'Client Portal': 'Client Portal'}


def test_status_uses_the_row_card_by_default(ctx):
    _, sessions = ctx
    with sessions() as db:
        make_late(db)
        user = db.get(Employee, 1)
        assert chat_layouts.current(user.id) == 'summary'
        card = chat_layouts.summary(status_report.structured(db, user, 'status'))['cardsV2'][0]['card']
        first = card['sections'][0]
        assert first['header'] == 'Needs attention' and all('decoratedText' in w for w in first['widgets'][:3])
        assert first['collapsible'] and first['uncollapsibleWidgetsCount'] == 3
        assert 'late' in card['header']['subtitle'] and not any('textParagraph' in w for s in card['sections'] for w in s['widgets'])


@pytest.mark.parametrize('text', ['status team', 'team status', 'my team status', 'status of the team'])
def test_a_team_request_leaves_the_readers_own_tasks_out(ctx, text):
    _, sessions = ctx
    with sessions() as db:
        make_late(db)
        user = db.get(Employee, 1)
        data = status_report.structured(db, user, text)
        assert data['kind'] == 'team' and data['mine'] == [] and data['people']
        own = {w.title for w in db.scalars(select(WorkItem).where(WorkItem.owner_id == user.id))}
        for name in ('summary', 'rows', 'triage', 'people'):
            shown = json.dumps(chat_layouts.RENDER[name](data), ensure_ascii=False)
            assert not any(f'<b>{chat_style.esc(title)}</b>' in shown for title in own), name
        assert not any(s['header'].endswith('Your projects') for s in status_report.personal(db, user, text))


def test_my_status_leaves_the_team_out(ctx):
    _, sessions = ctx
    with sessions() as db:
        user = db.get(Employee, 1)
        data = status_report.structured(db, user, 'my status')
        assert data['kind'] == 'personal' and data['mine'] and data['people'] == []
        assert status_report.structured(db, user, 'status')['people']


def test_a_named_persons_status_is_about_that_person_only(ctx):
    _, sessions = ctx
    with sessions() as db:
        user = db.get(Employee, 1)
        other = db.scalar(select(Employee).where(Employee.name == 'Arjun Mehta'))
        for text in ('arjun status', 'status of Arjun Mehta'):
            data = status_report.structured(db, user, text)
            assert data['kind'] == 'person' and data['person_id'] == other.id and data['title'] == 'Arjun Mehta'
            assert all(r['work'].owner_id == other.id for r in data['rows'])
            assert status_report.report(db, user, text)[0]['header'] == 'Arjun Mehta'
        from backend.app.services import intent
        assert intent.valid('status of Arjun Mehta') and intent.valid('my status')


def test_the_answer_to_which_one_completes_the_earlier_message(ctx):
    _, sessions = ctx
    with sessions() as db:
        user = db.get(Employee, 1)
        other = db.scalar(select(Employee).where(Employee.name == 'Arjun Mehta'))
        twin = Employee(name='Arjun Rao', email='arjun.rao@teampulse.local', role='employee', team_id=other.team_id, manager_id=other.manager_id,
                        password_hash=other.password_hash)
        db.add(twin)
        db.commit()
        assert status_report.report(db, user, 'arjun status')[0]['header'] == 'Which person?'
        assert manager_chat.resolve_choice(user.id, 'arjun') is None  # still unclear: the question stays open
        command = manager_chat.resolve_choice(user.id, 'Mehta')
        assert command == 'Arjun Mehta status'
        assert status_report.structured(db, user, command)['person_id'] == other.id
        assert manager_chat.resolve_choice(user.id, 'mehta') is None  # answered once
        status_report.report(db, user, 'arjun status')
        assert manager_chat.resolve_choice(user.id, 'what is due today') is None and user.id not in manager_chat._asked
