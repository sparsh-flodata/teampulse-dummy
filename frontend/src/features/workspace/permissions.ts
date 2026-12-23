import type { Permissions } from "./types";

/** UX-only permission checks. The backend enforces every permission. */
export const reachOf = (permissions: Permissions, key: string) =>
  permissions[key] ?? null;

export const hasEverywhere = (permissions: Permissions, key: string) =>
  reachOf(permissions, key) === "everyone";

/** Reaches other people, not only the person themselves. */
export const beyondOwn = (permissions: Permissions, key: string) =>
  ![null, "own"].includes(reachOf(permissions, key));
