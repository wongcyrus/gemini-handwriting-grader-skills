import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import yaml
from docx import Document
from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo
from pptx import Presentation

import test_grading
from handwriting_grader.advanced import create_advanced_report, inspect_image_report
from handwriting_grader.cli import main
from handwriting_grader.infographic_layout import render_teaching_infographic
from handwriting_grader.regions import file_hash


def synthetic_png():
    output = io.BytesIO()
    metadata = PngInfo()
    metadata.add_text("Provenance", "Synthetic offline test")
    Image.new("RGB", (960, 640), "#123456").save(output, format="PNG", pnginfo=metadata)
    return output.getvalue()


def response(data):
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
            SimpleNamespace(inline_data=SimpleNamespace(data=data))]))],
        usage_metadata=SimpleNamespace(prompt_token_count=12, candidates_token_count=4, total_token_count=16),
    )


class InfographicReportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_grading.GradingTests("test_ai_analysis_requires_review_and_generates_office_reports")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        with redirect_stdout(io.StringIO()):
            self.grading, self.analysis, self.images = self.fixture.prepare_image_analysis()
        self.args = (self.fixture.config, self.fixture.root, self.fixture.exam)

    def generate(self):
        with patch("handwriting_grader.advanced.genai.Client") as factory:
            client = factory.return_value.__enter__.return_value
            client.models.generate_content.side_effect = [response(synthetic_png()), response(synthetic_png())]
            output = create_advanced_report(*self.args, infographics=True, image_model_config=self.images)
            return output, factory, client

    def test_preview_and_changed_content_or_budget_fail_before_requests_and_writes(self):
        content = self.analysis / "infographic-content.yaml"
        with patch("google.genai.Client") as client:
            preview = inspect_image_report(*self.args, image_model_config=self.images)
            self.assertEqual(preview["request_count"], 2)
            self.assertFalse((self.analysis / "reports").exists())
            selected = yaml.safe_load(content.read_text())
            selected["sections"][0]["action"] = "Review every part of the answer."
            content.write_text(yaml.safe_dump(selected))
            with self.assertRaisesRegex(ValueError, "consent preview changed"):
                create_advanced_report(*self.args, infographics=True, image_model_config=self.images,
                                       image_revision=preview["revision_token"])
            config = yaml.safe_load(self.images.read_text())
            config["image_options"]["max_requests"] = 1
            self.images.write_text(yaml.safe_dump(config))
            with self.assertRaisesRegex(ValueError, "budget"):
                inspect_image_report(*self.args, image_model_config=self.images)
            client.assert_not_called()
            self.assertFalse((self.analysis / "reports").exists())

    def test_missing_stale_or_placeholder_content_never_generates_images(self):
        path = self.analysis / "infographic-content.yaml"
        saved = yaml.safe_load(path.read_text())
        with patch("google.genai.Client") as client:
            for failure in ("missing", "stale", "placeholder", "unsupported-visual"):
                content = yaml.safe_load(yaml.safe_dump(saved))
                if failure == "missing":
                    path.unlink(missing_ok=True)
                else:
                    if failure == "stale":
                        content["analysis_approval_sha256"] = "old"
                    elif failure == "placeholder":
                        content["sections"][0]["heading"] = ""
                    else:
                        content["sections"][0]["visual"]["kind"] = "portrait"
                    path.write_text(yaml.safe_dump(content))
                with self.assertRaises(ValueError):
                    inspect_image_report(*self.args, image_model_config=self.images)
                self.assertFalse((self.analysis / "reports").exists())
            client.assert_not_called()

    def test_vertex_images_use_aggregate_only_prompts_and_full_slide_local_diagrams(self):
        protected = [directory / name for directory in (self.grading, self.analysis)
                     for name in ("review.xlsx", "manifest.json", "approval.json")]
        hashes = {path: file_hash(path) for path in protected}
        output, factory, client = self.generate()
        self.assertEqual(client.models.generate_content.call_count, 2)
        self.assertTrue(factory.call_args.kwargs["vertexai"])
        self.assertEqual(factory.call_args.kwargs["http_options"].retry_options.attempts, 1)
        for call in client.models.generate_content.call_args_list:
            self.assertNotIn("Reviewed freeform analysis.", call.kwargs["contents"])
            self.assertNotIn("001", call.kwargs["contents"])
            self.assertIn("Do not draw letters, words, numbers", call.kwargs["contents"])
        manifest = json.loads((output / "manifest.json").read_text())
        self.assertTrue(manifest["completed"])
        self.assertEqual(len(Document(output / "teacher-report.docx").inline_shapes), 2)
        presentation = Presentation(output / "class-presentation.pptx")
        self.assertEqual(len(presentation.slides), 2)
        for slide, item in zip(presentation.slides, manifest["presentation_images"]):
            picture = slide.shapes[0]
            self.assertEqual(len(slide.shapes), 1)
            self.assertEqual((picture.left, picture.top), (0, 0))
            self.assertEqual((picture.width, picture.height),
                             (presentation.slide_width, presentation.slide_height))
            self.assertEqual(picture.image.size, (1440, 810))
            self.assertEqual((output / item["original_image"]).read_bytes(), synthetic_png())
            self.assertNotEqual(file_hash(output / item["path"]), file_hash(output / item["original_image"]))
            self.assertIn("Reviewed freeform analysis.", slide.notes_slide.notes_text_frame.text)
            self.assertIn("Teacher review required", slide.notes_slide.notes_text_frame.text)
        self.assertEqual(hashes, {path: file_hash(path) for path in protected})

    def test_offline_reuse_preserves_originals_and_rejects_paid_overrides(self):
        original, _, _ = self.generate()
        protected = {path: file_hash(path) for path in original.iterdir() if path.is_file()}
        with patch("google.genai.Client") as client, redirect_stdout(io.StringIO()):
            for flags in (["--confirm-cost"], ["--image-model-config", str(self.images)], ["--no-infographics"]):
                self.assertEqual(main(["advanced-report", "--exam", str(self.fixture.exam),
                                       "--reuse-infographics", str(original), "--report-name", "rebuilt", *flags]), 1)
                self.assertFalse((self.analysis / "rebuilt").exists())
            self.assertEqual(main(["advanced-report", "--exam", str(self.fixture.exam),
                                   "--reuse-infographics", str(original), "--report-name", "rebuilt"]), 0)
            client.assert_not_called()
        rebuilt = self.analysis / "rebuilt"
        manifest = json.loads((rebuilt / "manifest.json").read_text())
        self.assertEqual(manifest["image_reuse"]["new_model_requests"], 0)
        for image in manifest["images"]:
            self.assertEqual((rebuilt / image["path"]).read_bytes(), (original / image["path"]).read_bytes())
        self.assertEqual(protected, {path: file_hash(path) for path in protected})
        self.assertFalse((rebuilt / "telemetry").exists())

    def test_reuse_rejects_incomplete_escaped_or_changed_sources_before_writes(self):
        original, _, _ = self.generate()
        path = original / "manifest.json"
        saved = json.loads(path.read_text())
        with patch("google.genai.Client") as client:
            for change in ({"completed": False}, {"analysis_approval_sha256": "stale"},
                           {"images": [{**saved["images"][0], "path": "../outside.png"}, saved["images"][1]]}):
                path.write_text(json.dumps({**saved, **change}))
                with self.assertRaises(ValueError):
                    create_advanced_report(*self.args, reuse_infographics=original, report_name="rebuilt")
                self.assertFalse((self.analysis / "rebuilt").exists())
            path.write_text(json.dumps(saved))
            (original / saved["images"][0]["path"]).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "hash changed"):
                create_advanced_report(*self.args, reuse_infographics=original, report_name="rebuilt")
            client.assert_not_called()
            self.assertFalse((self.analysis / "rebuilt").exists())

    def test_invalid_second_image_retains_partial_manifest_and_unpriced_failed_attempt(self):
        with patch("google.genai.Client") as factory, redirect_stdout(io.StringIO()):
            client = factory.return_value.__enter__.return_value
            client.models.generate_content.side_effect = [response(synthetic_png()), response(b"not a PNG")]
            self.assertEqual(main(["advanced-report", "--exam", str(self.fixture.exam), "--infographics",
                                   "--image-model-config", str(self.images), "--confirm-cost"]), 1)
            self.assertEqual(main(["cost-report", "--exam", str(self.fixture.exam)]), 0)
        output = self.analysis / "reports"
        manifest = json.loads((output / "manifest.json").read_text())
        self.assertFalse(manifest["completed"])
        self.assertEqual(len(manifest["images"]), 1)
        self.assertTrue((output / "failure.json").is_file())
        self.assertFalse((output / "teacher-report.docx").exists())
        failed = json.loads((output / "telemetry/gemini_failures.jsonl").read_text())
        self.assertIsNone(failed["cost_usd"])
        self.assertIsNone(failed["usage"])
        summary = json.loads((output / "cost_summary.json").read_text())
        self.assertEqual(summary["total_calls"], 2)
        self.assertEqual(summary["unpriced_calls"], 1)

    def test_sdk_exception_preserves_original_failure_and_records_one_unpriced_attempt(self):
        with patch("google.genai.Client") as factory, redirect_stdout(io.StringIO()):
            client = factory.return_value.__enter__.return_value
            client.models.generate_content.side_effect = RuntimeError("Synthetic SDK failure")
            self.assertEqual(main(["advanced-report", "--exam", str(self.fixture.exam), "--infographics",
                                   "--image-model-config", str(self.images), "--confirm-cost"]), 1)
        client.models.generate_content.assert_called_once()
        output = self.analysis / "reports"
        self.assertFalse(json.loads((output / "manifest.json").read_text())["completed"])
        self.assertFalse((output / "teacher-report.docx").exists())
        failure = json.loads((output / "telemetry/gemini_failures.jsonl").read_text())
        self.assertEqual(failure["message"], "Synthetic SDK failure")
        self.assertEqual(failure["error_type"], "RuntimeError")
        summary = json.loads((output / "cost_summary.json").read_text())
        self.assertEqual(summary["total_calls"], 1)
        self.assertEqual(summary["unpriced_calls"], 1)
        self.assertEqual(summary["total_images"], 0)

    def test_content_changed_during_generation_blocks_the_next_request(self):
        path = self.analysis / "infographic-content.yaml"

        def change_content(**kwargs):
            path.write_text(path.read_text() + "\n# changed during the request\n")
            return response(synthetic_png())

        with patch("google.genai.Client") as factory:
            client = factory.return_value.__enter__.return_value
            client.models.generate_content.side_effect = change_content
            with self.assertRaisesRegex(ValueError, "inputs or configuration changed"):
                create_advanced_report(*self.args, infographics=True, image_model_config=self.images)
        self.assertEqual(client.models.generate_content.call_count, 1)
        manifest = json.loads((self.analysis / "reports/manifest.json").read_text())
        self.assertFalse(manifest["completed"])
        self.assertEqual(len(manifest["images"]), 1)

    def test_visual_relationships_are_distinct_and_labels_stay_inside_slide(self):
        nodes = [{"icon": "book", "label": "Theory"}, {"icon": "tools", "label": "Practice"},
                 {"icon": "lightbulb", "label": "Problem solving"}, {"icon": "briefcase", "label": "Work"}]
        layouts = []
        original_text = ImageDraw.ImageDraw.text

        def bounded_text(draw, position, text, *args, **kwargs):
            left, top, right, bottom = draw.textbbox(
                position, text, font_size=kwargs["font_size"], anchor=kwargs.get("anchor"))
            self.assertGreaterEqual(min(left, top), 0)
            self.assertLessEqual(right, 1440)
            self.assertLessEqual(bottom, 810)
            return original_text(draw, position, text, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", autospec=True, side_effect=bounded_text):
            for kind, count in (("process", 3), ("combine", 3), ("comparison", 2), ("pathway", 2), ("hub", 4)):
                image = render_teaching_infographic(
                    {"section_label": "Question 1", "heading": "Connect ideas visually",
                     "visual": {"kind": kind, "nodes": nodes[:count], "tip": "Explain the connection.",
                                "relation": "Successful completion"}}, synthetic_png())
                layouts.append(image.tobytes())
        self.assertEqual(len(set(layouts)), 5)
