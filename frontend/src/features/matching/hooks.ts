import { useCallback } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "@tanstack/react-router";
import type { WorkspaceSearch } from "@/features/workspace/navigation";

/**
 * A write on a match. The match is read again even when the write failed: saving the
 * list can succeed and scoring it fail, and old results must not stay on screen.
 */
export function useMatchMutation<TVars, TResult>(
  mutationFn: (vars: TVars) => Promise<TResult>,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["matches"] }),
  });
}

/** The open match, kept in the address (/match#match-12) so refresh, Back and links work. */
export function useOpenMatch() {
  const hash = useLocation({ select: (l) => l.hash });
  const navigate = useNavigate();
  const found = /^#?match-(\d+)$/.exec(hash);
  const open = useCallback(
    (matchId: number | null) =>
      void navigate({
        to: ".",
        search: (previous: WorkspaceSearch) => previous,
        hash: matchId === null ? "" : `match-${matchId}`,
        hashScrollIntoView: false,
      }),
    [navigate],
  );
  return { matchId: found ? Number(found[1]) : null, open };
}
