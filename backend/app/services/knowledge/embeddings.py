"""Vectors for knowledge search (docs/KNOWLEDGE_BASE_PLAN.md, step 5, decision D4).

    KB_EMBEDDINGS=openai   the configured provider's OpenAI-compatible /embeddings (AI_BASE_URL, AI_API_KEY),
                           model KB_EMBEDDINGS_MODEL (default text-embedding-3-small)
    KB_EMBEDDINGS=local    Ollama at KB_EMBEDDINGS_URL (default http://localhost:11434), model KB_EMBEDDINGS_LOCAL_MODEL
                           (default nomic-embed-text)

Vectors are stored as JSON text with the model that made them (KbEvent.embedding / KbDigest.embedding), so switching the
setting re-embeds everything through backfill() and never compares vectors of two different models. Search ranks in
Python over the candidates SQL already filtered by permission; there is no pgvector index yet, so vectors are kept short:
the text-embedding-3 models are made to be cut to their first numbers, and 512 rank almost as well as all 1536.
nomic-embed-text wants to know whether a text is a question or a document, so it gets its prefixes here.

Embeddings are optional: when they are off, misconfigured or failing, every function here returns None or 0 and search
ranks by keywords only. Nothing here raises to the caller, and nothing logs the texts.
"""
import json
import logging
import math
import os
from operator import mul
import httpx
from sqlalchemy import or_, select, update
from backend.app.models import KbDigest, KbEvent
from backend.app.services.knowledge import usage

log = logging.getLogger('teampulse.knowledge')

BATCH = 64
DIMENSIONS = 512   # what is kept of an OpenAI text-embedding-3 vector
PLAIN = 'plain'    # KbDigest.embedding_model of a list written without the model: digests.run writes it again, embed it then


def provider() -> str:
    value = (os.getenv('KB_EMBEDDINGS') or 'openai').strip().lower()
    return value if value in ('openai', 'local', 'off') else 'openai'


def _model() -> str:
    if provider() == 'local':
        return (os.getenv('KB_EMBEDDINGS_LOCAL_MODEL') or 'nomic-embed-text').strip()
    return (os.getenv('KB_EMBEDDINGS_MODEL') or 'text-embedding-3-small').strip()


def _cut() -> bool:
    return provider() == 'openai' and _model().startswith('text-embedding-3')


def _prefixed() -> bool:
    return 'nomic-embed-text' in _model()


def model_name() -> str:
    """'<provider>:<model>' and how its vectors are made, stored with every vector."""
    return f'{provider()}:{_model()}' + (f'/{DIMENSIONS}' if _cut() else '/prefixed' if _prefixed() else '')


def min_similarity() -> float:
    """From this cosine on, a text that shares no word with the question still counts as related. Local models rate any two
    texts as fairly similar, so they need more. Starting values: check them with real questions (KB_EMBEDDINGS_MIN_SIMILARITY)."""
    try:
        return float(os.environ['KB_EMBEDDINGS_MIN_SIMILARITY'])
    except (KeyError, ValueError):
        return 0.6 if provider() == 'local' else 0.35


def available() -> bool:
    if provider() == 'off':
        return False
    if provider() == 'openai':
        from backend.app.core import llm
        base, _, key = llm.settings()
        return bool(base and key)
    return True


def _local(texts: list[str]) -> list[list[float]]:
    url = (os.getenv('KB_EMBEDDINGS_URL') or 'http://localhost:11434').rstrip('/')
    response = httpx.post(url + '/api/embed', json={'model': _model(), 'input': texts},
                          timeout=float(os.getenv('AI_TIMEOUT_SECONDS', '60')))
    response.raise_for_status()
    return response.json()['embeddings']


def _unit(vector: list[float]) -> list[float]:
    size = math.sqrt(sum(map(mul, vector, vector)))
    return [x / size for x in vector] if size else vector


def embed_texts(texts: list[str], on_usage=None, question: bool = False) -> list[list[float]] | None:
    """One vector per text, or None when embeddings are unavailable (the caller then ranks by keywords).
    `question`: the texts are what someone asks, not what is searched."""
    if not texts or not available():
        return None
    if _prefixed():
        texts = [('search_query: ' if question else 'search_document: ') + t for t in texts]
    try:
        if provider() == 'local':
            vectors = _local(texts)
        else:
            from backend.app.core import llm
            vectors = llm.embed(texts, _model(), on_usage=on_usage)
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        log.warning('Embeddings unavailable (%s); ranking by keywords.', type(exc).__name__)
        return None
    if len(vectors) != len(texts) or not all(isinstance(v, list) and v for v in vectors):
        log.warning('Embeddings came back malformed; ranking by keywords.')
        return None
    return [_unit(v[:DIMENSIONS]) for v in vectors] if _cut() else vectors


def embed_one(text: str, on_usage=None) -> list[float] | None:
    """The vector of a question."""
    vectors = embed_texts([text], on_usage, question=True)
    return vectors[0] if vectors else None


def load(row) -> list[float] | None:
    """The stored vector of an event or digest, if it was made by the current model."""
    if not row.embedding or row.embedding_model != model_name():
        return None
    try:
        vector = json.loads(row.embedding)
    except ValueError:
        return None
    return vector if isinstance(vector, list) and vector else None


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    size = math.sqrt(sum(map(mul, a, a)) * sum(map(mul, b, b)))
    return sum(map(mul, a, b)) / size if size else 0.0


def backfill(db, limit: int = 200) -> int:
    """Embed events and digests that have no vector from the current model (new ones, or all after a switch).
    Returns how many were embedded; 0 when embeddings are unavailable."""
    if not available():
        return 0
    current = model_name()
    done = 0
    for model in (KbEvent, KbDigest):
        if done >= limit:
            break
        rows = db.execute(select(model.id, model.text).where(or_(model.embedding == '', model.embedding_model != current))
                          .where(model.text != '', model.embedding_model != PLAIN).order_by(model.id.desc()).limit(limit - done)).all()
        db.commit()  # no transaction stays open while the texts are embedded
        for start in range(0, len(rows), BATCH):
            chunk = rows[start:start + BATCH]
            vectors = embed_texts([text[:4000] for _, text in chunk], usage.tracker(db, None, 'embed'))
            if vectors is None:
                db.commit()
                return done
            for (row_id, text), vector in zip(chunk, vectors):  # only if the text is still there: it may have been taken back
                db.execute(update(model).where(model.id == row_id, model.text == text).values(
                    embedding=json.dumps([round(x, 6) for x in vector]), embedding_model=current)
                    .execution_options(synchronize_session='fetch'))
            done += len(chunk)
            db.commit()
    return done
