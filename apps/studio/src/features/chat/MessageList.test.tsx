import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ChatMessage } from "@/api/types";
import { MessageList } from "./MessageList";

const MESSAGES: ChatMessage[] = [
  { role: "user", content: "I live in Berlin" },
  { role: "assistant", content: "Noted, Berlin." },
];

describe("MessageList", () => {
  it("gives each bubble a tail corner, and lifts the user's own bubble", () => {
    render(<MessageList messages={MESSAGES} />);
    const classes = (element: Element) => element.className.split(" ");

    const user = screen.getByTestId("user-message");
    expect(classes(user)).toContain("rounded-br-sm");
    expect(classes(user)).toContain("bg-primary");
    expect(classes(user)).toContain("shadow-sm");

    const assistant = screen.getByTestId("assistant-message");
    expect(classes(assistant)).toContain("rounded-bl-sm");
    expect(classes(assistant)).toContain("border");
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
