import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { getAppAvailability } from "@/api/availability";
import { ErrorBanner } from "./ErrorBanner";

export function AppAvailabilityBanner() {
  const queryClient = useQueryClient();
  const wasUnavailable = useRef(false);
  const query = useQuery({
    queryKey: ["app-availability"],
    queryFn: ({ signal }) => getAppAvailability(signal),
    refetchInterval: 5_000,
    refetchIntervalInBackground: false,
    retry: false,
    throwOnError: false,
  });

  useEffect(() => {
    if (query.isError) {
      wasUnavailable.current = true;
      return;
    }
    if (query.isSuccess && wasUnavailable.current) {
      wasUnavailable.current = false;
      void queryClient.invalidateQueries({ queryKey: ["memory-health"] });
    }
  }, [query.isError, query.isSuccess, queryClient]);

  if (!query.isError) return null;

  return (
    <ErrorBanner
      title="Application unavailable"
      message="Can't reach the server. Is the app running?"
      onRetry={() => void query.refetch()}
      retryLabel="Retry"
    />
  );
}
