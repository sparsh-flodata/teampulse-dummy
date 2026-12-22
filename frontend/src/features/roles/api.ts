import { queryOptions } from "@tanstack/react-query";
import { api } from "@/lib/api/client";

export type Reach = "own" | "direct" | "reports" | "team" | "everyone";

export type CatalogueEntry = {
  resource: string;
  label: string;
  actions: string[];
  organisation_wide: boolean;
};

export type RoleRecord = {
  key: string;
  name: string;
  description: string;
  protected: boolean;
  is_default: boolean;
  people: number;
  permissions: Record<string, Reach>;
};

export type RolesCatalogue = {
  catalogue: CatalogueEntry[];
  reaches: { key: Reach; label: string }[];
  roles: RoleRecord[];
  mine: string;
  super_admin: boolean;
};

export type Override = { effect: "allow" | "deny"; reach: Reach | null };

export type PersonPermissions = {
  person_id: number;
  role: string;
  role_name: string;
  super_admin: boolean;
  overrides: Record<string, Override>;
  effective: Record<string, Reach>;
};

export const rolesQuery = () =>
  queryOptions({
    queryKey: ["roles"] as const,
    queryFn: () => api.get<RolesCatalogue>("/roles"),
  });

export const personPermissionsQuery = (personId: number) =>
  queryOptions({
    queryKey: ["employees", personId, "permissions"] as const,
    queryFn: () =>
      api.get<PersonPermissions>(`/employees/${personId}/permissions`),
  });

export type RoleInput = {
  name: string;
  description: string;
  permissions: Record<string, Reach>;
};

export const createRole = (body: RoleInput) =>
  api.post<RoleRecord>("/roles", body);

export const updateRole = ({
  key,
  ...body
}: Partial<RoleInput> & { key: string; is_default?: true }) =>
  api.patch<RoleRecord>(`/roles/${key}`, body);

export const deleteRole = (key: string) => api.delete(`/roles/${key}`);

export const setPersonOverrides = ({
  personId,
  overrides,
}: {
  personId: number;
  overrides: Record<string, Override>;
}) =>
  api.post<PersonPermissions>(`/employees/${personId}/permissions`, {
    overrides,
  });
