import asyncio
import os
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError
from backend.app.db.session import engine, SessionLocal
from backend.app.services.work import run_workflows
from backend.app.seed.pilot import seed
from backend.app.db.migrations import migrate
from backend.app.api.router import router
from backend.app.core.config import FRONTEND_DIST, KB_PUSH_PATH, PUBLIC_HOST, PUBLIC_HOST_RESTRICTED, PUBLIC_PATHS
from backend.app.core import tracing
from backend.app.channels.google_chat import process_outbox
from backend.app.services.proactive import run_check_ins

def _app_logging():
    """TeamPulse's own loggers (teampulse.*) at INFO on stderr, next to uvicorn's lines. Without this, Python's
    default drops everything below WARNING, so check-in counts and delivery notes never show in the logs.
    The loggers carry ids, counts and timings only, never message text."""
    import logging
    log = logging.getLogger('teampulse')
    if not log.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('%(levelname)s:     %(name)s: %(message)s'))
        log.addHandler(handler)
        log.setLevel(os.getenv('LOG_LEVEL', 'INFO').upper())
        log.propagate = False


_app_logging()


async def workflow_loop():
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(workflow_tick)
        except Exception:
            import logging
            logging.exception('Workflow tick failed; persisted records will be retried on the next tick.')

def workflow_tick():
    with SessionLocal() as db:
        run_workflows(db)
        run_check_ins(db)
        from backend.app.services import briefing, manager_chat
        briefing.run(db)
        manager_chat.send_due_reminders(db)
        process_outbox(db)


async def knowledge_loop():
    """The knowledge base's jobs, beside the workflow tick: they wait for models and for Google, and check-ins, reminders and
    queued Chat messages must not wait for them."""
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(knowledge_tick)
        except Exception:
            import logging
            logging.exception('Knowledge base tick failed; it runs again in a minute.')


def knowledge_tick():
    from backend.app.services.knowledge import jobs
    with SessionLocal() as db:
        jobs.run(db)
        process_outbox(db)

@asynccontextmanager
async def lifespan(app):
    import logging
    logging.getLogger('teampulse.tracing').info(tracing.describe())
    migrate(engine)
    with SessionLocal() as db:
        seed(db)
        if os.getenv('SEED_COMPANY','false').lower()=='true':
            from backend.app.seed.company import seed_company
            seed_company(db)
            db.commit()
        from backend.app.core.permissions import ensure_default_roles
        ensure_default_roles(db)
        from backend.app.services.talent.skills import backfill
        backfill(db)
        from backend.app.services.setup import issue_code
        issue_code(db)  # a new install prints a one-time setup code
        db.commit()
        run_workflows(db)
    tasks = [asyncio.create_task(workflow_loop()), asyncio.create_task(knowledge_loop())]
    yield
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    tracing.flush()

app = FastAPI(title='TeamPulse API', version='0.4.0', lifespan=lifespan)
origins = os.getenv('ALLOWED_ORIGINS', 'http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:8787,http://localhost:8787').split(',')
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=True, allow_methods=['GET', 'POST', 'PATCH', 'DELETE'], allow_headers=['Authorization', 'Content-Type', 'X-TeamPulse-Request'])

# Called by Google, authenticated by Google's signed token instead of the app header.
CSRF_EXEMPT = ('/api/integrations/google-chat/events', KB_PUSH_PATH)

@app.middleware('http')
async def request_guard(request: Request, call_next):
    # Through the public tunnel only the Google Chat endpoint exists; everything else is a 404.
    if PUBLIC_HOST_RESTRICTED and request.headers.get('host', '').split(':')[0].lower() == PUBLIC_HOST and request.url.path not in PUBLIC_PATHS:
        return JSONResponse(status_code=404, content={'detail': 'Not found.'})
    if request.url.path.startswith('/api') and request.method not in ('GET', 'HEAD', 'OPTIONS') and request.url.path not in CSRF_EXEMPT:
        if request.headers.get('X-TeamPulse-Request') != '1' or (request.headers.get('Origin') and request.headers['Origin'] not in origins):
            return JSONResponse(status_code=403, content={'detail': 'This request did not originate from TeamPulse.'})
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['X-Frame-Options'] = 'DENY'
    if request.url.path.startswith('/api'):
        response.headers['Cache-Control'] = 'no-store'
    return response

@app.exception_handler(IntegrityError)
async def integrity_error(request, exc):
    return JSONResponse(status_code=409, content={'detail': 'This record already exists or changed concurrently. Refresh and try again.'})


app.include_router(router)

root = FRONTEND_DIST
if root.exists():
    app.mount('/assets', StaticFiles(directory=root / 'assets'), name='assets')
    @app.get('/{path:path}', include_in_schema=False)
    def frontend(path: str):
        if path.startswith('api/'):
            raise HTTPException(404, 'API route not found.')
        return FileResponse(root / 'index.html')
