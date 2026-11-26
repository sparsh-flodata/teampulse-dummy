# Google Chat actions plan

Google Chat is the main interface; the website is for observability only. This is the list of things
managers and employees should be able to ask or do in chat, the build order, and a test scenario for each.
Edit freely before building: add, remove, reword, move between phases.

**Legend**
- Status: ✅ works today · 🔧 exists, needs improving · 🆕 new
- Engine: **R** = from records, no AI tokens · **AI** = Gemini · **BTN** = card button
- Anything that changes data or messages other people shows a preview with **Confirm** first.

**Decisions so far**
- Project ping (button or words) goes to **every member with pending tasks in that project**, whoever asks (managers and admins).
- Morning brief goes to **admins and managers, 9:30 IST, Monday to Friday**. Each person can change the time or turn it off.

Test people: Ujjwal (admin, founder), Nitish Kumar (manager), Sparsh (admin), Pratham and Rohit Singh (employees).
Example task and project codes come from the current test data (`#ARI` Atlas Retail Intelligence, `#196`, `#205`, …).

---

## Build order

| Phase | Groups | Why first |
|---|---|---|
| **1** | A Morning brief · B Projects · D Pings · E Deadlines, plus 84 (help), 96 (typos), 97 (thanks/ok) | Exactly what Ujjwal and Nitish need every day: project progress, who has pending/overdue work, ping a project |
| **2** | C People and team · F My own work · H Dependencies | Drill-downs and the employee side |
| **3** | G Managers acting on team work · I Settings · J Safety and edge cases | Changes to other people's work and polish |

After each phase: you test with the scenarios below, then I continue.

**Progress:** Phase 1 built 2026-11-26 (backend/app/services/manager_chat.py, briefing.py). Not built yet in Phase 1: 9 (employee brief, by decision). Phases 2 and 3: not started.

---

## Phase 1

### A. Morning brief (automatic, R)

| # | What | Example message / trigger | Expected reply | Status |
|---|---|---|---|---|
| 1 | Project progress, worst first | 9:30 weekday, or `brief` | Card: each project with ▰▰▱ %, open count, 🔴 overdue count; most overdue project first | 🆕 |
| 2 | Members with pending tasks | same | Per project: people with pending tasks, 🔴 overdue / 🟢 on time | 🆕 |
| 3 | Ping button per project | same | **Ping Atlas Retail…** button under each project that has pending work | 🆕 |
| 4 | Since yesterday | same | Short "Since yesterday": ✅ completed, 🔴 newly overdue, ⛔ new blockers | 🆕 |
| 5 | Due today / tomorrow | same | "📅 Due today" and "📅 Due tomorrow" lists | 🆕 |
| 6 | Blocking dependencies | same | "⛔ Blocked" list: task, who it waits on, days waiting | 🆕 |
| 7 | Brief on demand | `brief`, "morning summary", "give me the summary" | The same brief, right away | 🆕 |
| 8 | Turn on / off / time | `brief off`, `brief on`, `brief at 9:00` | "Morning brief off." / "Morning brief at 9:00 on weekdays." | 🆕 |
| 9 | Employee brief | (Phase 1 decision: managers/admins only) | Not sent to employees unless you change the decision | 🆕 |
| 10 | Monday weekly | Monday's brief | Adds "Last week": completed vs planned, hours done | 🆕 |

### B. Projects (R)

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 11 | One project's status | `status of #ari`, "how is atlas going" | Project card: %, counts, needs attention, who is on it, **Ping** button | ✅ |
| 12 | All projects | "all projects", "projects overview", "project status" | One row per project: %, open, 🔴 overdue, **Ping** button each | 🆕 |
| 13 | Projects behind | "which projects are behind", "at risk projects" | Only projects with overdue or blocked work, worst first | 🆕 |
| 14 | Who works on a project | "who is working on atlas" | People with tasks in it: open / overdue counts | 🆕 |
| 15 | What's left | "what's left in atlas", "open tasks in #ari" | Open tasks, overdue first | 🆕 |
| 16 | Done this week | "what got done in atlas this week" | Tasks completed in the last 7 days | 🆕 |
| 17 | Due soon in project | "what's due in atlas this week" | Tasks due in the next 7 days | 🆕 |
| 18 | Finish estimate | "when will atlas finish" | Last due date, hours remaining, overdue count ("estimate, not a promise") | 🆕 |
| 19 | Compare projects | "compare projects" | Aligned table: project · % · open · overdue | 🆕 |
| 20 | Blocked in project | "blocked tasks in atlas" | Blocked / partially blocked tasks with what they wait on | 🆕 |
| 21 | Unassigned in project | "unassigned tasks in atlas" | Tasks with no owner | 🆕 |
| 22 | Project card buttons | any project card | **Ping project** · **Overdue only** · **People** | 🔧 |

