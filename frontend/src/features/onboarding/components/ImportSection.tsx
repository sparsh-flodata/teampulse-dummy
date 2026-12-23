import { useState } from "react";
import { Download, Upload } from "lucide-react";
import { Badge, FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspaceMutation } from "@/features/workspace/hooks";
import {
  applyImport,
  previewImport,
  readFile,
  type ImportFile,
  type ImportRow,
} from "../api";

const TONE = {
  create: "green",
  update: "purple",
  unchanged: "neutral",
  reject: "red",
} as const;
const LABEL = {
  create: "New",
  update: "Update",
  unchanged: "No change",
  reject: "Rejected",
};

const TEMPLATE_CSV =
  "name,email,title,team,manager_email,role,checklist\nAsha Rao,asha.rao@company.com,Data Analyst,Analytics,lead@company.com,employee,\n";

function downloadTemplate() {
  const text = TEMPLATE_CSV;
  const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = "teampulse-people.csv";
  a.click();
  URL.revokeObjectURL(url);
}

/** Upload, preview (nothing saved), then apply. Rows match on email, so a second import updates. */
export function ImportSection() {
  const [file, setFile] = useState<ImportFile | null>(null);
  const [rows, setRows] = useState<ImportRow[] | null>(null);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [send, setSend] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const apply = useWorkspaceMutation(
    applyImport,
    (r) =>
      `Import done: ${r.created} added, ${r.updated} updated, ${r.rejected.length} skipped` +
      (r.emails_sent ? `, ${r.emails_sent} invitations emailed.` : "."),
  );
  return (
    <section className="panel">
      <div className="panel-heading">
        <div>
          <h2>Import people</h2>
          <p>
            A CSV or XLSX file with one person per row. You see what will change
            before anything is saved.
          </p>
        </div>
        <button className="button small" onClick={downloadTemplate}>
          <Download size={13} /> Template
        </button>
      </div>
      <div className="import-body">
        <label className="file-picker">
          <Upload size={15} />
          <span>{file ? file.filename : "Choose a .csv or .xlsx file"}</span>
          <input
            type="file"
            accept=".csv,.xlsx"
            onChange={async (e) => {
              const picked = e.target.files?.[0];
              setError("");
              setRows(null);
              if (!picked) return;
              setBusy(true);
              try {
                const read = await readFile(picked);
                setFile(read);
                const preview = await previewImport(read);
                setRows(preview.rows);
                setCounts(preview.counts);
              } catch (err) {
                setError(errorMessage(err));
              } finally {
                setBusy(false);
              }
            }}
          />
        </label>
        <FormError message={error} />
        {busy && <p className="muted">Reading the file…</p>}
        {rows && file && (
          <>
            <p className="import-counts">
              {(["create", "update", "unchanged", "reject"] as const).map(
                (a) => (
                  <Badge
                    key={a}
                    value={`${counts[a] ?? 0} ${LABEL[a]}`}
                    tone={TONE[a]}
                    plain
                  />
                ),
              )}
            </p>
            <div className="permission-grid-scroll" role="region" tabIndex={0}>
              <table className="import-table">
                <thead>
                  <tr>
                    <th>Row</th>
                    <th>Person</th>
                    <th>Result</th>
                    <th>Details</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.row} className={"tone-" + TONE[r.action]}>
                      <td>{r.row}</td>
                      <td>
                        <strong>{r.name}</strong>
                        <small>{r.email}</small>
                      </td>
                      <td>
                        <Badge value={LABEL[r.action]} tone={TONE[r.action]} />
                      </td>
                      <td>
                        {r.reasons.length
                          ? r.reasons.join(" ")
                          : r.action === "update"
                            ? Object.entries(r.changes)
                                .map(
                                  ([k, v]) => `${k.replace("_", " ")} → ${v}`,
                                )
                                .join(", ")
                            : r.new_team
                              ? `Creates team “${r.new_team}”.`
                              : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="row-actions">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={send}
                  onChange={(e) => setSend(e.target.checked)}
                />
                Email the invitations now
              </label>
              <button
                className="button primary small"
                disabled={apply.isPending || !(counts.create || counts.update)}
                onClick={async () => {
                  setError("");
                  try {
                    await apply.mutateAsync({ ...file, send_invites: send });
                    setRows(null);
                    setFile(null);
                  } catch (err) {
                    setError(errorMessage(err));
                  }
                }}
              >
                Import {(counts.create ?? 0) + (counts.update ?? 0)} rows
              </button>
            </div>
          </>
        )}
      </div>
    </section>
  );
}
