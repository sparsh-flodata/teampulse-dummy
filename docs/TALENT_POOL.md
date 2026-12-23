# Talent pool

Managers see what each person can do and whether they have room, and find the best people for a new project from its
document. Decided 2026-12-23. The scoring model comes from the ML team; its JSON is in `TALENT_MODEL_CONTRACT.md`.

## Decisions

1. **Two separate scores.** The *employee rating* (overall, plus factors) does not depend on a project. The *project
   fit* is for one role in one project.
2. **Ratings measure capability and delivery.** Delays caused by someone else's blocked work do not count against a person,
   and neither does a task that was already late when they took it over, a date they never agreed to, or waiting for a reviewer.
3. **Who sees what**

   | | Skills and skill scores | Factors and overall rating | Project fit |
   |---|---|---|---|
   | The person | yes | **no** | no |
   | Managers above them, and administrators | yes | yes | yes |
   | Other managers | no | no | yes, plus name, title, team and availability |

   For someone outside the viewer's line, the fit is a number only: no confidence, skill breakdown or reasons. The viewer's own row has no fit.
   Nobody sees their own rating unless their role gives `ratings.view` at reach *own* or *everyone*; a company changes
   this in the role editor.
4. **Skills** are read from a CV or HR data first, corrected by the employee, and confirmed by their manager. An
   employee's later change to a confirmed skill removes the confirmation.
5. **Group chat may only suggest a skill.** The suggestion goes to the person's own DM with the bot, never to the space
   it came from, and counts only once accepted. Chat never affects delivery factors.
6. **Little history:** delivery factors read "Not enough data" until 5 tasks were completed in the last 12 months, and the
   overall rating is marked as based on limited data.
7. **Availability is never part of a score.** It is shown beside it and can be filtered on. It covers the next five
   workdays; when someone's part in a project ends is left for later.
8. **The model runs when a manager asks.** A saved rating is reused while its input and the model version are the same.
9. **Project documents** are read by the configured AI provider into a list of roles and skills. The manager corrects the
   list before matching. The list is kept, the file is not. Neither documents nor CVs go to LangSmith or to a log.
10. **Matching covers everyone active.** A manager can filter by team and availability across the company, and by a single
    factor only for people whose rating they may see.
11. **Approval:** putting someone on a project (from matching, as a member, or by assigning a task) needs their own
    manager's approval. Not needed when the person is anywhere below the requester in the reporting line, is already on
    the project, or the requester is an administrator. With no manager, any administrator decides. When the person moves to another manager, the open request moves too.
12. The whole flow works in Google Chat and on the website, on the same services.
13. The model suggests and the manager decides. Nobody is added to a project by a score alone.

## Permissions

`skills` (view, edit, approve), `ratings` (view) and `matching` (create, organisation-wide). Defaults: managers get skills
view and approve and ratings view for all reports, plus matching; employees view and edit their own skills.

## Code map: one owner per file

Everything is synchronous unless marked *async*. Service functions do not commit unless marked *commits*. A route or Chat
handler commits. Errors are `HTTPException` with a plain sentence. Import other talent modules inside functions.

| Area | Files |
|---|---|
| Shared (done) | `models/talent.py`, `services/talent/contract.py`, `services/talent/documents.py`, permissions, migration 11 |
| **A** Skills, CVs, employee database | `services/talent/skills.py`, `services/talent/cv.py`, `services/employee_db.py`, `api/routes/skills.py`, `api/routes/employee_db.py` |
| **B** Ratings | `services/talent/inputs.py`, `model.py`, `placeholder.py`, `ratings.py`, `availability.py`, `api/routes/talent.py`, `talent_model/`, `compose.talent.yaml` |
| **C** Matching | `services/talent/needs.py`, `matching.py`, `api/routes/matching.py` |
| **D** Approval | `services/talent/staffing.py`, `api/routes/staffing.py`, `services/work.py`, `services/projects.py`, `api/routes/projects.py`, `api/routes/work.py` |
| **E** Google Chat | `services/talent/chat.py`, small hooks in `intent.py`, `manager_chat.py`, `proactive.py`, `integrations.py` |
| **F** Web: talent pool | `features/talent/`, `features/employee-db/`, `routes/_app/talent.tsx`, `routes/_app/match.tsx`, navigation, sidebar, profile page |
| **G** Web: matching | `features/matching/`, the link in `CreateProjectForm.tsx` |

