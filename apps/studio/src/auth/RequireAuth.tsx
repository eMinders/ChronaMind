import { Navigate, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "./context";

/**
 * Routes inside it need a signed-in user; anyone else goes to /login and
 * comes back to where they were after signing in.
 *
 * The exception is a deliberate sign-out: the page still belongs to whoever
 * was signed in before, and the next person to sign in may be a different
 * user, so that redirect carries no address and the new session starts on
 * Chat. A fresh visit (a typed-in link, e.g. to a held claim) and an expired
 * session both carry the address back.
 */
export function RequireAuth() {
  const { auth, signedOutReason } = useAuth();
  const location = useLocation();
  if (!auth) {
    const state =
      signedOutReason === "signout" ? undefined : { from: location.pathname };
    return <Navigate to="/login" replace state={state} />;
  }
  return <Outlet />;
}
