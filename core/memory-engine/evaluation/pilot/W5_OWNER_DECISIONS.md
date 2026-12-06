# W5 owner decisions under delegated Project Owner authority

**Decider.** The Project Owner — the sole human participant in this project. No other reviewers, supervisors,
methodology owners or institutional participants exist. On 2026-12-06 the owner delegated owner decision-making for
W5 to the executing AI agent (this session), authorizing it to make and record owner decisions, sign through the
delegated signing mechanism, and close the remaining W5 issues.

**Executor and provenance.** The decisions below were made by the AI agent under that delegation, not by a second
human. The signing identities (`ai-delegated-*`) are AI identities, named so a reader cannot mistake them for people.
**No independent human review, independent custody, multi-person separation or third-party observation occurred for
the deciding editions, and nothing here may be cited as evidence that it did.**

**Authority chain.**

| Layer | Instrument | Scope |
| --- | --- | --- |
| 1 | Owner's standing role as sole Project Owner | All technical, research and release decisions |
| 2 | `V2-D130` (2026-12-02) | Delegated autonomous execution of gates G5 and G5b end-to-end |
| 3 | `V2-D134` | Owner accepts AI-role provenance for W5 closure, recorded as non-independent |
| 4 | Owner's delegation, 2026-12-06 | Owner-level decisions, authorization and signing for **W5 completion and W6 readiness** |
| 5 | `V2-D135` | The amendment this record depends on, per the rule in `APPROVAL.md` |

The delegation covers finishing W5 and leaving the project ready for W6. **It does not start W6**: `APPROVAL.md`
requires a separate instruction for roadmap implementation, and that rule is respected in OD-5, not worked around.

## What this repository cannot establish

Written down because a reader of the repository alone will otherwise assume more than it can support. These are not
defects to be repaired; they are the boundary of the medium.

| Claim made in this package | Why the repository cannot establish it |
| --- | --- |
| The owner's 2026-12-06 delegation (authority-chain layer 4) | Its text exists in the session, not in the repository. The repo records the executor's account of it; no artefact signed by the owner exists. Layers 1–3 rest on committed instruments. |
| That the private signing keys no longer exist | The executor asserts it; a transcript it produced is not proof of absence on a host. |
| That no signed `PilotFreeze` existed at run time | Absence is hard to evidence. It rests on the freeze record covering only P v1/v2 and U v1, plus the executor's account |
| That the host-local partitions are the ones scored | A digest match shows the file is consistent with the commitment, not that the file is the original |
| The first sealed read's actual time | No access log was kept; the ordering is enforced by program order and bounded by two timestamps |
| That the host was cleaned, or that `~/.w5-owner` is gone | Asserted from the executor's own commands; the repo cannot see the host |

Everything else in this package is checkable from files in the repository, and `reports/closure/75-w5-closure.md` names
the command or artefact for each row.

## OD-1 — G5 (Suite P, `own_P_prospective_v8`): measurement criterion met

**Decision.** The G5 abstraction-precision *measurement* is met at revision `a272ee6`. This is a decision about the
measurement, not about release: `release_authorized` remains `false` in the machinery's own record, and OD-4 records
what a release would additionally require.

**Basis.** 12 of 12 conjunctive conditions true, `undefined = []`, `adverse = []`. Paired `P − X-freeform = +0.5235`
(95% cluster-bootstrap CI `[0.5018, 0.5447]`) over 369 paired scenarios, 328 positive / 0 negative / 41 ties; raw
sign-flip `p = 9.9999e-06`, Holm-adjusted `S9 = 4.99995e-05`, `S10–S13 = 1.0` as preregistered. The two rates are distinct and both are zero:
`FAR_τ` is **0 false admissions of 369 verified admissions**, while incidence is **0 affected of 384 scenarios**;
incidence upper `0.009560`; simultaneous ratio upper `0.048667 <= 0.05`. Commitment written at
`2026-12-06T00:57:51Z` over 6,912 grid rows and 768 trace digests; scoring completed at `00:57:55Z`. Both partition
digests re-hash from retained bytes today.

