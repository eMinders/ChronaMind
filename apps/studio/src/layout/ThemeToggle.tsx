import { Moon, Sun } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { applyTheme, persistTheme, readTheme, type Theme } from "@/theme/theme";

/** Switches dark / light; the choice is applied immediately and persisted. */
export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(readTheme);
  const next: Theme = theme === "dark" ? "light" : "dark";
  const iconLabel = `Switch to ${next} theme`;

  function toggle() {
    setTheme(next);
    applyTheme(next);
    persistTheme(next);
  }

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
