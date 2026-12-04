import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Markdown } from "./Markdown";

// Note: the markdown strings are braced (`content={"…"}`) on purpose — a JSX
// attribute string would keep `\n` as a literal backslash-n.

describe("Markdown", () => {
  it("renders emphasis as elements", () => {
    render(
      <Markdown content={"You're traveling to **Lebanon** and *close* by."} />,
    );
    expect(screen.getByText("Lebanon").tagName).toBe("STRONG");
    expect(screen.getByText("close").tagName).toBe("EM");
  });

  it("renders lists with real list items", () => {
    render(
      <Markdown content={"Top picks:\n\n- Food\n- Coastline\n- History"} />,
    );
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[1]).toHaveTextContent("Coastline");
  });

  it("keeps the starting number of a continued list", () => {
    render(<Markdown content={"4. Fourth\n5. Fifth"} />);
    expect(screen.getByRole("list")).toHaveAttribute("start", "4");
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("renders inline code distinctly from plain text", () => {
    render(<Markdown content={"Use the `npx vite` command."} />);
    const code = screen.getByText("npx vite");
    expect(code.tagName).toBe("CODE");
  });

  it("renders fenced code inside a pre block", () => {
    render(<Markdown content={"Run this:\n\n```\nnpx vite\n```"} />);
    const code = screen.getByText("npx vite", { selector: "pre code" });
    expect(code.closest("pre")).not.toBeNull();
  });

  it("renders links that open in a new tab", () => {
    render(
      <Markdown
        content={"See [the docs](https://example.com/docs) for more."}
      />,
    );
    const link = screen.getByRole("link", { name: "the docs" });
    expect(link).toHaveAttribute("href", "https://example.com/docs");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel") ?? "").toContain("noopener");
  });

  it("shows image descriptions without loading model-supplied URLs", () => {
    const { container } = render(
      <Markdown content="![Elevation profile](https://example.com/map.png)" />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText("Elevation profile")).toBeInTheDocument();
  });

  it("renders headings as heading elements", () => {
    render(<Markdown content={"## Highlights\n\nSome text."} />);
    expect(
      screen.getByRole("heading", { name: "Highlights" }),
    ).toBeInTheDocument();
  });

  it("renders strikethrough and tables (GFM)", () => {
    render(
      <Markdown content={"~~old~~ and\n\n| a | b |\n| - | - |\n| 1 | 2 |"} />,
    );
    expect(screen.getByRole("table")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "1" })).toBeInTheDocument();
  });

  it("never renders raw HTML from the model", () => {
    const { container } = render(
      <Markdown
        content={
          '<script>window.hacked = true</script> and <b onclick="x()">hi</b>'
        }
      />,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("b")).toBeNull();
    // The markup stays visible as inert text.
    expect(container.textContent).toContain("<script>");
  });

  it("passes plain text through without inventing elements", () => {
    const { container } = render(<Markdown content={"Noted, Berlin."} />);
    expect(container.querySelector("strong")).toBeNull();
    expect(container.querySelector("ul")).toBeNull();
    expect(container.textContent).toContain("Noted, Berlin.");
  });
});
