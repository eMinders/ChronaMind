import { afterEach, describe, expect, it, vi } from "vitest";
import {
  applyTheme,
  documentTheme,
  initialTheme,
  parseTheme,
  persistTheme,
  readTheme,
  storedTheme,
} from "./theme";

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

describe("parseTheme", () => {
  it.each([
    ["dark", "dark"],
    ["light", "light"],
  ])("accepts %s", (value, theme) => {
    expect(parseTheme(value)).toBe(theme);
  });

  it.each([null, "", "neon", "DARK"])("rejects %s", (value) => {
    expect(parseTheme(value)).toBeNull();
  });
});

describe("documentTheme", () => {
  it("is dark when the document carries no mark", () => {
    expect(documentTheme()).toBe("dark");
  });

  it("is light when the document is marked light", () => {
    document.documentElement.setAttribute("data-theme", "light");
    expect(documentTheme()).toBe("light");
  });
});

describe("readTheme", () => {
  it("defaults to dark when nothing is stored", () => {
    expect(readTheme()).toBe("dark");
  });

  it.each(["dark", "light"])("honours a stored %s choice", (stored) => {
    localStorage.setItem("chronamind-theme", stored);
    expect(readTheme()).toBe(stored);
  });

  it("falls back to dark for an unknown stored value", () => {
    localStorage.setItem("chronamind-theme", "neon");
    expect(readTheme()).toBe("dark");
  });
});

describe("storedTheme", () => {
  it.each(["dark", "light"])("returns a stored %s choice", (stored) => {
    localStorage.setItem("chronamind-theme", stored);
    expect(storedTheme()).toBe(stored);
  });

  it("is null when nothing is stored", () => {
    expect(storedTheme()).toBeNull();
  });

  it("is null for an invalid stored value", () => {
    localStorage.setItem("chronamind-theme", "neon");
    expect(storedTheme()).toBeNull();
  });

  it("is null when storage cannot be read", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    expect(storedTheme()).toBeNull();
  });
});

describe("initialTheme", () => {
  it("prefers a stored choice over the (stale) applied document", () => {
    localStorage.setItem("chronamind-theme", "light");
    // startup painted the then-stored dark; another tab has since switched
    expect(initialTheme()).toBe("light");
  });

  it("falls back to the applied document when nothing is stored", () => {
    document.documentElement.setAttribute("data-theme", "light");
    expect(initialTheme()).toBe("light");
  });

  it("falls back to the applied document when storage cannot be read", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    expect(initialTheme()).toBe("dark");
  });
});

describe("applyTheme", () => {
  it("marks the document light", () => {
    applyTheme("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("leaves the document unmarked for dark (the default)", () => {
    applyTheme("light");
    applyTheme("dark");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  });
});

describe("persistTheme", () => {
  it("stores the choice under chronamind-theme", () => {
    persistTheme("light");
    expect(localStorage.getItem("chronamind-theme")).toBe("light");
  });
});