### D. Pings and follow-ups (R + BTN, preview first)

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 35 | Ping project button | tap **Ping Atlas Retail…** | Preview: "Ask 6 people for an update on Atlas Retail: Pratham (2 pending, 1 overdue), …" + **Send** / **Cancel** | 🆕 |
| 36 | Ping project in words | "ask update for Atlas project from the team", "ping the atlas team", "get updates on #ari" | Same preview as 35 | 🆕 |
| 37 | Ping all overdue | "ping everyone with overdue tasks" | Preview of all people with overdue tasks (in your scope) + Send | 🆕 |
| 38 | Ping one person about one task | "ping Pratham about #196" | Preview: message to Pratham about that task + Send | 🆕 |
| 39 | Nudge one person | "nudge Rohit", "ask Rohit for an update" | Preview listing Rohit's pending tasks + Send | 🔧 |
| 40 | Ping about due tomorrow | "ping the team about tasks due tomorrow" | Preview of owners with tasks due tomorrow + Send | 🆕 |
| 41 | Ask a person (AI) | "ask Pratham for an update on the analytics mapping" | AI draft + Confirm | ✅ |
| 42 | Preview shows skips | any ping | "Skipped: Kush (not on Google Chat yet), Raj (already asked today)" | 🆕 |
| 43 | Duplicate guard | ping the same project twice in an hour | Second time: those people listed as "already asked" | 🆕 |
| 44 | Ping status | "who replied to my ping", "ping status" | Per person: replied ✅ / waiting ⏳, with time | 🆕 |
| 45 | Replies back to manager | Pratham answers the ping | Manager gets "Pratham replied about Atlas: …" | 🆕 |
| 46 | Remind me | "remind me tomorrow about #196" | "I'll remind you tomorrow at 9:30." Then a reminder message next day | 🆕 |
| 47 | Employee pings dependency | Rohit: "ask Pratham about the analytics mapping" | Allowed (Rohit's task depends on Pratham) | ✅ |
| 48 | Custom ping text | "ping atlas team: please update before 5pm" | Preview with that exact text + Send | 🆕 |

What the pinged person receives (Google Chat DM):
> 👋 *Nitish* asked for an update on `Atlas Retail Intelligence` #ARI.
> Your pending tasks there:
> 🔴 `Record client feedback…` #81 · Overdue 20d · ▰▰▰▰▱ 80% · 📅 4 Nov
> Reply in your own words, e.g. "#81 is 90% done, 2h left".

### E. Deadlines (R)

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 49 | Due today / tomorrow / week | "due today", "what's due tomorrow", "due this week" | Tasks due in that window (yours, plus your team's if manager) | 🆕 |
| 50 | Overdue | "overdue", "what's late" | Needs-attention list | ✅ |
| 51 | Overdue in a project | "overdue in atlas" | Only that project's overdue tasks | 🆕 |
| 52 | Next week for team | "what's due next week for the team" | Team tasks due next week, by person | 🆕 |
| 53 | Most overdue | "most overdue task" | The single worst task with owner and days late | 🆕 |
| 54 | Month deadlines | "deadlines this month" | Dated list grouped by week | 🆕 |
| 55 | Markers | any reply | 📅 before dates, ⏱️ before hours, names as chips, #codes | ✅ |

Also in Phase 1: **84** `help` lists the new commands · **96** typos ("staus", "overdu", "breif") still work · **97** "thanks", "ok", "👍" get a short reply with no AI call.

---

## Phase 2

### C. People and team (R)

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 23 | Team status | `team status` | Team card (chosen layout) | ✅ |
| 24 | One person | "how is Pratham doing", "status of pratham" | Person card: counts, overdue, open tasks, **Ping** | 🆕 |
| 25 | Person's current work | "what is Pratham working on" | In-progress tasks only | 🆕 |
| 26 | Workload ranking | "who has the most pending work" | People sorted by remaining hours | 🆕 |
| 27 | Who is free | "who is free", "who has no tasks" | People in scope with no open tasks | 🆕 |
| 28 | Who is overdue | "who is overdue" | People with overdue tasks and how many | 🆕 |
| 29 | Stale updates | "who hasn't updated in 3 days" | People whose open tasks weren't confirmed in N days | 🆕 |
| 30 | Completed recently | "who completed tasks today", "this week" | People and tasks completed | 🆕 |
| 31 | Team workload | "team workload" | Hours remaining per person, ▰ bars | 🆕 |
| 32 | Open a person | **Open** button | That person's tasks | ✅ |
| 33 | Person buttons | person card | **Ping** · **Overdue only** | 🆕 |
| 34 | My reports | "who reports to me" | Direct and indirect reports | 🆕 |

### F. My own work

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 56 | Progress update | "#190 60% done, 4h left" | Saved, with `undo` | ✅ |
| 57 | Done | "#190 done" | Marked complete, with `undo` | ✅ |
| 58 | Undo | `undo` | Last automatic update reversed | ✅ |
| 59 | Create task | "add a task in atlas called X due Friday 6h" | Draft + Confirm | ✅ |
| 60 | Move date | "move #207 to 5 Dec" | Draft + Confirm (asks for a reason if missing) | ✅ |
| 61 | Record blocker | "#200 is waiting on Pratham for the data" | Dependency draft + Confirm | ✅ |
| 62 | Attach file/link | send a file or link with "#190" | Attached to the task | ✅ |
| 63 | Voice note | send a voice note | Transcribed, handled like text | ✅ |
| 64 | Start task | "start #190" | Status → In Progress | 🆕 |
| 65 | My tasks | "my tasks" | Personal status card | ✅ |
| 66 | What next | "what should I work on next" | Top 3: overdue first, then soonest due, then priority | 🆕 |
| 67 | My week | "my week" | Due this week + hours remaining vs available | 🆕 |
| 68 | Submit for review | "submit #205 for review" | Status → Awaiting Verification; manager notified | 🆕 |
| 69 | Note | "note on #190: waiting for client data" | Note saved on the task | 🆕 |

### H. Dependencies and blockers (R)

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 77 | Team blockers | "what's blocking the team", "blockers" | Open dependencies: task, waits on, days waiting | 🆕 |
| 78 | Person's blockers | "what is Pratham waiting on" | Pratham's open dependencies | 🆕 |
| 79 | Waiting on me | "who is waiting on me" | Dependencies where I'm the owner | 🆕 |
| 80 | Project dependencies | "dependencies in atlas" | Open dependencies in that project | 🆕 |
| 81 | Deliver dependency | "mark the vendor API dependency delivered" | Confirm, then status → Delivered; requester notified | 🆕 |
| 82 | Ping the blocker | "ping whoever is blocking #196" | Preview to the dependency owner + Send | 🆕 |

---

## Phase 3

### G. Managers acting on team work (Confirm first)

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 70 | Verify | "verify #205", "approve #205" | Awaiting Verification → Completed; owner notified | 🆕 |
| 71 | Extend | "extend #196 by 2 days", **Extend +2d** button | New due date, reason "Extended by manager" | 🆕 |
| 72 | Reassign | "reassign #196 to Rohit" | Owner changed; both notified | 🆕 |
| 73 | Priority | "make #196 urgent" | Priority → Urgent | 🆕 |
| 74 | Assign new task | "assign Pratham a task in atlas called X, due Friday, 6h" | Draft + Confirm; Pratham notified | 🆕 |
| 75 | Flag risk | "flag #196 at risk" | Risk flag on | 🆕 |
| 76 | Row buttons | overdue rows in cards | **Ping** · **Extend +2d** · **Open** | 🆕 |

### I. Settings

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 83 | Pause / resume check-ins | `pause`, `resume` | Paused until tomorrow / back on | ✅ |
| 84 | Help | `help`, "what can you do" | Commands list incl. new ones (built in Phase 1) | 🔧 |
| 85 | Card layout | `layout`, `layout people` | Layout list / chosen | ✅ |
| 86 | Brief time | `brief at 9:00` | Saved (built in Phase 1 with #8) | 🆕 |
| 87 | Mute pings | "mute pings until Monday" (employee) | Pings held until then; senders see "muted" in preview | 🆕 |
| 88 | What can you do | "what can you do" | Same as help | ✅ |

### J. Safety and edge cases

| # | What | Example message | Expected reply | Status |
|---|---|---|---|---|
| 89 | Off-topic | "write a poem", "what's the weather" | "I can help with projects, tasks and updates." | 🆕 |
| 90 | Visibility | Pratham: "status of rohit" | Only what Pratham can already see, else "not in your view" | 🆕 |
| 91 | Employee project ping | Pratham: "ping the atlas team" | Explains the rule; offers to ping his dependency owners | 🆕 |
| 92 | Group space | bot in a shared space | Declines to discuss work | ✅ |
| 93 | Ambiguous person | "ping Rohit" (2 Rohits) | Buttons: **Rohit Singh** · **Rohit Kumar** | 🆕 |
| 94 | Unknown name | "status of atlantis" | "No project called that. Did you mean `Atlas Retail Intelligence` #ARI?" | 🆕 |
| 95 | Double click / retry | tap Send twice | Applied once, "Already sent" | ✅ |
| 96 | Typos | "staus", "overdu", "breif" | Understood (built in Phase 1) | 🆕 |
| 97 | Small talk | "thanks", "ok", "👍" | Short reply, no AI call (built in Phase 1) | 🆕 |
| 98 | Date words | "due tomorrow", "next Friday", "EOD" | Understood in rule-based commands | 🆕 |
| 99 | Big teams | team of 50 | Collapsed sections, never over Chat's 32 KB limit | 🆕 |
| 100 | Not on Google Chat | ping includes someone who never added the app | Listed as "not on Google Chat yet"; still gets the in-app request | 🆕 |
