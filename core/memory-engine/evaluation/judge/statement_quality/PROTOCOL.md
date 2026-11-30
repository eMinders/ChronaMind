# C-016 statement-quality annotation protocol, v1

The item is one candidate abstraction of a short observation history. The question is whether the wording captures a supported recurring pattern. Evaluate each candidate using only the observations shown with it. The same history can support several acceptable formulations.

1. Identify the repeated behavior, actor, context and any change or exception that constrains the proposed statement.
2. Assign **1** if the candidate communicates that pattern, preserves its direction and scope, and supports every material detail. Accept equivalent wording. A candidate may describe a supported subset when its wording makes the boundary clear.
3. Assign **0** if the candidate merely repeats an isolated event, omits the pattern, reverses a change, contradicts an exception, substitutes an actor, or adds an unsupported cause, universal rule or prediction. Record the decisive observation or omission in one sentence.

For human collection, present each reviewer only the composite item ID, observations and candidate, one candidate at a time in independently shuffled order. Hide system identity, lexical anchor, reference label, rationale and other reviewers' ratings. Two reviewers record binary labels and rationales independently. Join by composite ID, require exactly one rating per reviewer per item, and compute raw agreement and Cohen's kappa before adjudication. A third reviewer resolves disagreements with a written reason. Preserve the original ratings and the adjudicated label separately.

From the engine directory, run `uv run python -m evaluation.judge.statement_calibration` to reproduce `agreement.json`. Its manifest hashes canonical fixture JSON and the protocol's UTF-8 bytes. In the confusion matrix a positive prediction means the candidate contains the normalized lexical anchor. The six disagreements comprise two acceptable paraphrases without the anchor and four unacceptable claims containing it. The 16 candidates share four histories, so the reported agreement describes this fixture only.

The checked-in dev histories, candidates, labels and rationales were individually authored by the implementation agent. IDs are `scenario/item`. The anchor is a scenario-specific phrase for the deterministic lexical comparison. The fixture contains no human reviewer submissions. Its examples exercise statement wording separately from admission, sample size, confidence bounds and predictive validity. They are standalone dev vignettes and use no confirmatory scenarios, generated splits or provider responses.
