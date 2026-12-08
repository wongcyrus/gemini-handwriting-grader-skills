"""Offline workflow navigation; decisions never grant approval or cost consent."""

import html
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import yaml

from .regions import atomic_json, file_hash
from .run_context import run_directory


STAGES = (
    ("preparation", "Preparation/attendance"),
    ("rubric", "Rubric"),
    ("regions", "Regions"),
    ("grading", "Grading/recovery"),
    ("review", "Grouping/score review"),
    ("reports", "Reports/statistics"),
    ("analysis", "AI analysis/review"),
    ("office", "Word/PPT/infographics"),
    ("distribution", "Export/email"),
    ("retention", "Retention"),
)
OPTIONS = {
    "answer-sheets": ("preparation", ("yes", "no"), "Printable answer sheets (offline)"),
    "rubric": ("rubric", ("import", "extract"), "Import XLSX or paid DOCX extraction"),
    "fact-check": ("rubric", ("yes", "no"), "Cited rubric fact-checking (paid)"),
    "layout": ("regions", ("manual", "paid"), "Manual regions or paid layout suggestions"),
    "grouping": ("review", ("none", "lexical", "semantic"), "No grouping, free word matching, or paid meaning-based embeddings"),
    "reports": ("reports", ("yes", "no"), "Marked PDFs and scorebooks (offline)"),
    "statistics": ("reports", ("yes", "no"), "Statistics and plots (offline)"),
    "ai-analysis": ("analysis", ("yes", "no"), "AI feedback requiring human review (paid)"),
    "office": ("office", ("yes", "no"), "Word/PPT from approved analysis (offline)"),
    "infographics": ("office", ("none", "new", "reuse"), "Text-only, new paid visuals, or offline verified-image reuse"),
    "moodle": ("distribution", ("yes", "no"), "Moodle export (offline)"),
    "email": ("distribution", ("yes", "no"), "Separate reviewed email preview and dispatch"),
    "retention": ("retention", ("keep", "archive", "clean"), "Keep outputs, archive, or separately confirmed cleanup"),
}
REQUIRED_ROUTES = frozenset(("rubric", "layout"))
OPTIONS = {name: (stage, values if name in REQUIRED_ROUTES else values + ("not-applicable",), purpose)
           for name, (stage, values, purpose) in OPTIONS.items()}
DECISION_GROUPS = (
    ("preparation", "Preparation extras", ("answer-sheets", "fact-check")),
    ("review", "Review aids", ("grouping",)),
    ("outputs", "Post-approval outputs", ("reports", "statistics", "ai-analysis", "office", "infographics", "moodle", "email")),
    ("finish", "Retention at finish", ("retention",)),
)
START = "<!-- handwriting-grading:index:start -->"
END = "<!-- handwriting-grading:index:end -->"
LEGACY_START = "<!-- handwriting-grading:legacy:start -->"
LEGACY_END = "<!-- handwriting-grading:legacy:end -->"


def _clock():
    return datetime.now(timezone.utc).isoformat()


def _choice_status(value):
    if value == "not-applicable":
        return "not applicable"
    return "skipped" if value in ("no", "none") else "selected"


def _root(config, config_dir, config_path, run_id):
    declared = (Path(config_dir) / Path(config["exam"]["output_dir"]).expanduser())
    if declared.is_symlink():
        raise ValueError("Output directory must not be a symlink")
    base = run_directory(config, config_dir)
    root = run_directory(config, config_dir, run_id)
    inputs = [Path(config_path).resolve()]
    for key in ("roster", "scanned_pdf", "question_paper", "marking_scheme", "answer_sheet_template"):
        if config["exam"].get(key):
            inputs.append((Path(config_dir) / config["exam"][key]).expanduser().resolve())
    if any(path == base or base in path.parents for path in inputs):
        raise ValueError("Output directory must not contain exam inputs")
    return root


def _json(path):
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Unsafe or oversized workflow metadata")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Workflow metadata must be an object")
    return value