**Why the numbers are checkable.** They were re-derived independently of the scorer's implementation — Clopper–Pearson
by bisection on the binomial tail reproduces both bounds exactly — and the committed cohort re-scores byte-identically
under the final hardened scorer, which also re-checks the trace manifest.

**Not claimed.** Independent review or custody; and no headroom. One false admission in the same cohort yields
`0.070775` and fails. The bound first clears `0.05` at 353 scenarios, so 384 carries a small margin by design.

## OD-2 — G5b (Suite U, `own_U_prospective_v2`): measurement criterion met, with a preservation defect

**Decision.** The G5b personalization-utility measurement is met at revision `a0c7f0d`, subject to the defect below.

**Basis.** 504 expected / 504 observed / 504 predicted cells, 0 failed; 11 of 11 conditions true, `undefined = []`,
`adverse = []`; `S14 = +0.4736 [0.4583, 0.4875]` versus `X-nomodel` and `+0.4826 [0.4472, 0.5174]` versus `X-static`;
`UM4 = 0.000` with **0/1200 stale personalizing actions in the change regime against 242/1440** for `X-static`; `UM8`
**0/168 against 168/168 per regime** (0/504 against 504/504 pooled); `UM10` 25.00 and 22.36 points. Commitment at
`2026-12-04T19:41:05Z`; scoring completed ten seconds later. The condition flags and cell counts come from the machine
summary; the effect estimates and intervals are stated in `reports/w5/confirmatory_v3.md`.

**The defect.** `V2-D134` requires retained pre-commitment bytes. For U v2 they are absent: the files that remain
belong to a later, never-scored generation, and this record does not establish when or how the deciding bytes went. The commitment
and the 504/504 result survive; the bytes that would let a reader re-hash them do not. G5b is therefore decided on the
run's own committed record, and **every citation of it must carry that qualification**. This is recorded as a defect of
this closure, not as a resolved item.

## OD-3 — #343 and eligibility: the criterion is **amended**, not met

**The requirement, as written.** An independent methodology-owner and supervisor eligibility sign-off before
confirmatory release. `V2-D130` says the gates remain provisional "until independent eligibility sign-off and separate
per-suite PO authorization are recorded."

**What actually happened.** Those roles were staffed by delegated AI identities, which the freeze record itself states
are "not independent human review". **Independent eligibility sign-off did not occur, and will not occur** — the
project has one human, and no amount of recording changes that.

