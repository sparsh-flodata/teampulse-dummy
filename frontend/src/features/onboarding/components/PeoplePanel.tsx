import { useQuery } from "@tanstack/react-query";
import { FormError } from "@/components/ui";
import { errorMessage } from "@/lib/forms";
import { useWorkspace } from "@/features/workspace/hooks";
import { hasEverywhere, reachOf } from "@/features/workspace/permissions";
import { onboardingQuery } from "../api";
import { ChecklistsSection } from "./ChecklistsSection";
import { ImportSection } from "./ImportSection";
import { InvitesSection } from "./InvitesSection";
import { TemplatesSection } from "./TemplatesSection";
import "./onboarding.css";

/** Organization → People & onboarding: your onboarding tasks, onboardings, invites, sign-ups, import, templates. */
export function PeoplePanel() {
  const state = useWorkspace();
  const query = useQuery(onboardingQuery());
  const canInvite = !["", null, "own"].includes(
    reachOf(state.permissions, "employees.create"),
  );
  const canImport =
    hasEverywhere(state.permissions, "employees.create") &&
    hasEverywhere(state.permissions, "employees.edit");
  if (query.error) return <FormError message={errorMessage(query.error)} />;
  if (!query.data) return <p className="muted">Loading…</p>;
  const data = query.data;
  return (
    <div className="people-layout">
      <div className="people-column">
        <ChecklistsSection data={data} />
        {(data.templates.length > 0 || data.can_manage_templates) && (
          <TemplatesSection
            templates={data.templates}
            canManage={data.can_manage_templates}
          />
        )}
      </div>
      {(canInvite || hasEverywhere(state.permissions, "employees.approve")) && (
        <div className="people-column">
          <InvitesSection templates={data.templates} />
          {canImport && <ImportSection />}
        </div>
      )}
    </div>
  );
}
