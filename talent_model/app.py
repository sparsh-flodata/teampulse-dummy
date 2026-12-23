"""Serves the ML team's scoring package to TeamPulse. See README.md.

It passes requests to the package and its answers back, unchanged. TeamPulse checks every answer against the contract.
Nothing about the people in a request is logged.
"""
import hmac
import importlib
import json
import logging
import os
import threading
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import Response

log = logging.getLogger('uvicorn.error')
TOKEN = os.getenv('TALENT_MODEL_TOKEN', '').strip()
package = importlib.import_module(os.environ['TALENT_MODEL_PACKAGE'])  # a missing package stops the start, which is what you want
lock = threading.Lock()  # few model libraries promise to be safe when called from two threads


def allowed(request: Request):
    if TOKEN and not hmac.compare_digest(request.headers.get('Authorization', '').encode(), f'Bearer {TOKEN}'.encode()):
        raise HTTPException(401, 'Wrong or missing token.')


def run(function: str, request: dict) -> str:
    """The package's answer as JSON. numpy numbers become plain ones; NaN is refused, because unknown must be null."""
    with lock:
        answer = getattr(package, function)(request)
    return json.dumps(answer, allow_nan=False, default=lambda value: value.item() if hasattr(value, 'item') else value.isoformat())


def probe() -> str | None:
    """The model's version, asked with an empty request; a refusal carries it too."""
    try:
        empty = {'contract_version': '1.0', 'request_id': 'health', 'as_of': '2026-01-01', 'employees': []}
        return json.loads(run('rate_employees', empty)).get('model_version')
    except Exception as exc:
        log.warning('The model gave no version for an empty request (%s).', type(exc).__name__)
        return None


version = probe()
app = FastAPI(title='TeamPulse talent model', docs_url=None, redoc_url=None, openapi_url=None)


def answer(function: str, request: dict) -> Response:
    try:
        return Response(run(function, request), media_type='application/json')
    except Exception as exc:  # the message can quote someone's data, so only the type is logged
        log.error('%s failed: %s', function, type(exc).__name__)
        raise HTTPException(500, 'The model failed on this request.')


@app.get('/health')
def health():
    return {'status': 'ok', 'model_version': version}


@app.post('/rate', dependencies=[Depends(allowed)])
def rate(request: dict):
    return answer('rate_employees', request)


@app.post('/match', dependencies=[Depends(allowed)])
def match(request: dict):
    return answer('match_project', request)
