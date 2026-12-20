const MAX_TIMEOUT_MS = 2_147_483_647;

/** Schedule an update at an expiry, safely covering dates beyond setTimeout's limit. */
export function scheduleExpiryUpdate(
  expiresAt: string,
  onExpire: () => void,
): () => void {
  const deadline = new Date(expiresAt).getTime();
  if (!Number.isFinite(deadline)) return () => undefined;

  let timer: number | undefined;
  const schedule = () => {
    const remaining = deadline - Date.now();
    timer = window.setTimeout(
      () => {
        if (Date.now() >= deadline) {
          onExpire();
        } else {
          schedule();
        }
      },
      Math.min(MAX_TIMEOUT_MS, Math.max(0, remaining) + 1),
    );
  };
  schedule();
  return () => {
    if (timer !== undefined) window.clearTimeout(timer);
  };
}
