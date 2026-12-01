/** Live run: erase and re-seed Layla on the stack, so J5 always starts from her held claim. */
import { resetAndSeedLayla } from "./demoStack.ts";

export default function globalSetup(): void {
  resetAndSeedLayla();
}
