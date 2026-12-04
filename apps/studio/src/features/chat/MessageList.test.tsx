import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { ChatMessage } from "@/api/types";
import { MessageList } from "./MessageList";

const MESSAGES: ChatMessage[] = [
  { role: "user", content: "I live in Berlin" },
  { role: "assistant", content: "Noted, Berlin." },
];

describe("MessageList", () => {
  it("sets quiet user turns apart from full-width answers", () => {
    render(<MessageList messages={MESSAGES} />);
    const classes = (element: Element) => element.className.split(" ");

    const user = screen.getByTestId("user-message");
    expect(classes(user)).toContain("rounded-br-sm");
    expect(classes(user)).toContain("bg-muted");

    const assistant = screen.getByTestId("assistant-message");
    expect(classes(assistant)).toContain("w-full");
    expect(classes(assistant)).not.toContain("border");
  });

  it("copies the original answer including its Markdown", async () => {
    const user = userEvent.setup();
    render(
      <MessageList messages={[{ role: "assistant", content: "**Berlin**" }]} />,
    );
    await user.click(screen.getByRole("button", { name: "Copy answer" }));
    expect(await navigator.clipboard.readText()).toBe("**Berlin**");
    expect(await screen.findByText("Copied")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Ask again/ })).toBeNull();
  });

  it("shows thinking dots before the first streamed token", () => {
    render(
      <MessageList
        messages={MESSAGES}
        pendingText="I moved to Paris last week"
        streamingText={null}
      />,
    );
    const status = screen.getByRole("status");
    const dots = Array.from(status.querySelectorAll("span"));
    expect(dots).toHaveLength(3);
    expect(dots[0].className.split(" ")).toContain(
      "motion-safe:animate-think-dot",
    );
  });

  it("renders the streamed reply as markdown, as tokens arrive", () => {
    render(
      <MessageList
        messages={[]}
        pendingText="where am I going?"
        streamingText="You're going to **Lebanon**."
      />,
    );
    const assistant = screen.getByTestId("assistant-message");
    expect(assistant.querySelector("strong")).toHaveTextContent("Lebanon");
    // No raw markdown syntax reaches the user while it streams.
    expect(assistant.textContent).not.toContain("**");
  });

  it("renders the assistant's markdown as typed elements, not raw markup", () => {
    render(
      <MessageList
        messages={[
          { role: "user", content: "where am I traveling to?" },
          {
            role: "assistant",
            content:
              "You're traveling to **Lebanon** — here is what to expect:\n\n- Great food\n- Stunning coastline",
          },
        ]}
      />,
    );

    const assistant = screen.getByTestId("assistant-message");
    expect(assistant.querySelector("strong")).toHaveTextContent("Lebanon");
    expect(assistant.querySelectorAll("li")).toHaveLength(2);
    // No raw markdown syntax may reach the user.
    expect(assistant.textContent).not.toContain("**");
    expect(assistant.textContent).not.toContain("- Great food");
  });

  it("keeps the user's own message plain text", () => {
    render(
      <MessageList
        messages={[
          { role: "user", content: "write **bold** for me" },
          { role: "assistant", content: "Done." },
        ]}
      />,
    );

    const user = screen.getByTestId("user-message");
    expect(user.querySelector("strong")).toBeNull();
    expect(user.textContent).toContain("**bold**");
  });
});
