# Talent model: input and output format

Draft 1.0, 2026-12-23. For the ML team: this is what TeamPulse sends to the scoring model and what it needs back.
Please change anything that does not work for you, then we both build to the agreed version.

There are two use cases, so two calls:

| Call | When TeamPulse runs it | Returns |
|---|---|---|
| `rate_employees` | A manager opens the latest status of one or more employees | An overall rating, factor scores and skill scores per person |
| `match_project` | A manager submits the document of a new project | A fit score per person, for each role in that project |

The two results are independent. Someone with an average overall rating can be the best fit for a project.

If you ship a Python package, please expose two functions that take and return plain dictionaries:

```python
def rate_employees(request: dict) -> dict: ...
def match_project(request: dict) -> dict: ...
```

If it becomes an HTTP API later, the same JSON is the request and response body.

---

## Use case 1: rate employees

### What the model receives

Lists are shortened in this example. The second person is a new joiner with little data.

```json
{
  "contract_version": "1.0",
  "request_id": "rate-0001",
  "as_of": "2026-12-23",
  "employees": [
    {
      "employee_id": 42,
      "title": "Data Analyst",
      "department": "Data Science",
      "total_experience_years": 4.5,
      "skills": [
        {
          "skill": "python",
          "level": 4,
          "years": 4,
          "last_used": "2026-12-10",
          "manager_confirmed": true
        },
        {
          "skill": "sql",
          "level": 3,
          "years": 3,
          "last_used": "2026-11-18",
          "manager_confirmed": true
        }
      ],
      "completed_tasks": [
        {
          "task_id": 190,
          "project_id": 7,
          "skills": ["python", "sql"],
          "priority": "High",
          "estimated_hours": 16,
          "first_due_date": "2026-11-16",
          "final_due_date": "2026-11-18",
          "completed_on": "2026-11-18",
          "days_blocked_by_others": 2
        }
      ]
    },
    {
      "employee_id": 57,
      "title": "Junior Analyst",
      "department": "Data Science",
      "total_experience_years": null,
      "skills": [
        {
          "skill": "python",
          "level": 2,
          "years": null,
          "last_used": null,
          "manager_confirmed": false
        }
      ],
      "completed_tasks": []
    }
  ]
}
```

### What the model returns

```json
{
  "contract_version": "1.0",
  "request_id": "rate-0001",
  "model_version": "2.3.0",
  "results": [
    {
      "employee_id": 42,
      "status": "ok",
      "overall": { "score": 78, "confidence": 0.82 },
      "factors": [
        {
          "key": "technical_skill",
          "group": "capability",
          "score": 84,
          "confidence": 0.9,
          "reasons": ["Advanced Python, used this month"]
        },
        {
          "key": "on_time_delivery",
          "group": "delivery",
          "score": 71,
          "confidence": 0.7,
          "reasons": ["Most tasks finished by the agreed date"]
        }
      ],
      "skills": [
        { "skill": "python", "score": 86, "confidence": 0.9 },
        { "skill": "sql", "score": 70, "confidence": 0.8 }
      ]
    },
    {
      "employee_id": 57,
      "status": "insufficient_data",
      "overall": { "score": null, "confidence": null },
      "factors": [
        {
          "key": "technical_skill",
          "group": "capability",
          "score": 45,
          "confidence": 0.4,
          "reasons": ["Basic Python, not confirmed by a manager"]
        },
        {
          "key": "on_time_delivery",
          "group": "delivery",
          "score": null,
          "confidence": null,
          "reasons": ["No completed tasks"]
        }
      ],
      "skills": [
        { "skill": "python", "score": 40, "confidence": 0.4 }
      ]
    }
  ]
}
```

---

## Use case 2: match people to a new project

TeamPulse reads the project document, turns it into the `project` object below, and the manager checks it.
The model does not receive the document itself.

### What the model receives

Each entry in `employees` has the same fields as in use case 1.

```json
{
  "contract_version": "1.0",
  "request_id": "match-0001",
  "as_of": "2026-12-23",
  "project": {
    "summary": "Dashboard that forecasts store demand from sales data.",
    "roles": [
      {
        "role_id": "r1",
        "title": "Data engineer",
        "people_needed": 2,
        "skills": [
          { "skill": "python", "min_level": 4, "importance": "required" },
          { "skill": "sql", "min_level": 3, "importance": "preferred" }
        ]
      }
    ]
  },
  "employees": [
    {
      "employee_id": 42,
      "title": "Data Analyst",
      "department": "Data Science",
      "total_experience_years": 4.5,
      "skills": [
        {
          "skill": "python",
          "level": 4,
          "years": 4,
          "last_used": "2026-12-10",
          "manager_confirmed": true
        },
        {
          "skill": "sql",
          "level": 3,
          "years": 3,
          "last_used": "2026-11-18",
          "manager_confirmed": true
        }
      ],
      "completed_tasks": []
    },
    {
      "employee_id": 57,
      "title": "Junior Analyst",
      "department": "Data Science",
      "total_experience_years": null,
      "skills": [
        {
          "skill": "python",
          "level": 2,
          "years": null,
          "last_used": null,
          "manager_confirmed": false
        }
      ],
      "completed_tasks": []
    }
  ]
}
```

