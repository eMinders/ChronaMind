/** Mock run: Layla is in the recorded fixtures; any password signs in, and her claim id is the recorded one. */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { LAYLA_EMAIL, STUDIO_DIR, writeLayla } from "./demoStack.ts";

export default function globalSetup(): void {
  const claim = JSON.parse(
    readFileSync(
      join(STUDIO_DIR, "src", "mocks", "fixtures", "layla-held-claim.json"),
      "utf8",
    ),
  ) as { id: string };
  writeLayla({
    email: LAYLA_EMAIL,
    password: "Mock-Layla-2026!",
    claimPath: `/memory/${encodeURIComponent(claim.id)}`,
  });
}
