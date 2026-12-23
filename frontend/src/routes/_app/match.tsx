import { createFileRoute } from "@tanstack/react-router";
import { MatchPage } from "@/features/matching/components/MatchPage";

export const Route = createFileRoute("/_app/match")({
  staticData: { title: "Match people" },
  component: MatchPage,
});
