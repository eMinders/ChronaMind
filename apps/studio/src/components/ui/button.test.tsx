import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Button } from "./button";

describe("Button", () => {
  it("lights the primary action up with the brand hover tone and a soft halo", () => {
    render(<Button>Save</Button>);
    const classes = screen
      .getByRole("button", { name: "Save" })
      .className.split(" ");

    expect(classes).toContain("bg-primary");
    expect(classes).toContain("hover:bg-primary-hover");
    expect(classes).toContain("hover:shadow-primary/50");
  });

  it("keeps the token focus ring and disabled handling on the primary action", () => {
    render(<Button disabled>Save</Button>);
    const classes = screen
      .getByRole("button", { name: "Save" })
      .className.split(" ");

    expect(classes).toContain("focus-visible:ring-ring");
    expect(classes).toContain("disabled:pointer-events-none");
  });
});
