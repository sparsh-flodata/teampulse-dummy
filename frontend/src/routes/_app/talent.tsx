import { createFileRoute } from "@tanstack/react-router";
import { z } from "zod";
import { TalentPage } from "@/features/talent/components/TalentPage";

// Text and teams come from the shared workspace search (/_app); availability,
// the sort order and the open person are this page's own.
export const Route = createFileRoute("/_app/talent")({
  staticData: { title: "Talent pool" },
  validateSearch: z.object({
    availability: z.string().optional().catch(undefined),
    sort: z.string().optional().catch(undefined),
    person: z.coerce.number().int().positive().optional().catch(undefined),
  }),
  component: function TalentRoute() {
    const { availability, sort, person } = Route.useSearch();
    const navigate = Route.useNavigate();
    return (
      <TalentPage
        availability={availability}
        sort={sort}
        person={person}
        onSearch={(patch) =>
          void navigate({
            search: (prev) => ({ ...prev, ...patch }),
            // Opening a person can be undone with Back; typing a filter should not fill the history.
            replace: !patch.person,
            resetScroll: false,
          })
        }
      />
    );
  },
});
