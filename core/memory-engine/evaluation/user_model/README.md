# UM-002 and UM-003

`metrics.py` is the single typed definition of UM1–UM10. It scores preference
recovery at each supplied time point, change latency, post-change accuracy at
fixed interaction deltas, stale harm, utility, recommendation acceptance,
decision-support agreement, correction persistence within seven cycles, drift
robustness, and the intervention utility frontier.

`baselines.py` implements the four provider-neutral controls. Each consumes only
`UserEvent` values returned by `UserScenario.public_events()`. The controls do
not import or call the Tier-A engine. Their local operations return
`evaluation.harness.models.Usage.zero()`, so the normal harness can include them
without inventing provider cost.

The focused baseline tests run the hand-computed metric references and assert
that `X-static` and `X-frozen` miss both change-detection and post-change
accuracy on the evolving `own_U` case.