### Service functions

```python
# skills.py (A)
skill_key(name) -> str                                  # 'Spatial  SQL' -> 'spatial sql'
get_skill(db, name, create=False) -> Skill | None
employee_skills(db, employee_id) -> list[dict]          # EmployeeSkillView, below
set_skill(db, actor, employee_id, name, level=None, years=None, source='employee') -> EmployeeSkill
remove_skill(db, actor, employee_id, skill_id) -> None
confirm_skill(db, actor, employee_id, skill_id, level=None, years=None, seen=None) -> EmployeeSkill
suggest_skill(db, employee_id, name, source='chat', source_ref='') -> SkillSuggestion | None   # tells the person in their DM
decide_suggestion(db, user, suggestion_id, accept, level=None, years=None) -> SkillSuggestion
backfill(db) -> int                                     # Employee.skills text -> rows with level None, source 'legacy'; safe to repeat
# cv.py (A)
async read_cv(filename, content_type, data) -> dict     # {'skills': [{name, level, years}], 'total_experience_years'}; saves nothing
# services/employee_db.py (A)
STATUSES = ('Awaiting approval', 'Invited', 'Onboarding', 'Active', 'On leave', 'Left')
set_status(db, employee_id, status, end_date=None) -> EmployeeRecord
                                                        # the only code that writes the status; 422 for an unknown one.
                                                        # end_date is stored when given, else the stored one stays
status_of(db, employee_id) -> str                       # 'Active' when there is no record

# availability.py (B)
availability(db, person) -> dict                        # {state, available_hours, confirmed, projects, open_tasks}
# model.py (B)
rate(request: RateRequest) -> RateResponse              # TALENT_MODEL_URL when set, else the placeholder; raises ModelUnavailable
match(request: MatchRequest) -> MatchResponse
is_placeholder() -> bool
# inputs.py (B)
employees_input(db, people) -> list[EmployeeIn]
# ratings.py (B)
can_see_rating(db, viewer, employee_id) -> bool
talent_rows(db, viewer, people=None, force=False) -> list[dict]     # TalentRow; commits new ratings
# needs.py (C)
async read_needs(text, known_skills=()) -> tuple[str, ProjectNeeds]   # (title, needs); both empty when the AI can't read it
# matching.py (C)
async create_match(db, user, title='', text='', filename='', content_type='', data=None) -> ProjectMatch
update_needs(db, user, match_id, title, needs: ProjectNeeds) -> ProjectMatch
run_match(db, user, match_id) -> ProjectMatch
match_view(db, user, match_id, role_id=None, team_ids=None, available_only=False, factor=None, min_score=None) -> dict  # MatchView
select_people(db, user, match_id, picks, project_id=None, project=None) -> dict   # picks: [{'role_id', 'employee_id'}]
list_matches(db, user) -> list[dict]                    # what GET /matches returns
# staffing.py (D)
needs_approval(db, actor, person, project) -> bool
add_or_request(db, actor, person, project, work=None, match_id=None, role_title='', note='') -> dict
                                                        # {'status': 'added' | 'requested' | 'already', 'request_id': int | None}
decide(db, user, request_id, approve, note='') -> StaffingRequest
cancel(db, user, request_id) -> StaffingRequest
inbox(db, user) -> dict                                 # {'to_decide': [StaffingView], 'mine': [StaffingView]}
# chat.py (E)
queue_approval(db, request) -> None                     # DM card with Approve and Decline, called by staffing
queue_suggestion(db, suggestion) -> None                # DM card with Add and Dismiss, called by skills
```

### API (all under `/api`; files are sent as base64 in JSON, at most 10 MB)

