# Clean data room v2.0: where each ask lives

## Built and tested

| Ask | Code | Test |
|---|---|---|
| Cold batch <= $0.40, cached <= $0.08 per CV | `core/finops.py`, `worker.finalize_run` | `test_cost_ladder_matches_data_room` |
| No cost pop-ups for Silico, confirm above $0.25 for Carbon Bank | `tenants.settings.cost_guard` | `test_cost_guard_confirms_for_carbon_and_stays_silent_for_silico` |
| Read past 4,096 characters | `core/screening.extract_pages` | `test_full_document_fixes_senior_underscoring` |
| OCR for provincial scans | `core/screening.ocr_page` | `test_scanned_provincial_cv_is_read_but_needs_a_human` |
| Hidden white-text prompts | `core/screening.sanitize` | `test_hidden_white_text_prompt_is_removed` |
| Freeze when salary changes after approval; block offers 15% above budget | `main._freeze`, `PeopleCoreAdapter.check_offer` | `test_salary_edit_after_approval_freezes_and_restarts_quorum` |
| Risk Committee approves with no HR seat | guest links | `test_parallel_dual_approval_with_guest_risk_committee` |
| Strip GitHub, LinkedIn and personal sites on the server | `core/pii.py`, `anonymize.py` | `test_personal_urls_masked` |
| Silico-branded guest page | `tenants.settings.guest_brand` | `test_guest_page_is_white_label` |
| Blind multi-pod lock, close competing pitches | `ats_pod_submittals`, `set_submittal` | `test_blind_multi_pod_lock_and_placement` |
| Bench ERP night lock and HTTP 409 | `ports/bench_erp.py`, `outbox_events` | `test_erp_night_lock_holds_event_and_409_is_success` |
| Pods cannot read each other's data | RLS policy `pod_isolation` | `test_pods_cannot_read_each_others_submittals` |
| 60-75% shared core | `scripts/shared_core.py` | 67% (66 of 98 items) |

## Not built

Say so if the jury asks.

- **Pilot scope next:** 15-minute autosave, payroll 48h lock queue, 30-day handover overlap, Core Banking feed, 72h erasure with crypto-shredding, agency ownership, Codility and English-readiness signals, per-pod retention, bench roll-off intake from the ERP (two bench engineers are seeded).
- **Phase 2 adapters:** ITviec/TopDev import, Zalo, VNPT SmartCA / Viettel-CA, auto-outreach.
- **Declined (Annex B or unsafe):** SBV credit-check engine, FX margin CRM, importing the "Do-Not-Rehire" list into prompts, skipping the Risk Committee.
