"""C-015 evaluation-only, free-form reflection over the current replay history."""

from datetime import datetime
from time import perf_counter

from evaluation.baselines.base import BaseAdapter
from evaluation.baselines.context import answer_messages, fit_ranked_items, history_items, join_items
from evaluation.baselines.contracts import (
    EVIDENCE_METRICS,
    REFLECTION_PROMPT,
    REFLECTION_PROMPT_SHA256,
    REFLECTION_TASK,
    BaselineSettings,
    ModelServices,
)
from evaluation.harness.config import HarnessConfig
from evaluation.harness.models import QueryMode, QuestionRecord, RetrievalResult, RetrievedItem, Usage


class XFreeformAdapter(BaseAdapter):
    def __init__(self, config: HarnessConfig, settings: BaselineSettings, services: ModelServices) -> None:
        super().__init__(config, settings, services)
        if self.config.system_id != "X-freeform":
            raise ValueError("x_freeform_system_identity_required")
        self._reflection_settings = self.settings.model_copy(update={"answer_prompt": REFLECTION_PROMPT})

    def _reflect(self, user_id: str, clock: datetime, token_budget: int) -> RetrievalResult:
        turns = self._state(user_id).turns
        task = QuestionRecord(user_id=user_id, question_id="reflection", question=REFLECTION_TASK)
        tokenizer = self.services.tokenizer
        inputs, dropped = history_items(turns, task, self._reflection_settings, tokenizer, clock)
        items: tuple[RetrievedItem, ...] = ()
        if inputs:
            messages = answer_messages(self._reflection_settings, task, join_items(inputs), clock)
            note = self.services.complete(messages).text.strip()
            if not note:
                raise ValueError("empty_reflection_completion")
            if note != "NO_INSIGHT":
                items = (RetrievedItem(reference_id="freeform-reflection", content=note),)
        visible, clipped = fit_ranked_items(items, tokenizer, token_budget)
        self._emit(
            {
                "event": "freeform_reflection",
                "source_turns": len(turns),
                "selected_turns": len(inputs),
                "dropped_history_tokens": dropped,
                "clipped_reflection_tokens": clipped,
            }
        )
        context = join_items(visible)
        return RetrievalResult(
            items=visible,
            rendered_context=context,
            context_tokens=len(tokenizer.encode(context)),
            usage=Usage.zero(),
            unavailable_metrics=EVIDENCE_METRICS,
            unavailable_metrics_reason="freeform_reflection_has_no_turn_provenance",
        )

    def retrieve(
        self, user_id: str, query: str, mode: QueryMode, as_of: datetime, token_budget: int
    ) -> RetrievalResult:
        question = self._question(user_id, query, mode, as_of, token_budget)
        clock = self.clock
        assert clock is not None
        self._invalidate(user_id)
        started = perf_counter()
        result, usage = self._run("retrieve", lambda: self._reflect(user_id, clock, token_budget))
        result = result.model_copy(update={"usage": usage, "retrieval_latency_ms": (perf_counter() - started) * 1000})
        self._emit(
            {
                "event": "freeform_reflection_retrieval",
                "user_id": user_id,
                "question_id": question.question_id,
                "usage": usage.model_dump(mode="json"),
                "latency_ms": result.retrieval_latency_ms,
            }
        )
        return self._remember(question, as_of, result)

    def adapter_metadata(self) -> dict[str, object]:
        return {
            **super().adapter_metadata(),
            "reflection_prompt_sha256": REFLECTION_PROMPT_SHA256,
            "reflection_model": self.settings.answer_model,
            "reflection_policy": "question_independent_recompute_on_retrieval",
        }
