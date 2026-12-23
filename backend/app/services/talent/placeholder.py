"""NOT the ML team's model. A small, explainable formula that answers in the same format until their package is connected
(services/talent/model.py), so the rest of the talent pool can be built and tried. Do not judge anyone by these numbers.

    skill score        the stated level sets the base (25, 42, 60, 78, 92); up to 5 points for years and 3 for use in the
                       last 12 months. With no stated level it is estimated from years and completed tasks, at most 60,
                       and is unknown when there are neither.
    technical_skill    the average of the person's three best skill scores
    experience         30 plus 7 per year, up to 100 at ten years
    on_time_delivery   the share of tasks finished by the agreed date, plus the days spent waiting on someone else
    deadline_stability the share of tasks whose date did not move, or moved by no more than those waiting days
    overall            60% capability and 40% delivery, or whichever of the two is known
    project fit        each needed skill counts 3 (required) or 1 (preferred): fully when the level is met (a stronger
                       person slightly more), partly below it, not at all when missing

A task that slipped while its waiting time is unknown is left out rather than counted against the person.
"""
from datetime import timedelta
from backend.app.services.talent.contract import (
    CONTRACT_VERSION, Candidate, Factor, MatchRequest, MatchResponse, Overall, RateRequest, RateResponse, RatingResult,
    RoleResult, SkillMatch, SkillScore,
)

VERSION = 'placeholder-1'
_BASE = {1: 25, 2: 42, 3: 60, 4: 78, 5: 92}
_LEVEL = {1: 'Beginner', 2: 'Basic', 3: 'Independent', 4: 'Advanced', 5: 'Expert'}
_WEIGHT = {'required': 3, 'preferred': 1}


def _plural(n, word):
    return f'{n} {word}' if n == 1 else f'{n} {word}s'


def _mean(values):
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def _round(value):
    return None if value is None else round(value, 1)


def _skill_scores(employee, as_of) -> dict[str, SkillScore]:
    out = {}
    for s in employee.skills:
        used = sum(s.skill in t.skills for t in employee.completed_tasks)
        if s.level:
            recent = s.last_used and (as_of - s.last_used).days <= 365
            score = _BASE[s.level] + min(s.years or 0, 5) + (3 if recent else 0)
            confidence = 0.5 + (0.3 if s.manager_confirmed else 0) + 0.04 * min(used, 5)
        elif used or s.years:
            score, confidence = 35 + 5 * min(max(used, s.years or 0), 5), 0.2 + 0.02 * min(used, 5)
        else:
            score = confidence = None
        out[s.skill] = SkillScore(skill=s.skill, score=_round(score), confidence=confidence and round(confidence, 2))
    return out


def _capability(employee, scores) -> list[Factor]:
    best = sorted((s for s in scores.values() if s.score is not None), key=lambda s: -s.score)[:3]
    levels = {s.skill: s.level for s in employee.skills}
    skill = Factor(key='technical_skill', group='capability', score=_round(_mean([s.score for s in best])),
                   confidence=round(_mean([s.confidence for s in best]), 2) if best else None,
                   reasons=[f'{_LEVEL[levels[s.skill]]} in {s.skill}' if levels[s.skill] else f'Has used {s.skill}, level not stated' for s in best]
                   or ['No skill levels recorded'])
    total, stated = employee.total_experience_years, True
    if total is None:
        total, stated = max((s.years for s in employee.skills if s.years), default=None), False
    if total is None:
        experience = Factor(key='experience', group='capability', reasons=['Years of experience not recorded'])
    else:
        experience = Factor(key='experience', group='capability', score=_round(30 + 7 * max(0, min(total, 10))), confidence=0.8 if stated else 0.4,
                            reasons=[f'{total:g} years of experience' if stated else f'At least {total:g} years, from their skills'])
    return [skill, experience]


def _delivery(employee) -> list[Factor]:
    def share(key, slipped, sentence):
        counted = good = 0
        for t in employee.completed_tasks:
            late_by = slipped(t)
            if late_by > timedelta(0) and t.days_blocked_by_others is None:
                continue
            counted += 1
            good += late_by <= timedelta(days=t.days_blocked_by_others or 0)
        if not counted:
            return Factor(key=key, group='delivery', reasons=['No completed tasks to go by'])
        return Factor(key=key, group='delivery', score=_round(100 * good / counted), confidence=round(min(counted, 20) / 20, 2),
                      reasons=[f'{good} of {_plural(counted, "task")} {sentence}'])
    return [share('on_time_delivery', lambda t: t.completed_on - t.final_due_date, 'finished on time, not counting days blocked by others'),
            share('deadline_stability', lambda t: t.final_due_date - t.first_due_date, 'kept the first agreed date')]


def rate(request: RateRequest) -> RateResponse:
    results = []
    for employee in request.employees:
        scores = _skill_scores(employee, request.as_of)
        capability, delivery = _capability(employee, scores), _delivery(employee)
        can, does = _mean([f.score for f in capability]), _mean([f.score for f in delivery])
        overall = 0.6 * can + 0.4 * does if can is not None and does is not None else can if can is not None else does
        confidence = _mean([f.confidence for f in capability + delivery])
        known = capability[0].score is not None
        results.append(RatingResult(
            employee_id=employee.employee_id, status='ok' if known else 'insufficient_data',
            overall=Overall(score=_round(overall), confidence=round(confidence, 2)) if known else Overall(),
            factors=capability + delivery, skills=list(scores.values())))
    return RateResponse(contract_version=CONTRACT_VERSION, request_id=request.request_id, model_version=VERSION, results=results)


def _candidate(employee, role, as_of) -> Candidate:
    if not role.skills or not employee.skills:
        return Candidate(employee_id=employee.employee_id, status='insufficient_data',
                         reasons=['This role lists no skills' if not role.skills else 'No skills recorded'])
    scores, levels = _skill_scores(employee, as_of), {s.skill: s.level for s in employee.skills}
    earned = possible = 0
    matches, reasons = [], []
    for need in role.skills:
        weight = _WEIGHT[need.importance]
        possible += weight
        if need.skill not in levels:
            matches.append(SkillMatch(skill=need.skill, match='missing'))
            reasons.append(f'No {need.skill} recorded')
            continue
        level, score = levels[need.skill], scores[need.skill].score
        meets = bool(level) and level >= need.min_level
        earned += weight * (0.85 + 0.15 * score / 100 if meets else 0.7 * level / need.min_level if level else 0.35)
        matches.append(SkillMatch(skill=need.skill, match='meets' if meets else 'below', score=score))
        reasons.append(f'Meets the {need.skill} level' if meets else f'Below the {need.skill} level' if level else f'Has {need.skill}, level not stated')
    confidence = _mean([scores[m.skill].confidence or 0.1 if m.skill in scores else 0.3 for m in matches])
    return Candidate(employee_id=employee.employee_id, status='ok', fit_score=_round(100 * earned / possible), confidence=round(confidence, 2),
                     skills=matches, reasons=reasons)


def match(request: MatchRequest) -> MatchResponse:
    return MatchResponse(contract_version=CONTRACT_VERSION, request_id=request.request_id, model_version=VERSION,
                         results=[RoleResult(role_id=role.role_id, candidates=[_candidate(e, role, request.as_of) for e in request.employees])
                                  for role in request.project.roles])
