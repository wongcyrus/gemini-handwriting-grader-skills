# Detailed workflow and notebook parity

This describes the Python implementation in the working tree, not an
assertion that it is identical to the notebooks or that unpublished changes
are available in a released version. Use `grading.md`, `regions.md`,
`answer-sheets.md` and `email.md` for executable details.

## Decisions and prerequisites

The skill's [core stages](../SKILL.md#non-skippable-core-stages) and applicable
safety gates are non-skippable. Only selectable add-ons in the
[decision checklist](../SKILL.md#required-task-checklist) belong in grouped add-on menus
at preparation, before review, after approval and finish, not skip prompts per
step. Reuse submitted menu decisions; defer unanswered extras without blocking
unrelated core work. Show both categories on start/resume; never offer skip for required
work. Silence, defaults and missing configuration are not add-on skips.
Declining a required action pauses/stops the workflow, not its safety gates.

Before creating or modifying a run, inspect existing settings, stage choices
and approval bindings. Reuse VERIFIED values, including the intended Google
project/location/models; ask only unresolved decisions needed for the selected
stage. Do not repeat setup or defer all work until optional settings are supplied.
The following are a stage-needed checklist, not a questionnaire to repeat:

1. Exam name, roster XLSX and sheet, and private output directory. Confirm
   each ID, including any leading zeroes, and that ID, NAME and CLASS are
   present and unique where required. Confirm the full roster and whether
   a separately reviewed attendance list is needed.
2. The scanned PDF and its ordering, pages per student, and whether every
   script has the same layout. Preflight requires exactly one complete script
   per present student, or per roster entry without an attendance list; it
   does not infer absences, extra pages or ordering.
3. The source rubric and whether to import an existing structured XLSX or
   extract a DOCX with AI. Confirm the maximum marks and question labels.
4. State the default overall pass rule: >= 40% of approved total marks, without
   rounding up. Ask only for a requested override, setting both absolute pass
   mark and equality policy before approvals. Per-question thresholds are opt-in.
5. Only when needed: answer-sheet DOCX template; model configuration, Google
   Cloud project, location and authentication; or email recipients, sender
   and SMTP settings. Never put passwords in configuration files.

Model discovery lists metadata by default, not quota/pricing verification.
Paid capability pings require separately previewed `--probe --confirm-cost`.
Every new paid stage still requires explicit cost/data consent; retaining
settings or a prior approval does not authorize inference.

Use the repository's Python environment (`handwriting-grader`). PDF rendering uses
pure-Python `pypdfium2` (no Poppler needed); LibreOffice is only required for
optional answer-sheet DOCX-to-PDF conversion. Resolve paths relative to the exam
YAML, and keep configuration, data, caches and outputs outside version control.

## Stage-by-stage flow

Each command below is invoked as `handwriting-grader COMMAND` (from an active
virtual environment or via `.venv/bin/handwriting-grader` on Unix / `.venv\Scripts\handwriting-grader` on Windows).
The relevant references specify required arguments and error handling.

| Stage | Inputs and command | Output and required human decision |
|---|---|---|
| Optional answer sheets | Roster and DOCX template; `answer-sheets --exam EXAM` | Numbered PDFs, roster mapping, `combined.pdf` and completion manifest in `answer-sheets/`. Personalized DOCX files are temporary. Check identity, order and pagination before printing. |
| Preflight | Exam YAML, roster, scan and rubric; `preflight --exam EXAM` | Read-only check of paths, roster columns, page count and shared layout. The teacher must still confirm scan order and layout. |
| Optional attendance | Complete `ID,STATUS` CSV; `prepare-attendance`, then `approve-attendance --confirm-reviewed` | Resolve `attendance/current.json` -> `attendance/versions/<review_id>/attendance_review.xlsx`; validate that version's approval and inputs. Absences are never inferred. |
| Rubric | Structured XLSX via `import-rubric`, or DOCX via `extract-rubric` with model config, project and location | `rubric/rubric.xlsx` and manifest. DOCX extraction requires a preview and separate `--confirm-cost`. Compare every question, marking criterion and maximum to the source. |
| Optional rubric fact check | Imported/extracted rubric; `verify-rubric` with model target | Search-grounded `rubric/verification/verification.xlsx` and `verification.docx` with sources. Separate cost/data consent is required; check actual sources. It does not approve or change the rubric. |
| Rubric approval | Reviewed rubric; `approve-rubric --exam EXAM --confirm-reviewed` | Separate hash-bound approval. Reapprove after relevant changes. |
| Region preparation | Preflight-confirmed scan; `prepare-regions --exam EXAM` | First script's pages and a draft in `regions/`. No model call. |
| Region suggestions or manual choice | Prepared pages + approved rubric; recommended `suggest-regions` with configured Gemini annotation model, or explicit offline manual `review-regions` | Proposals use exact question IDs but do not approve boxes. Paid proposals require preview/consent; manual fallback remains available. |
| Region review | `review-regions --exam EXAM` | Local browser draws/edits labels and boxes. Verify every page and save it reviewed; approve only after review. ID must be on the first page. Grading additionally checks labels against the approved rubric. |
| OCR, grading and moderation | Current rubric and region approvals; `grade` with model target | New-run bounded offline FFT scanner registration handles small shifts, skew and size/scale differences on copies; uncertainty stops before model calls. Preserve `grading/original-images/` and `grading/scanner-alignment.json`. Extract all metadata first; no answers until IDs are nonempty, unique and exactly cover the expected present-student roster. ID failures stop with exact PDF pages/scripts in `grading/id-check.json` and an incomplete checkpoint. Other outputs: `grading/images/`, `results.json`, manifest and completed-run `review.xlsx`. Batch is default; item mode remains available. Application image cap is 105, preserving 35 metadata scripts × three fields; it is not a provider limit. Preview bounds excluding SDK retries and obtain cost consent. Failure is not a zero mark or guaranteed consistency. |
| Targeted failure retry | Completed grading run with failed marks or moderation errors; `retry-grading` | Isolates failed crops, re-evaluates local blank filter, re-grades failed items using SDK HttpRetryOptions, re-moderates affected questions, and refreshes review.xlsx preserving existing manual marks. Preview and cost consent required before `--confirm-cost`. |
| Resume interrupted grading | `grading/manifest.json` + `grading/results.json` with `completed: false`; `resume-grading --exam EXAM` | Supported incomplete runs only, without review workbook/approval. Preview, then new `--confirm-cost`; checkpointed work is retained but an in-flight call can repeat and be billed. |
| Incomplete failed-batch recovery | `retry-failed-batches`, or offline `export-failed-review --output FRESH_DIR` | Retry requires preview hash `--checkpoint-sha256` and new cost consent; retains successful rows and incomplete state. Export makes no calls/imports/approval. |
| Completed safety-block recovery | Completed original batch run; `bisect-failed-batch --question ID --max-requests N` | Actual Gemini safety-block classification only; revision-bound new consent. No policy bypass; blocked singletons remain unscored/manual. |
| Required grouping decision | Explicit no/free lexical/paid semantic choice; offline `cluster-answers`; paid `--preview-embedding [--model-config PATH]` | Proactively offer and record the choice before review; the lexical default is not a declined embedding choice. Native embeddings require explicit `vertex_ai.project_id`/`vertex_ai.location`. Paid `--confirm-cost --revision REVISION` binds review/grading state and selected model-config SHA-256; changes require new preview/consent. Existing clusters are not overwritten. |
| Targeted regrading | Approved parent; optional separately approved replacement rubric; `regrade` | One question is rerun for every present student in an isolated child. Preview and obtain cost consent; all identities and scores need fresh review. Use `--run CHILD` for child review and subsequent stages. |
| Identity and mark review | Completed run; `review-grading --exam EXAM`, or edit `grading/review.xlsx` | Compare every identity and answer with its crop or full page. Select distinct roster IDs and explicitly review each identity and mark. Correct answers and reasoning; failed, flagged or corrected answers require a manual mark. No saved edit is an approval. |
| Optional discrepancy check | Completed run and review workbook; `check-grading-review --exam EXAM` | Read-only private diagnostics for identity and mark discrepancies. Use `--run CHILD` for a child. Exit 0 is not human approval; exit 1 indicates discrepancies or an input error. |
| Score approval | Browser approval after explicit confirmation, or `approve-grading --exam EXAM --confirm-reviewed` | Validates complete present roster and question coverage, flags, score ranges and corrections; writes a separate hash-bound approval. |
| Basic reports | Current grading approval; `report --exam EXAM` | `reports/` contains score workbooks, individual and combined marked PDFs, available stratified samples and a completion manifest. Inspect scores and PDFs before sharing. Reviewed and raw answers/reasoning are kept separately. |
| Offline analytics | Current grading approval; `analytics --exam EXAM` | `analytics/statistics.xlsx` with overall, class and question statistics and charts, plus question box-plot PNGs. Overall/class pass results default to >= 40%; per-question pass results need explicit policies. |
| Optional AI analysis | Current grading approval; `ai-analysis` with model target | `ai-analysis/review.xlsx` for student feedback, questions and class overview. Preview and obtain separate cost/data consent before `--confirm-cost`; review and correct every item. |
| Analysis approval | Reviewed feedback; `approve-analysis --exam EXAM --confirm-reviewed` | Separate approval required before advanced reports or feedback in email. |
| Advanced reports | Current analysis approval; `advanced-report --exam EXAM` | Offline teacher DOCX/PPTX by default; compatible `--no-infographics`. Offer text-only, new paid backgrounds or verified offline reuse. New images require `--infographics --confirm-cost`, source-bound teaching-content YAML, current image settings and fresh `--report-name`. Illustrated slides are full-bleed local visuals with editable YAML and full notes; originals/composites have separate provenance. |
| Workflow guidance | `workflow-plan`, `record-choice`, `build-index`, `capabilities` | Offline parser-backed next actions, explicit run-bound choice history and fixed-order managed navigation. Choices and source-current drafts never grant approval, cost/send/delete consent or sharing permission. |
| Optional email | Current grading approval and scored PDFs, explicit CSV for present recipients and separate settings YAML; `preview-email` | Private individual `.eml` files and preview manifest; nothing is sent. Check every recipient, body and attachment. `{feedback}` also requires current analysis approval. |
| Email approval and send | Reviewed preview; `approve-email --confirm-reviewed`, then separate `send-email --confirm-send` | Requires a second explicit authorization immediately before dispatch. SMTP STARTTLS acceptance is not delivery. Inspect the delivery journal after errors; ambiguous attempts are not retried automatically. |

Similarity in newly generated runs is saved with each grade and shown during
review. The teacher may enter a similarity threshold and mark increment to
calculate a **per-answer suggestion** or preview suggestions across a
question using original OCR answers. These ignore moderation. Bulk selections
require explicit confirmation and are saved only as unreviewed manual drafts.
Corrected answers cannot use the original similarity. Older runs without a
saved similarity show it as unavailable.

## State, safety and recovery

- Approval records bind to specific inputs and review hashes. Changes can
  invalidate downstream approvals; existing generated files do not disappear
  automatically and must not be shared as if current.
- Most stages refuse to overwrite existing output. Preserve partial runs and
  choose a new output directory with the user's agreement. Only supported
  incomplete grading checkpoints resume; there is no general resume for
  other stages.
- A completed grading run (`results.json.completed: true`) is not resumable
  merely because marks failed. Use its manual review/targeted recovery branch;
  see [grading recovery](grading.md#failure-recovery).
- The grading editor retains prior workbook versions in
  `grading/review-history/`. Keep spreadsheet editors closed while using it:
  independent programs do not honor its lock and can race with a save. Never
  remove a live lock; investigate stale locks. The bearer-token localhost
  URL is private and is not a multi-user authorization system.
- Caches are opt-in for annotation, rubric extraction, OCR, grading,
  moderation and AI analysis. Shared reuse requires an explicitly selected
  private user-owned directory. Cache files can contain student data and are
  never automatically cleaned up. Model aliases can change without cache-key
  changes; cost consent and human review remain mandatory even on hits.
- A regrade can explicitly reuse an approved parent's run cache with
  `--reuse-parent-cache`; matching responses may not be freshly generated.
  Follow `regrading.md` for prerequisites and preview.
- Preserve source files, review history, delivery journals and partial
  outputs, including approval-bound `regions/images/` and `grading/images/`.
  Cleanup requires a separate confirmed plan and verified backup; missing images
  must not be silently regenerated/reapproved. No automatic notebook cleanup.
- Refresh the private assistant-maintained [offline HTML index](output-index.md)
  on resume and after every output change, failure, archive and cleanup.
  Preserve its user content, encode/escape relative links, omit student identities,
  and mark partial/stale/unverified outputs. Use `build-index --exam EXAM`
  (with `--run RUN` for a child); the generated guide is not approval or permission to publish.
- Recorded usage/priced estimates are not invoices or every SDK retry charge.
  Unknown embedding usage persists as `cost_usd: null` with **UNPRICED** audit
  rows/subtotals, not free usage. Do not promise fixed savings, accuracy or consistency.

## Notebook comparison and remaining gaps

The comparison uses the original repository's `notebbooks/step1` through
`step7` sources and `templates/questions/`, not saved notebook outputs.
“Implemented” means a corresponding workflow exists, not exact parity.

| Original area | Current status and missing or intentionally different behavior |
|---|---|
| Step 1: personalized answer sheets | Core generation and merge implemented, including ordinary Word text boxes and hyperlink text. Placeholders in Word fields and multi-paragraph fields are unsupported; LibreOffice and template appearance still need real-environment review. Original cleanup is not automated. |
| Step 2: rubric | Extraction, XLSX import, review and optional grounded verification implemented, with XLSX and Word review outputs. Verification format, prompts and agent orchestration differ; extraction quality and live search grounding remain unverified. |
| Step 3: annotations | Browser editing and optional suggestions replace notebook widgets. The initial layout must be shared; duplicate canonical labels are rejected. Later crop proposals can adjust a selected question per script for a child regrade, but cannot change its page or support mixed page layouts. |
| Step 4: OCR and scoring | Core ID, NAME and CLASS OCR, grading and moderation implemented through the Google Gen AI SDK, not the original ADK agent orchestration. Older runs may not contain NAME OCR. A selected question can be rerun in a separate reviewed child, including with a separately approved replacement rubric. Prompting, retries and output files are not identical. |
| Step 4: review screen | Local individual review and a per-question comparison table support filtering, sorting and navigation. Bulk similarity suggestions can be explicitly applied as unreviewed drafts. Crop adjustments are temporary visual previews unless a separate shared/per-script crop proposal is reviewed and used for a child regrade. Old results cannot recover discarded similarity. |
| Step 5: post-scoring checks | Read-only discrepancy diagnostics assist review; approval enforces complete unique present-student IDs, reviewed rows and score bounds. Explicit reviewed attendance provides a separate absence report; formatting differs from the notebook. The score editor supports resetting an unapproved review to its baseline while preserving history; automatic history cleanup is not implemented. |
| Step 6.1: reports | Score workbooks, marked PDFs and stratified samples implemented. Layout, filenames and annotations differ; confirmed cleanup preserves review/source evidence and deliverables. Explicit pass settings replace the notebook's assumed threshold. |
| Step 6.2: analytics | Student/question/class AI reviews, offline statistics, charts including question box plots, teacher DOCX and PPTX exist. Explicit per-question thresholds enable pass rates; none are inferred. Chart layout, detailed formatting and analysis prompts are not fully reproduced. Review all generated material. |
| Step 7: distribution | Individual preview, review, approval, SMTP STARTTLS send and delivery journal implemented. Recipient lookup and settings differ from the notebook; no live SMTP delivery has been verified. |
| Caching and operations | The original ADK callbacks/notebook cache are not imported. Engine uses `google-genai`, not required ADK/Framework; ADK is optional external integration. Grounded verification is not cached. No automatic cleanup or generalized recovery; explicitly confirmed archive/cleanup and supported grading recovery only. |

## Verification status

The test suite uses synthetic data, browser automation where available,
LibreOffice conversion, and local fake Vertex and SMTP services. These checks
do not establish live Vertex model availability, quality, cost, real SMTP
delivery, performance on large exams, or exact visual and scoring parity
with the notebooks. Run the tests on the current working tree after changes;
never treat test success as a teacher's approval.