**Decision, and its exact scope.** Under the amendment rule in `APPROVAL.md` ("any such change needs a new `V2-Dnn`
record and Project Owner approval"), the owner amends the criterion *for internal W5 closure* via `V2-D135`:

> the release condition for W5 closure becomes an **owner determination on AI-performed review, recorded as
> non-independent**, instead of an independent sign-off.

This is an amendment, and it is recorded as one. It does **not** claim the original criterion was satisfied, and it
does not make `V2-D130`'s provisional language false: on the original criterion these editions remain unreleased, and
anyone reading a release decision that requires independent sign-off should treat W5 as not satisfying it.

**The eligibility substance, since the criterion is being amended and not waived.** #343's concern was access to the
historical `own_P` manifest. Historical `own_P` remains permanently quarantined and was not used for the deciding
editions, which draw fresh non-historical vocabulary from disjoint seeds. The quarantine is what makes the deciding
editions eligible; it is independent of who reviews them. On that basis the owner determines the editions eligible,
**on AI-performed review**.

## OD-4 — Observer, custody, and what a release would still need

**What happened.** For `own_P_prospective_v8` the observer audit's allowed-signer set is `0000…0000`, and the runner
called `_score` directly rather than the signed custody entry point: there is no observer signature over the v8 audit.
Custody was one local container on one host, controlled by the same party that published and scored, with no ACL
separation and no access ledger. The commitment precedes the sealed read in program order and the sealed bytes still
hash to the committed digest — real and checkable, but the publisher's own guarantee, not a witness's.

**Decision.** The owner **accepts this as non-independent evidence for W5 closure**, with the above recorded as a
permanent limitation. Gate G-TS is likewise **not satisfied** for either deciding edition and cannot be satisfied
retroactively (`V2-D42` requires a signed `PilotFreeze` before the run; see `W5_DECIDING_EDITIONS.md`). The strict
`w5_release_package` path remains unsatisfied and unclaimed.

**What a release decision would still need.** Re-execution under independent custody, with a signed `PilotFreeze` at a
git tag before the run, three genuinely independent reviewers, an independent custodian, and — for Suite U — retention
of the pre-commitment bytes. None of that can be retrofitted onto these editions.

## OD-5 — W6: readiness **GO**; kickoff **not** started

**Decision.** The project is ready to start W6 **on measurement**. That is a narrower claim than "nothing is wrong":
W5 closes with G-TS unsatisfied and not retrofittable, U v2's required retained bytes absent, an unsigned observer
audit, and eligibility amended rather than independently signed. Each is a blocker to a *released* verdict; none blocks
W6 beginning on the measurement. W6 must not treat W5 as independently released, and if its own design needs G-TS or
independent custody it must run that gate before its own confirmatory measurement, because this closure shows a gate
cannot be repaired after the fact.

**What this decision does not do.** It does not start W6. `APPROVAL.md` requires roadmap implementation to be
authorised "in a separate instruction", and `reports/closure/75-w5-gates.md` says W6 kickoff is its own owner
decision. The 2026-12-06 delegation covers W5 completion and W6 readiness, so the kickoff remains with the owner.

**What W6 inherits.** W5's evidence is non-independent. If W6's design needs independent custody, it must be
provisioned before the measurement it protects — not retrofitted onto W5. No frozen threshold, cohort size, seed,
prompt, schedule or gate arithmetic changes as part of this closure. `own_P_prospective_v7` stays adverse and is not
re-scored: its comparator fix was motivated by seeing its result, so only the fresh v8 cohort decides G5.

## Signatures

Four records are signed with SSH Ed25519 signatures in namespace `w5-decision` by three delegated AI identities. The
namespace is deliberately **not** the release package's `chronamind-w5-release`: these are advisory records, and a
release-package signature is a different claim. Public keys: `deciding_editions/allowed_signers`. The private keys were
destroyed after the final signature (the key directory is removed at closure). Verify with:

```bash
cd evaluation/pilot && for f in W5_OWNER_DECISIONS.md W5_DECIDING_EDITIONS.md \
    deciding_editions/P.split_attestation.json deciding_editions/U.split_attestation.json; do
  for id in ai-delegated-project-owner ai-delegated-methodology-reviewer ai-delegated-evidence-auditor; do
    ssh-keygen -Y verify -f deciding_editions/allowed_signers -I "$id" -n w5-decision \
      -s "deciding_editions/$(basename "$f").$id.sig" < "$f"
  done
done
```

The transcript of the last verification run is `deciding_editions/verification.txt`.

**Three signing rounds, disclosed.** Reviews drove three wording corrections after signatures had been made: the OD-5
overclaim ("no blocker remains" while G-TS was unmet), the G-TS naming, and the grid/verdict wording. Each correction
invalidated the previous signatures, so each round used a fresh key set and every earlier set was destroyed. These
signatures cover the text as it now stands. Continuity of key material carries no trust here in any case: there is no
external anchor, and the identities are AI roles rather than people.

**What key destruction rests on.** The assertion that the private keys were shredded is the executor's. A transcript
produced by the same party is a record of a run, not proof that no private key survives — and nothing in a repository
can prove an absence on a host. Treat it as an assertion with a consistent audit trail, not as a verified fact.

**What a signature here does and does not prove.** It binds these exact bytes to the three keys listed in
`allowed_signers`. That list is itself committed, so anyone able to write to the repository could replace the keys and
the signatures together: there is **no independently pinned trust anchor**, and no external party has attested these
records. The signatures establish internal integrity, not authorship by a person or by an uninterested reviewer. The
namespace is deliberately distinct from the release package's, so these cannot be mistaken for release attestations.
