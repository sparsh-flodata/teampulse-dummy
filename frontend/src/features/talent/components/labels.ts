export const yearsLabel = (years: number | null) =>
  years === null
    ? "Years not stated"
    : years < 1
      ? "Under a year"
      : `${years} ${years === 1 ? "year" : "years"}`;

export const lastUsed = (date: string | null) =>
  date === null
    ? "No finished task yet"
    : "Last used " +
      new Date(date + "T12:00:00").toLocaleDateString("en-IN", {
        month: "short",
        year: "numeric",
      });

/** The API sends UTC times, with or without the Z. */
export const dateTime = (stamp: string) =>
  new Date(/Z|[+-]\d\d:\d\d$/.test(stamp) ? stamp : stamp + "Z").toLocaleString(
    "en-IN",
    {
      day: "numeric",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    },
  );
