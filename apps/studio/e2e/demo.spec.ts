/**
 * The demo script, journeys J1–J5, in a real browser (WEB-12). One serial story: J1 creates the account J2–J4 use.
 *
 * `npm run e2e:live` runs it against the live stack, `npm run e2e:mock` against the recorded-rehearsal build. No
 * assertion reads the assistant's answer text, which varies between runs: the spec only waits for an answer to exist,
 * then checks memory, the record, Time Travel, the erasure receipt and the confirmed claim.
 */
import { expect, type Page, test } from "@playwright/test";
import { readFileSync } from "node:fs";
const manifest = JSON.parse(
  readFileSync(
    new URL("../src/mocks/fixtures/manifest.json", import.meta.url),
    "utf8",
  ),
);
import { readLayla } from "./demoStack.ts";

const expectedMockBadge =
  manifest.source === "synthesized"
    ? "DEMO DATA — synthesized fixtures"
    : "model_source" in manifest && manifest.model_source === "local_stub"
      ? "DEMO DATA — recorded with local model stub"
      : "DEMO DATA — recorded rehearsal";

const email = `demo-${Date.now()}@example.com`;
const password = "Demo-Pass-2026!";
const HELD_CLAIM = "I might switch to a vegetarian diet";
/** The app writes memory a few seconds after it answers (up to 15 s); the spec allows 20. */
const MEMORY_WAIT = { timeout: 20_000, intervals: [1_500] };
/** The app's own LLM budget is 60 s; leave room for it. */
const REPLY_WAIT = 70_000;

test.describe.configure({ mode: "serial" });

let page: Page;

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
});

test.afterAll(async () => {
  await page.close();
});

async function sendChip(chip: string): Promise<void> {
  const replies = page.getByTestId("assistant-message");
  const before = await replies.count();
  await page.getByRole("button", { name: chip, exact: true }).click();
  await expect(replies).toHaveCount(before + 1, { timeout: REPLY_WAIT });
}

function knownFacts() {
  return page
    .getByRole("region", { name: "Memory" })
    .getByRole("region", { name: "Known facts" });
}

test("J1 remember and update: one current fact, both sentences in the record", async () => {
  await page.goto("/login");
  const mock = test.info().project.metadata.mock === true;
  if (mock) {
    await expect(
      page.getByText(expectedMockBadge, { exact: true }),
    ).toBeVisible();
  }
  await page.getByRole("tab", { name: "Register" }).click();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page).toHaveURL(/\/chat$/);

  await expect(page.locator("[data-demo-mode]")).toHaveText(
    mock ? expectedMockBadge : "LIVE",
  );
  await sendChip("I live in Berlin");
  await sendChip("I moved to Paris last week");

  await expect(async () => {
    await expect(
      knownFacts().getByTestId("memory-item").filter({ hasText: /Paris/ }),
      "Known facts must hold exactly one Paris fact",
    ).toHaveCount(1);
    await expect(
      knownFacts()
        .getByTestId("memory-item")
        .filter({ hasText: /Berlin/ }),
      "Known facts must no longer hold the Berlin fact",
    ).toHaveCount(0);
  }).toPass(MEMORY_WAIT);

  const record = page.getByTestId("conversation-record");
  await record.getByText(/Conversation record/).click();
  await expect(record).toContainText("I live in Berlin");
  await expect(record).toContainText("I moved to Paris last week");
});

test("J2 where a memory came from: an asserted fact, from your own message", async () => {
  await knownFacts()
    .getByTestId("memory-item")
    .filter({ hasText: /Paris/ })
    .click();
  const drawer = page.getByRole("dialog", { name: "Memory detail" });
  await expect(drawer).toBeVisible();
  await expect(drawer).toContainText(/asserted/i);
  await expect(drawer).toContainText("From your own message");
  await page.keyboard.press("Escape");
});

test("J3 time travel: Berlin was believed then, Paris is believed now", async () => {
  await page.goto("/time");
  await page
    .getByRole("button", { name: "Jump to turn: I moved to Paris last week" })
    .click();
  await expect(
    page.getByRole("region", { name: "Believed then" }),
  ).toContainText(/Berlin/);
  await expect(
    page.getByRole("region", { name: "Believed now" }),
  ).toContainText(/Paris/);
});

test("J4 forget me: every check passes, and a new session remembers nothing", async () => {
  await page.goto("/forget");
  await page.getByLabel(/to confirm/).fill("DELETE");
  const erasures: string[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      new URL(request.url()).pathname.endsWith("/memory/forget")
    )
      erasures.push(request.url());
  });
  await page.getByRole("button", { name: "Erase all memory" }).dblclick();

  const checks = page
    .getByRole("region", { name: "After-erasure checks" })
    .locator("[data-testid^='check-']");
  await expect(checks.first()).toBeVisible({ timeout: 30_000 });
  for (const check of await checks.all()) {
    await expect(
      check,
      `${await check.getAttribute("data-testid")} must pass`,
    ).toHaveAttribute("data-status", "passed");
  }

  expect(erasures).toHaveLength(1);
  await page.getByRole("button", { name: "Ask the assistant again" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  await sendChip("Where do I live?");
  // The panel's memory sections must stay empty for the whole window in which a memory write could still land. The
  // conversation record is left out on purpose: it holds the assistant's own reply, whose wording varies by run.
  const panel = page.getByRole("region", { name: "Memory" });
  const until = Date.now() + 15_000;
  while (Date.now() < until) {
    for (const section of ["Known facts", "Hypotheses", "Conflicts"]) {
      await expect(
        panel.getByRole("region", { name: section }).getByTestId("memory-item"),
        `${section} must stay empty after Forget`,
      ).toHaveCount(0);
    }
    await page.waitForTimeout(1_500);
  }
});

test("J5 resolve a conflict: only Layla can turn her held claim into a fact", async () => {
  const layla = readLayla();
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.goto("/login");
  await page.getByRole("tab", { name: "Sign in" }).click();
  await page.getByLabel("Email").fill(layla.email);
  await page.getByLabel("Password").fill(layla.password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/chat$/);

  await page.goto(layla.claimPath);
  const drawer = page.getByRole("dialog", { name: "Memory detail" });
  await expect(drawer).toContainText(HELD_CLAIM);
  await drawer.getByRole("button", { name: "Confirm", exact: true }).click();
  const adjudications: string[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      new URL(request.url()).pathname.endsWith("/adjudicate")
    )
      adjudications.push(request.url());
  });
  await page.getByRole("button", { name: "Confirm claim" }).dblclick();
  await expect(drawer).toContainText("Confirmed — now a known fact");
  await page.keyboard.press("Escape");

  await page.getByRole("tab", { name: /^Known facts/ }).click();
  await expect(page.getByRole("tabpanel")).toContainText(HELD_CLAIM);
  expect(adjudications).toHaveLength(1);
});
