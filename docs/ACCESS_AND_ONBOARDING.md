# Access control, employee database and onboarding

TeamPulse is sold to companies that install and run it for themselves. This spec records the decisions for roles and permissions, the super-admin, the employee database, onboarding and offboarding. Decided 2026-12-22.

## Deployment

- One install per company (own deployment, own database). New tables carry an `organisation_id` (always `1` today) so that a later multi-tenant version is cheaper. Existing tables are not changed for this.
- The first super-admin is created by a **setup wizard** on first visit. The wizard is unlocked by a **one-time setup code printed in the server log**, so whoever finds the URL first cannot take over the install. It asks for the company name, allowed email domains, email (SMTP) settings and the first super-admin account.

## Roles and permissions

- **Permission** = what + action + reach.
  - *What*: a fixed catalogue shipped with the product (tasks, projects, dependencies, employee profile, HR fields, employee accounts, teams & org chart, onboarding checklists, reports & dashboards, audit log, settings & integrations, roles & permissions). The code can only enforce permissions it knows, so companies cannot invent new ones; they combine these into roles.
  - *Action*: view, create, edit, delete, approve (only the ones that make sense for each *what*).
  - *Reach*: **own** (my records), **direct reports** (people whose manager is me), **all reports** (everyone below me), **team** (my team and its sub-teams), **everyone**. Organisation-wide things (settings, roles, audit log, teams & org chart) only take *everyone*.
- **Role** = a named set of permissions. Each employee has **exactly one role**.
- **Per-person overrides**: for any permission a person can be set to *allow* (with a reach) or *deny*. A person's override beats their role.
- **Super-admin** is a **protected built-in role**. It always has every permission at reach *everyone*, cannot be edited or deleted, and its holders cannot be given overrides, so they can never be locked out of managing access.
- **At least one super-admin, always.** Counted: everyone holding the role whose account is **activated** (has ever set up their account). Being logged in or offline does not matter. A never-accepted invite does not count. Any change that would bring the count to zero is refused: changing a role, deactivating, offboarding, deleting, and stepping down yourself.
- Only super-admins can give or take away the super-admin role.
- **Managing roles can be delegated** (the *roles & permissions* permission), with guards:
  - nobody can change their own role or their own overrides;
  - you can only grant a permission at a reach you hold yourself;
  - the super-admin role and super-admin accounts are off-limits;
  - every change is written to the audit log.
- The same "within your own" rule applies when inviting or importing: you can only assign roles whose permissions you hold, and only super-admins can assign super-admin.
- **Seeded roles**: Super-admin (protected), plus Admin, Manager and Employee (editable, preset to exactly today's behaviour). On upgrade every person keeps the same-named role and today's admins also become super-admins.
- A role still held by anyone cannot be deleted. The super-admin picks a **default role** (initially Employee). It pre-fills invites and applies when a self-registration is approved. The default role and Super-admin cannot be deleted.
- Google Chat follows exactly the same permission checks as the web.

## Employee database

- Today's work profile (name, email, title, team, manager, skills, capacity) stays.
- **HR basics**: employee ID, phone, work location, department, employment type (full-time / contract / intern), start date, end date, status.
- **Custom fields** defined per install by the super-admin (text, number, date, choice).
- Two visibility tiers: **profile** fields (phone, location, department) fall under the *employee profile* permission; **HR** fields (employee ID, employment type, start date, status) fall under the *HR fields* permission. Each custom field is put in one tier.
- No sensitive personal data (date of birth, address, government ID) and no compensation.
- Name, title, team and manager stay visible to everyone, as today.

## Onboarding

- **Invite-only by default.** The super-admin can turn on self-registration for allowed email domains; people who sign up that way are *awaiting approval* with no access until someone with permission approves them and assigns a role and manager.
- **Invites** are emailed and can also be copied as a link. Links expire after 7 days and can be resent.
- **Sign-in**: password always; the super-admin can turn on *Sign in with Google* (allowed email domains still apply). The FloData SSO becomes the FloData install's own configuration.
- **Bulk import** of CSV/XLSX from a downloadable template. The manager column is matched by email. A preview lists the rows that will be created, updated or rejected (with reasons) before anything is saved; rows are matched on email, so re-importing updates. Inviting is a separate choice: now or later.
- **Onboarding checklists** from templates linked to teams and/or roles. Each item has an owner (the new hire, their manager, or a named person or role) and a due offset ("day 3"). The invite form suggests the matching template and the inviter confirms or changes it; import has an optional template column. Item owners are told through Google Chat.
- **Status lifecycle**: Awaiting approval → Invited → Onboarding → Active, plus On leave and Left. Daily Chat check-ins hold off during Onboarding and On leave. Onboarding becomes Active when the checklist is done or someone with permission marks it done early.

## Offboarding

Marking someone *Left* (with an end date) requires reassigning their open work and their direct reports first. Sign-in is blocked, sessions are revoked and check-ins stop. The record and its history are kept, never hard-deleted.

## Where it lives

The role editor, employee database, import, invites, setup wizard and checklist templates are web pages. Google Chat carries the day-to-day nudges: checklist items assigned to you, people waiting for approval, and an *Open in TeamPulse* link.

## Build order

Each slice is tested and committed on its own.

1. Permission engine and migration: replace the hard-coded `employee` / `manager` / `admin` checks with no change in behaviour.
2. Super-admin rules, role editor and per-person overrides.
3. Employee database: HR fields and custom fields.
4. Setup wizard, invites, email, Google sign-in, self-registration approval.
5. Bulk import.
6. Onboarding checklists.
7. Offboarding.

## Status (2026-12-23)

| Slice | State | Where |
|---|---|---|
| 1 Permission engine | Built | `core/permissions.py`, `models/access.py` |
| 2 Role editor | Built | `api/routes/roles.py`, `features/roles/` (Organization → Roles & permissions) |
| 3 Employee database | Built by the talent-pool work (`docs/TALENT_POOL.md`, workstream A) | `services/employee_db.py`, `api/routes/employee_db.py` |
| 4 Setup, invites, sign-in | Built | `services/setup.py`, `services/lifecycle.py`, `services/mailer.py`, `services/workspace_settings.py`, `api/routes/setup.py`, `api/routes/onboarding.py`; web: login page, Organization → People & onboarding, Organization → Workspace |
| 5 Bulk import | Built | `services/people_import.py` (CSV, and XLSX through the standard library) |
| 6 Onboarding checklists | Built | `services/checklists.py`, `models/onboarding.py` |
| 7 Offboarding | Built | `services/offboarding.py`; web: Edit reporting → Offboard… |

Shared rules between this work and the talent pool:

- The lifecycle status lives in `EmployeeRecord.status` and is written only through `employee_db.set_status(db, employee_id, status, end_date=None)`. This work calls it through `services/lifecycle.set_status`, which does nothing until that module exists.
- Account access is `Employee.active`. People who are awaiting approval, invited or gone have `active = False`. An invited super-admin is inactive until they accept, so "active super-admin" means "activated".
- Daily check-ins skip people whose status is Onboarding or On leave, or who have a started, unfinished checklist (`lifecycle.checkins_paused`).
- Migration 12 belongs to this work, and 11 to the talent pool. Upgraded installs keep a sign-up page, behind approval. New installs are invite-only.

Email is sent only when SMTP is set in Organization → Workspace. Without it, every invitation is a link to copy. Google sign-in needs an OAuth client ID. No AI provider is used by any of this.

## Open doubts to walk through after building

- Onboarding checklists: what they are for and what each user sees, with an example.
- Guided offboarding: the same.
