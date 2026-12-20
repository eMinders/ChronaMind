# One monthly snapshot from the provider billing export, not a cumulative counter.
if (.spend_usd | type == "number" and isfinite and . >= 0)
   and (.budget_usd | type == "number" and isfinite and . > 0)
   and (.as_of | type == "number" and isfinite and . > 0 and . <= now)
then "cme_llm_month_spend_usd \(.spend_usd)",
     "cme_llm_month_budget_usd \(.budget_usd)",
     "cme_llm_spend_timestamp_seconds \(.as_of)"
else error("invalid_billing_snapshot") end
