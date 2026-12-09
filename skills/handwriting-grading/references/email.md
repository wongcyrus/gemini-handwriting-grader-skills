# Email distribution

## Inputs and privacy

Require approved grading and completed, current scored PDFs. Ask the user
only for unresolved distribution settings; reuse VERIFIED selections but still
review the exact new preview and obtain separate dispatch authorization.
Require an explicit `ID,EMAIL` CSV matching every present roster ID and a separate YAML
with `sender`, `smtp_host`, `smtp_port`, `smtp_username`, `subject` and
`body`. Never guess email addresses or store a password in these files.
Without an attendance list, every roster entry is present. Never infer or
email absentees automatically. The subject supports `{name}`, `{marks}`, `{exam}`; the body also supports
`{feedback}`, which requires reviewed and approved AI analysis. Credentials
are read from the local `HANDWRITING_SMTP_PASSWORD` environment variable.
Never print or commit credentials, previews, student data or generated PDFs.

## Procedure

1. Run `handwriting-grader preview-email --exam /path/to/exam.yaml
   --settings /private/email.yaml --recipients /private/recipients.csv`.
   (`--recipients` accepts either `ID,EMAIL` or a Moodle participants CSV with
   `ID number` and `Email address` columns; it automatically matches present roster
   students.)
   This creates private `.eml` files and `email/preview.json`; it sends nothing.
2. Ask the user to review every exact recipient, subject, body and PDF
   attachment. Then run `approve-email --exam /path/to/exam.yaml
   --confirm-reviewed` only after explicit human approval.
3. Immediately before dispatch obtain separate explicit authorization. Run
   `send-email --exam /path/to/exam.yaml --confirm-send`. SMTP uses STARTTLS;
   the program rechecks source, preview, approval and attachments.

Refresh the private [output index](output-index.md) after preview, approval,
dispatch journal changes, exports or failure. Link preview/collection folders;
never enumerate recipients or student identities in the index.

## Failure handling

No automatic retry is performed: `email/delivery.json` records accepted
messages and any in-flight message. SMTP success means accepted, not delivered.
An error after submission can be ambiguous; reconcile with the SMTP provider
and recipients before manually deciding on any further dispatch. Never delete
or reset the journal automatically. Existing previews are not overwritten.
Changing inputs or feedback invalidates approval; preserve stale output and
discuss how to start again. SMTP has only been tested with a mock, not live.

## Moodle / LMS Bulk Release

For releasing marks, feedback, and marked PDFs via Moodle instead of email (including creating the Moodle Assignment and downloading/uploading the grading worksheet), see [moodle.md](moodle.md). You can also pass Moodle's participants CSV to `moodle-export --participants` to generate `output/moodle/recipients.csv` for `preview-email`.
