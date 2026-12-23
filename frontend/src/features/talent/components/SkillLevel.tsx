import { levelLabel } from "../api";

/** Five steps and the word, so the level never depends on colour or counting. */
export function SkillLevel({ level }: { level: number | null }) {
  return (
    <span className="skill-level">
      <span className="skill-level-steps" aria-hidden="true">
        {[1, 2, 3, 4, 5].map((n) => (
          <i key={n} className={level !== null && n <= level ? "on" : ""} />
        ))}
      </span>
      {level === null ? "Level not stated" : levelLabel(level)}
    </span>
  );
}
