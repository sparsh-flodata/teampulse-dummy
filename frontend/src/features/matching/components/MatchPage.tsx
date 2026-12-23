import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowLeft,
  ChevronRight,
  Info,
  Loader2,
  Pencil,
} from "lucide-react";
import { Badge, Empty, FormError, type BadgeTone } from "@/components/ui";
import { ago } from "@/lib/format";
import { errorMessage } from "@/lib/forms";
import { useNow, useWorkspace } from "@/features/workspace/hooks";
import { hasEverywhere } from "@/features/workspace/permissions";
import { matchesQuery, matchQuery, NO_FILTERS } from "../api";
import { useOpenMatch } from "../hooks";
import type { MatchStatus } from "../types";
import { MyRequests, RequestsToDecide } from "./Approvals";
import { ChooseStep } from "./ChooseStep";
import { DocumentStep } from "./DocumentStep";
import { NeedsStep } from "./NeedsStep";
import { PeopleStep, type Picked } from "./PeopleStep";

const STATUS: Record<MatchStatus, { label: string; tone: BadgeTone }> = {
  Draft: { label: "Needs to check", tone: "amber" },
  Matched: { label: "People found", tone: "purple" },
  Staffed: { label: "People chosen", tone: "green" },
};

/**
 * Find the best people for a new project: its document, what it needs, who fits, and
 * the choice. Requests for people outside the manager's line are answered here too.
 */
export function MatchPage() {
  const state = useWorkspace();
  const { matchId, open } = useOpenMatch();
  const allowed = hasEverywhere(state.permissions, "matching.create");
  return (
    <div className="match-page">
      <RequestsToDecide />
      {!allowed ? (
        <section className="panel">
          <Empty
            title="Project matching is for managers"
            description="Ask an administrator if you need to find people for a project."
          />
        </section>
      ) : matchId ? (
        <OpenMatch key={matchId} matchId={matchId} onClose={() => open(null)} />
      ) : (
        <>
          <DocumentStep
            aiConnected={state.assistant_connected}
            onCreated={open}
          />
          <EarlierMatches onOpen={open} />
        </>
      )}
      <MyRequests />
    </div>
  );
}

