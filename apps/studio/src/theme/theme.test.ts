import { afterEach, describe, expect, it } from "vitest";
import { applyTheme, persistTheme, readTheme } from "./theme";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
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
