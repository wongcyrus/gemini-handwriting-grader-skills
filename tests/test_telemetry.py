"""Unit tests for ADK telemetry, progress reporting, and cost calculation."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from handwriting_grader.cli import main

from handwriting_grader.telemetry import (
    DEFAULT_RATES,
    CallTrace,
    TelemetryTracker,
    get_active_tracker,
    get_thinking_config,
    set_active_tracker,
)


class TestTelemetryTracker(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.log_dir = Path(self.temp_dir.name)
        self.tracker = TelemetryTracker(log_dir=self.log_dir)

    def tearDown(self):
        set_active_tracker(None)
        self.temp_dir.cleanup()

    def test_calculate_cost_flash(self):
        # gemini-3.8-flash: input=0.075, output=0.30, cached=0.01875 per 1M
        # 1,000,000 prompt tokens (non-cached) -> $0.075
        # 1,000,000 candidate tokens -> $0.30
        cost = self.tracker.calculate_cost(
            model="gemini-3.8-flash",
            prompt_tokens=1_000_000,
            candidate_tokens=1_000_000,
            cached_tokens=0,
        )
        self.assertAlmostEqual(cost, 0.375, places=5)

    def test_missing_usage_is_unpriced_in_logs_and_reports(self):
        from openpyxl import load_workbook

        for usage in (None, SimpleNamespace()):
            trace = self.tracker.record_call("embedding", "Q1", "gemini-embedding-2", usage, 1)
            self.assertIsNone(trace.cost_usd)
        self.assertEqual(self.tracker.get_summary()["unpriced_calls"], 2)
        output = self.tracker.write_cost_report(self.log_dir)
        book = load_workbook(output)
        try:
            self.assertEqual(book["API Audit Log"]["K2"].value, "UNPRICED")
            self.assertEqual(book["Summary"]["H2"].value, 2)
        finally:
            book.close()
        restored = TelemetryTracker()
        restored.load_existing_log(self.log_dir / "gemini_usage.jsonl")
        self.assertEqual(restored.get_summary()["unpriced_calls"], 2)

    def test_reasoning_is_charged_as_output_without_changing_raw_candidate_usage(self):
        self.tracker.rates_table["synthetic"] = {"input": 1, "output": 10}
        trace = self.tracker.record_call(
            "moderation", "Q1", "synthetic",
            SimpleNamespace(prompt_token_count=1_000_000, candidates_token_count=100_000,
                            thoughts_token_count=900_000), 1)
        self.assertEqual(trace.cost_usd, 11)
        self.assertEqual(trace.candidate_tokens, 100_000)
        self.assertEqual(trace.thoughts_tokens, 900_000)
        self.assertEqual(trace.total_tokens, 2_000_000)
        summary = self.tracker.get_summary()
        self.assertEqual(summary["total_output_tokens"], 100_000)
        self.assertEqual(summary["total_billable_output_tokens"], 1_000_000)
        restored = TelemetryTracker()
        restored.load_existing_log(self.log_dir / "gemini_usage.jsonl")
        self.assertEqual(restored.get_summary(), summary)
        self.tracker.write_cost_report(self.log_dir)
        report = json.loads((self.log_dir / "cost_summary.json").read_text())
        self.assertEqual(report["total_billable_output_tokens"], 1_000_000)
        self.assertEqual(report["total_cost_usd"], 11)
        failed = self.tracker.record_failed_call(
            "moderation", "Q2", "synthetic", RuntimeError("offline failure"), 1,
            usage_metadata=SimpleNamespace(thoughts_token_count=500))
        self.assertIsNone(failed.cost_usd)

    def test_infographic_response_without_image_still_records_usage(self):
        from handwriting_grader.advanced import _generate_infographic

        client = MagicMock()
        client.models.generate_content.return_value = SimpleNamespace(
            candidates=[], usage_metadata=SimpleNamespace(prompt_token_count=100),
        )
        set_active_tracker(self.tracker)
        result, error = _generate_infographic(client, "gemini-3-pro-image", "Synthetic example",
                                             self.log_dir / "image.png")
        self.assertIsNone(result)
        self.assertEqual(error, "No image data returned")
        self.assertEqual(self.tracker.traces[0].prompt_tokens, 100)
        self.assertEqual(self.tracker.traces[0].images_count, 0)
        self.assertIsNone(self.tracker.traces[0].cost_usd)
        client.models.generate_content.assert_called_once()
    def test_retry_cli_uses_manifest_pricing_and_selected_child_telemetry(self):
        model_config = self.log_dir / "models.yaml"
        model_config.write_text("pricing:\n  gemini-3.8-flash:\n    input: 2\n    output: 8\n")
        target = self.log_dir / "output" / "runs" / "child" / "grading"
        info = {
            "target": target, "failed_marks": [{}], "unmoderated_questions": [],
            "regions_updated": False, "target_question": None, "estimated_requests": 1,
            "manifest": {"project": "test-project", "location": "global",
                         "models": {"grading": "gemini-3.8-flash"}, "model_config_path": str(model_config)},
        }

        def retry(*args, **kwargs):
            get_active_tracker().record_call(
                "grading", "Q1", "gemini-3.8-flash",
                SimpleNamespace(prompt_token_count=1000, candidates_token_count=1000), 1,
            )
            return target

        with patch("handwriting_grader.cli.load_config", return_value={"exam": {"output_dir": "output"}}), \
                patch("handwriting_grader.cli.check_exam", return_value=([], {})), \
                patch("handwriting_grader.grading.inspect_retry_grading", return_value=info), \
                patch("handwriting_grader.grading.retry_grading", side_effect=retry):
            self.assertEqual(main([
                "retry-grading", "--exam", str(self.log_dir / "exam.yaml"), "--run", "child", "--confirm-cost",
            ]), 0)
        trace = json.loads((target / "telemetry" / "gemini_usage.jsonl").read_text())
        self.assertEqual(trace["cost_usd"], 0.01)
        self.assertEqual(json.loads((target / "cost_summary.json").read_text())["total_cost_usd"], 0.01)
        self.assertFalse((self.log_dir / "output" / "grading" / "telemetry").exists())

    def test_infographic_cli_uses_pricing_from_analysis_manifest(self):
        from handwriting_grader.advanced import image_generation_settings
        model_config = self.log_dir / "models.yaml"
        model_config.write_text(
            "vertex_ai:\n  use_vertexai: true\n  project_id: test-project\n  location: global\n"
            "models:\n  analytics_image: gemini-3-pro-image\n"
            "pricing:\n  gemini-3-pro-image:\n    input: 2\n    output: 8\n"
        )
        analysis = self.log_dir / "ai-analysis"
        analysis.mkdir()
        (analysis / "manifest.json").write_text(json.dumps({
            "model_config_path": str(model_config), "project": "test-project", "location": "global",
        }))

        def report(*args, **kwargs):
            get_active_tracker().record_call(
                "infographics", "Class", "gemini-3-pro-image",
                SimpleNamespace(prompt_token_count=1000, candidates_token_count=1000), 1,
            )
            return analysis / "reports"

        with patch("handwriting_grader.cli.load_config", return_value={"exam": {"output_dir": "output"}}), \
                patch("handwriting_grader.cli.check_exam", return_value=([], {})), \
                patch("handwriting_grader.run_context.run_directory", return_value=self.log_dir), \
                patch("handwriting_grader.advanced.read_approved_analysis",
                      return_value=(analysis, (None, None, None, []), None, [], None, None)), \
                patch("handwriting_grader.advanced.inspect_image_report", return_value={
                    **image_generation_settings(analysis), "request_count": 1, "revision_token": "reviewed-preview"}), \
                patch("handwriting_grader.advanced.create_advanced_report", side_effect=report):
            self.assertEqual(main(["advanced-report", "--exam", str(self.log_dir / "exam.yaml"),
                                   "--infographics", "--confirm-cost"]), 0)
        trace = json.loads((analysis / "reports" / "telemetry" / "gemini_usage.jsonl").read_text())
        self.assertEqual(trace["cost_usd"], 0.01)
        self.assertEqual(json.loads((analysis / "reports" / "cost_summary.json").read_text())["total_cost_usd"], 0.01)

    def test_calculate_cost_cached_tokens(self):
        # 500,000 cached, 500,000 regular input
        # cached: 0.5 * 0.01875 = 0.009375
        # non-cached: 0.5 * 0.075 = 0.0375
        # output: 100,000 -> 0.1 * 0.30 = 0.030
        cost = self.tracker.calculate_cost(
            model="gemini-3.8-flash",
            prompt_tokens=1_000_000,
            candidate_tokens=100_000,
            cached_tokens=500_000,
        )
        expected = 0.009375 + 0.0375 + 0.030
        self.assertAlmostEqual(cost, round(expected, 6), places=5)

    def test_calculate_cost_tier_fallback(self):
        cost = self.tracker.calculate_cost(
            model="gemini-4-hydrogen",
            prompt_tokens=1_000_000,
            candidate_tokens=100_000,
            cached_tokens=0,
        )
        self.assertAlmostEqual(cost, 1.25 + 0.50, places=4)

    def test_record_call_and_summary(self):
        usage = MagicMock()
        usage.prompt_token_count = 1000
        usage.candidates_token_count = 200
        usage.cached_content_token_count = 100
        usage.total_token_count = 1200
        usage.thoughts_token_count = 50

        trace = self.tracker.record_call(
            phase="grading",
            step_label="Q1 Script #1",
            model="gemini-3.8-flash",
            usage_metadata=usage,
            duration_sec=1.5,
        )
        self.assertEqual(len(self.tracker.traces), 1)
        self.assertEqual(trace.phase, "grading")
        self.assertEqual(trace.prompt_tokens, 1000)
        self.assertEqual(trace.candidate_tokens, 200)
        self.assertEqual(trace.cached_tokens, 100)
        self.assertGreater(trace.cost_usd, 0.0)

        # Check log file written
        jsonl = self.log_dir / "gemini_usage.jsonl"
        self.assertTrue(jsonl.exists())

        summary = self.tracker.get_summary()
        self.assertEqual(summary["total_calls"], 1)
        self.assertEqual(summary["total_input_tokens"], 1000)
        self.assertEqual(summary["total_output_tokens"], 200)
        self.assertEqual(summary["total_cached_tokens"], 100)
        self.assertIn("grading", summary["by_phase"])
        self.assertIn("gemini-3.8-flash", summary["by_model"])

    def test_write_cost_report_excel_and_json(self):
        usage = MagicMock()
        usage.prompt_token_count = 500
        usage.candidates_token_count = 150
        usage.cached_content_token_count = 0
        usage.total_token_count = 650
        usage.thoughts_token_count = 0

        self.tracker.record_call(
            phase="ocr",
            step_label="Script #1 ID",
            model="gemini-3.8-flash",
            usage_metadata=usage,
            duration_sec=0.8,
        )
        xlsx_path = self.tracker.write_cost_report(self.log_dir)
        self.assertTrue(xlsx_path.exists())
        self.assertEqual(xlsx_path.name, "cost_report.xlsx")

        summary_json = self.log_dir / "cost_summary.json"
        self.assertTrue(summary_json.exists())
        with summary_json.open(encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["total_calls"], 1)

    def test_show_progress_formatting(self):
        output = self.tracker.show_progress(
            phase="grading",
            current=2,
            total=10,
            item_label="Question 2 Script 1",
            duration_sec=1.2,
        )
        self.assertIn("[ADK Progress]", output)
        self.assertIn("20.0%", output)
        self.assertIn("Question 2 Script 1", output)

    def test_active_tracker_context(self):
        self.assertIsNone(get_active_tracker())
        set_active_tracker(self.tracker)
        self.assertIs(get_active_tracker(), self.tracker)
        set_active_tracker(None)
        self.assertIsNone(get_active_tracker())

    def test_get_thinking_config_flash_and_reasoning(self):
        # Gemini 3.8 Flash on reasoning task -> dynamic thinking (-1)
        cfg_38_reasoning = get_thinking_config("gemini-3.8-flash", is_reasoning=True)
        self.assertIsNotNone(cfg_38_reasoning)
        self.assertEqual(cfg_38_reasoning.thinking_budget, -1)

        # Gemini 3.8 Flash on perception/OCR task -> thinking budget 0
        cfg_38_ocr = get_thinking_config("gemini-3.8-flash", is_reasoning=False)
        self.assertIsNotNone(cfg_38_ocr)
        self.assertEqual(cfg_38_ocr.thinking_budget, 0)

        # Gemini 4 Argon on reasoning task -> thinking_level MEDIUM
        from google.genai import types
        cfg_4_reasoning = get_thinking_config("gemini-4-argon", is_reasoning=True)
        self.assertIsNotNone(cfg_4_reasoning)
        self.assertEqual(cfg_4_reasoning.thinking_level, types.ThinkingLevel.MEDIUM)
        self.assertIsNone(cfg_4_reasoning.thinking_budget)

        # Gemini 4 Argon on perception/OCR task -> thinking_level LOW
        cfg_4_ocr = get_thinking_config("gemini-4-argon", is_reasoning=False)
        self.assertIsNotNone(cfg_4_ocr)
        self.assertEqual(cfg_4_ocr.thinking_level, types.ThinkingLevel.LOW)
        self.assertIsNone(cfg_4_ocr.thinking_budget)

        # Legacy Gemini 1.5 -> None (no thinking_config)
        cfg_15 = get_thinking_config("gemini-1.5-flash", is_reasoning=True)
        self.assertIsNone(cfg_15)

        # Empty / None model -> None
        self.assertIsNone(get_thinking_config("", is_reasoning=True))

    def test_embedding_model_pricing_uses_known_tokens(self):
        from types import SimpleNamespace
        from handwriting_grader.telemetry import TelemetryTracker

        tracker = TelemetryTracker()
        trace = tracker.record_call(
            "embedding", "Q1", "gemini-embedding-2",
            SimpleNamespace(prompt_token_count=1_000_000, total_token_count=1_000_000),
            0.1,
        )
        self.assertEqual(trace.cost_usd, 0.2)
        unknown = tracker.record_call("embedding", "Q1", "gemini-embedding-2", None, 0.1)
        self.assertIsNone(unknown.cost_usd)


if __name__ == "__main__":
    unittest.main()
