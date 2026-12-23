"""Company settings kept in the database (table workspace_settings), set by the setup wizard and the super-admin.

Keys and defaults are in DEFAULTS. Secrets (SECRET_KEYS) are never sent back to the browser.
"""
from sqlalchemy import select
from backend.app.models.onboarding import WorkspaceSetting

DEFAULTS = {
    'company_name': '',
    'allowed_domains': '',          # comma-separated; empty: the ALLOWED_EMAIL_DOMAINS environment variable
    'self_registration': 'off',     # off (invite only) | approval (people on allowed domains sign up, then wait)
    'google_signin': 'off',         # off | on
    'google_client_id': '',
    'smtp_host': '',
    'smtp_port': '587',
    'smtp_user': '',
    'smtp_password': '',
    'smtp_from': '',
    'smtp_security': 'starttls',    # starttls | ssl | none
    'setup_complete': '',
    'setup_code_hash': '',
}
SECRET_KEYS = ('smtp_password', 'setup_code_hash')
INTERNAL_KEYS = ('setup_complete', 'setup_code_hash')
CHOICES = {'self_registration': ('off', 'approval'), 'google_signin': ('off', 'on'), 'smtp_security': ('starttls', 'ssl', 'none')}


def _cache(db):
    if db is None:
        return {}
    if 'workspace_settings' not in db.info:
        db.info['workspace_settings'] = {s.key: s.value for s in db.scalars(select(WorkspaceSetting))}
    return db.info['workspace_settings']


def get(db, key: str) -> str:
    return _cache(db).get(key, DEFAULTS.get(key, ''))


def put(db, key: str, value: str):
    if key not in DEFAULTS:
        raise KeyError(key)
    row = db.get(WorkspaceSetting, key)
    if row is None:
        db.add(WorkspaceSetting(key=key, value=value))
    else:
        row.value = value
    db.flush()
    db.info.pop('workspace_settings', None)


def allowed_domains(db=None) -> tuple[str, ...]:
    stored = get(db, 'allowed_domains') if db is not None else ''
    if not stored:
        from backend.app.core import security  # ALLOWED_EMAIL_DOMAINS from the environment
        return security.ALLOWED_EMAIL_DOMAINS
    return tuple(d.strip().lower().lstrip('@') for d in stored.split(',') if d.strip())


def public_view(db) -> dict:
    """Everything a settings editor sees; secrets only as 'is set'."""
    out = {k: get(db, k) for k in DEFAULTS if k not in SECRET_KEYS and k not in INTERNAL_KEYS}
    out['allowed_domains'] = list(allowed_domains(db))
    out['smtp_password_set'] = bool(get(db, 'smtp_password'))
    out['email_configured'] = email_configured(db)
    return out


def email_configured(db) -> bool:
    return bool(get(db, 'smtp_host') and (get(db, 'smtp_from') or get(db, 'smtp_user')))
