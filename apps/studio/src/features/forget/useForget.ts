import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { forgetEverything } from "@/api/memory";
import { useAuth } from "@/auth/context";
import { CONFIRM_WORD, clearTurnMarkers } from "./forgetHelpers";

export function useConfirmWord() {
  const [typed, setTyped] = useState("");
  return { typed, setTyped, confirmed: typed === CONFIRM_WORD };
}

export function useForget(userKey: string, onResetConfirm?: () => void) {
  const queryClient = useQueryClient();
  const { newChatSession } = useAuth();
  const [sessionError, setSessionError] = useState<unknown>(null);

  const startFreshSession = useCallback(async () => {
    setSessionError(null);
    try {
      await newChatSession();
    } catch (error) {
      setSessionError(error);
    }
  }, [newChatSession]);

  const mutation = useMutation({
    mutationFn: () => forgetEverything(),
    onMutate: () => {
      setSessionError(null);
    },
    onSuccess: async () => {
      clearTurnMarkers(userKey);
      queryClient.removeQueries({ queryKey: ["chat"] });
      onResetConfirm?.();
      await startFreshSession();
      await queryClient.invalidateQueries({ queryKey: ["memory"] });
    },
  });

  return {
    ...mutation,
    sessionError,
    retryNewSession: startFreshSession,
  };
}
