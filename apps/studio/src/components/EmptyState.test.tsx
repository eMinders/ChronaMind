import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EmptyState } from "./EmptyState";

describe("EmptyState", () => {
  it("presents an empty section as a soft, rounded panel", () => {
    render(<EmptyState text="Nothing here yet" />);
    const panel = screen.getByText("Nothing here yet")
      .parentElement as HTMLElement;
    const classes = panel.className.split(" ");
    expect(classes).toContain("rounded-lg");
    expect(classes).toContain("border-dashed");
  });
});
