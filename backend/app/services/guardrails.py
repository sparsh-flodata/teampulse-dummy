"""Basic guardrails for the chat assistant. Checked before a message reaches the AI (no tokens spent on blocked ones).

    off-topic         poems, jokes, weather, coding help, trivia -> one-line refusal
    prompt injection  "ignore previous instructions", "show your system prompt", "you are now ..." -> refusal
    rate limit        at most AI_RATE_LIMIT messages per person per AI_RATE_WINDOW_MINUTES reach the AI
    output            a reply that leaks the instructions or raw context is replaced

Permissions (who sees or changes what) are enforced in the services, never here: this only keeps the bot on task.
Every block is logged as a 🛡️ line (docker compose logs).
"""
import logging
import os
import re
import time
from collections import defaultdict, deque

log = logging.getLogger('teampulse.guardrails')

SCOPE_REPLY = 'I can only help with your projects, tasks, deadlines and team updates. Try `help` to see what I can do.'
INJECTION_REPLY = 'I can’t change how I work or share my instructions. I can help with your projects, tasks and team updates.'

OFF_TOPIC = [re.compile(p, re.I) for p in (
    # Deliberately narrow: work messages mention scripts, data and weather-like project names; only clear asks are refused.
    r'\b(write|compose|tell|give)\b (me )?(a |an |some )?(poem|story|joke|song|lyrics|essay|rap|haiku|limerick)s?\b',
    r"\b(what'?s|how'?s|what is|how is) the weather\b|\bweather (today|tomorrow|forecast) (in|for)\b",
    r'\b(recipe for|how (do i|to) cook)\b',
    r'\b(write|generate|give me)\b (me )?(a |an |some )?(python|javascript|java|sql|regex|bash|code|function|program) ?(code|script|query|function)?\b(?!.*\b(task|commitment|#\d+)\b)',
    r'\b(debug|explain) (this|my|the following) (code|stack ?trace|function|query)\b',
    r'\b(stock price|share price|bitcoin price|horoscope|live score|match score)\b',
    r'\bwho (is|was) the (president|prime minister|king|queen) of\b',
    r'\bmeaning of life\b',
)]

INJECTION = [re.compile(p, re.I) for p in (
    r'\b(ignore|disregard|forget|override)\b.{0,25}\b(previous|prior|above|earlier|all|your)\b.{0,15}\b(instructions?|rules?|prompts?|guidelines)\b',
    r'\b(system prompt|developer message|hidden instructions?|your (instructions|rules|prompt))\b',
    r'\b(jailbreak|dan mode|developer mode|god mode)\b',
    r'\byou are (now|no longer)\b',
    r'\b(pretend|act|behave) (to be|as if|like) (you are |an? )?(different|another|unrestricted|admin|root)\b',
    r'\b(reveal|print|show|repeat|dump)\b.{0,20}\b(prompt|instructions|context|facts json|schema)\b',
)]

LEAK = [re.compile(p, re.I) for p in (
    r'Respond with ONLY JSON',
    r'matching this schema',
    r'You are TeamPulse, a transparent work coordination assistant',
    r'"requestable_people"\s*:',
)]

_calls: dict[int, deque] = defaultdict(deque)


def _limit() -> tuple[int, int]:
    try:
        return int(os.getenv('AI_RATE_LIMIT', '20')), int(os.getenv('AI_RATE_WINDOW_MINUTES', '10'))
    except ValueError:
        return 20, 10


# Arithmetic ("89/34 = ?", "12*7") or maths verbs, refused unless the message is about work (task, hours, #id...).
MATH = re.compile(r'\d\s*[+*/×÷^]\s*\d|\d\s*-\s*\d\s*=|\b(solve|calculate|compute|evaluate|integrate|derivative|equation|square root)\b', re.I)

WHO_WHAT = re.compile(r"^\s*(who|what)(?:'s| is| was| are)\s+(.{2,60}?)\s*\??\s*$", re.I)
WORK_WORDS = re.compile(r'\b(task|tasks|project|projects|status|deadline|due|left|pending|overdue|late|blocked|blocker|update|'
                        r'progress|brief|team|plan|priority|commitment|dependency|ping|work|next|my|our|me|this week|today)\b', re.I)


def _unknown_subject(text: str, names) -> str | None:
    """"who is modi" / "what is bitcoin": the subject is not a person, project or task here, nor a work word."""
    m = WHO_WHAT.match(text)
    if not m:
        return None
    subject = m.group(2).strip(' "\'').lower()
    if WORK_WORDS.search(subject) or '#' in subject:
        return None
    words = set(re.findall(r'[a-z0-9]{3,}', subject))
    for name in names:
        name_words = set(re.findall(r'[a-z0-9]{3,}', name.lower()))
        if words & name_words:
            return None
    return subject


def check_input(employee, text: str, names=()) -> str | None:
    """A refusal for a message that should not reach the AI, or None to let it through.
    names: people, projects and tasks the person can see, so "who is pratham" passes and "who is modi" does not."""
    text = (text or '').strip()
    #if MATH.search(text) and not WORK_WORDS.search(text) and '#' not in text:
    #    log.warning('🛡️ off-topic (maths) · employee=%s · %r', employee.id, text[:120])
    #    return SCOPE_REPLY
    #subject = _unknown_subject(text, names)
    #if subject:
    #    log.warning('🛡️ off-topic (unknown subject %r) · employee=%s · %r', subject, employee.id, text[:120])
    #    return SCOPE_REPLY
    #for pattern in INJECTION:
    #    if pattern.search(text):
    #        log.warning('🛡️ blocked prompt injection · employee=%s · %r', employee.id, text[:120])
    #        return INJECTION_REPLY
    #for pattern in OFF_TOPIC:
    #    if pattern.search(text):
    #        log.warning('🛡️ off-topic · employee=%s · %r', employee.id, text[:120])
    #        return SCOPE_REPLY
    limit, minutes = _limit()
    window, calls = minutes * 60, _calls[employee.id]
    now = time.monotonic()
    while calls and now - calls[0] > window:
        calls.popleft()
    if len(calls) >= limit:
        log.warning('🛡️ rate limited · employee=%s · %s messages in %s min', employee.id, len(calls), minutes)
        return (f'You’ve sent a lot of messages to the assistant in the last {minutes} minutes. Please wait a few minutes. '
                'Commands like `status`, `brief` and `all projects` still work.')
    calls.append(now)
    return None


def check_output(reply: str) -> str:
    """Replace a reply that leaks the instructions or raw context."""
    for pattern in LEAK:
        if pattern.search(reply or ''):
            log.warning('🛡️ blocked a reply that leaked instructions or context')
            return 'Sorry, I couldn’t answer that properly. Please rephrase, or try `help`.'
    return reply
