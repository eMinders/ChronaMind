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

  it("pulses the thinking indicator only when motion is acceptable", () => {
    render(
      <MessageList
        messages={MESSAGES}
        pendingText="I moved to Paris last week"
      />,
    );
    const classes = screen.getByRole("status").className.split(" ");
    expect(classes).toContain("motion-safe:animate-pulse");
  });
});
