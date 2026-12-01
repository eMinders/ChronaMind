# UM-014 development verification

The public policy module `src/custom_memory_engine/api/protected_attributes.py` supplies one versioned vocabulary for candidate generation, inference, channel assembly and statement rendering. Candidate generation checks source passages and proposed predicates. Inference checks structured metadata and the statement before opening its write session. Channel assembly and audit reads exclude protected abstractions while preserving a user's grounded claims. The renderer checks the verified statement before template selection. Its provider can select only a registered template ID.

| Control | Evidence | Result |
|---|---|---|
| Vocabulary and structured input | `tests/test_user_model_policies.py::test_protected_attribute_policy_covers_aliases_multilingual_text_and_code_switching` | English, Arabic, code-switched and nested field-name examples refused. Ordinary feedback formatting passed. |
| Channel boundaries | `tests/test_channels.py::test_protected_attribute_text_is_refused_before_any_channel_renders_it` | Protected inferred abstraction excluded. A grounded medical appointment remained visible. |
| Provider output | `tests/test_chronamind_cognition.py::test_public_workflow_rejects_protected_provider_output` | A verified artifact containing protected content triggered a static refusal before the selector received it. |

The integrated suite ran with repository fixtures enabled. It included candidate generation, facet inference, the public renderer and PostgreSQL facet-ledger and contradiction controls. Matching covers the reviewed vocabulary. These tests do not establish recall for arbitrary natural-language paraphrases or indirect attributes.
