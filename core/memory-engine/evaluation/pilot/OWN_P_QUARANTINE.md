# own_P quarantine decision

**Decision:** retire the existing `own_P` split from any future confirmatory use unless a new authorized protocol explicitly requalifies it. The split remains stored for historical reproducibility and is quarantined from PDP-1 and safe CI.

## Basis

The project records prior manifest access and split-regeneration exposure during the guard investigation. The exposure history cannot establish that the split remained scientifically eligible, and current byte integrity cannot reverse that history. The correct methodological response is quarantine, not retrospective eligibility restoration.

## Consequences

- No one-shot claim may be created for the existing `own_P` test split.
- No confirmatory result may use the existing split under the current PilotFreeze package.
- PDP-1 uses generated in-memory rows and does not read the split.
- The existing manifests, freeze records and exposure history remain preserved for audit.
- A future confirmatory replacement requires a fresh prospective generation event, an independently recorded access ledger, a new protocol, and explicit authorization before any test read.

This is a project-owner-delegated internal methodological decision. It is not an independent external review or a claim that the original data were untouched.
