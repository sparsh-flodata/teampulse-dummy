"""The one place that talks to the scoring model.

TALENT_MODEL_URL       where the ML team's model is served (talent_model/, compose.talent.yaml). Empty: placeholder.py answers.
TALENT_MODEL_TOKEN     optional bearer token
TALENT_MODEL_TIMEOUT   seconds to wait for an answer (default 120)

An answer is used only when it follows the contract and covers exactly the people and roles that were sent.

Noticing a new model version: the service reports its version on GET /health, read at most every five minutes, and every
answer carries one. Ratings saved under another version are scored again the next time someone opens them. A service
without a version on /health is noticed at its next answer; "refresh" on the talent page forces one.
"""
import logging
import os
import time
import httpx
from backend.app.services.talent import placeholder
from backend.app.services.talent.contract import CONTRACT_VERSION, MatchRequest, MatchResponse, RateRequest, RateResponse

log = logging.getLogger('teampulse.talent')

HEALTH_EVERY = 300
_version = {'checked': None, 'health': None, 'answered': None}


class ModelUnavailable(Exception):
    """The scoring model could not be reached or broke the contract. The message is safe to show."""


def _url() -> str:
    return os.getenv('TALENT_MODEL_URL', '').strip().rstrip('/')


def _headers() -> dict:
    token = os.getenv('TALENT_MODEL_TOKEN', '').strip()
    return {'Content-Type': 'application/json'} | ({'Authorization': 'Bearer ' + token} if token else {})


def is_placeholder() -> bool:
    return not _url()


def current_version() -> str | None:
    """The version a new answer would carry, or None while it is not known."""
    if is_placeholder():
        return placeholder.VERSION
    if _version['checked'] is None or time.monotonic() - _version['checked'] > HEALTH_EVERY:
        _version['checked'] = time.monotonic()
        try:
            response = httpx.get(_url() + '/health', headers=_headers(), timeout=3)
            response.raise_for_status()
            found = response.json().get('model_version')
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError):
            found = None
        if isinstance(found, str) and found and found != _version['health']:
            _version.update(health=found, answered=None)  # another model was deployed
    return _version['answered'] or _version['health']


def _ask(path: str, request, response_type):
    """The validated answer to one call. Logs what went wrong, never what was sent or returned."""
    try:
        reply = httpx.post(_url() + path, content=request.model_dump_json(), headers=_headers(), timeout=float(os.getenv('TALENT_MODEL_TIMEOUT', '120')))
        reply.raise_for_status()
    except httpx.TimeoutException:
        log.warning('Scoring model %s timed out.', path)
        raise ModelUnavailable('The scoring model took too long to answer. Please try again in a few minutes.')
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        log.warning('Scoring model %s failed: %s', path, code)
        raise ModelUnavailable('The scoring model can’t be reached right now. Please try again in a few minutes.')
    try:
        return response_type.model_validate_json(reply.content)
    except ValueError as exc:  # pydantic's error text quotes the values, so only the places are logged
        places = sorted({'.'.join(str(part) for part in e['loc'] if not isinstance(part, int)) for e in exc.errors()})[:10] if hasattr(exc, 'errors') else []
        log.warning('Scoring model %s broke the contract at: %s', path, ', '.join(places) or 'invalid JSON')
        raise ModelUnavailable('The scoring model sent an answer TeamPulse can’t read. Please tell the ML team.')


def _refuse(path, why):
    log.warning('Scoring model %s: %s', path, why)
    raise ModelUnavailable('The scoring model sent an incomplete answer, so it was not used. Please tell the ML team.')


def _check(path, request, response):
    if response.error:
        log.warning('Scoring model %s refused the request: %s', path, response.error.code[:60])
        raise ModelUnavailable('The scoring model could not handle this request. Please tell the ML team.')
    if response.contract_version.split('.')[0] != CONTRACT_VERSION.split('.')[0]:
        _refuse(path, 'contract version ' + response.contract_version[:20])
    if response.request_id != request.request_id:
        _refuse(path, 'the answer belongs to another request')


def _same_ids(path, sent, returned, what):
    if sorted(sent) != sorted(returned):
        _refuse(path, f'{what} do not match: {len(sent)} sent, {len(returned)} returned')


def _done(response):
    if not is_placeholder():
        _version['answered'] = response.model_version
    return response


def rate(request: RateRequest) -> RateResponse:
    response = placeholder.rate(request) if is_placeholder() else _ask('/rate', request, RateResponse)
    _check('/rate', request, response)
    _same_ids('/rate', [e.employee_id for e in request.employees], [r.employee_id for r in response.results], 'employees')
    return _done(response)


def match(request: MatchRequest) -> MatchResponse:
    response = placeholder.match(request) if is_placeholder() else _ask('/match', request, MatchResponse)
    _check('/match', request, response)
    _same_ids('/match', [r.role_id for r in request.project.roles], [r.role_id for r in response.results], 'roles')
    people = [e.employee_id for e in request.employees]
    for role in response.results:
        _same_ids('/match', people, [c.employee_id for c in role.candidates], 'employees of a role')
    return _done(response)
