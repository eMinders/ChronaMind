/**
 * Theme selection: dark is the default and is the *absence* of
 * `data-theme="light"` on <html>, so a page that loads before any script
 * runs is already dark (no flash). Light mode is opt-in and persisted.
 */

export type Theme = "dark" | "light";

export const STORAGE_KEY = "chronamind-theme";
const DEFAULT_THEME: Theme = "dark";

/** A stored value that names a theme, or null when absent or invalid. */
export function parseTheme(value: string | null): Theme | null {
  return value === "dark" || value === "light" ? value : null;
}

/** The stored choice, or dark when nothing (sensible) is stored. */
export function readTheme(): Theme {
  try {
    return (
      parseTheme(window.localStorage.getItem(STORAGE_KEY)) ?? DEFAULT_THEME
    );
  } catch {
    return DEFAULT_THEME;
  }
}

/** The stored choice, or null when absent, invalid, or unreadable. */
export function storedTheme(): Theme | null {
  try {
    return parseTheme(window.localStorage.getItem(STORAGE_KEY));
  } catch {
    return null;
  }
}

/**
 * The theme the UI should start from: the persisted choice when one exists
 * (it can be newer than the document, which startup painted), else the theme
 * currently applied to the document.
 */
export function initialTheme(): Theme {
  return storedTheme() ?? documentTheme();
}

/** The theme currently applied to the document — the source of truth for UI. */
export function documentTheme(): Theme {
  return document.documentElement.getAttribute("data-theme") === "light"
    ? "light"
    : "dark";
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
