# UM-011 and UM-013 development verification (#333 and #336)

| Criterion | Evidence | Observed result |
|---|---|---|
| Trust ladder, bounds, provenance and scope | `tests/integration/test_personalization_db.py::test_the_public_ladder_demotes_at_expiry_and_requires_new_ground_for_renewal` | A provisional facet was available for form adaptation only. With 40 discovery witnesses, 80 held-out weeks and eight independent control weeks, public verification admitted it. Recommendations and decision support carried its bound and provenance. Another principal could not see it. |
| Expiry and renewal | `tests/integration/test_personalization_db.py::test_the_public_ladder_demotes_at_expiry_and_requires_new_ground_for_renewal` | The preference remained fresh one microsecond before expiry and lost its allowed uses exactly at expiry with salience 0.5. Renaming an old split failed. Newly grounded evidence from a separate window renewed the bound. Replaying that verification was refused. |
| Invalid, refuted and deleted facets | `tests/integration/test_personalization_db.py::test_legacy_facet_verification_without_controls_leaves_the_route_provisional` and `tests/integration/test_personalization_db.py::test_refuted_and_deleted_facets_leave_every_personalization_use` | Verification without required control pins left a legacy facet provisional. A verified facet was excluded from all three uses after refutation or deletion. |
| Public development change point | `tests/integration/test_personalization_db.py::test_the_evolving_dev_choices_remain_form_only_on_both_sides_of_the_change` | The public evolving-user replay produced a change in choice while the inferred preferences stayed provisional. Neither choice entered a recommendation or decision support. |

The five PostgreSQL cases passed on the integrated verifier. These results cover development routing, evidence requirements and clock boundaries. Comparative personalization utility is measured separately by G5b.
