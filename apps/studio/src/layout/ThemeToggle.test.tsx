import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyTheme } from "@/theme/theme";
import { ThemeToggle } from "./ThemeToggle";

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

describe("ThemeToggle", () => {
  it("switches to light, applies it to the document, and persists it", async () => {
    const user = userEvent.setup();
    render(<ThemeToggle />);

    await user.click(
      screen.getByRole("button", { name: "Switch to light theme" }),
    );

    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(localStorage.getItem("chronamind-theme")).toBe("light");
    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();
  });

  it("switches back to dark and clears the document mark", async () => {
    const user = userEvent.setup();
    localStorage.setItem("chronamind-theme", "light");
    // the startup path (main.tsx) applies the stored choice to the document
    applyTheme("light");
    render(<ThemeToggle />);

    await user.click(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    );

    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(localStorage.getItem("chronamind-theme")).toBe("dark");
    expect(
      screen.getByRole("button", { name: "Switch to light theme" }),
    ).toBeInTheDocument();
  });

  it("starts from the light document applied at startup", () => {
    localStorage.setItem("chronamind-theme", "light");
    // the startup path (main.tsx) applies the stored choice to the document
    applyTheme("light");
    render(<ThemeToggle />);
    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();
  });

  it("tracks a choice made in another tab (storage event)", async () => {
    render(<ThemeToggle />);

    await act(async () => {
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "chronamind-theme",
          newValue: "light",
        }),
      );
    });

    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();
  });

  it("ignores storage events for other keys", async () => {
    render(<ThemeToggle />);

    await act(async () => {
      window.dispatchEvent(
        new StorageEvent("storage", {
          key: "some-other-key",
          newValue: "light",
        }),
      );
    });

    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(
      screen.getByRole("button", { name: "Switch to light theme" }),
    ).toBeInTheDocument();
  });

  it("reads the applied document theme when storage is blocked", () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    document.documentElement.setAttribute("data-theme", "light");

    render(<ThemeToggle />);

    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();
  });

  it("applies a choice another tab made while this tab was still booting", () => {
    // Startup applied the then-stored dark to the document; another tab then
    // switched to light, and this tab missed the `storage` event because it
    // was still waiting (mock worker) before the toggle mounted.
    localStorage.setItem("chronamind-theme", "light");
    document.documentElement.removeAttribute("data-theme");

    render(<ThemeToggle />);

    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();
  });

  it("keeps the applied document theme when storage cannot be read", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    document.documentElement.setAttribute("data-theme", "light");

    render(<ThemeToggle />);

    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(
      screen.getByRole("button", { name: "Switch to dark theme" }),
    ).toBeInTheDocument();
  });
});