function OpenMatch({
  matchId,
  onClose,
}: {
  matchId: number;
  onClose: () => void;
}) {
  const state = useWorkspace();
  const [filters, setFilters] = useState(NO_FILTERS);
  const [picks, setPicks] = useState<Picked[]>([]);
  const [editing, setEditing] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const {
    data: match,
    error,
    isPlaceholderData,
    refetch,
  } = useQuery(matchQuery(matchId, filters));
  const loaded = !!match;
  // The form that opened this match is gone; continue from its heading.
  useEffect(() => {
    if (loaded) heading.current?.focus({ preventScroll: true });
  }, [loaded]);

  if (!match)
    return (
      <section className="panel match-panel">
        {error ? (
          <div className="match-inset">
            <FormError
              message={errorMessage(error)}
              icon={<AlertCircle size={16} />}
            />
            <div className="match-inset-actions">
              <button className="button small" onClick={onClose}>
                <ArrowLeft size={13} aria-hidden="true" />
                All matches
              </button>
              <button className="button small" onClick={() => void refetch()}>
                Try again
              </button>
            </div>
          </div>
        ) : (
          <p className="match-loading" role="status">
            <Loader2 size={16} className="spin" aria-hidden="true" />
            Opening the match…
          </p>
        )}
      </section>
    );

  const draft = match.status === "Draft";
  const status = STATUS[match.status];
  return (
    <>
      <section className="panel match-panel match-head">
        <button className="text-button" onClick={onClose}>
          <ArrowLeft size={14} aria-hidden="true" />
          All matches
        </button>
        <div className="match-head-main">
          <div>
            <h2 ref={heading} tabIndex={-1}>
              {match.title || "Untitled project"}
            </h2>
            {match.source_name && <p>Read from {match.source_name}</p>}
          </div>
          <Badge value={status.label} tone={status.tone} />
          {!draft && !editing && (
            <button
              className="button small"
              onClick={() => {
                setEditing(true);
                // A filter on a skill that is then removed would be refused.
                setFilters(NO_FILTERS);
              }}
            >
              <Pencil size={13} aria-hidden="true" />
              Change what it needs
            </button>
          )}
        </div>
        {!draft && !editing && (
          <p className="match-note tone-info">
            <Info size={15} aria-hidden="true" />
            These scores are a suggestion to help you look. You decide who joins
            the project.
          </p>
        )}
        {!draft && !editing && match.note && (
          <p className="match-note tone-amber">
            <Info size={15} aria-hidden="true" />
            {match.note}
          </p>
        )}
        {!draft && match.placeholder && (
          <p className="match-note tone-amber">
            <AlertCircle size={15} aria-hidden="true" />
            The scoring model is not connected yet. These scores come from a
            simple stand-in formula, so use them only to try the page.
          </p>
        )}
        {error && (
          <div className="match-inset-actions">
            <FormError
              message={errorMessage(error)}
              icon={<AlertCircle size={16} />}
            />
            <button className="button small" onClick={() => void refetch()}>
              Try again
            </button>
          </div>
        )}
      </section>
      {(draft || editing) && (
        <NeedsStep
          match={match}
          onMatched={() => {
            setEditing(false);
            setPicks([]);
            heading.current?.focus();
          }}
          onCancel={draft ? undefined : () => setEditing(false)}
        />
      )}
      {!draft && !editing && (
        <>
          <PeopleStep
            match={match}
            state={state}
            filters={filters}
            onFilters={setFilters}
            refreshing={isPlaceholderData && !error}
            picks={picks}
            onToggle={(role, c) =>
              setPicks((now) =>
                now.some((p) => p.employee_id === c.employee_id)
                  ? now.filter((p) => p.employee_id !== c.employee_id)
                  : [
                      ...now,
                      {
                        role_id: role.role_id,
                        employee_id: c.employee_id,
                        name: c.name,
                        needs_approval: c.needs_approval,
                      },
                    ],
              )
            }
          />
          <ChooseStep
            match={match}
            state={state}
            picks={picks}
            onRemove={(pick) =>
              setPicks((now) =>
                now.filter((p) => p.employee_id !== pick.employee_id),
              )
            }
            onDone={() => setPicks([])}
          />
        </>
      )}
    </>
  );
}

function EarlierMatches({ onOpen }: { onOpen: (matchId: number) => void }) {
  const now = useNow();
  const { data, error, isPending, refetch } = useQuery(matchesQuery);
  return (
    <section className="panel match-panel">
      <div className="panel-heading">
        <div>
          <h2>Earlier matches</h2>
          <p>Open one to change what it needs or choose people.</p>
        </div>
      </div>
      {isPending ? (
        <p className="match-loading">
          <Loader2 size={16} className="spin" aria-hidden="true" />
          Loading earlier matches…
        </p>
      ) : error && !data ? (
        <div className="match-inset">
          <FormError
            message={errorMessage(error)}
            icon={<AlertCircle size={16} />}
          />
          <button className="button small" onClick={() => void refetch()}>
            Try again
          </button>
        </div>
      ) : data?.length ? (
        <ul className="match-earlier">
          {data.map((m) => (
            <li key={m.id}>
              <button onClick={() => onOpen(m.id)}>
                <span>
                  <strong>{m.title || "Untitled project"}</strong>
                  <small>{ago(m.created_at, now)}</small>
                </span>
                <Badge
                  value={STATUS[m.status].label}
                  tone={STATUS[m.status].tone}
                />
                <ChevronRight size={15} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <Empty
          title="No matches yet"
          description="Projects you match people to are kept here."
        />
      )}
    </section>
  );
}
