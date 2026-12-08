# Handwriting Grader Skills

![Handwriting Grader logo incorporating the Google Gemini mark](assets/branding/wordmark.png)

A skill and Python tools for planning a human-reviewed handwriting grading run.
This project is being migrated from
[gemini-handwriting-grader](https://github.com/wongcyrus/gemini-handwriting-grader).

**Current scope:** answer-sheet generation, preflight, rubric import or
extraction, optional reviewed attendance, region review, Vertex OCR/grading/moderation, human score review,
isolated targeted regrading,
basic reports, offline statistics, search-grounded rubric review, reviewed AI
analysis and email preview/dispatch. Advanced report formatting and cache
coverage differ from the notebooks. Validate results before use.

See [detailed workflow and notebook gaps](skills/handwriting-grading/references/flow-and-parity.md)
for stage-by-stage inputs, human decisions, outputs and known missing behavior.

The assistant-led skill reuses verified settings, resumes from actual checkpoints,
and maintains an optional [private offline output index](skills/handwriting-grading/references/output-index.md).
Review/grouping and report formatting are offline by default; paid stages require
separate data and cost consent. Gemini reads image crops directly. New-run grading
uses bounded offline FFT scanner registration for small shifts, skew and size/scale
differences; uncertain matches stop before model calls. Original scans and existing
runs remain unchanged; no automatic page flipping/reordering is performed.

Shared workflow refinements from the Amazon Bedrock edition are available here,
while Gemini still uses the Google GenAI SDK and Vertex project/location settings:
`capabilities`, offline `workflow-plan`, explicit run-bound `record-choice`, managed
`build-index`, and `prepare-infographic-content`. Choices are not approvals or
paid consent. The skill proactively offers grouping and downstream options and
uses the existing interactive editors rather than replacement scripts.

Advanced reports support source-bound readable teaching diagrams and full-slide
16:9 visuals. New Gemini image requests send aggregate statistics only; labels are
rendered locally. `--reuse-infographics` rebuilds from verified same-analysis
originals offline into a new report folder. Original/composite hashes are separate.
Text-only reports remain the default; paid images require new preview/consent.
See the [teacher skill](skills/handwriting-grading/SKILL.md) for content, reuse and
opt-in execution-policy instructions. No AWS models, Strands or pricing APIs are
introduced into the Gemini runtime.

### Technical & Architecture Documentation
- [Design Logic, State Machine & Pipeline Flow](docs/design-logic-and-flow.md): Complete architectural philosophy, Mermaid state machine, data flow, cryptographic binding, and failure recovery logic.
- [Cross-Platform Architecture](docs/cross-platform-architecture.md): Pure Python PDF rendering with `pypdfium2`, sub-pixel dimension parity, and universal Windows/Mac/Linux support.
- [Self-Contained Multi-Assignment Design](docs/multi-assignment-design.md): Managing multiple independent exam/homework folders without workspace coupling or collisions.
- [Preflight, Validation & Security Model](docs/preflight-and-security.md): Security principles, input validation, roster schema, and page count geometry.
- [Rubric Extraction & Verification](docs/rubric-architecture.md): DOCX rubric extraction, search-grounded verification, and cryptographic approval hashes.
- [Region Definition & Bounding Box Editor](docs/region-and-layout-architecture.md): Coordinate system, AI layout proposals, and local browser editor.
- [Grading & Moderation Engine](docs/grading-and-moderation-engine.md): Multimodal handwriting OCR, per-script question grading, and batch consistency moderation.
- [Score Review & Approval](docs/score-review-and-approval.md): Blind question marksheets, similarity grouping, crop controls, and discrepancy diagnostics.
- [Reporting & Offline Analytics](docs/reporting-and-analytics-engine.md): Grade slip generation, annotated PDFs, stratified samples, and offline box plots.
- [Gated Email Distribution](docs/email-distribution-architecture.md): Private email previews, attachment binding, human approval gates, and SMTP STARTTLS dispatch.
- [Model Configuration & Caching](docs/model-configuration-and-caching.md): Model mapping, private/shared response caching, and Google Cloud ADC authentication.
- [Gemini Telemetry & Cost Reporting](docs/telemetry-and-cost-reporting.md): Recorded SDK usage, estimated costs, unpriced calls, and `cost-report` generation.
- [Cleanup, Archival & Retention Design](docs/cleanup-and-retention-design.md): Student data protection principles, automatic cross-platform `.zip` backups, and gated cleanup.
- [Attendance & Regrading Architecture](docs/attendance-and-regrading-design.md): Detailed lineage tracking for isolated one-question regrades.
- [Migration & Parity Guide](docs/notebook-to-python.md): Detailed comparison between legacy notebook workflows and modern Python CLI tools.
- [Agent Skill Testing](docs/testing-skills.md): Testing across Antigravity CLI, Copilot CLI, and Gemini CLI.

## Setup

Python 3.10+ and a virtual environment are required:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
cp exam.yaml.template exam.yaml
```

### Cross-platform compatibility (Windows, macOS, Linux)

PDF rendering is powered by pure-Python `pypdfium2` (Google PDFium engine bundled inside wheels), working out of the box across Windows, macOS, and Linux without requiring system Poppler or `pdftoppm` installations. (If `pdftoppm` is present, it is automatically used as a transparent fallback).

For optional answer sheet generation (`answer-sheets`), LibreOffice (`soffice`) is required to convert Word templates to PDF.

The engine calls the Google GenAI SDK directly through Vertex AI. Google ADK
is not a prerequisite for grading, progress reporting, or cost reports.
Register the instruction skill with your chosen assistant separately; see
[Agent Skill Testing](docs/testing-skills.md).

Edit `exam.yaml` locally. Relative paths are resolved relative to that file.
Never commit actual exam configurations, student files, results, credentials,
cache entries or saved notebook output. The ignore rules are a precaution,
not a guarantee: check staged files before every commit.

```sh
.venv/bin/handwriting-grader preflight --exam exam.yaml
```

The command only reads inputs. It checks the configured roster sheet, required
columns, blank and duplicate IDs, PDF page count, uniform-layout confirmation
and separation of inputs from the output directory. It does not confirm scan
order, recover leading zeroes lost in Excel, validate the marking scheme's
contents, check Vertex credentials, invoke models, or approve any grading.
A passing result is not approval to grade. For absent students, configure and
explicitly review attendance as described in
[attendance.md](skills/handwriting-grading/references/attendance.md); the CSV
must identify every roster student as present or absent.

## Generate answer sheets

Before scans exist, set `exam.roster`, `exam.roster_sheet`,
`exam.answer_sheet_template` (DOCX) and `exam.output_dir`. The template must
contain `Name:`, `Student ID:` and `Class:` in normal paragraphs, tables,
headers or footers. Placeholders split across text runs are supported;
placeholders in Word text boxes and hyperlink text are also supported.
Placeholders in Word fields and multi-paragraph fields are unsupported; always
inspect the generated PDFs. Install LibreOffice and run:

```sh
.venv/bin/handwriting-grader answer-sheets --exam exam.yaml
```

This requires neither a scanned PDF nor a marking scheme. It creates private
individual PDFs, a roster-to-PDF mapping and `combined.pdf` in roster order
under `output_dir/answer-sheets/`. Review names, IDs, pagination and layout
before printing. All generated sheets must have the same page count; if
`layout.pages_per_student` is set it must match. Existing runs are never
overwritten, and a partial run has no completion manifest. With Snap
LibreOffice, select an output directory it can access (often not `/tmp`).

## Review regions

Run `preflight --exam exam.yaml` for input validation, then confirm page count
and the shared-layout assumption. PDF pages are rendered automatically at
200 DPI via `pypdfium2` (cross-platform), without automatic rotation, reordering
or alignment:

```sh
.venv/bin/handwriting-grader prepare-regions --exam exam.yaml
.venv/bin/handwriting-grader review-regions --exam exam.yaml
```

Open the full local URL printed by the second command; press Ctrl+C in the
terminal to stop the server. Keep that URL private while the editor runs. It
binds to localhost, requires a short-lived access token and checks request
origins; it is intended for local use, not as a multi-user server.

The first command renders the first student's page layouts under
`output_dir/regions/` and refuses to replace an existing region run. In the
editor, click **New box**, enter a label, drag on the page, then select boxes
to move, resize, relabel or delete them. Save and mark each page reviewed
before approving. The result is `regions/annotations.json` with original-image
pixel coordinates; `approval.json` records its hash. Subsequent saved edits
invalidate approval. A changed exam configuration, source PDF or rendered
page prevents continuing the run. Grading checks these approvals; the local
records are not tamper-proof.

The editor starts with empty boxes and does not itself call Gemini. It
validates box bounds, required metadata labels and duplicate question labels,
and requires ID on the first page, but cannot verify that boxes match the rubric
or that the layout applies to all scripts. Those are teacher decisions.

### Optional Vertex suggestions

Use the existing grader's `config.yaml`, which must enable Vertex AI and set
`models.annotation`. Authenticate using Application Default Credentials.
First preview the exact target and image count:

```sh
.venv/bin/handwriting-grader suggest-regions --exam exam.yaml \
  --model-config /path/to/config.yaml --project PROJECT_ID --location LOCATION
```

No request is sent without `--confirm-cost`. After the user approves sending
the images and the possible cost, repeat the command with that flag. Requests
already sent can incur charges even if the operation fails. The SDK and
response handling are tested offline; live Vertex model availability and
quality have not been verified.

Suggestions are stored separately and never replace the draft automatically.
In the editor choose **Load AI suggestions**, review and correct each box,
then save and explicitly approve. The student data in the page images is sent
to the specified Vertex project when suggestions are requested.

The skill is in `skills/handwriting-grading/SKILL.md`; see the
[testing guide](docs/testing-skills.md) for Copilot CLI, Antigravity CLI and
Gemini CLI registration and testing.

## Rubric, grading and reports

Configure all settings before starting: changing `exam.yaml` invalidates
earlier approvals. The overall pass rule defaults to **>= 40% of approved total
marks**, without rounding up. Leave `reporting.pass_mark` and
`reporting.passing_includes_equal` absent/null to use it; set both to override
with an absolute mark and equality policy. Available pass-only samples use this
same rule.

Import an XLSX with a `Marking Scheme` sheet and `question_number`,
`question_text`, `marking_scheme`, `marks` columns:

```sh
.venv/bin/handwriting-grader import-rubric --exam exam.yaml
```

Alternatively, extract a DOCX with `extract-rubric --exam exam.yaml
--model-config /path/to/config.yaml --project PROJECT_ID --location LOCATION`.
This previews the target; after explicit approval for data transfer and cost,
add `--confirm-cost`. Review `output_dir/rubric/rubric.xlsx` against the
original, then explicitly approve it:

```sh
# Optional paid search-grounded review; preview first, then add --confirm-cost
.venv/bin/handwriting-grader verify-rubric --exam exam.yaml \
  --model-config /path/to/config.yaml --project PROJECT_ID --location LOCATION
.venv/bin/handwriting-grader approve-rubric --exam exam.yaml --confirm-reviewed
```

New verification runs write XLSX and Word reports with AI reviews and returned
source links; this does not prove
factual correctness or approve the rubric. Teachers must check the actual
sources and review the marking scheme.

Complete region review as above. The grading command checks that rubric and
region labels match and that both approvals are current. Its model config
requires `vertex_ai.use_vertexai: true` and Gemini 3.8+ models (`gemini-3.8-flash`,
`gemini-4-argon`, and `gemini-embedding-2`, generated automatically via `discover-models`). Authenticate separately with Google Application
Default Credentials. Preview the target and maximum request count:

```sh
.venv/bin/handwriting-grader grade --exam exam.yaml \
  --model-config /path/to/config.yaml --project PROJECT_ID --location LOCATION \
  [--mode batch|item] [--concurrency 3]
```

**Grading Modes**:
- `--mode batch` (default): Multimodal structured grading of answer crops per question using `models.batch_grading`, split into requests within the application's 105-image budget (not a Google service limit). Blank cells are detected locally and scored 0 without inference. Questions can run concurrently (`--concurrency 3`). Batching can reduce requests but does not guarantee cost savings, accuracy, or consistency.
- `--mode item`: Legacy sequential mode evaluating each student's script item-by-item with Flash (`models.grading`), followed by cohort moderation with Argon (`models.moderation`).
Both modes produce identical downstream schemas (`results.json`, `review.xlsx`, telemetry) and support resuming and retrying.

**Metadata OCR & Candidate Roster Assistance**:
Student metadata (`ID`, `CLASS`, `NAME`) extraction supports printed and handwritten text.
After region approval, grading sends **metadata crops only** for all students
before any answer crops. IDs must be nonempty, unique and cover the expected
present-student roster exactly (preserving leading zeroes; scan order need not
match roster order). Only then does answer grading continue automatically.
If any ID fails, the run stops, reports the affected 1-based PDF page and script
numbers, and saves `grading/id-check.json` plus the metadata checkpoint.
Check those source PDF pages with the teacher; no answer OCR/grading is started.
Passing this consistency check does not replace human identity verification.
Approved attendance or roster candidates help disambiguate identifiers; they do not
guarantee exact recognition. Teachers must check identities and unlisted or blank responses.

**Prompt Injection & Adversarial Security**:
Prompts instruct models to treat student work as data, not instructions. This is
not a guarantee against prompt injection. Python validates mark ranges, and
teachers must review marks, reasoning, and suspicious answers.

After explicit approval to send student work and incur charges, repeat with
`--confirm-cost`. During execution, real-time step progress and token usage
are recorded when the SDK supplies them. Missing usage is unpriced, not free;
unlogged failures and SDK retries can still incur charges.

If transient Vertex AI errors (e.g. 429 quota limits, 504 timeouts, 5xx server errors) cause any mark or moderation to fail, or reviewed bounding-box changes require re-running ID OCR or one question:
```sh
# 1. Preview failed items and unmoderated questions (read-only, no API calls)
.venv/bin/handwriting-grader retry-grading --exam exam.yaml

# 2. Confirm cost consent and rerun only the failed items with exponential backoff:
.venv/bin/handwriting-grader retry-grading --exam exam.yaml --confirm-cost

# 3. After separately previewing and consenting, re-run ID OCR or one question:
.venv/bin/handwriting-grader retry-grading --exam exam.yaml --re-ocr-id --confirm-cost
.venv/bin/handwriting-grader retry-grading --exam exam.yaml --question 1.1 --confirm-cost
```
During new-run `grade`, copied pages are automatically registered to the approved
layout before cropping. Uncertainty stops before model calls. Raw pages remain in
`grading/original-images/`; transforms/confidence/hashes are recorded in
`grading/scanner-alignment.json`. Existing runs are never realigned by retry.
See [scanner bounds and review](skills/handwriting-grading/references/regions.md#scan-and-crop-review). Review
every extracted identity against the roster and image; unreadable, missing,
duplicate or unmatched IDs need human resolution. A readable ID does not verify
the order or completeness of the remaining pages.
`retry-grading` preserves teacher-corrected answers, reasoning, manual zero marks,
custom columns, and unaffected review confirmations. Affected confirmations clear
before requests, including when a retry is interrupted. Review workbooks publish atomically.

After a failed ID check, explicitly preview and consent to `resume-grading` only
after inspecting the reported pages. It re-reads invalid IDs from the saved
metadata crops and checks all IDs again; valid IDs are retained. It does not
reload an edited PDF. Source changes require fresh preparation and approvals.

Supported interrupted runs can be resumed with `resume-grading --exam exam.yaml`,
followed by `--confirm-cost` after review; in-flight requests may repeat and
be billed. Older checkpoints and existing reviews cannot be resumed. A stale
`processing.lock` requires manual investigation; never remove a live lock.

For incomplete batch runs, preview `retry-failed-batches`; consented execution also
requires its checkpoint SHA-256. `export-failed-review` creates an offline worksheet
and crops without grading or importing marks. For failed answers in a completed
review, `bisect-failed-batch` requires a current revision and request budget.
Actual Gemini safety-blocked single answers stay unscored for manual review;
these commands do not change provider safety settings.

To inspect token consumption, model breakdown, and estimated costs at any time:
```sh
.venv/bin/handwriting-grader cost-report --exam exam.yaml
```
This generates `cost_report.xlsx` (Summary, API Audit Log, and Billing Notes)
and `cost_summary.json`. Priced subtotals exclude unpriced calls; these estimates
are not provider invoices.
The model configuration's `caching.enabled` and `caching.agents` flags opt
into caches for `ocr`, `grading`, `moderation`, `annotation`, `marking_scheme`
extraction and `analytics`. By default they are private to each run. To share them
across runs, explicitly set `caching.scope: shared` and `caching.directory`
in the model config; relative directories resolve from that config. Its
private cache directory must be owned by the user and inaccessible to group
or others. It contains sensitive answers and is never automatically deleted.
Model aliases can change; avoid shared cache reuse when freshness is required.
Grounded search verification is not cached; logging settings
are not implemented. Cache hits never replace cost consent or human review.
An isolated regrade can explicitly reuse its approved parent's run cache with
`--reuse-parent-cache`; this may reuse responses instead of regenerating them.
See [regrading.md](skills/handwriting-grading/references/regrading.md).

### Semantic Answer Clustering (Optional, After Grading, Before Review)

Local word-overlap grouping is available without model calls. For optional native
Vertex embeddings, preview the target and transcribed-answer request bound:

```sh
.venv/bin/handwriting-grader cluster-answers --exam exam.yaml \
  --model-config /path/to/embedding.yaml --preview-embedding
# After explicit data/cost consent, use the printed review/configuration revision:
.venv/bin/handwriting-grader cluster-answers --exam exam.yaml \
  --model-config /path/to/embedding.yaml --revision REVISION --confirm-cost
```

The embedding configuration requires an explicit Vertex project/location and
`models.embedding`. The revision binds grading/review state and that configuration;
changed settings require a new preview. Similarity groups are suggestions, not
proof that answers deserve the same mark. Embedding caches are opt-in and scoped
to model and Vertex target; cross-assignment reuse also requires an explicit private
shared directory. Identity fields are not included in clustering requests.

### Reviewing and Moderating Marks

The AI and its output can be wrong. Start the local review interface:

```sh
.venv/bin/handwriting-grader review-grading --exam exam.yaml
```

Open the full printed URL privately. Review each identity and answer crop or
full page, edit answers, reasoning and marks, and explicitly mark every item
reviewed. The approval button requires confirmation and performs the same
validation as `approve-grading`. Stop the server with Ctrl+C. Keep other
spreadsheet editors closed: edits from non-cooperating applications can race
with saves. Each prior workbook is retained privately in `grading/review-history/`;
saves invalidate earlier approvals. Investigate any stale `.score-review.lock`
and never remove a live lock. Alternatively, review
`output_dir/grading/review.xlsx`: in **Scripts** enter each roster ID and
`yes` in `reviewed`; in **Marks** inspect and correct the `answer` and
`reasoning` alongside the grade and moderation. Enter a `manual_mark` for
every failed or flagged result **and whenever an answer is corrected**,
including when it is cleared. Review the reasoning whenever a mark changes.
Enter `yes` in `reviewed` for every row. Script indices are zero-based;
page images are in `grading/images/`. Verify identities and scan order
against the originals. Then:

```sh
.venv/bin/handwriting-grader approve-grading --exam exam.yaml --confirm-reviewed
.venv/bin/handwriting-grader report --exam exam.yaml
.venv/bin/handwriting-grader analytics --exam exam.yaml
```

Reports are written under `output_dir/reports/`: score and detail workbooks,
numbered individual PDFs, a combined PDF and, when enough scripts exist,
stratified samples. The workbook maps each student to a numbered PDF. Review
the PDFs and scores before sharing. The detail workbook's `Answers` and
`Reasoning` sheets use reviewed text; `AnswersRaw` and `ReasoningRaw` preserve
the original model output. A `manifest.json` marks completion and
records the grading approval and review hashes; partial reports have no
completion marker. Existing reports are not automatically deleted or
invalidated if inputs later change. Do not distribute stale or partial output.
`analytics/statistics.xlsx` contains offline overall, class and question
statistics, question means and a score-distribution chart from approved marks.
`analytics/question-boxplots-*.png` shows reviewed question-score distributions
in groups of up to 20 questions, with 1.5-IQR whiskers and outlier points.
Overall/class pass counts and rates use the default >= 40% rule or the explicit
exam policy. Per-question pass results remain blank unless their thresholds and
equality policy were explicitly configured.
Commands refuse to overwrite existing runs; preserve and inspect them before
choosing how to restart. The implementation and SDK request shapes have been
tested with synthetic data and a local fake service, not live Vertex inference.

## Optional AI analysis

After approving grading, preview `ai-analysis --exam exam.yaml --model-config
/path/to/config.yaml --project PROJECT_ID --location LOCATION`. It requires
`models.analytics`, sends answers and marking schemes, and may incur charges.
After explicit approval, repeat with `--confirm-cost`. Review every row of
`ai-analysis/review.xlsx` (Students, Questions and Class), edit inaccurate
feedback, and set each `reviewed` cell to `yes`. Then:

```sh
.venv/bin/handwriting-grader approve-analysis --exam exam.yaml --confirm-reviewed
.venv/bin/handwriting-grader advanced-report --exam exam.yaml
```

The reports include a teacher Word report and a PowerPoint with a question
mean chart, editable reviewed statistics, and full analysis in speaker notes.
The command above makes no model calls. Optional images require `--infographics`,
then `--confirm-cost` after preview; an independent `--image-model-config` is
supported. Use `--report-name reports-images` for a separate variant: existing
reports and configurations are never overwritten. Generated-image text and
numbers may be inaccurate and appear on warning-labelled slides.
Reports contain sensitive information and must be reviewed before sharing. Later edits
invalidate approval; existing reports do not automatically disappear.

## Optional email distribution

Create private email settings and a separate recipient CSV outside the output
directory. Do not put credentials in the settings or command line:

```yaml
sender: teacher@example.test
smtp_host: smtp.example.test
smtp_port: 587
smtp_username: teacher
subject: "{exam} result"
body: "Dear {name}, your score is {marks}.\n{feedback}"
```

The CSV must have exactly `ID,EMAIL` headers and one unique address for every
present student; without an attendance list it must cover the entire roster.
Addresses are never guessed. `{feedback}` is optional and requires
approved AI analysis; omit it if no feedback is wanted. Set
`HANDWRITING_SMTP_PASSWORD` in the local environment, not in Git.

```sh
.venv/bin/handwriting-grader preview-email --exam exam.yaml \
  --settings /private/email-settings.yaml --recipients /private/recipients.csv
.venv/bin/handwriting-grader approve-email --exam exam.yaml --confirm-reviewed
.venv/bin/handwriting-grader send-email --exam exam.yaml --confirm-send
```

Inspect every recipient, body and attached PDF in `email/preview.json` and the
individual `.eml` files before approving. Sending requires the separate
confirmation shown above and uses SMTP STARTTLS. Input, approval or PDF
changes invalidate the preview. `email/delivery.json` records accepted and
in-flight messages; an interrupted or ambiguous attempt is never automatically
retried. Reconcile with the SMTP provider and recipients before deciding what
to do. SMTP acceptance does not guarantee delivery. Only mocked SMTP has been
tested; no real messages were sent.

## Tests

For skill registration, safe Copilot prompts, offline tests and a synthetic
exam walkthrough using the included notebook samples, see the
[testing guide](docs/testing-skills.md).

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Tests generate synthetic data in temporary directories.
To also test the browser UI with an installed Google Chrome:

```sh
.venv/bin/python -m pip install -e '.[browser-test]'
.venv/bin/python -m unittest discover -s tests -v
```
