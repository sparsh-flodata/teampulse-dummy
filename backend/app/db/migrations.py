"""Small, versioned, additive migrations for the pilot's SQLite/PostgreSQL schema.
Existing data is preserved. Back up the database before running an upgrade.
"""
import os
from sqlalchemy import inspect, text
import backend.app.models  # Register tables before inspecting Base.metadata.
from backend.app.db.session import Base


def migrate(engine):
    # create_all creates fresh installations and newly introduced tables only.
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, description VARCHAR(200) NOT NULL)'))
        applied = set(conn.execute(text('SELECT version FROM schema_migrations')).scalars())
        additions = {
            'teams': [('parent_id', 'INTEGER REFERENCES teams(id)'), ('lead_id', 'INTEGER REFERENCES employees(id)')],
            'employees': [('active', 'BOOLEAN NOT NULL DEFAULT true'), ('agent_auto_updates', 'BOOLEAN NOT NULL DEFAULT false'),
                           ('proactive_checkins', 'BOOLEAN NOT NULL DEFAULT true'), ('checkins_paused_until', 'DATE'),
                           ('brief_enabled', 'BOOLEAN NOT NULL DEFAULT true'), ('brief_time', "VARCHAR(5) NOT NULL DEFAULT '09:30'"),
                           ('brief_sent_on', 'DATE'), ('brief_layout', "VARCHAR(10) NOT NULL DEFAULT 'you'")],
            'work_items': [('completed_at', 'TIMESTAMP'), ('owner_since', 'TIMESTAMP'), ('ready_at', 'TIMESTAMP')],
            'dependencies': [('resolved_at', 'TIMESTAMP')],
            'project_matches': [('read_problem', "VARCHAR(20) NOT NULL DEFAULT ''")],
            'agent_actions': [('base_snapshot', "TEXT NOT NULL DEFAULT '{}'"), ('check_in_id', 'INTEGER REFERENCES check_ins(id)'),
                               ('source', "VARCHAR(20) NOT NULL DEFAULT 'chat'"), ('applied_at', 'TIMESTAMP')],
            'channel_outbox': [('check_in_id', 'INTEGER REFERENCES check_ins(id)'), ('chat_message_name', "VARCHAR(200) NOT NULL DEFAULT ''"),
                               ('chat_thread_name', "VARCHAR(200) NOT NULL DEFAULT ''"), ('space', "VARCHAR(120) NOT NULL DEFAULT ''")],
            'update_requests': [('kind', "VARCHAR(20) NOT NULL DEFAULT 'request'")],
            'conversations': [('agent', "VARCHAR(40) NOT NULL DEFAULT ''")],
            'notifications': [('link', "VARCHAR(200) NOT NULL DEFAULT ''")],
            'check_ins': [('message', "TEXT NOT NULL DEFAULT ''")],
        }
        for table, columns in additions.items():
            existing = {c['name'] for c in inspect(conn).get_columns(table)}
            for column, definition in columns:
                if column not in existing:
                    conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {definition}'))
        # Upgrade only the unchanged, known local demo hierarchy. Never reparent custom staff.
        if 2 not in applied and os.getenv('SEED_DEMO', '').lower() == 'true':
            root = conn.execute(text("SELECT id FROM employees WHERE email='nitish@teampulse.local' AND manager_id IS NULL AND role='manager'")).scalar()
            if root:
                conn.execute(text("UPDATE employees SET role='admin' WHERE id=:root"), {'root': root})
                lead = conn.execute(text("SELECT id FROM employees WHERE email='rahul@teampulse.local' AND role='employee' AND manager_id=:root"), {'root': root}).scalar()
                if lead:
                    conn.execute(text("UPDATE employees SET role='manager' WHERE id=:lead"), {'lead': lead})
                    conn.execute(text("UPDATE employees SET manager_id=:lead WHERE email IN ('priya@teampulse.local','karan@teampulse.local') AND manager_id=:root"), {'lead': lead, 'root': root})
        if 1 not in applied:
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(1, 'Initial work visibility schema')"))
        if 2 not in applied:
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(2, 'Reporting hierarchy, team structure, and agent receipts')"))
        if 3 not in applied:
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(3, 'Channel-ready employee update requests')"))

        for table in ('teams', 'projects'):
            if 'archived' not in {column['name'] for column in inspect(conn).get_columns(table)}:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN archived BOOLEAN NOT NULL DEFAULT false'))
        if 4 not in applied:
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(4, 'Department import and cross-department project participation')"))
        if 5 not in applied:
            # Cookie sessions are replaced by JWT access tokens and rotating refresh tokens.
            # New tables (refresh_tokens, chat_links, channel_outbox) come from create_all above.
            conn.execute(text('DROP TABLE IF EXISTS sessions'))
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(5, 'JWT refresh tokens and the Google Chat channel')"))
        if 6 not in applied:
            # New tables (check_ins, attachments) come from create_all above; columns from the additions map.
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(6, 'Proactive check-ins, attachments, and undo support')"))
        if 7 not in applied:
            # Status, progress and hours from chat now save at once (with undo) for everyone; Settings can turn it off.
            conn.execute(text('UPDATE employees SET agent_auto_updates = true'))
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(7, 'Direct status and progress updates from chat, with undo')"))
        if 8 not in applied:
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(8, 'Knock knock on commitments')"))
        if 9 not in applied:
            # Department no longer makes someone part of a project; membership is explicit (added, or assigned work).
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(9, 'Explicit project membership: add, remove, leave')"))
        if 10 not in applied:
            # Tables roles, role_permissions, permission_overrides come from create_all above. The seeded roles
            # are stored, and administrators become super-admins, by permissions.ensure_default_roles at startup.
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(10, 'Editable roles, permissions and super-admins')"))
        if 11 not in applied:
            # Tables come from create_all above. Roles stored before these permissions existed get their defaults;
            # a fresh installation stores them with the roles (permissions.ensure_default_roles).
            from backend.app.core.permissions import DEFAULT_ROLES
            for key in ('admin', 'manager', 'employee'):
                role_id = conn.execute(text('SELECT id FROM roles WHERE key=:key'), {'key': key}).scalar()
                for (resource, action), reach in DEFAULT_ROLES[key]['permissions'].items() if role_id else ():
                    row = {'role': role_id, 'resource': resource, 'action': action, 'reach': reach}
                    if resource in ('skills', 'ratings', 'matching') and not conn.execute(text(
                            'SELECT id FROM role_permissions WHERE role_id=:role AND resource=:resource AND action=:action'), row).scalar():
                        conn.execute(text('INSERT INTO role_permissions(organisation_id, role_id, resource, action, reach) '
                                          'VALUES(1, :role, :resource, :action, :reach)'), row)
            # Roles a company made: whoever sees profiles keeps seeing the skills on them, and people keep their own up to date.
            for role_id, resource, reach in conn.execute(text(
                    "SELECT p.role_id, p.resource, p.reach FROM role_permissions p JOIN roles r ON r.id = p.role_id WHERE p.resource = 'profiles' "
                    "AND p.action = 'view' AND r.key NOT IN ('super_admin', 'admin', 'manager', 'employee') "
                    "AND NOT EXISTS (SELECT 1 FROM role_permissions s WHERE s.role_id = p.role_id AND s.resource = 'skills')")).all():
                for action, skill_reach in (('view', reach), ('edit', 'own')):
                    conn.execute(text("INSERT INTO role_permissions(organisation_id, role_id, resource, action, reach) VALUES(1, :role, 'skills', :action, :reach)"),
                                 {'role': role_id, 'action': action, 'reach': skill_reach})
            # When a task last changed hands, from its history, so that lateness from before a handover is not the new owner's.
            conn.execute(text(
                "UPDATE work_items SET owner_since = (SELECT MAX(a.created_at) FROM audit_events a WHERE a.work_item_id = work_items.id AND ("
                "a.message LIKE 'Handed “' || work_items.title || '” over from %' OR a.message LIKE 'Proposed “' || work_items.title || '” to %' "
                "OR a.message LIKE '% took “' || work_items.title || '”%')) WHERE owner_since IS NULL"))
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(11, 'Talent pool: skills, ratings, project matching, approvals')"))
        if 12 not in applied:
            # Tables chat_spaces, chat_users, chat_space_members, chat_messages come from create_all above; channel_outbox.space
            # from the additions map. Stored roles get the new `knowledge` permissions: the seeded ones their defaults, roles a
            # company made may use the knowledge base and ask to record a space (an administrator still approves).
            from backend.app.core.permissions import DEFAULT_ROLES
            for role_id, key in conn.execute(text("SELECT id, key FROM roles WHERE key <> 'super_admin'")).all():
                defaults = DEFAULT_ROLES.get(key, {}).get('permissions')
                wanted = ({(r, a): v for (r, a), v in defaults.items() if r == 'knowledge'} if defaults is not None
                          else {('knowledge', 'view'): 'everyone', ('knowledge', 'create'): 'everyone'})
                for (resource, action), reach in wanted.items():
                    row = {'role': role_id, 'resource': resource, 'action': action, 'reach': reach}
                    if not conn.execute(text('SELECT id FROM role_permissions WHERE role_id=:role AND resource=:resource AND action=:action'), row).scalar():
                        conn.execute(text('INSERT INTO role_permissions(organisation_id, role_id, resource, action, reach) '
                                          'VALUES(1, :role, :resource, :action, :reach)'), row)
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(12, 'Group chat recording for the company knowledge base')"))
        if 13 not in applied:
            # Tables kb_events, kb_links, kb_digests come from create_all above.
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(13, 'Knowledge base timeline, links and digests')"))
        if 14 not in applied:
            # Table kb_usage comes from create_all above; notifications.link from the additions map.
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(14, 'Knowledge base cost per space and notification links')"))
        if 15 not in applied:
            # Tables workspace_settings, invitations, checklist_templates, checklist_template_items, checklists,
            # checklist_items and offboarding_records come from create_all above. An install that already has people
            # keeps a sign-up page, now behind approval; a new install is invite-only (set by the setup wizard).
            if conn.execute(text('SELECT id FROM employees LIMIT 1')).scalar() is not None:
                conn.execute(text("INSERT INTO workspace_settings(key, organisation_id, value) VALUES('self_registration', 1, 'approval')"))
                conn.execute(text("INSERT INTO workspace_settings(key, organisation_id, value) VALUES('setup_complete', 1, '1')"))
            conn.execute(text("INSERT INTO schema_migrations(version, description) VALUES(15, 'Setup wizard, invitations, onboarding checklists and offboarding')"))
