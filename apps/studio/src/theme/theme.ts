/**
 * Theme selection: dark is the default and is the *absence* of
 * `data-theme="light"` on <html>, so a page that loads before any script
 * runs is already dark (no flash). Light mode is opt-in and persisted.
 */

export type Theme = "dark" | "light";

const STORAGE_KEY = "chronamind-theme";
const DEFAULT_THEME: Theme = "dark";

/** The stored choice, or dark when nothing (sensible) is stored. */
export function readTheme(): Theme {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return stored === "dark" || stored === "light" ? stored : DEFAULT_THEME;
  } catch {
    return DEFAULT_THEME;
  }
}

/** Applies the theme to the document. Idempotent. */
export function applyTheme(theme: Theme): void {
  if (theme === "light") {
    document.documentElement.setAttribute("data-theme", "light");
  } else {
    document.documentElement.removeAttribute("data-theme");
  }
}

/** Persists the choice; a private-mode storage failure is not an app error. */
export function persistTheme(theme: Theme): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // ignore: the theme still applies for this session
  }
}
