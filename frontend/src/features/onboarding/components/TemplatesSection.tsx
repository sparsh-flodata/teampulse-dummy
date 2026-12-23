import { useState } from "react";
import { ClipboardList, Plus, Trash2 } from "lucide-react";
import { FormError, Modal } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspace, useWorkspaceMutation } from "@/features/workspace/hooks";
import {
  archiveTemplate,
  saveTemplate,
  type ChecklistTemplate,
  type OwnerKind,
  type TemplateItem,
} from "../api";

const OWNERS: { key: OwnerKind; label: string }[] = [
  { key: "new_hire", label: "The new hire" },
  { key: "manager", label: "Their manager" },
  { key: "person", label: "A named person" },
  { key: "role", label: "Anyone with a role" },
];

function TemplateEditor({
  template,
  onClose,
}: {
  template: ChecklistTemplate | "new";
  onClose: () => void;
}) {
  const state = useWorkspace();
  const fresh = template === "new";
  const [name, setName] = useState(fresh ? "" : template.name);
  const [description, setDescription] = useState(
    fresh ? "" : template.description,
  );
  const [teamIds, setTeamIds] = useState<number[]>(
    fresh ? [] : template.team_ids,
  );
  const [roleKeys, setRoleKeys] = useState<string[]>(
    fresh ? [] : template.role_keys,
  );
  const [items, setItems] = useState<TemplateItem[]>(
    fresh
      ? [
          {
            title: "",
            owner_kind: "new_hire",
            owner_ref: "",
            due_offset_days: 0,
          },
        ]
      : template.items,
  );
  const [error, setError] = useState("");
  const save = useWorkspaceMutation(saveTemplate, "Checklist template saved.");
  const update = (i: number, patch: Partial<TemplateItem>) =>
    setItems((list) =>
      list.map((item, j) => (j === i ? { ...item, ...patch } : item)),
    );
  const toggle = <T,>(list: T[], value: T) =>
    list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
  return (
    <Modal
      title={fresh ? "New checklist template" : name}
      subtitle="Each new hire gets a copy. Changing the template later does not change onboardings already started."
      onClose={onClose}
      wide
    >
      <form
        className="form template-editor"
        onSubmit={async (e) => {
          e.preventDefault();
          setError("");
          try {
            await save.mutateAsync({
              id: fresh ? undefined : template.id,
              name,
              description,
              team_ids: teamIds,
              role_keys: roleKeys,
              items: items.map((i) => ({
                ...i,
                due_offset_days: Number(i.due_offset_days) || 0,
              })),
            });
            onClose();
          } catch (err) {
            setError(errorMessage(err));
          }
        }}
      >
        <label>
          Name
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
        </label>
        <label>
          Description
          <input
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </label>
        <fieldset className="chip-picker">
          <legend>Suggest for these teams (none: every team)</legend>
          {state.teams.map((t) => (
            <label key={t.id} className={teamIds.includes(t.id) ? "on" : ""}>
              <input
                type="checkbox"
                checked={teamIds.includes(t.id)}
                onChange={() => setTeamIds((ids) => toggle(ids, t.id))}
              />
              {t.name}
            </label>
          ))}
        </fieldset>
        <fieldset className="chip-picker">
          <legend>… and these roles (none: every role)</legend>
          {state.roles.map((r) => (
            <label key={r.key} className={roleKeys.includes(r.key) ? "on" : ""}>
              <input
                type="checkbox"
                checked={roleKeys.includes(r.key)}
                onChange={() => setRoleKeys((keys) => toggle(keys, r.key))}
              />
              {r.name}
            </label>
          ))}
        </fieldset>
        <div className="template-items">
          <div className="template-item head">
            <span>Item</span>
            <span>Who does it</span>
            <span />
            <span>Workdays after start</span>
            <span />
          </div>
          {items.map((item, i) => (
            <div className="template-item" key={i}>
              <input
                aria-label="Item"
                value={item.title}
                placeholder="e.g. Set up your laptop"
                onChange={(e) => update(i, { title: e.target.value })}
                required
              />
              <select
                aria-label="Who does it"
                value={item.owner_kind}
                onChange={(e) =>
                  update(i, {
                    owner_kind: e.target.value as OwnerKind,
                    owner_ref: "",
                  })
                }
              >
                {OWNERS.map((o) => (
                  <option key={o.key} value={o.key}>
                    {o.label}
                  </option>
                ))}
              </select>
              {item.owner_kind === "person" ? (
                <select
                  aria-label="Person"
                  value={item.owner_ref}
                  onChange={(e) => update(i, { owner_ref: e.target.value })}
                  required
                >
                  <option value="">Choose…</option>
                  {state.directory
                    .filter((p) => p.active)
                    .map((p) => (
                      <option key={p.id} value={String(p.id)}>
                        {p.name}
                      </option>
                    ))}
                </select>
              ) : item.owner_kind === "role" ? (
                <select
                  aria-label="Role"
                  value={item.owner_ref}
                  onChange={(e) => update(i, { owner_ref: e.target.value })}
                  required
                >
                  <option value="">Choose…</option>
                  {state.roles.map((r) => (
                    <option key={r.key} value={r.key}>
                      {r.name}
                    </option>
                  ))}
                </select>
              ) : (
                <span />
              )}
              <input
                aria-label="Workdays after start"
                type="number"
                min={0}
                max={120}
                value={item.due_offset_days}
                onChange={(e) =>
                  update(i, { due_offset_days: Number(e.target.value) })
                }
              />
              <button
                type="button"
                className="icon-button"
                aria-label="Remove item"
                disabled={items.length === 1}
                onClick={() =>
                  setItems((list) => list.filter((_, j) => j !== i))
                }
              >
                <Trash2 size={14} />
              </button>
            </div>
          ))}
          <button
            type="button"
            className="button small"
            onClick={() =>
              setItems((list) => [
                ...list,
                {
                  title: "",
                  owner_kind: "new_hire",
                  owner_ref: "",
                  due_offset_days: 0,
                },
              ])
            }
          >
            <Plus size={13} /> Add item
          </button>
        </div>
        <FormError message={error} />
        <div className="row-actions">
          <button type="button" className="button small" onClick={onClose}>
            Cancel
          </button>
          <button className="button primary small" disabled={save.isPending}>
            Save template
          </button>
        </div>
      </form>
    </Modal>
  );
}

