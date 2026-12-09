# Moodle / LMS Bulk Release (`moodle-export`)

Use `moodle-export` to release individual marks, personalized AI feedback (when `ai-analysis` is approved), and marked script PDFs through **Moodle** without sending emails.

## 1. Create the Assignment in Moodle (for paper/handwriting tests)

1. In your Moodle course, turn editing on and **Add an activity or resource → Assignment**.
2. Name the assignment (for example, the exam name).
3. Under **Submission types**, **uncheck** *Online text* and *File submissions* (students submitted on paper, not in Moodle).
4. Under **Feedback types**, enable **Feedback comments**, **Feedback files**, and **Offline grading worksheet** (leave *Annotate PDF* unchecked and *Comment inline* set to `No`).
5. Under **Notifications**, check *Default for 'Notify student'* (`Yes` notifies students on upload; set to `No` if you prefer to release silently first).
6. Under **Grade**, set **Type** to `Point`, **Maximum grade** to the approved rubric total marks, and optionally **Grade to pass** to the exam pass mark.
7. Save the assignment.

## 2. Download the Moodle CSV(s)

1. Open the Assignment → **View all submissions** → **Grading action** dropdown → **Download grading worksheet** (saves a `.csv` file).
2. *(Optional, only if you also want an email `recipients.csv`)*: Open Moodle **Participants** → select all → **Download table data as Comma separated values (.csv)**.

## 3. Run `moodle-export` (Offline)

```bash
handwriting-grader moodle-export --exam /path/to/exam.yaml \
  [--worksheet /path/to/grading_worksheet.csv] \
  [--participants /path/to/courseid_participants.csv]
```

- **Per-Student Combined PDFs** (`output/moodle/student_pdfs/<ID>_<Name>.pdf`): Always generated. Merges an A4 personalized AI feedback & score cover page (if `ai-analysis` is approved) ahead of each student's marked exam script PDF.
- **Moodle Assignment Bulk Upload** (`output/moodle/grading_worksheet_filled.csv` + `output/moodle/feedback_files.zip`): Generated when `--worksheet` is passed. Fills `Grade` and `Feedback comments` and packages each student's combined PDF under Moodle's `<Full name>_<ParticipantID>_assignsubmission_file_/` naming format.
- **Email Recipients Helper** (`output/moodle/recipients.csv`): Generated when `--participants` is passed, extracting matched `ID,EMAIL` pairs for `preview-email`.

## 4. Upload Results Back to Moodle

In the Moodle Assignment → **View all submissions** → **Grading action**:
1. **Upload grading worksheet** → upload `output/moodle/grading_worksheet_filled.csv`.
2. **Upload multiple feedback files in a zip** → upload `output/moodle/feedback_files.zip`.
