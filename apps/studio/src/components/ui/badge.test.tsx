import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Badge } from "./badge";

describe("Badge", () => {
  it("renders status and channel tags as quiet pills", () => {
    render(<Badge>Fact</Badge>);
    const classes = screen.getByText("Fact").className.split(" ");

    expect(classes).toContain("rounded-full");
    expect(classes).toContain("px-2.5");
  });
});
