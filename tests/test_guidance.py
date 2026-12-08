import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml
import test_grading

from handwriting_grader.cli import build_parser, main
from handwriting_grader.guidance import (
    END, START, STAGES, build_index, prepare_infographic_content, record_choice, workflow_plan,
)
from handwriting_grader.skill_guard import capabilities, guard_tool_call, hook_response
from handwriting_grader.regions import file_hash


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_grading.GradingTests("test_grading_preserves_original_scans_and_retry_uses_registered_images")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root / "output"
        self.args = (self.fixture.config, self.fixture.root, self.fixture.exam)

    def test_plan_is_read_only_and_exposes_missing_command_arguments(self):
        before = {path: file_hash(path) for path in self.root.rglob("*") if path.is_file()}
        with patch("google.genai.Client", side_effect=AssertionError("Offline plan must not create model clients")):
            plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "grade")
        self.assertIn("--model-config", plan["next_action"]["missing_flags"])
        self.assertFalse(plan["next_action"]["command_is_complete"])
        self.assertFalse(plan["approval_or_cost_consent"])
        self.assertEqual(before, {path: file_hash(path) for path in self.root.rglob("*") if path.is_file()})

    def test_required_routes_reject_skip_choices_in_helper_and_cli_without_writes(self):
        before = {path: file_hash(path) for path in self.root.rglob("*") if path.is_file()}
        for option in ("rubric", "layout"):
            for selection in ("not-applicable", "skip", "no", "none"):
                with self.subTest(option=option, selection=selection):
                    with self.assertRaisesRegex(ValueError, "mandatory stage cannot be skipped"):
                        record_choice(*self.args, option, selection, "Try to bypass required work")
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                        result = main(["record-choice", "--exam", str(self.fixture.exam),
                                       "--option", option, "--selection", selection,
                                       "--reason", "Try to bypass required work", "--confirm-choice"])
                    self.assertEqual(result, 1)
                    self.assertIn("mandatory stage cannot be skipped", errors.getvalue())
        self.assertEqual(before, {path: file_hash(path) for path in self.root.rglob("*") if path.is_file()})

    def test_unanswered_extras_do_not_replace_required_rubric_regions_or_review(self):
        with patch("handwriting_grader.rubric.read_approved_rubric", side_effect=ValueError("Not approved")):
            plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "approve-rubric")
        self.assertEqual(plan["decision_groups"][0]["id"], "preparation")
        self.assertEqual({q["option"] for q in plan["questions"]}, {"answer-sheets", "fact-check"})
        with patch("handwriting_grader.grading.approved_inputs", side_effect=ValueError("Not approved")):
            plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "review-regions")
        self.assertFalse(plan["stages"][2]["skippable"])
        self.fixture.run_grading()
        plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "review-grading")
        self.assertEqual(plan["decision_groups"][0]["id"], "review")
        self.assertFalse(plan["stages"][4]["skippable"])
        self.assertFalse((self.root / "grading" / "approval.json").exists())
        self.assertFalse((self.root / "workflow-choices.json").exists())

    def test_configured_xlsx_route_is_inferred_without_paid_extraction_or_questionnaire(self):
        (self.root / "rubric" / "rubric.xlsx").unlink()
        plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "import-rubric")
        self.assertNotIn("rubric", [q["option"] for q in plan["questions"]])
        self.assertFalse(plan["options"]["rubric"]["skippable"])
        self.assertFalse((self.root / "workflow-choices.json").exists())

    def test_legacy_invalid_core_choice_is_ignored_and_repair_preserves_history(self):
        record_choice(*self.args, "rubric", "import", "Explicit source selection")
        ledger = self.root / "workflow-choices.json"
        state = json.loads(ledger.read_text())
        legacy = {**state["choices"]["rubric"], "value": "not-applicable", "status": "not applicable"}
        state["choices"]["rubric"] = legacy
        state["history"][0]["decision"] = legacy
        ledger.write_text(json.dumps(state))
        before = ledger.read_bytes()
        with patch("handwriting_grader.rubric.read_approved_rubric", side_effect=ValueError("Not approved")):
            plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "approve-rubric")
        self.assertEqual(plan["stages"][1]["choices"]["rubric"]["status"], "undecided")
        self.assertIn("ignored for planning", plan["choice_warnings"][0])
        self.assertEqual(ledger.read_bytes(), before)
        repaired = record_choice(*self.args, "rubric", "import", "Corrected mandatory route")
        self.assertEqual(repaired["history"][:-1], state["history"])
        self.assertEqual(repaired["history"][-1]["previous"], legacy)
        self.assertEqual(repaired["choices"]["rubric"]["value"], "import")
        self.assertEqual(workflow_plan(*self.args)["choice_warnings"], [])

    def test_selected_answer_sheets_precede_scan_preflight_and_unrelated_choices(self):
        from test_answer_sheets import AnswerSheetTests
        fixture = AnswerSheetTests("test_missing_placeholder_and_duplicate_roster_fail_without_outputs")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        args = fixture.config, fixture.root, fixture.exam
        record_choice(*args, "answer-sheets", "yes", "Teacher selected printable sheets before scanning")
        with patch("google.genai.Client", side_effect=AssertionError("Offline planning")):
            action = workflow_plan(*args)["next_action"]
        self.assertEqual(action["command"][1], "answer-sheets")
        self.assertFalse((fixture.root / "output" / "answer-sheets").exists())
        partial = fixture.root / "output" / "answer-sheets"
        partial.mkdir()
        (partial / "manifest.json").write_text('{"completed": false}')
        self.assertNotIn("command", workflow_plan(*args)["next_action"])
        self.assertIn("never overwrite", workflow_plan(*args)["next_action"]["action"])

    def test_attendance_routes_preparation_then_review_without_automatic_approval(self):
        from handwriting_grader.attendance import prepare_attendance, approve_attendance
        self.fixture.config["exam"]["attendance"] = "attendance.csv"
        (self.fixture.root / "attendance.csv").write_text("ID,STATUS\n001,present\n002,present\n")
        self.fixture.exam.write_text(yaml.safe_dump(self.fixture.config))
        self.assertEqual(workflow_plan(*self.args)["next_action"]["command"][1], "prepare-attendance")
        workbook = prepare_attendance(*self.args)
        before = {path: file_hash(path) for path in workbook.parent.iterdir()}
        action = workflow_plan(*self.args)["next_action"]
        self.assertEqual(action["command"][1], "approve-attendance")
        self.assertEqual(action["review_path"], str(workbook))
        self.assertNotIn("--confirm-reviewed", action["command"])
        self.assertEqual(before, {path: file_hash(path) for path in workbook.parent.iterdir()})
        approval = approve_attendance(*self.args)
        digest = file_hash(approval)
        self.assertNotEqual(workflow_plan(*self.args)["next_action"].get("command", [None, None])[1],
                            "prepare-attendance")
        approval.write_text("{}")
        self.assertEqual(workflow_plan(*self.args)["next_action"]["command"][1], "prepare-attendance")
        self.assertNotEqual(file_hash(approval), digest)
        self.assertEqual(approval.read_text(), "{}")

    def test_invalid_existing_grading_is_preserved_without_unsupported_resume(self):
        grading = self.root / "grading"
        grading.mkdir()
        (grading / "results.json").write_text('{"completed": false}')
        action = workflow_plan(*self.args)["next_action"]
        self.assertNotIn("command", action)
        self.assertIn("invalid/unsupported", action["action"])

    def test_planner_validates_checkpoint_contents_before_suggesting_resume(self):
        grading = self.fixture.run_grading()
        (grading / "review.xlsx").unlink()
        checkpoint = grading / "results.json"
        results = json.loads(checkpoint.read_text())
        results["completed"] = False
        checkpoint.write_text(json.dumps(results))
        self.assertEqual(workflow_plan(*self.args)["next_action"]["command"][1], "resume-grading")
        results["marks"].append(results["marks"][0])
        checkpoint.write_text(json.dumps(results))
        action = workflow_plan(*self.args)["next_action"]
        self.assertNotIn("command", action)
        self.assertIn("checkpoint is invalid", action["reason"])
        self.assertEqual(json.loads(checkpoint.read_text()), results)

    def test_explicit_choices_are_persistent_idempotent_and_not_approval(self):
        record_choice(*self.args, "grouping", "semantic", "Teacher explicitly chose meaning-based grouping")
        state = record_choice(*self.args, "grouping", "semantic", "Teacher explicitly chose meaning-based grouping")
        self.assertEqual(len(state["history"]), 1)
        grading = self.fixture.run_grading()
        plan = workflow_plan(*self.args)
        self.assertEqual(plan["next_action"]["command"][1], "cluster-answers")
        self.assertIn("--preview-embedding", plan["next_action"]["command"])
        (grading / "clusters.json").write_text("{}")
        resumed = workflow_plan(*self.args)
        self.assertEqual(resumed["next_action"]["command"][1], "review-grading")
        self.assertIn("--model-config", resumed["next_action"]["missing_flags"])
        self.assertEqual(resumed["stages"][4]["choices"]["grouping"]["value"], "semantic")
        self.assertFalse((grading / "approval.json").exists())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["record-choice", "--exam", str(self.fixture.exam), "--option", "email",
                                   "--selection", "yes", "--reason", "Not yet confirmed"]), 1)
        self.assertEqual(workflow_plan(*self.args)["stages"][8]["choices"]["email"]["status"], "undecided")
        record_choice(*self.args, "email", "not-applicable", "No recipients are applicable to this exam")
        self.assertEqual(workflow_plan(*self.args)["stages"][8]["choices"]["email"]["status"], "not applicable")

    def test_post_review_options_include_embeddings_in_ledger_and_infographics_as_question(self):
        grading = self.fixture.run_grading()
        self.fixture.fill_review(grading / "review.xlsx")
        test_grading.approve_grading(*self.args)
        plan = workflow_plan(*self.args)
        self.assertIn("infographics", [question["option"] for question in plan["questions"]])
        self.assertIn("grouping", plan["stages"][4]["choices"])
        self.assertEqual(plan["stages"][4]["choices"]["grouping"]["status"], "undecided")

    def test_output_choices_are_grouped_and_saved_menu_is_not_asked_again(self):
        grading = self.fixture.run_grading()
        self.fixture.fill_review(grading / "review.xlsx")
        test_grading.approve_grading(*self.args)
        plan = workflow_plan(*self.args)
        group = plan["next_action"]["decision_group"]
        self.assertEqual(group["id"], "outputs")
        self.assertEqual({q["option"] for q in group["questions"]},
                         {"reports", "statistics", "ai-analysis", "office", "infographics", "moodle", "email"})
        self.assertNotIn("grouping", [q["option"] for q in plan["questions"]])
        approval_hash = file_hash(grading / "approval.json")
        for question in group["questions"]:
            value = "none" if question["option"] == "infographics" else "no"
            record_choice(*self.args, question["option"], value, "Teacher submitted menu with no extras selected")
        resumed = workflow_plan(*self.args)
        self.assertEqual([g["id"] for g in resumed["decision_groups"]], ["finish"])
        self.assertEqual(resumed["next_action"]["decision_group"]["id"], "finish")
        record_choice(*self.args, "retention", "keep", "Teacher chose to keep outputs")
        self.assertEqual(workflow_plan(*self.args)["decision_groups"], [])
        self.assertEqual(file_hash(grading / "approval.json"), approval_hash)
        self.assertFalse((self.root / "reports").exists())

    def test_declined_analysis_blocks_dependencies_without_more_skip_questions(self):
        grading = self.fixture.run_grading()
        self.fixture.fill_review(grading / "review.xlsx")
        test_grading.approve_grading(*self.args)
        record_choice(*self.args, "ai-analysis", "no", "Teacher declined analysis in the output menu")
        record_choice(*self.args, "reports", "yes", "Teacher selected marked reports only")
        plan = workflow_plan(*self.args)
        self.assertTrue(any(action.get("command", ["", ""])[1] == "report"
                            for action in plan["next_action"]["available"]))
        self.assertFalse({"office", "infographics"} & {q["option"] for q in plan["questions"]})
        self.assertEqual(plan["stages"][7]["choices"]["office"]["status"], "blocked")
        self.assertIn("no current approved analysis", plan["stages"][7]["choices"]["office"]["reason"])
        self.assertNotIn("office", json.loads((self.root / "workflow-choices.json").read_text())["choices"])

    def test_stale_sources_do_not_erase_explicit_choices(self):
        record_choice(*self.args, "layout", "paid", "Teacher selected layout suggestions")
        self.fixture.exam.write_text("changed: true\n")
        plan = workflow_plan(*self.args)
        self.assertEqual(plan["stages"][2]["status"], "stale")
        self.assertEqual(plan["stages"][2]["choices"]["layout"]["value"], "paid")

    def test_index_preserves_user_sections_legacy_guidance_and_fixed_order(self):
        path = self.root / "index.html"
        path.write_text("<html>USER PREFIX" + START + "<p>Old warning &amp; notes</p>" + END + "USER SUFFIX</html>")
        record_choice(*self.args, "grouping", "none", "Teacher declined grouping")
        with patch("google.genai.Client", side_effect=AssertionError("No network")):
            build_index(*self.args)
            first = path.read_text()
            build_index(*self.args)
        text = path.read_text()
        self.assertTrue(text.startswith("<html>USER PREFIX"))
        self.assertTrue(text.endswith("USER SUFFIX</html>"))
        self.assertIn("Old warning &amp;amp; notes", text)
        self.assertEqual(text.count(START), 1)
        positions = [text.index(title) for _, title in STAGES]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("grouping: skipped (none)", text)
        self.assertEqual(first.count("Preserved earlier managed guidance"), text.count("Preserved earlier managed guidance"))
        self.assertNotIn("<script", text)
        path.write_text("Unmanaged teacher notes")
        with self.assertRaisesRegex(ValueError, "Unmanaged"):
            build_index(*self.args)
        self.assertEqual(path.read_text(), "Unmanaged teacher notes")

    def test_unverified_existing_outputs_are_not_current_or_approved(self):
        directory = self.root / "ai-analysis" / "reports <draft>"
        directory.mkdir(parents=True)
        (directory / "manifest.json").write_text('{"completed": true}')
        (directory / "class-presentation.pptx").write_text("unverified")
        text = build_index(*self.args).read_text()
        self.assertIn("reports%20%3Cdraft%3E", text)
        self.assertIn("unverified", text)
        self.assertIn("not sharing approval", text)

    def test_index_closes_temporary_file_before_replace_for_windows(self):
        original_file = tempfile.NamedTemporaryFile
        original_replace = os.replace
        files = []

        def temporary_file(**kwargs):
            file = original_file(**kwargs)
            files.append(file)
            return file

        def replace(source, destination):
            self.assertTrue(files[-1].closed)
            return original_replace(source, destination)

        with patch("handwriting_grader.guidance.tempfile.NamedTemporaryFile", side_effect=temporary_file):
            with patch("handwriting_grader.guidance.os.replace", side_effect=replace):
                self.assertTrue(build_index(*self.args).is_file())

    def test_scaffold_uses_current_approval_and_cannot_generate_placeholder_reports(self):
        self.fixture.prepare_image_analysis()
        output = self.root / "ai-analysis" / "draft-content.yaml"
        with patch("google.genai.Client", side_effect=AssertionError("No network")):
            prepare_infographic_content(*self.args, output)
        content = yaml.safe_load(output.read_text())
        self.assertEqual(content["analysis_approval_sha256"], file_hash(output.parent / "approval.json"))
        self.assertEqual([section["label"] for section in content["sections"]], ["Class overview", "Question 1"])
        index = build_index(*self.args).read_text()
        self.assertIn('href="ai-analysis/review.xlsx"', index)
        from handwriting_grader.advanced import _load_infographic_content
        with self.assertRaisesRegex(ValueError, "nonempty"):
            _load_infographic_content(output.parent, output,
                                     [{"label": "Class overview"}, {"label": "Question 1"}],
                                     content["analysis_approval_sha256"])
        with self.assertRaises(FileExistsError):
            prepare_infographic_content(*self.args, output)

    def test_child_planning_never_suggests_implicit_original_grading(self):
        plan = workflow_plan(*self.args, run_id="new-child")
        self.assertNotIn("command", plan["next_action"])
        self.assertIn("child", plan["next_action"]["action"])

    def test_installed_cli_routes_planning_choice_index_and_scaffold(self):
        with redirect_stdout(io.StringIO()) as buffer:
            self.assertEqual(main(["workflow-plan", "--exam", str(self.fixture.exam), "--json"]), 0)
        self.assertFalse(json.loads(buffer.getvalue())["approval_or_cost_consent"])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["record-choice", "--exam", str(self.fixture.exam), "--option", "grouping",
                                   "--selection", "lexical", "--reason", "Explicit teacher selection",
                                   "--confirm-choice"]), 0)
        with redirect_stdout(io.StringIO()) as buffer:
            self.assertEqual(main(["build-index", "--exam", str(self.fixture.exam)]), 0)
        self.assertEqual(buffer.getvalue().strip(), (self.root / "index.html").as_uri())
        self.fixture.prepare_image_analysis()
        target = self.root / "ai-analysis" / "cli-draft.yaml"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["prepare-infographic-content", "--exam", str(self.fixture.exam),
                                   "--output", str(target)]), 0)
        self.assertTrue(target.is_file())

    def test_planner_preserves_required_vertex_targets_without_aws_commands(self):
        action = workflow_plan(*self.args)["next_action"]
        self.assertIn("--project", action["missing_flags"])
        self.assertIn("--location", action["missing_flags"])
        surface = capabilities(build_parser())
        self.assertNotIn("discover-bedrock", surface)
        self.assertNotIn("lookup-prices", surface)

    def test_paid_layout_choice_routes_to_supported_preview_then_existing_editor(self):
        (self.root / "regions" / "approval.json").unlink()
        record_choice(*self.args, "layout", "paid", "Explicit teacher selection")
        action = workflow_plan(*self.args)["next_action"]
        self.assertEqual(action["command"][1], "suggest-regions")
        self.assertIn("--model-config", action["missing_flags"])
        (self.root / "regions" / "ai_suggestions.json").write_text("{}")
        self.assertEqual(workflow_plan(*self.args)["next_action"]["command"][1], "review-regions")

    def test_visual_mode_is_not_silently_replaced_with_text_only_reports(self):
        self.fixture.prepare_image_analysis()
        from handwriting_grader.guidance import OPTIONS
        record_choice(*self.args, "office", "yes", "Teacher selected Office reports")
        pending = workflow_plan(*self.args)["next_action"]["available"]
        self.assertFalse(any(action.get("command", ["", ""])[1] == "advanced-report" for action in pending))
        self.assertTrue(any("grouped output menu" in action["action"] for action in pending))
        selections = {"reports": "no", "statistics": "no", "ai-analysis": "yes", "office": "yes",
                      "infographics": "new", "moodle": "no", "email": "no", "retention": "keep"}
        for option, value in selections.items():
            self.assertIn(value, OPTIONS[option][1])
            record_choice(*self.args, option, value, "Explicit teacher selection")
        actions = workflow_plan(*self.args)["next_action"]["available"]
        self.assertFalse(any("Existing ai-analysis is stale" in action["action"] for action in actions))
        report = next(action for action in actions if action.get("command", [None, None])[1] == "advanced-report")
        self.assertIn("--infographics", report["command"])
        self.assertIn("--image-model-config", report["missing_flags"])
        record_choice(*self.args, "infographics", "reuse", "Teacher selected offline reuse")
        report = next(action for action in workflow_plan(*self.args)["next_action"]["available"]
                      if action.get("command", [None, None])[1] == "advanced-report")
        self.assertIn("--reuse-infographics", report["missing_flags"])
        self.assertFalse(report["command_is_complete"])
        (self.root / "ai-analysis" / "approval.json").unlink()
        actions = workflow_plan(*self.args)["next_action"]["available"]
        self.assertIn("approve-analysis", [action["command"][1] for action in actions if "command" in action])
        self.assertNotIn("advanced-report", [action["command"][1] for action in actions if "command" in action])
        record_choice(*self.args, "email", "yes", "Teacher selected an email preview, not dispatch")
        record_choice(*self.args, "retention", "archive", "Teacher selected archive preview only")
        actions = workflow_plan(*self.args)["next_action"]["available"]
        preview = next(action for action in actions if action.get("command", [None, None])[1] == "preview-email")
        self.assertIn("--settings", preview["missing_flags"])
        self.assertIn("--recipients", preview["missing_flags"])
        self.assertTrue(any(action.get("command", [None, None])[1] == "clean" for action in actions))
        self.assertFalse(any("--confirm-send" in action.get("command", []) or "--confirm-delete" in action.get("command", []) for action in actions))

class SkillGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.private = self.repo / "example"
        self.private.mkdir()
        self.exam = self.private / "exam.yaml"
        self.exam.write_text(yaml.safe_dump({"exam": {"output_dir": "output"}}))
        self.parser = build_parser()

    def guard(self, name, args):
        return guard_tool_call({"toolName": name, "toolArgs": args}, self.parser, self.repo,
                               enabled=True, write_roots=[self.private])

    def test_contract_comes_from_real_parser(self):
        surface = capabilities(self.parser)
        self.assertIn("advanced-report", surface)
        self.assertIn("workflow-plan", surface)
        required = [flag["names"][0] for flag in surface["workflow-plan"]["flags"] if flag["required"]]
        self.assertEqual(required, ["--exam"])

    def test_guard_blocks_wrappers_chaining_notebooks_and_source_edits(self):
        for command in ("python -c 'import google.genai'", "handwriting-grader --help; python bad.py",
                        "handwriting-grader --help $(python bad.py)"):
            self.assertEqual(self.guard("bash", {"command": command})["permissionDecision"], "deny")
        self.assertEqual(self.guard("execute_code", {"code": "import google.genai"})["permissionDecision"], "deny")
        self.assertEqual(self.guard("edit", {"path": str(self.repo / "src/cli.py")})["permissionDecision"], "deny")
        self.assertEqual(self.guard("edit", {"path": str(self.private / "replacement.py")})["permissionDecision"], "deny")
        self.assertEqual(self.guard("edit", {"path": str(self.private / "output/index.html")}), {})

    def test_supported_readonly_and_help_commands_are_allowed_without_stdout_noise(self):
        for command in ("handwriting-grader capabilities --json", f"handwriting-grader workflow-plan --exam {self.exam} --json",
                        "handwriting-grader grade --help"):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                self.assertEqual(self.guard("bash", {"command": command}), {})
            self.assertEqual(buffer.getvalue(), "")

    def test_explicit_confirmation_still_asks_and_outputs_cannot_target_source(self):
        command = f"handwriting-grader approve-grading --exam {self.exam} --confirm-reviewed"
        self.assertEqual(self.guard("bash", {"command": command})["permissionDecision"], "ask")
        command = f"handwriting-grader prepare-infographic-content --exam {self.exam} --output {self.repo / 'src/content.yaml'}"
        self.assertEqual(self.guard("bash", {"command": command})["permissionDecision"], "deny")

    def test_guard_is_opt_in_and_does_not_claim_a_sandbox(self):
        with patch.dict("os.environ", {"HANDWRITING_SKILL_MODE": "", "HANDWRITING_SKILL_WRITE_ROOTS": "invalid"}):
            self.assertEqual(hook_response({"toolName": "bash", "toolArgs": {"command": "python code.py"}}, self.parser, self.repo), {})

    def test_hook_cli_reads_event_and_returns_only_permission_json(self):
        event = {"toolName": "bash", "toolArgs": {"command": "python replacement.py"}}
        with patch.dict("os.environ", {"HANDWRITING_SKILL_MODE": "run", "HANDWRITING_SKILL_WRITE_ROOTS": "[]"}):
            with patch("sys.stdin", io.StringIO(json.dumps(event))), redirect_stdout(io.StringIO()) as buffer:
                self.assertEqual(main(["guard-tool", "--repo", str(self.repo)]), 0)
        self.assertEqual(json.loads(buffer.getvalue())["permissionDecision"], "deny")


if __name__ == "__main__":
    unittest.main()