export function TemplatesSection({
  templates,
  canManage,
}: {
  templates: ChecklistTemplate[];
  canManage: boolean;
}) {
  const [editing, setEditing] = useState<ChecklistTemplate | "new" | null>(
    null,
  );
  const archive = useWorkspaceMutation(archiveTemplate, "Template archived.");
  const live = templates.filter((t) => !t.archived);
  return (
    <section className="panel">
      <div className="panel-heading">
        <div>
          <h2>Checklist templates</h2>
          <p>Reusable onboarding steps, suggested by team and role.</p>
        </div>
        {canManage ? (
          <button className="button small" onClick={() => setEditing("new")}>
            <Plus size={13} /> New template
          </button>
        ) : (
          <ClipboardList size={18} />
        )}
      </div>
      {live.length === 0 ? (
        <p className="panel-empty">No templates yet.</p>
      ) : (
        <ul className="template-list">
          {live.map((t) => (
            <li key={t.id}>
              <span>
                <strong>{t.name}</strong>
                <small>
                  {t.items.length} items
                  {t.description && ` · ${t.description}`}
                </small>
              </span>
              {canManage && (
                <span className="row-actions">
                  <button
                    className="button small"
                    onClick={() => setEditing(t)}
                  >
                    Edit
                  </button>
                  <button
                    className="button small danger"
                    onClick={() => archive.mutate(t.id)}
                  >
                    Archive
                  </button>
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {editing && (
        <TemplateEditor template={editing} onClose={() => setEditing(null)} />
      )}
    </section>
  );
}
