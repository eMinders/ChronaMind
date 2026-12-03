import {
  Brain,
  FileCheck2,
  History,
  MessageSquare,
  Trash2,
} from "lucide-react";
import type { ReactNode } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useOptionalAuth } from "@/auth/context";
import { BrandMark } from "@/components/BrandMark";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { HealthIndicator } from "./HealthIndicator";
import { ThemeToggle } from "./ThemeToggle";

export type DemoMode = "live" | "mock";

const NAV_ITEMS = [
  { to: "/chat", label: "Chat", icon: MessageSquare },
  { to: "/memory", label: "Memory", icon: Brain },
  { to: "/time", label: "Time Travel", icon: History },
  { to: "/forget", label: "Forget", icon: Trash2 },
  { to: "/about", label: "Evidence", icon: FileCheck2 },
] as const;

export interface ModeBadgeProps {
  mode: DemoMode;
  className?: string;
}

export function ModeBadge({ mode, className }: ModeBadgeProps) {
  const isMock = mode === "mock";
  const label =
    import.meta.env.VITE_FIXTURE_SOURCE === "recorded"
      ? import.meta.env.VITE_FIXTURE_MODEL === "local_stub"
        ? "recorded with local model stub"
        : "recorded rehearsal"
      : "synthesized fixtures";
  return (
    <Badge
      variant="outline"
      data-demo-mode={mode}
      className={cn(
        isMock
          ? "border-amber-400 bg-amber-100 text-amber-950"
          : "border-emerald-300 bg-emerald-50 text-emerald-900",
        className,
      )}
    >
      {isMock ? `DEMO DATA — ${label}` : "LIVE"}
    </Badge>
  );
}

/** The signed-in user and a sign-out button; nothing when nobody is signed in. */
export function UserMenu() {
  const session = useOptionalAuth();
  if (!session?.auth) {
    return null;
  }
  return (
    <div className="flex items-center gap-2">
      <span
        className="max-w-48 truncate text-xs text-muted-foreground"
        title={session.auth.email}
      >
        {session.auth.email}
      </span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={session.logout}
      >
        Sign out
      </Button>
    </div>
  );
}

export interface AppShellProps {
  children?: ReactNode;
  demoMode?: DemoMode;
}

export function AppShell({ children, demoMode }: AppShellProps) {
  const resolvedMode: DemoMode =
    demoMode ?? (import.meta.env.VITE_DEMO_MODE === "mock" ? "mock" : "live");

  return (
    <div className="flex min-h-screen flex-col bg-background text-foreground">
      <a
        href="#main-content"
        className="skip-link rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground shadow-lg focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2"
      >
        Skip to content
      </a>
      <header className="sticky top-0 z-40 flex flex-wrap items-center justify-between gap-3 border-b border-border bg-card/95 px-4 py-3 backdrop-blur sm:px-6">
        <div className="flex items-center gap-2.5">
          <BrandMark />
          <span className="text-base font-semibold tracking-tight text-foreground">
            ChronaMind{" "}
            <span className="font-medium text-foreground-secondary">
              Studio
            </span>
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
          <HealthIndicator />
          <ModeBadge mode={resolvedMode} />
          <UserMenu />
          <ThemeToggle />
        </div>
      </header>

      <div className="flex flex-1 flex-col md:flex-row">
        <aside className="border-b border-border bg-muted/20 md:w-56 md:shrink-0 md:border-r md:border-b-0">
          <nav
            aria-label="Primary navigation"
            className="flex gap-1 overflow-x-auto p-2 md:flex-col md:p-3"
          >
            <span
              aria-hidden="true"
              className="hidden w-full px-3 pb-1 text-xs font-medium tracking-wider text-foreground-muted uppercase md:block"
            >
              Navigate
            </span>
            {NAV_ITEMS.map(({ to, label, icon: Icon }) => (
              <NavLink
                key={to}
                to={to}
                className={({ isActive }) =>
                  cn(
                    "relative flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
                    isActive
                      ? "bg-surface-2 text-foreground md:before:absolute md:before:-left-3 md:before:top-1/2 md:before:h-5 md:before:w-[3px] md:before:-translate-y-1/2 md:before:rounded-r-full md:before:bg-primary"
                      : "text-foreground-secondary hover:bg-surface-2 hover:text-foreground",
                  )
                }
              >
                <Icon aria-hidden="true" className="size-4 shrink-0" />
                <span>{label}</span>
              </NavLink>
            ))}
          </nav>
        </aside>

        <main id="main-content" className="min-w-0 flex-1 p-4 sm:p-6">
          {children ?? <Outlet />}
        </main>
      </div>
    </div>
  );
}
