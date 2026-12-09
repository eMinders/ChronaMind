# Attribution for Review & Agent Tooling

The review rules and workflows in this repository incorporate patterns inspired by permissively licensed upstream work. No upstream files are vendored whole; all project-specific architecture, invariants, authority order, evidence rules, scripts, and tests belong to ChronaMind under the repository `LICENSE`.

| Repository Files | Upstream Inspiration | License | Adopted Concepts |
|---|---|---|---|
| `REVIEW.md`, `.claude/skills/review-pr/SKILL.md` | [`anthropics/claude-plugins-official`](https://github.com/anthropics/claude-plugins-official) (`plugins/code-review`) | Apache-2.0 | High-signal finding definition, false-positive exclusion list, verify-before-posting discipline, complete-fix-only suggestions. |
| `REVIEW.md`, `.claude/skills/review-pr/SKILL.md` | [`amd/gaia`](https://github.com/amd/gaia) (`REVIEW.md`) | MIT | Sibling-path checks, documentation-drift verification, nit caps, re-review strictness, severity table structure. |
| `REVIEW.md`, `.claude/skills/review-pr/SKILL.md`, `.github/workflows/claude-code-review.yml` | [`anthropics/claude-code-action`](https://github.com/anthropics/claude-code-action) | MIT | Base-branch trusted-instruction checkout layout, strict tool allow/deny lists, concise workspace guide structure (`core/memory-engine/CLAUDE.md`). |
| `REVIEW.md` | Anthropic Code Review documentation | Documentation reference | Base-branch file resolution, file/byte sizing limits, severity naming (`Important`, `Nit`, `Pre-existing`). |

Tracked in `PLAN/V2/DECISIONS_V2.md` (`V2-D85`).
