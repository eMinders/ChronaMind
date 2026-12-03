import { Moon, Sun } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  applyTheme,
  documentTheme,
  parseTheme,
  persistTheme,
  STORAGE_KEY,
  type Theme,
} from "@/theme/theme";

/** Switches dark / light; the choice is applied immediately and persisted. */
export function ThemeToggle() {
  // Start from what the document already shows, not from storage alone:
  // storage can be blocked while the pre-paint script still applied a theme.
  const [theme, setTheme] = useState<Theme>(documentTheme);
  const next: Theme = theme === "dark" ? "light" : "dark";
  const iconLabel = `Switch to ${next} theme`;

  function toggle() {
    setTheme(next);
    applyTheme(next);
    persistTheme(next);
  }

  // `storage` events fire in *other* tabs only, so this is exactly the signal
  // that another tab changed the choice; keep this tab from disagreeing.
  useEffect(() => {
    function onStorage(event: StorageEvent) {
      if (event.key !== STORAGE_KEY) {
        return;
      }
      const stored = parseTheme(event.newValue);
      if (stored === null) {
        return;
      }
      applyTheme(stored);
      setTheme(stored);
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const Icon = theme === "dark" ? Sun : Moon;
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      onClick={toggle}
      aria-label={iconLabel}
      title={iconLabel}
    >
      <Icon aria-hidden="true" className="size-4" />
    </Button>
  );
}
