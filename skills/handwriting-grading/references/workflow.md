# Workflow and human gates

Inspect existing state first. Reuse VERIFIED settings and clear stage choices;
ask only unresolved questions needed now. Configuration reuse is not paid consent.
The engine uses `google-genai`; Google ADK is optional external integration only.

## Required stages and add-on decisions

Follow the [non-skippable core stages](../SKILL.md#non-skippable-core-stages):
input validation, rubric approval, region approval, the metadata identity gate,
grading, and human score review/approval. Reuse valid current evidence; do not
offer skip for these stages. If a required action is declined, pause or stop.
Configured attendance and selected paid/analysis/email/cleanup stages retain
their applicable non-skippable approval and consent gates.

Use grouped add-on menus from the [add-on checklist](../SKILL.md#required-task-checklist):
preparation extras, review aids, post-approval outputs, and retention at finish.
Offer each milestone menu once, not a skip question per step. Explain that an
explicit multi-select submission declines unselected listed extras; silence,
defaults, missing configuration or an omitted question do not. Record decisions
once and reuse them. Unanswered extras do not block unrelated mandatory work.
Explain blocked dependencies without a chain of downstream skip questions.
Planner `decision_groups` guide menus; `next_action` preserves required progress.
Before reporting the workflow complete, core stages must be complete/current,
never skipped; account for add-on decisions and pending work separately.

## Supported stage flow

Start with `workflow-plan --exam EXAM --json`, `capabilities --json` and the existing
handler/help. Record explicit choices with `record-choice --confirm-choice`;
reuse that run-bound history. Do not create replacement scripts, unsupported OCR
stages or new frameworks during a skill test. Guidance fixes, bounded source
development, paid execution and human approval require separate authorization.

1. **Answer sheets:** include offline generation in the preparation menu before scans.
   Confirm identities and pagination before printing; reuse the chosen roster/template/output.
   An explicit selection uses roster/template validation, not full scan preflight.
   Preserve partial or stale answer-sheet folders instead of overwriting them.
2. **Preflight/attendance:** offline input validation before regions, without a
   heuristic orientation/sequence check. New-run grading performs bounded offline
   FFT scanner registration; uncertainty stops before model calls. Review all
   extracted identities against the roster and crops during score review; never
   silently reorder or rotate scans. No mandatory paid scan-marker stage. Review and
   approve attendance's current version separately; see [attendance](attendance.md).
   Use `prepare-attendance` for a new/current-source review, inspect the workbook,
   then `approve-attendance --confirm-reviewed` only after explicit human review.
3. **Rubric:** import offline or preview/consent to extraction. Teacher approval
   of every question, marking criterion and maximum is separate from generation.
4. **Regions:** recommend Gemini proposals after explicit cost consent, with an
   explicit offline manual choice/fallback. Review every page and box before
   approval. See [regions](regions.md).
5. **Grading:** retain the selected mode, or explain batch/item choices. Preview
   target, data, current price estimates and request bounds excluding SDK retries.
   Obtain a new `--confirm-cost` for this paid stage. Extract all students'
   metadata before any answer crops: IDs must be readable, unique and exactly
   cover the expected present-student roster before answers proceed. On failure,
   stop and report source PDF page/script numbers from `grading/id-check.json`;
   have the teacher inspect the source before separately consented recovery.
   Google SDK bounded retries
   handle transient failures; never add automatic retry loops. Report failures
   and offer manual review, quota investigation or separately consented recovery.
   Incomplete checkpoints and completed failed runs use different branches;
   see [grading recovery](grading.md#failure-recovery).
   Resume supported incomplete children with `resume-grading --run RUN`;
   `retry-grading` does not fill missing student/question pairs.
6. **Review-aids menu:** proactively offer no grouping, free lexical grouping or
   paid semantic embeddings before score review, unless already decided. Record the actual decision;
   the offline default is not a declined embedding choice.
   `cluster-answers` defaults offline/cached/local lexical.
   Paid embeddings: `--preview-embedding [--model-config PATH]`, then consented
   `--confirm-cost --revision REVISION`. The printed review/configuration revision
   binds review/grading state and selected model-config SHA-256; changes require
   a new preview and consent. Native calls require explicit `vertex_ai.project_id`
   and `vertex_ai.location`; offline grouping does not.
   Do not overwrite existing clusters or
   include identities. Caches are private, not proof of freshness or approval.
7. **Score review:** `review-grading` defaults offline; optional paid grouping
   requires explicit model settings/consent. Review all identities/marks and
   exceptions; edits and calculated suggestions do not approve anything.
8. **Post-approval menu:** proactively offer offline `report`, `analytics`,
   optional paid `ai-analysis` followed by separate review/`approve-analysis`,
   advanced reports, Moodle/LMS export, and email. Advanced DOCX/PPTX default
   offline; ask about images if unclear, honor an existing clear choice.
   Offer text-only reports, new paid backgrounds or offline verified-image reuse.
   New infographics need `--infographics --confirm-cost`, current image settings,
   source-bound teaching-content YAML and a fresh report folder. Offline
   `--reuse-infographics` verifies same-analysis originals and makes no model calls.
   Local readable diagrams and full speaker notes preserve the approved analysis;
   original and composite provenance remain distinct.
9. **Distribution:** exact preview -> separate `approve-email` -> immediately
   authorized `send-email`. SMTP acceptance is not delivery.
10. **Navigation/cleanup:** use `build-index` to refresh the managed private offline
    [HTML index](output-index.md) on resume and after every output change/failure,
    archive or cleanup. Separately confirm cleanup and verify backups; preserve
    sources, approval-bound region/grading images, reviews/history and outputs.

Approval records bind to relevant hashes; changed inputs make downstream approvals
stale. Never infer approval from file presence. Do not share partial/stale reports.
Recorded usage and priced estimates are not invoices, and request bounds do not
include SDK retries. Unknown embedding usage is `cost_usd: null` with **UNPRICED**
audit rows/subtotals, not zero cost. Skill instructions are not an executable
security boundary.

The assistant must launch the existing interactive region/score editor, verify
that it is responsive and provide its actual private link. Static previews and
asking the teacher to launch it are not substitutes. Editor launch and saved
changes do not grant approval or paid-embedding consent.
