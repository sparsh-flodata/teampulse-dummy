import { queryOptions } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/query-keys";
import type {
  Forgotten,
  KnowledgeSpace,
  KnowledgeStatus,
  PersonKept,
} from "./types";

// Every endpoint needs knowledge.approve (administrators); the server enforces it.

export const knowledgeStatusQuery = () =>
  queryOptions({
    queryKey: queryKeys.knowledgeStatus,
    queryFn: () => api.get<KnowledgeStatus>("/knowledge/status"),
  });

export const knowledgeSpacesQuery = () =>
  queryOptions({
    queryKey: queryKeys.knowledgeSpaces,
    queryFn: () => api.get<KnowledgeSpace[]>("/knowledge/spaces"),
    // Delivery state changes on the server (Google subscribes, renews, fails).
    refetchInterval: 60_000,
  });

export const decideSpace = ({
  id,
  approve,
  note,
}: {
  id: number;
  approve: boolean;
  note: string;
}) =>
  api.post<KnowledgeSpace>(`/knowledge/spaces/${id}/decision`, {
    approve,
    note,
  });

export const stopSpace = ({ id, note }: { id: number; note: string }) =>
  api.post<KnowledgeSpace>(`/knowledge/spaces/${id}/stop`, { note });

/** What deleting one person's recorded messages would remove. */
export const personKeptQuery = (employeeId: number) =>
  queryOptions({
    queryKey: queryKeys.knowledgePerson(employeeId),
    queryFn: () => api.get<PersonKept>(`/knowledge/people/${employeeId}`),
  });

export const forgetPerson = (employeeId: number) =>
  api.post<Forgotten>(`/knowledge/people/${employeeId}/forget`);
