import type { FactorKind, TalentRow } from "./types";

/** "overall", "free", "name", "factor:<key>" or "skill:<key>", as kept in the URL. */
export type SortKey = string;

export type SkillKind = { key: string; name: string };

export const skillKinds = (people: TalentRow[]): SkillKind[] =>
  [
    ...new Map(
      people.flatMap((p) => p.skills.map((s) => [s.key, s.name] as const)),
    ),
  ]
    .map(([key, name]) => ({ key, name }))
    .sort((a, b) => a.name.localeCompare(b.name));

/** A sort from an old link may name a factor or skill that is gone. */
export function validSort(
  sort: string | undefined,
  factors: FactorKind[],
  skills: SkillKind[],
): SortKey {
  if (!sort) return "overall";
  const [kind, key] = [sort.split(":")[0], sort.slice(sort.indexOf(":") + 1)];
  const known =
    ["free", "name"].includes(sort) ||
    (kind === "factor" && factors.some((f) => f.key === key)) ||
    (kind === "skill" && skills.some((s) => s.key === key));
  return known ? sort : "overall";
}

export const factorOf = (row: TalentRow, key: string) =>
  row.rating?.factors.find((f) => f.key === key);
export const skillOf = (row: TalentRow, key: string) =>
  row.skills.find((s) => s.key === key);

/** The number a sort orders by. null always goes last. */
function valueOf(row: TalentRow, sort: SortKey): number | null {
  if (sort === "free") return row.availability.available_hours;
  if (sort.startsWith("factor:")) {
    const factor = factorOf(row, sort.slice(7));
    return factor?.enough_data ? factor.score : null;
  }
  if (sort.startsWith("skill:")) {
    const skill = skillOf(row, sort.slice(6));
    if (!skill) return null;
    // Not scored yet: below every scored person, ordered by level.
    return skill.score ?? (skill.level ?? 0) - 10;
  }
  return row.rating?.overall ?? null;
}

export function sortPeople(people: TalentRow[], sort: SortKey): TalentRow[] {
  const byName = (a: TalentRow, b: TalentRow) => a.name.localeCompare(b.name);
  if (sort === "name") return [...people].sort(byName);
  return [...people].sort((a, b) => {
    const [x, y] = [valueOf(a, sort), valueOf(b, sort)];
    if (x === y) return byName(a, b);
    if (x === null) return 1;
    if (y === null) return -1;
    return y - x;
  });
}

export const topSkills = (row: TalentRow) =>
  [...row.skills].sort(
    (a, b) =>
      (b.score ?? -1) - (a.score ?? -1) ||
      (b.level ?? 0) - (a.level ?? 0) ||
      a.name.localeCompare(b.name),
  );