def read_choices(root, config_path, run_id):
    """Keep legacy route skips readable for repair, never as effective routes."""
    state = _json(root / "workflow-choices.json")
    if not state:
        return {"version": 1, "exam_path": str(Path(config_path).resolve()),
                "run_id": run_id, "choices": {}, "history": []}
    if (state.get("version") != 1 or state.get("exam_path") != str(Path(config_path).resolve())
            or state.get("run_id") != run_id or not isinstance(state.get("choices"), dict)
            or not isinstance(state.get("history"), list)):
        raise ValueError("Choice history belongs to a different exam/run or is invalid")
    for option, choice in state["choices"].items():
        if (option not in OPTIONS or not isinstance(choice, dict)
                or (choice.get("value") not in OPTIONS[option][1]
                    and not (option in REQUIRED_ROUTES and choice.get("value") == "not-applicable"))
                or not isinstance(choice.get("reason"), str) or not choice["reason"].strip()
                or choice.get("status") != _choice_status(choice["value"])):
            raise ValueError("Invalid explicit option choice")
    return state


@contextmanager
def _lock(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / ".workflow-guidance.lock"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.close(descriptor)
        yield
    finally:
        path.unlink()


def record_choice(config, config_dir, config_path, option, selection, reason, *, run_id=None):
    if option in REQUIRED_ROUTES and selection not in OPTIONS[option][1]:
        raise ValueError("This mandatory stage cannot be skipped; choose a supported route or pause the workflow")
    if option not in OPTIONS or selection not in OPTIONS[option][1]:
        raise ValueError("Unsupported option or selection")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValueError("Record the explicit user decision/reason (1..2000 characters)")
    root = _root(config, config_dir, config_path, run_id)
    with _lock(root):
        state = read_choices(root, config_path, run_id)
        previous = state["choices"].get(option)
        if previous and previous["value"] == selection and previous["reason"] == reason.strip():
            return state
        choice = {"value": selection, "status": _choice_status(selection),
                  "reason": reason.strip(), "recorded_at": _clock()}
        state["history"].append({"option": option, "previous": previous, "decision": choice})
        state["choices"][option] = choice
        atomic_json(root / "workflow-choices.json", state)
    return state


def _verify(function, *args, **kwargs):
    try:
        return True, function(*args, **kwargs), None
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {str(exc)[:600]}"


def _stage_status(directory, approved, reason):
    if approved:
        return "complete", "current human approval"
    if (directory / "approval.json").exists():
        return "stale", reason
    if (directory / "manifest.json").exists():
        return "awaiting human review", reason
    return "not started", reason


def _artifact_status(directory, grading, analysis, root):
    manifest = _json(directory / "manifest.json")
    if not manifest:
        return "unverified"
    if manifest.get("completed") is not True:
        return "failed" if (directory / "failure.json").exists() else "partial"
    if "analysis_approval_sha256" in manifest:
        if not analysis or manifest["analysis_approval_sha256"] != file_hash(root / "ai-analysis" / "approval.json"):
            return "stale"
    elif "grading_approval_sha256" in manifest and "review_sha256" in manifest:
        if (not grading or manifest["grading_approval_sha256"] != file_hash(root / "grading" / "approval.json")
                or manifest["review_sha256"] != file_hash(root / "grading" / "review.xlsx")):
            return "stale"
    else:
        return "unverified"
    hashes = list(manifest.get("script_pdf_sha256", {}).items())
    for key in ("images", "references", "presentation_images", "question_boxplots"):
        for entry in manifest.get(key, []):
            hashes.append((entry["path"], entry["sha256"]))
    for name, digest in hashes:
        path = directory / name
        if (path.is_symlink() or not path.resolve().is_relative_to(directory.resolve())
                or not path.is_file() or file_hash(path) != digest):
            return "stale"
    return "source-current draft"


def workflow_plan(config, config_dir, config_path, *, run_id=None):
    from .advanced import read_approved_analysis
    from .attendance import approved_attendance, current_review
    from .cli import check_exam
    from .grade_review import read_approved_grading, verify_grading_run
    from .grading import approved_inputs, validate_grading_checkpoint
    from .rubric import read_approved_rubric

    root = _root(config, config_dir, config_path, run_id)
    base = run_directory(config, config_dir)
    state = read_choices(root, config_path, run_id)
    legacy_routes = [name for name, choice in state["choices"].items()
                     if name in REQUIRED_ROUTES and choice["value"] == "not-applicable"]
    choice_warnings = [f"{name}: legacy not-applicable decision is not a valid route or approval; "
                       "preserved in the ledger but ignored for planning" for name in legacy_routes]
    state = {**state, "choices": {name: choice for name, choice in state["choices"].items()
                                 if name not in legacy_routes}}
    errors, summary = check_exam(config, config_dir)
    attendance, _, attendance_error = _verify(approved_attendance, config, config_dir, config_path)
    rubric, _, rubric_error = _verify(read_approved_rubric, config, config_dir, config_path)
    regions, _, regions_error = _verify(approved_inputs, config, config_dir, config_path)
    graded, _, graded_error = _verify(verify_grading_run, config, config_dir, config_path, run_id=run_id)
    reviewed, _, review_error = _verify(read_approved_grading, config, config_dir, config_path, run_id=run_id)
    analysis, _, analysis_error = _verify(read_approved_analysis, config, config_dir, config_path, run_id=run_id)
    statuses = {
        "preparation": ("inputs valid" if not errors and attendance else "blocked", "; ".join(errors) or attendance_error),
        "rubric": _stage_status(base / "rubric", rubric, rubric_error),
        "regions": _stage_status(base / "regions", regions, regions_error),
        "grading": ("complete" if graded else "partial" if (root / "grading").exists() else "not started", graded_error),
        "review": _stage_status(root / "grading", reviewed, review_error),
        "analysis": _stage_status(root / "ai-analysis", analysis, analysis_error),
    }
    artifacts = []
    directories = [root / "reports", root / "analytics", root / "moodle", root / "distribution",
                   root / "ai-analysis", root / "email", root / "answer-sheets"]
    analysis_root = root / "ai-analysis"
    if analysis_root.is_dir() and not analysis_root.is_symlink():
        directories.extend(path for path in sorted(analysis_root.iterdir()) if path.is_dir() and not path.is_symlink())
    for directory in directories:
        if not directory.is_dir() or directory.is_symlink():
            continue
        try:
            if directory == analysis_root:
                manifest = _json(directory / "manifest.json")
                if analysis:
                    status = "human-approved feedback"
                elif manifest.get("completed") is not True:
                    status = "failed" if (directory / "failure.json").exists() else "partial"
                else:
                    status = "unverified feedback draft"
            else:
                status = _artifact_status(directory, reviewed, analysis, root)
        except (OSError, ValueError, KeyError, TypeError):
            status = "unverified"
        artifacts.append({"path": str(directory), "status": status,
                          "sharing_approved": False})
    evidence = {
        "rubric": [base / "rubric" / "rubric.xlsx", base / "rubric" / "approval.json"],
        "regions": [base / "regions" / "manifest.json", base / "regions" / "approval.json"],
        "grading": [root / "grading" / "manifest.json", root / "grading" / "scanner-alignment.json"],
        "review": [root / "grading" / "review.xlsx", root / "grading" / "approval.json"],
        "analysis": [root / "ai-analysis" / "review.xlsx", root / "ai-analysis" / "approval.json"],
        "office": [root / "ai-analysis"],
    }
    blocked_dependencies = {}
    if not analysis and state["choices"].get("ai-analysis", {}).get("value") in ("no", "not-applicable"):
        blocked_dependencies = {option: "AI analysis was declined and no current approved analysis is available"
                                for option in ("office", "infographics")}
    stages, questions = [], []
    for name, title in STAGES:
        status, gate = statuses.get(name, ("optional", None))
        branches = {}
        for option, (stage, values, purpose) in OPTIONS.items():
            if stage != name:
                continue
            choice = state["choices"].get(option)
            branches[option] = choice or {"status": "undecided", "value": None}
            if option in blocked_dependencies and (not choice or choice["status"] == "selected"):
                branches[option] = {**branches[option], "status": "blocked", "reason": blocked_dependencies[option]}
            relevant = (name in ("preparation", "rubric") and not rubric
                        or name == "regions" and not regions
                        or name == "review" and graded and not reviewed
                        or name in ("reports", "analysis", "office", "distribution", "retention") and reviewed)
            if not choice and relevant and option not in REQUIRED_ROUTES and option not in blocked_dependencies:
                questions.append({"option": option, "purpose": purpose, "values": list(values),
                                  "skippable": True})
        stages.append({"id": name, "label": title, "status": status, "gate": gate,
                       "required": name in ("preparation", "rubric", "regions", "grading", "review"),
                       "skippable": name not in ("preparation", "rubric", "regions", "grading", "review"),
                       "choices": branches, "evidence": [str(path) for path in evidence.get(name, []) if path.exists()]})
    decision_groups = [
        {"id": name, "label": label, "questions": [q for q in questions if q["option"] in options],
         "instruction": "Offer together once at this milestone, not as per-step skip prompts; "
                        "record only explicit answers. Core stages and separate consent are not in this menu."}
        for name, label, options in DECISION_GROUPS
        if any(q["option"] in options for q in questions)
    ]
    command = ["handwriting-grader"]
    suffix = ["--exam", str(Path(config_path).resolve())] + (["--run", run_id] if run_id else [])
    sheets_action = None
    if state["choices"].get("answer-sheets", {}).get("value") == "yes":
        from .answer_sheets import prepare_inputs
        valid_sheets, inputs, sheets_error = _verify(prepare_inputs, config, config_dir, config_path)
        sheet_root = base / "answer-sheets"
        if not valid_sheets:
            sheets_action = {"action": "Resolve printable answer-sheet inputs", "reason": sheets_error}
        elif not sheet_root.exists():
            sheets_action = {"action": "Generate selected printable answer sheets before scanning (offline)",
                             "command": command + ["answer-sheets", "--exam", str(config_path)]}
        else:
            valid_manifest, manifest, _ = _verify(_json, sheet_root / "manifest.json")
            _, _, _, roster, source_hash, template_hash = inputs
            from .regions import config_hash
            if (not valid_manifest or sheet_root.is_symlink() or manifest.get("version") != 1
                    or manifest.get("completed") is not True
                    or manifest.get("roster_sha256") != source_hash
                    or manifest.get("template_sha256") != template_hash
                    or manifest.get("config_sha256") != config_hash(config)
                    or manifest.get("students") != len(roster)
                    or not (sheet_root / "combined.pdf").is_file()
                    or not (sheet_root / "students.xlsx").is_file()
                    or any(not (sheet_root / "pdfs" / f"student-{index:05d}.pdf").is_file()
                           for index in range(1, len(roster) + 1))):
                sheets_action = {"action": "Inspect preserved partial/stale answer sheets; never overwrite existing outputs"}
    if sheets_action:
        next_action = sheets_action
    elif errors:
        next_action = {"action": "Resolve input blockers", "command": command + ["preflight", "--exam", str(config_path)]}
    elif not attendance:
        current, review, error = _verify(current_review, config, config_dir, config_path)
        if current and not (review[0] / "approval.json").exists():
            next_action = {"action": "Inspect the attendance workbook, then explicitly confirm human review",
                           "command": command + ["approve-attendance", "--exam", str(config_path)],
                           "review_path": str(review[0] / "attendance_review.xlsx")}
        else:
            next_action = {"action": "Prepare a new attendance review; preserve earlier versions and approvals",
                           "command": command + ["prepare-attendance", "--exam", str(config_path)],
                           "reason": error or attendance_error}
    elif rubric and state["choices"].get("fact-check", {}).get("value") == "yes" and not (base / "rubric" / "verification").exists():
        next_action = {"action": "Preview selected cited rubric fact-checking; separate pricing/data/cost consent required",
                       "command": command + ["verify-rubric", "--exam", str(config_path)]}
    elif not rubric:
        choice = state["choices"].get("rubric", {}).get("value")
        if choice is None:
            choice = "import" if Path(config["exam"]["marking_scheme"]).suffix.lower() == ".xlsx" else "extract"
        step = "approve-rubric" if (base / "rubric" / "rubric.xlsx").exists() else "import-rubric" if choice == "import" else "extract-rubric"
        if (step == "approve-rubric" and state["choices"].get("fact-check", {}).get("value") == "yes"
                and not (base / "rubric" / "verification").exists()):
            step = "verify-rubric"
        next_action = {"action": "Review rubric or preview the selected preparation route", "command": command + [step, "--exam", str(config_path)]}
    elif not regions:
        step = "review-regions" if (base / "regions" / "manifest.json").exists() else "prepare-regions"
        if (step == "review-regions" and state["choices"].get("layout", {}).get("value") == "paid"
                and not (base / "regions" / "ai_suggestions.json").exists()):
            step = "suggest-regions"
        next_action = {"action": "Prepare/review regions", "command": command + [step, "--exam", str(config_path)]}
    elif not graded and run_id is not None and not (root / "grading").exists():
        next_action = {"action": "A new child requires explicit approved regrade proposals/lineage; never grade the original implicitly"}
    elif not graded:
        existing = root / "grading"
        valid, checkpoint, checkpoint_error = _verify(
            verify_grading_run, config, config_dir, config_path, run_id=run_id, require_completed=False)
        if valid:
            valid, _, checkpoint_error = _verify(
                validate_grading_checkpoint, checkpoint[2], checkpoint[3], summary["students"])
        if existing.exists() and (not valid or checkpoint[2].get("checkpoint_version") != 1
                                  or checkpoint[2].get("completed") is not False
                                  or checkpoint[1].get("metadata_fields", ["ID", "CLASS"]) not in
                                  (["ID", "CLASS"], ["ID", "CLASS", "NAME"])
                                  or any((existing / name).exists() for name in
                                         ("review.xlsx", "approval.json", "processing.lock"))):
            next_action = {"action": "Inspect preserved invalid/unsupported grading state; no safe resume is ready",
                           "reason": checkpoint_error or graded_error}
        else:
            step = "resume-grading" if existing.exists() else "grade"
            next_action = {"action": "Resume the current checkpoint or preview grading; separate cost consent required",
                           "command": command + [step] + suffix, "needs_model_config": step == "grade",
                           "child_run_requires_existing_regrade_lineage": run_id is not None}
    elif not reviewed:
        if state["choices"].get("grouping", {}).get("value") == "semantic":
            saved = (root / "grading" / "clusters.json").is_file()
            next_action = {"action": "Inspect/reuse saved groups with the matching embedding configuration; file presence is not validity" if saved else
                           "Preview revision-bound embeddings before score review",
                           "command": command + (["review-grading"] if saved else ["cluster-answers", "--preview-embedding"]) + suffix,
                           "additional_required_flags": ["--model-config"]}
        else:
            next_action = {"action": "Human score review", "command": command + ["review-grading"] + suffix}
    else:
        actions = []
        choices = state["choices"]
        for option, step in (("reports", "report"), ("statistics", "analytics"), ("ai-analysis", "ai-analysis"),
                             ("office", "advanced-report"), ("moodle", "moodle-export")):
            if choices.get(option, {}).get("value") != "yes":
                continue
            folder = {"report": "reports", "analytics": "analytics", "ai-analysis": "ai-analysis",
                      "advanced-report": "ai-analysis", "moodle-export": "moodle"}[step]
            if step == "ai-analysis" and not analysis and (root / "ai-analysis" / "review.xlsx").exists():
                actions.append({"action": "Human analysis review; explicitly approve only after every feedback row is reviewed",
                                "command": command + ["approve-analysis"] + suffix})
            elif step == "advanced-report" and not analysis and (root / "ai-analysis" / "review.xlsx").exists():
                actions.append({"action": "Human analysis review before Office reports",
                                "command": command + ["approve-analysis"] + suffix})
            elif step == "advanced-report" and not analysis:
                actions.append({"action": "Office reports wait for completed, human-approved AI analysis; no report command is ready"})
            elif step == "advanced-report":
                visual = choices.get("infographics", {}).get("value")
                if visual is None:
                    actions.append({"action": "Choose the presentation mode in the grouped output menu before generating Office reports"})
                    continue
                extra_flags = []
                mode = []
                if visual == "new":
                    mode = ["--infographics"]
                    extra_flags = ["--image-model-config", "--infographic-content", "--report-name"]
                elif visual == "reuse":
                    extra_flags = ["--reuse-infographics", "--infographic-content", "--report-name"]
                actions.append({"action": "Prepare content/reuse or preview the selected report; never overwrite existing reports",
                                "command": command + [step] + mode + suffix,
                                "additional_required_flags": extra_flags, "infographics_choice": visual})
            elif not (root / folder).exists():
                actions.append({"action": "Run the selected output or paid preview",
                                "command": command + [step] + suffix, "needs_model_config": step == "ai-analysis"})
            elif any(Path(item["path"]) == root / folder
                     and item["status"] not in ("source-current draft", "human-approved feedback") for item in artifacts):
                actions.append({"action": f"Existing {folder} is stale/partial/unverified; inspect preserved evidence, never overwrite"})
        if choices.get("email", {}).get("value") == "yes":
            if (root / "email" / "preview.json").exists():
                actions.append({"action": "Review existing exact recipients/attachments; preview is not approval or dispatch consent",
                                "command": command + ["approve-email"] + suffix})
            else:
                actions.append({"action": "Prepare the selected recipient/attachment preview with explicit settings and recipient paths",
                                "command": command + ["preview-email"] + suffix})
        if choices.get("retention", {}).get("value") in ("archive", "clean"):
            actions.append({"action": "Preview selected archive/cleanup scope; no deletion is authorized by this choice",
                            "command": command + ["clean"] + suffix})
        next_action = {"action": "Selected downstream actions; inspect existing artifacts before execution",
                       "available": actions, "email_retention": "Separate previews/review/confirmation remain required"}
        if not actions and decision_groups:
            next_action = {"action": "Offer one grouped add-on menu at the current milestone; core grading is complete",
                           "decision_group": decision_groups[0]}
    from .cli import build_parser
    from .skill_guard import capabilities
    surface = capabilities(build_parser())

    def annotate(action):
        if "command" in action:
            argv = action["command"]
            required = [flag["names"][0] for flag in surface[argv[1]]["flags"] if flag["required"]]
            required.extend(action.get("additional_required_flags", []))
            action["missing_flags"] = [flag for flag in required if flag not in argv]
            action["command_is_complete"] = not action["missing_flags"]
        for child in action.get("available", []):
            annotate(child)

    annotate(next_action)
    return {"version": 1, "run_id": run_id, "exam_path": str(Path(config_path).resolve()),
            "output_dir": str(root), "stages": stages, "questions": questions,
            "decision_groups": decision_groups, "choice_warnings": choice_warnings,
            "next_action": next_action, "artifacts": artifacts, "history": state["history"],
            "options": {name: {"stage": stage, "values": list(values), "purpose": purpose,
                               "skippable": name not in REQUIRED_ROUTES,
                               "kind": "required-route" if name in REQUIRED_ROUTES else "add-on"}
                        for name, (stage, values, purpose) in OPTIONS.items()},
            "input_errors": errors, "approval_or_cost_consent": False}


def _link(root, base, path, label):
    path = Path(path)
    if path.is_symlink() or not path.exists() or not path.resolve().is_relative_to(base.resolve()):
        return html.escape(label)
    href = quote(Path(os.path.relpath(path, root)).as_posix(), safe="/")
    return f'<a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'


def build_index(config, config_dir, config_path, *, run_id=None):
    root = _root(config, config_dir, config_path, run_id)
    base = run_directory(config, config_dir)
    with _lock(root):
        path = root / "index.html"
        if path.is_symlink() or path.exists() and (path.stat().st_nlink != 1 or path.stat().st_size > 4 * 1024 * 1024):
            raise ValueError("Unsafe index path")
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old is not None and (old.count(START) != 1 or old.count(END) != 1 or old.index(START) >= old.index(END)):
            raise ValueError("Unmanaged or ambiguous index; obtain permission for an alternate index")
        plan = workflow_plan(config, config_dir, config_path, run_id=run_id)
        legacy = ""
        if old:
            managed = old.split(START, 1)[1].split(END, 1)[0]
            if LEGACY_START in managed and LEGACY_END in managed:
                legacy = managed.split(LEGACY_START, 1)[1].split(LEGACY_END, 1)[0]
            elif 'data-handwriting-ledger="1"' not in managed:
                legacy = "<details><summary>Preserved earlier managed guidance (historical, not current approval)</summary><pre>" + html.escape(managed) + "</pre></details>"
        body = ['<section data-handwriting-ledger="1"><h1>Handwriting workflow</h1>',
                "<p>Private navigation. Selection, completion, human approval and paid consent are separate.</p>",
                "<h2>Current deliverables</h2><ul>"]
        for item in plan["artifacts"]:
            directory = Path(item["path"])
            label = f"{directory.relative_to(root)}: {item['status']} (not sharing approval)"
            body.append("<li>" + _link(root, base, directory, label) + "</li>")
            for filename in ("teacher-report.docx", "class-presentation.pptx", "all.pdf", "statistics.xlsx", "review.xlsx"):
                if (directory / filename).is_file():
                    body.append("<li>" + _link(root, base, directory / filename, f"{directory.name}/{filename}: {item['status']}") + "</li>")
        if not plan["artifacts"]:
            body.append("<li>Pending: no verified deliverables. Existing inputs are not completed outputs.</li>")
        body.append("</ul><h2>Workflow ledger</h2><table><thead><tr><th>Stage</th><th>Required/optional</th><th>Status/gate</th><th>Choices</th><th>Evidence/review</th></tr></thead><tbody>")
        for stage in plan["stages"]:
            choices = "; ".join(f"{key}: {value['status']} ({value.get('value') or 'unresolved'})"
                                for key, value in stage["choices"].items())
            links = " ".join(_link(root, base, value, Path(value).name) for value in stage["evidence"])
            body.append("<tr>" + "".join("<td>" + html.escape(str(value)) + "</td>" for value in
                        (stage["label"], "required" if stage["required"] else "optional",
                         f"{stage['status']}; {stage['gate'] or 'separate gates still apply'}", choices)) +
                        "<td>" + (links or "Pending") + "</td></tr>")
        body.append("</tbody></table><h2>Decisions and next step</h2><p>" + html.escape(plan["next_action"]["action"]) + "</p><ul>")
        for warning in plan["choice_warnings"]:
            body.append("<li>" + html.escape(warning) + "</li>")
        for group in plan["decision_groups"]:
            body.append("<li>" + html.escape(group["label"] + ": " +
                        "; ".join(q["purpose"] for q in group["questions"]) + ". " + group["instruction"]) + "</li>")
        body.extend(["</ul><details><summary>Supported commands and unresolved flags</summary><pre>",
                     html.escape(json.dumps({"decision_groups": plan["decision_groups"], "next_action": plan["next_action"]}, indent=2)),
                     "</pre></details><h2>Run history and costs</h2>",
                     "<p>Run: " + html.escape(run_id or "original") + ". Checked UTC: " + _clock() +
                     ". Unknown charges remain UNPRICED; local estimates are not Google billing.</p>",
                     "<pre>" + html.escape(json.dumps(plan["history"], indent=2)) + "</pre>"])
        for cost in sorted(root.glob("**/cost-report*")):
            if cost.is_file():
                body.append("<p>" + _link(root, base, cost, str(cost.relative_to(root))) + "</p>")
        for item in plan["artifacts"]:
            body.append("<p>" + _link(root, base, Path(item["path"]) / "manifest.json",
                                     f"{Path(item['path']).name} manifest: {item['status']}") + "</p>")
        body.extend([LEGACY_START, legacy, LEGACY_END, "</section>"])
        managed = START + "\n" + "\n".join(body) + "\n" + END
        if old is None:
            text = '<!doctype html><html lang="en"><meta charset="utf-8"><title>Private handwriting workflow</title><body>' + managed + "</body></html>"
        else:
            text = old.split(START, 1)[0] + managed + old.split(END, 1)[1]
        if (path.read_text(encoding="utf-8") if path.exists() else None) != old:
            raise ValueError("Index changed during refresh")
        temp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as file:
                temp = Path(file.name)
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    return path


def prepare_infographic_content(config, config_dir, config_path, output, *, run_id=None):
    from .advanced import _image_report_plan, read_approved_analysis

    root, validated, _, _, _, _ = read_approved_analysis(config, config_dir, config_path, run_id=run_id)
    digest = file_hash(root / "approval.json")
    sections = []
    for label in [item["label"] for item in _image_report_plan(validated)]:
        sections.append({"label": label, "heading": "", "misconception": "", "concept": "", "action": "",
                         "visual": {"kind": "process", "tip": "",
                                    "nodes": [{"icon": "book", "label": ""} for _ in range(3)]}})
    content = {"version": 1, "analysis_approval_sha256": digest, "sections": sections,
               "draft_note": "Incomplete local scaffold, not generated teaching content or approval. Fill source-supported concepts and relationships; do not invent cohort counts."}
    output = Path(output).expanduser()
    if output.is_symlink() or not output.parent.is_dir() or output.suffix.lower() not in (".yaml", ".yml"):
        raise ValueError("Choose a new file in an existing private directory")
    read_approved_analysis(config, config_dir, config_path, run_id=run_id)
    if file_hash(root / "approval.json") != digest:
        raise ValueError("Analysis changed while preparing content")
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        yaml.safe_dump(content, file, sort_keys=False)
    return output