### What the model returns

```json
{
  "contract_version": "1.0",
  "request_id": "match-0001",
  "model_version": "2.3.0",
  "results": [
    {
      "role_id": "r1",
      "candidates": [
        {
          "employee_id": 42,
          "status": "ok",
          "fit_score": 88,
          "confidence": 0.84,
          "skills": [
            { "skill": "python", "match": "meets", "score": 92 },
            { "skill": "sql", "match": "meets", "score": 80 }
          ],
          "reasons": ["Meets the required Python level"]
        },
        {
          "employee_id": 57,
          "status": "ok",
          "fit_score": 31,
          "confidence": 0.5,
          "skills": [
            { "skill": "python", "match": "below", "score": 40 },
            { "skill": "sql", "match": "missing", "score": null }
          ],
          "reasons": ["Python is below the required level"]
        }
      ]
    }
  ]
}
```

---

## When a whole call fails

Return this instead of `results`:

```json
{
  "contract_version": "1.0",
  "request_id": "match-0001",
  "model_version": "2.3.0",
  "error": { "code": "invalid_input", "message": "project.roles is empty" }
}
```

---

## Fields

### Input

| Field | Type | Meaning |
|---|---|---|
| `request_id` | text | Return it unchanged |
| `as_of` | date | Treat this as today, so a past request can be repeated |
| `employee_id` | whole number | TeamPulse's id. Return it unchanged |
| `total_experience_years` | number or null | Whole career, from the CV or HR data |
| `skills[].skill` | text | A key from one shared skill list, lowercase |
| `skills[].level` | 1 to 5 or null | 1 beginner, 2 basic, 3 works independently, 4 advanced, 5 expert |
| `skills[].years` | number or null | Years using this skill |
| `skills[].last_used` | date or null | Last completed task that needed this skill |
| `skills[].manager_confirmed` | true or false | False means only the employee or their CV says so |
| `completed_tasks` | list | Tasks completed in the last 12 months |
| `priority` | text | `Low`, `Medium`, `High` or `Urgent` |
| `estimated_hours` | number | Estimate, not time actually spent |
| `first_due_date` | date | The date first agreed with this person |
| `final_due_date` | date | The last agreed date, after any changes |
| `completed_on` | date | The day the person finished it. Waiting for a reviewer is not included |
| `days_blocked_by_others` | number or null | Days the task waited on someone else. Do not count these against the person |
| `roles[].people_needed` | whole number | How many people this role needs |
| `importance` | text | `required` or `preferred` |

### Output

| Field | Type | Meaning |
|---|---|---|
| `model_version` | text | Change it whenever scores could change |
| `status` | text | `ok`, `insufficient_data` or `error`, per person |
| `score`, `fit_score` | 0 to 100 or null | Higher is better |
| `confidence` | 0 to 1 or null | How sure the model is |
| `factors[].key` | text | Fixed name of the factor |
| `factors[].group` | text | `capability` or `delivery`. TeamPulse uses it to decide who may see the factor |
| `skills[].match` | text | `meets`, `below` or `missing` |
| `reasons` | list of text | Short and factual. Can be empty |

---

## Rules

1. Unknown is `null`, never `0`, in both directions.
2. Return every employee we send, and in use case 2 every employee for every role, not only the top 10.
   Managers filter by team and availability afterwards.
3. Leave availability out of all scores. TeamPulse shows it separately.
4. The factor keys above are examples. You choose the list, but a key must never change its meaning.
5. New fields may be added in a later 1.x version. Removing or renaming a field needs version 2.0.
6. TeamPulse sends no names, emails, age or gender.

## Data TeamPulse does not have yet

| Data | State |
|---|---|
| Skill level, years, confirmation | Being added. Today skills are plain text without levels |
| `total_experience_years` | Being added, from CVs or HR data |
| `days_blocked_by_others` | `null` until TeamPulse records when a blocker was resolved |
| Hours actually spent on a task | Not recorded, so estimate accuracy in hours cannot be scored |
| Communication, leadership, teamwork | No data, so please do not return factors for these |

## Questions for the ML team

1. What is the final list of factor keys, and what does each one mean?
2. Which input fields are required, and is anything missing?
3. Which skills does the model know, and what happens with a skill it does not know?
4. Does the same input always give the same scores? TeamPulse saves scores and reuses them until the input changes.
5. How long does a call take for 100 employees? Under 20 seconds lets us answer directly in Google Chat.
6. Which Python version, memory and (if any) GPU does the package need?
7. What data was the model trained on, and has it been checked for unfair differences between groups of people?
