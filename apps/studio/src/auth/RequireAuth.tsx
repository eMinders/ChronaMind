import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "./context";

/**
 * Routes inside it need a signed-in user; anyone else goes to /login.
 *
 * The "come back here after" address is carried only when *this* user's own
 * session expired with a 401. After a deliberate sign-out — or on a fresh
 * visit — the page still belongs to whoever was signed in before, and the
 * next person to sign in may be a different user, so a new session starts on
 * Chat instead of resuming someone else's last page.
 */
export function RequireAuth() {
  const { auth, signedOutReason } = useAuth();
  const location = useLocation();
  if (!auth) {
    const state =
      signedOutReason === "expired" ? { from: location.pathname } : undefined;
    return <Navigate to="/login" replace state={state} />;
  }
  return <Outlet />;
}
