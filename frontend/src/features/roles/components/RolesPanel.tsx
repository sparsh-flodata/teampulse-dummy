import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { KeyRound, LockKeyhole, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { Badge, FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspace, useWorkspaceMutation } from "@/features/workspace/hooks";
import { hasEverywhere } from "@/features/workspace/permissions";
import {
  createRole,
  deleteRole,
  personPermissionsQuery,
  rolesQuery,
  setPersonOverrides,
  updateRole,
  type CatalogueEntry,
  type Override,
  type Reach,
  type RoleRecord,
  type RolesCatalogue,
} from "../api";
import "./roles.css";

const ACTIONS = ["view", "create", "edit", "delete", "approve"];

/** One select per permission: no access, or a reach. */
function ReachSelect({
  entry,
  value,
  reaches,
  disabled,
  onChange,
  label,
}: {
  entry: CatalogueEntry;
  value: Reach | null;
  reaches: RolesCatalogue["reaches"];
  disabled: boolean;
  onChange: (value: Reach | null) => void;
  label: string;
}) {
  const options = entry.organisation_wide
    ? reaches.filter((r) => r.key === "everyone")
    : reaches;
  return (
    <select
      aria-label={label}
      className={"reach-select" + (value ? " granted" : "")}
      value={value ?? ""}
      disabled={disabled}
      onChange={(e) => onChange((e.target.value || null) as Reach | null)}
    >
      <option value="">—</option>
      {options.map((r) => (
        <option key={r.key} value={r.key}>
          {r.label}
        </option>
      ))}
    </select>
  );
}

function PermissionGrid({
  data,
  value,
  disabled,
  onChange,
}: {
  data: RolesCatalogue;
  value: Record<string, Reach>;
  disabled: boolean;
  onChange: (next: Record<string, Reach>) => void;
}) {
  return (
    <div className="permission-grid-scroll" role="region" tabIndex={0}>
      <table className="permission-grid">
        <thead>
          <tr>
            <th scope="col">What</th>
            {ACTIONS.map((a) => (
              <th scope="col" key={a}>
                {a[0].toUpperCase() + a.slice(1)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.catalogue.map((entry) => (
            <tr key={entry.resource}>
              <th scope="row">
                {entry.label}
                {entry.organisation_wide && <small>Organisation-wide</small>}
              </th>
              {ACTIONS.map((action) => {
                const key = `${entry.resource}.${action}`;
                if (!entry.actions.includes(action))
                  return <td key={action} className="na" />;
                return (
                  <td key={action}>
                    <ReachSelect
                      entry={entry}
                      reaches={data.reaches}
                      value={value[key] ?? null}
                      disabled={disabled}
                      label={`${entry.label}: ${action}`}
                      onChange={(reach) => {
                        const next = { ...value };
                        if (reach) next[key] = reach;
                        else delete next[key];
                        onChange(next);
                      }}
                    />
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RoleEditor({
  data,
  role,
  canEdit,
  canDelete,
  onDone,
}: {
  data: RolesCatalogue;
  role: RoleRecord | "new";
  canEdit: boolean;
  canDelete: boolean;
  onDone: (key?: string) => void;
}) {
  const fresh = role === "new";
  const [name, setName] = useState(fresh ? "" : role.name);
  const [description, setDescription] = useState(fresh ? "" : role.description);
  const [permissions, setPermissions] = useState<Record<string, Reach>>(
    fresh ? {} : role.permissions,
  );
  const [error, setError] = useState("");
  const create = useWorkspaceMutation(createRole, "Role created.");
  const update = useWorkspaceMutation(updateRole, "Role saved.");
  const remove = useWorkspaceMutation(deleteRole, "Role deleted.");
  const own = !fresh && role.key === data.mine;
  const locked = !fresh && (role.protected || own);
  const editable = canEdit && !locked;

  const run = async (action: () => Promise<unknown>) => {
    setError("");
    try {
      await action();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  return (
    <section className="panel role-editor">
      <div className="panel-heading">
        <div>
          <h2>{fresh ? "New role" : role.name}</h2>
          <p>
            {fresh
              ? "Pick what this role can do, and how far each permission reaches."
              : role.protected
                ? "Super-admins always have every permission. Only a super-admin can appoint another."
                : own
                  ? "This is your own role. Ask someone else to change it."
                  : `${role.people} ${role.people === 1 ? "person has" : "people have"} this role.`}
          </p>
        </div>
        {locked ? <LockKeyhole size={18} /> : <KeyRound size={18} />}
      </div>
      <div className="role-editor-body">
        <div className="form-grid">
          <label>
            Name
            <input
              value={name}
              disabled={!editable && !fresh}
              maxLength={80}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label>
            Description
            <input
              value={description}
              disabled={!editable && !fresh}
              maxLength={500}
              onChange={(e) => setDescription(e.target.value)}
            />
          </label>
        </div>
        <PermissionGrid
          data={data}
          value={
            !fresh && role.protected
              ? Object.fromEntries(
                  data.catalogue.flatMap((c) =>
                    c.actions.map((a) => [`${c.resource}.${a}`, "everyone"]),
                  ),
                )
              : permissions
          }
          disabled={!(fresh || editable)}
          onChange={setPermissions}
        />
        <p className="reach-legend">
          <strong>Reach:</strong> Own = their own records · Direct reports =
          people whose manager they are · All reports = everyone below them ·
          Team = their team and its sub-teams · Everyone = the whole company.
          You can only hand out permissions you hold yourself.
        </p>
        <FormError message={error} />
        <div className="role-editor-actions">
          {!fresh && canDelete && !role.protected && !role.is_default && (
            <button
              className="button small danger"
              disabled={remove.isPending}
              onClick={() =>
                run(async () => {
                  await remove.mutateAsync(role.key);
                  onDone();
                })
              }
            >
              <Trash2 size={13} />
              Delete role
            </button>
          )}
          {!fresh && editable && !role.is_default && (
            <button
              className="button small"
              disabled={update.isPending}
              onClick={() =>
                run(() =>
                  update.mutateAsync({ key: role.key, is_default: true }),
                )
              }
            >
              Make default for new people
            </button>
          )}
          {(fresh || editable) && (
            <button
              className="button primary small"
              disabled={create.isPending || update.isPending}
              onClick={() =>
                run(async () => {
                  if (fresh) {
                    const saved = await create.mutateAsync({
                      name,
                      description,
                      permissions,
                    });
                    onDone(saved.key);
                  } else {
                    await update.mutateAsync({
                      key: role.key,
                      name,
                      description,
                      permissions,
                    });
                  }
                })
              }
            >
              {fresh ? "Create role" : "Save role"}
            </button>
          )}
        </div>
      </div>
    </section>
  );
}

/** Inherit from the role, allow at a reach, or deny: one person's exceptions. */
function PersonExceptions({
  data,
  canEdit,
}: {
  data: RolesCatalogue;
  canEdit: boolean;
}) {
  const state = useWorkspace();
  const [personId, setPersonId] = useState<number | null>(null);
  const people = state.directory
    .filter((p) => p.active && p.id !== state.user.id)
    .sort((a, b) => a.name.localeCompare(b.name));
  return (
    <section className="panel person-exceptions">
      <div className="panel-heading">
        <div>
          <h2>Exceptions for one person</h2>
          <p>
            Give someone a permission their role lacks, or take one away. A
            person&apos;s exception beats their role.
          </p>
        </div>
        <ShieldCheck size={18} />
      </div>
      <div className="role-editor-body">
        <label className="person-picker">
          Person
          <select
            value={personId ?? ""}
            onChange={(e) => setPersonId(Number(e.target.value) || null)}
          >
            <option value="">Choose a person…</option>
            {people.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name} · {p.title}
              </option>
            ))}
          </select>
        </label>
        {personId && (
          <ExceptionsEditor
            key={personId}
            data={data}
            personId={personId}
            canEdit={canEdit}
          />
        )}
      </div>
    </section>
  );
}

function ExceptionsEditor({
  data,
  personId,
  canEdit,
}: {
  data: RolesCatalogue;
  personId: number;
  canEdit: boolean;
}) {
  const query = useQuery(personPermissionsQuery(personId));
  const save = useWorkspaceMutation(setPersonOverrides, "Exceptions saved.");
  const [draft, setDraft] = useState<Record<string, Override> | null>(null);
  const [error, setError] = useState("");
  if (query.error) return <FormError message={errorMessage(query.error)} />;
  if (!query.data) return <p className="muted">Loading…</p>;
  const info = query.data;
  if (info.super_admin)
    return (
      <div className="info-strip">
        <LockKeyhole size={16} />
        <p>
          {info.role_name}: super-admins always have every permission, so they
          take no exceptions.
        </p>
      </div>
    );
  const overrides = draft ?? info.overrides;
  const role = data.roles.find((r) => r.key === info.role);
  const changed = draft !== null;
  return (
    <>
      <p className="muted">
        Role: <strong>{info.role_name}</strong>. Rows show what the role gives;
        set an exception only where this person should differ.
      </p>
      <div className="permission-grid-scroll" role="region" tabIndex={0}>
        <table className="permission-grid exceptions">
          <thead>
            <tr>
              <th scope="col">Permission</th>
              <th scope="col">From role</th>
              <th scope="col">Exception</th>
            </tr>
          </thead>
          <tbody>
            {data.catalogue.flatMap((entry) =>
              entry.actions.map((action) => {
                const key = `${entry.resource}.${action}`;
                const current = overrides[key];
                const fromRole = role?.permissions[key];
                const value = !current
                  ? ""
                  : current.effect === "deny"
                    ? "deny"
                    : `allow:${current.reach}`;
                const reaches = entry.organisation_wide
                  ? data.reaches.filter((r) => r.key === "everyone")
                  : data.reaches;
                return (
                  <tr
                    key={key}
                    className={
                      current?.effect === "deny"
                        ? "denied"
                        : current
                          ? "allowed"
                          : ""
                    }
                  >
                    <th scope="row">
                      {entry.label} · {action}
                    </th>
                    <td>
                      {fromRole
                        ? data.reaches.find((r) => r.key === fromRole)?.label
                        : "—"}
                    </td>
                    <td>
                      <select
                        aria-label={`${entry.label} ${action} exception`}
                        className="reach-select"
                        value={value}
                        disabled={!canEdit}
                        onChange={(e) => {
                          const next = { ...overrides };
                          const v = e.target.value;
                          if (!v) delete next[key];
                          else if (v === "deny")
                            next[key] = { effect: "deny", reach: null };
                          else
                            next[key] = {
                              effect: "allow",
                              reach: v.slice(6) as Reach,
                            };
                          setDraft(next);
                        }}
                      >
                        <option value="">Same as role</option>
                        {reaches.map((r) => (
                          <option key={r.key} value={`allow:${r.key}`}>
                            Allow · {r.label}
                          </option>
                        ))}
                        <option value="deny">Deny</option>
                      </select>
                    </td>
                  </tr>
                );
              }),
            )}
          </tbody>
        </table>
      </div>
      <FormError message={error} />
      {canEdit && (
        <div className="role-editor-actions">
          {changed && (
            <button className="button small" onClick={() => setDraft(null)}>
              Discard changes
            </button>
          )}
          <button
            className="button primary small"
            disabled={!changed || save.isPending}
            onClick={async () => {
              setError("");
              try {
                await save.mutateAsync({ personId, overrides });
                setDraft(null);
              } catch (e) {
                setError(errorMessage(e));
              }
            }}
          >
            Save exceptions
          </button>
        </div>
      )}
    </>
  );
}

/** The role editor: a list of roles, one role's permission grid, and per-person exceptions. */
export function RolesPanel() {
  const state = useWorkspace();
  const query = useQuery(rolesQuery());
  const [selected, setSelected] = useState<string | "new" | null>(null);
  const can = (action: string) =>
    hasEverywhere(state.permissions, `roles.${action}`);
  const data = query.data;
  const current = useMemo(() => {
    if (!data) return null;
    if (selected === "new") return "new" as const;
    return (
      data.roles.find((r) => r.key === selected) ??
      data.roles.find((r) => !r.protected) ??
      data.roles[0]
    );
  }, [data, selected]);
  if (query.error) return <FormError message={errorMessage(query.error)} />;
  if (!data || !current) return <p className="muted">Loading roles…</p>;
  return (
    <div className="roles-layout">
      <section className="panel roles-list">
        <div className="panel-heading">
          <div>
            <h2>Roles</h2>
            <p>Each person has one role.</p>
          </div>
          {can("create") && (
            <button className="button small" onClick={() => setSelected("new")}>
              <Plus size={13} />
              New role
            </button>
          )}
        </div>
        <ul>
          {data.roles.map((r) => (
            <li key={r.key}>
              <button
                className={
                  current !== "new" && current.key === r.key ? "active" : ""
                }
                onClick={() => setSelected(r.key)}
              >
                <span>
                  <strong>{r.name}</strong>
                  <small>
                    {r.people} {r.people === 1 ? "person" : "people"}
                  </small>
                </span>
                {r.protected && <Badge value="Protected" tone="purple" plain />}
                {r.is_default && <Badge value="Default" tone="neutral" plain />}
              </button>
            </li>
          ))}
        </ul>
      </section>
      <RoleEditor
        key={current === "new" ? "new" : current.key}
        data={data}
        role={current}
        canEdit={can("edit")}
        canDelete={can("delete")}
        onDone={(key) => setSelected(key ?? null)}
      />
      <PersonExceptions data={data} canEdit={can("edit")} />
    </div>
  );
}