| Method and path | Body | Returns |
|---|---|---|
| GET `/skills` | | `[{id, key, name}]` |
| GET `/people/{id}/skills` | | `{employee_id, skills: [EmployeeSkillView], suggestions: [{id, skill_id, name}], can_edit, can_confirm}` (suggestions: own only) |
| POST `/people/{id}/skills` | `{name, level, years}` | as GET |
| PATCH, DELETE `/people/{id}/skills/{skill_id}` | `{level, years}` | as GET |
| POST `/people/{id}/skills/{skill_id}/confirm` | `{level?, years?, seen_level, seen_years}` | as GET; 409 when the skill changed since it was shown |
| POST `/skill-suggestions/{id}/decide` | `{accept, level?, years?}` | `{status}` |
| POST `/people/{id}/cv` | `{filename, content_type, data}` | what was read, plus `can_set_experience`; nothing saved |
| POST `/people/{id}/cv/apply` | `{skills: [{name, level, years}], total_experience_years}` | as GET skills |
| GET, PATCH `/people/{id}/record` | the fields the caller may edit | `{fields, custom: [{field_id, label, kind, options, tier, value}], can_edit}` with only the tiers the caller may see |
| GET, POST `/custom-fields`, PATCH `/custom-fields/{id}` | `{label, kind, options, tier}`, `{archived}` | the list |
| GET `/talent` | `?team_ids=&state=&q=&refresh=` | `{people: [TalentRow], factors: [{key, label, group}], model: {version, placeholder}}` |
| GET `/people/{id}/talent` | | one TalentRow; `rating` is null when the viewer may not see it |
| POST `/matches` | `{title?, text?, filename?, content_type?, data?}` | MatchView (Draft) |
| GET `/matches` | | `[{id, title, status, created_at, project_id}]` |
| GET `/matches/{id}` | `?role_id=&team_ids=&available_only=&factor=&min_score=` | MatchView |
| PATCH `/matches/{id}` | `{title, needs}` | MatchView (Draft) |
| POST `/matches/{id}/run` | | MatchView |
| POST `/matches/{id}/select` | `{picks, project_id?}` or `{picks, project: {name, description, team_id}}` | `{project_id, added: [ids], requested: [ids]}` |
| GET `/staffing-requests` | | `{to_decide, mine}` |
| POST `/staffing-requests/{id}/decide` | `{approve, note}` | StaffingView |
| POST `/staffing-requests/{id}/cancel` | | StaffingView |

```
EmployeeSkillView  {skill_id, key, name, level, years, source, manager_confirmed, last_used, completed_tasks}
TalentRow          {employee_id, name, title, team_id, availability: {state, available_hours, confirmed, projects, open_tasks},
                    skills: [EmployeeSkillView + {score}],
                    rating: null | {overall, confidence, limited, rated_at, model_version, completed_tasks,
                                    factors: [{key, label, group, score, confidence, reasons, enough_data}]}}
MatchView          {id, title, status, source_name, project_id, model_version, placeholder, note, needs: ProjectNeeds,
                    factors: [{key, label, group}],
                    roles: [{role_id, title, people_needed, candidates: [{employee_id, name, title, team_id, fit_score, confidence,
                             in_line, needs_approval, availability, skills: [{skill, match, score}] | null, reasons: [...] | null,
                             factor_score}]}]}
StaffingView       {id, status, requester_id, requester_name, employee_id, employee_name, approver_id, approver_name, project_id,
                    project_name, work_item_id, work_title, role_title, note, decision_note, created_at, decided_at, can_decide, can_cancel}
```

### Matching, in detail (C)

- `create_match` takes the file as bytes in `data`; the route decodes the base64. A title alone is enough for an empty draft.
- `note` is a sentence to show above the needs: no skills were found (also when the AI provider is off or failed), or some roles have none. Usually empty.
- Role ids are given again (r1, r2...) whenever needs are saved, so use the ones in the answer. A role without skills gets no candidates.
- `factors` in MatchView lists the needed skills (group `skill`) and then the rating factors the viewer may see.
- With `factor`, only people whose rating the viewer may see are returned, highest `factor_score` first, and `min_score` applies to that
  score. Without it, `min_score` applies to the fit, best fit first. `team_ids` may be repeated or comma-separated.
- `in_line` means below the viewer in the reporting line. `skills` is null for the limited view, so test that and not `in_line`.
- `select` is safe to repeat. With neither `project_id` nor `project` it uses the project this match already has.
  People already on the project come back in `added`.
