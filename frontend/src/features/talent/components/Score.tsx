/** A score out of 100 with a thin bar. The bar has one colour on purpose: a low number is not an alarm. */
export function Score({
  label,
  value,
  empty = "Not scored",
}: {
  /** What is scored, for screen readers. */
  label: string;
  value: number | null;
  empty?: string;
}) {
  if (value === null) return <span className="score is-empty">{empty}</span>;
  const shown = Math.round(value);
  return (
    <span className="score">
      <span className="score-value" aria-hidden="true">
        <strong>{shown}</strong>/100
      </span>
      <span
        className="score-bar"
        role="img"
        aria-label={`${label}: ${shown} out of 100`}
      >
        <i style={{ width: `${shown}%` }} />
      </span>
    </span>
  );
}

export const confidenceLabel = (value: number | null) =>
  value === null
    ? "Confidence unknown"
    : `${Math.round(value * 100)}% confidence`;
