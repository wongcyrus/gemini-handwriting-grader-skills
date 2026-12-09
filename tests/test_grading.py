import base64
import io
import importlib.util
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yaml
from openpyxl import Workbook, load_workbook
from PIL import Image
from pypdf import PdfReader, PdfWriter
from docx import Document
from pptx import Presentation
from matplotlib.axes import Axes

from handwriting_grader.advanced import approve_analysis, create_analysis
from handwriting_grader.analytics import question_boxplots, question_passing_policy
from handwriting_grader.cli import check_exam, main
from handwriting_grader.grade_review import approve_grading, read_approved_grading, validate_review
from handwriting_grader.grading import (
    StudentIDCheckFailed, VertexGrader, approved_inputs, grade_exam, render_scripts, resume_grading,
    retry_grading, safe_append,
)
from handwriting_grader.regions import atomic_json, file_hash, prepare_regions, verify_run
from handwriting_grader.reporting import passing_policy, passing_rows, report_rows, sample_rows, write_workbooks
from handwriting_grader.rubric import approve_rubric, import_rubric, write_rubric
from handwriting_grader.score_editor import ScoreServer


class FakeGrader:
    def __init__(self, models, project, location):
        self.ids = iter(["001", "002"])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def ocr(self, image, field):
        if field == "ID":
            return next(self.ids)
        if field == "NAME":
            return "Example name"
        return "A" if field == "CLASS" else "Example answer"

    def grade(self, question, answer="", image=None):
        return {"answer": "Example answer", "mark": 1.0, "similarity_score": 0.5, "reasoning": "Example"}

    def moderate(self, question, entries):
        return {
            entry["script_index"]: {
                "script_index": entry["script_index"],
                "moderated_mark": entry["mark"],
                "flag": entry["script_index"] == 0,
                "note": "Check" if entry["script_index"] == 0 else "",
            }
            for entry in entries
        }


class GradingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        book = Workbook()
        sheet = book.active
        sheet.title = "Roster"
        sheet.append(["ID", "NAME", "CLASS"])
        sheet.append(["001", "One", "A"])
        sheet.append(["002", "Two", "A"])
        book.save(self.root / "roster.xlsx")
        book.close()
        from PIL import Image, ImageDraw
        pages = []
        for idx in range(4):
            img = Image.new("RGB", (200, 300), "white")
            draw = ImageDraw.Draw(img)
            for y_off in range(2, 100, 6):
                draw.line([(0, y_off), (200, y_off)], fill="black", width=2)
            if idx % 2 == 0:
                draw.rectangle([(20, 140), (180, 210)], fill="black")
            else:
                draw.ellipse([(40, 220), (160, 285)], fill="black")
            pages.append(img)
        pages[0].save(self.root / "scan.pdf", save_all=True, append_images=pages[1:], resolution=72.0)
        write_rubric(self.root / "source.xlsx", [{
            "question_number": "Q1", "question_text": "Question",
            "marking_scheme": "Award two marks", "marks": 2,
        }])
        self.config = {
            "exam": {
                "name": "Example", "roster": "roster.xlsx", "roster_sheet": "Roster",
                "scanned_pdf": "scan.pdf", "marking_scheme": "source.xlsx", "output_dir": "output",
            },
            "layout": {"pages_per_student": 2, "same_layout_for_all": True},
        }
        self.exam = self.root / "exam.yaml"
        self.exam.write_text(yaml.safe_dump(self.config))
        self.models = self.root / "models.yaml"
        self.models.write_text(yaml.safe_dump({
            "vertex_ai": {"use_vertexai": True},
            "models": {"ocr": "gemini-3.8-flash", "grading": "gemini-3.8-flash", "moderation": "gemini-4-argon"},
        }))
        _, self.summary = check_exam(self.config, self.root)
        import_rubric(self.config, self.root, self.exam)
        approve_rubric(self.config, self.root, self.exam)
        regions = prepare_regions(self.config, self.root, 2)
        _, manifest = verify_run(self.config, self.root, self.exam)
        boxes = [
            {"x": i * 40, "y": 10, "width": 30, "height": 30, "label": label}
            for i, label in enumerate(["NAME", "ID", "CLASS", "1"])
        ]
        annotations = {"0": boxes, "1": []}
        atomic_json(regions / "draft.json", {"revision": 1, "annotations": annotations, "reviewed": [0, 1]})
        atomic_json(regions / "annotations.json", annotations)
        atomic_json(regions / "approval.json", {
            "annotations_sha256": file_hash(regions / "annotations.json"),
            "config_sha256": manifest["config_sha256"], "pdf_sha256": manifest["pdf_sha256"],
            "revision": 1,
        })

    def run_grading(self, provider=FakeGrader):
        return grade_exam(self.config, self.root, self.exam, self.models, "test-project", "global",
                          self.summary, provider_factory=provider)

    def test_one_pass_cache_config_reaches_cli_and_real_grading_manifest(self):
        from test_batch_grading import FakeBatchProvider

        class BatchMetadataProvider(FakeBatchProvider):
            def ocr_metadata_batch(self, items, fields, roster_list=None):
                return {"students": [{"script_index": item["script_index"],
                                      "id_ocr": f"{item['script_index'] + 1:03d}",
                                      "class_ocr": "A", "name_ocr": "Synthetic"}
                                     for item in items]}

        settings = yaml.safe_load(self.models.read_text())
        settings["caching"] = {"enabled": True, "agents": {
            "one_pass_grading": True, "one_pass_metadata_ocr": True}}
        self.models.write_text(yaml.safe_dump(settings))
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["grade", "--exam", str(self.exam), "--model-config", str(self.models),
                                   "--project", "test-project", "--location", "global"]), 1)
        self.assertIn("batch_grading", output.getvalue())
        self.assertIn("batch_metadata_ocr", output.getvalue())
        grading = self.run_grading(provider=BatchMetadataProvider)
        manifest = json.loads((grading / "manifest.json").read_text())
        self.assertEqual(manifest["cache_agents"], ["batch_grading", "batch_metadata_ocr"])
        entries = [json.loads(path.read_text()) for path in (grading / "cache").glob("*.json")]
        self.assertEqual({entry["key"]["kind"] for entry in entries}, {"batch_grading", "batch_metadata_ocr"})

    def prepare_image_analysis(self):
        grading = self.run_grading()
        self.fill_review(grading / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        settings = yaml.safe_load(self.models.read_text())
        settings["models"].update({"analytics": "gemini-4-argon",
                                   "analytics_image": "gemini-3.1-flash-image"})
        settings["vertex_ai"].update({"project_id": "test-project", "location": "global"})
        analytics_models = self.root / "analytics-models.yaml"
        analytics_models.write_text(yaml.safe_dump(settings))

        class FakeAnalyst:
            def __init__(self, *args):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def analyze(self, task, data):
                return "Reviewed freeform analysis."

        output = create_analysis(self.config, self.root, self.exam, analytics_models,
                                 "test-project", "global", provider_factory=FakeAnalyst)
        book = load_workbook(output / "review.xlsx")
        for sheet in ("Students", "Questions", "Class"):
            for row in book[sheet].iter_rows(min_row=2):
                row[-1].value = "yes"
        book.save(output / "review.xlsx")
        book.close()
        approve_analysis(self.config, self.root, self.exam)
        (output / "infographic-content.yaml").write_text(yaml.safe_dump({
            "version": 1, "analysis_approval_sha256": file_hash(output / "approval.json"),
            "sections": [
                {"label": label, "heading": "Explain the connection",
                 "misconception": "Naming a concept without explaining it.",
                 "concept": "Connect the concept to the required outcome.",
                 "action": "Practise a complete answer using because.",
                 "visual": {"kind": "process", "tip": "Explain the connection.",
                            "nodes": [{"icon": "search", "label": "Read"},
                                      {"icon": "book", "label": "Explain"},
                                      {"icon": "checklist", "label": "Check"}]}}
                for label in ("Class overview", "Question 1")],
        }))
        images = self.root / "private-image-models.yaml"
        images.write_text(yaml.safe_dump({
            "vertex_ai": settings["vertex_ai"],
            "models": {"analytics_image": "gemini-3.1-flash-image"},
            "image_options": {"max_requests": 2},
        }))
        return grading, output, images

    def test_grading_preserves_original_scans_and_retry_uses_registered_images(self):
        rendered = {}
        metadata_fields = []

        class RecordingGrader(FakeGrader):
            def ocr(self, image, field):
                metadata_fields.append(field)
                return super().ocr(image, field)

        def capture_rendered_pages(*args):
            pages = render_scripts(*args)
            rendered.update({f"{index}.jpg": page.read_bytes() for index, page in enumerate(pages)})
            return pages

        with patch("handwriting_grader.grading.render_scripts", side_effect=capture_rendered_pages):
            target = self.run_grading(RecordingGrader)
        results = json.loads((target / "results.json").read_text())
        self.assertTrue(results["completed"])
        self.assertEqual([row["id_ocr"] for row in results["scripts"]], ["001", "002"])
        self.assertEqual(metadata_fields.count("ID"), 2)
        for name, original in rendered.items():
            self.assertEqual((target / "images" / name).read_bytes(), original)
            self.assertEqual((target / "original-images" / name).read_bytes(), original)
        manifest = json.loads((target / "manifest.json").read_text())
        self.assertEqual(
            manifest["image_sha256"],
            [file_hash(target / "images" / name) for name in rendered],
        )

        retry_grading(
            self.config, self.root, self.exam, self.summary,
            provider_factory=RecordingGrader, re_ocr_fields=["ID"],
        )
        self.assertEqual(metadata_fields.count("ID"), 4)
        for name, original in rendered.items():
            self.assertEqual((target / "images" / name).read_bytes(), original)

    def test_scanner_size_correction_preserves_raw_evidence_and_source_pdf(self):
        images = self.root / "output" / "regions" / "images"
        scanned = self.root / "scanner-size.jpg"
        with Image.open(images / "0.jpg") as image:
            size = image.size
            image.resize((image.width + 1, image.height), Image.Resampling.LANCZOS).save(scanned, quality=95)
        original_pdf_hash = file_hash(self.root / "scan.pdf")
        pages = [images / "0.jpg", images / "1.jpg", scanned, images / "1.jpg"]
        with patch("handwriting_grader.grading.render_pdf_to_images", return_value=pages):
            target = self.run_grading()
        self.assertEqual((target / "original-images" / "2.jpg").read_bytes(), scanned.read_bytes())
        self.assertEqual(file_hash(self.root / "scan.pdf"), original_pdf_hash)
        with Image.open(target / "images" / "2.jpg") as corrected:
            self.assertEqual(corrected.size, size)
        report = json.loads((target / "scanner-alignment.json").read_text())
        self.assertTrue(report["pages"][2]["corrected"])
        self.assertEqual(report["pages"][2]["source_size"], [size[0] + 1, size[1]])
        self.assertTrue(json.loads((target / "results.json").read_text())["completed"])

    def test_uncertain_scanner_correction_stops_before_model_calls(self):
        images = self.root / "output" / "regions" / "images"
        blank = self.root / "unrecognizable.jpg"
        with Image.open(images / "1.jpg") as image:
            Image.new("RGB", image.size, "white").save(blank)
        pages = [images / "0.jpg", images / "1.jpg", images / "0.jpg", blank]
        provider = Mock()
        with patch("handwriting_grader.grading.render_pdf_to_images", return_value=pages):
            with self.assertRaisesRegex(ValueError, r"uncertain at PDF page 4 \(Script #2\)"):
                self.run_grading(provider)
        provider.assert_not_called()
        self.assertFalse((self.root / "output" / "grading").exists())

    def test_scanner_without_landmarks_stops_before_model_calls(self):
        from PIL import ImageDraw

        regions = self.root / "output" / "regions"
        images = regions / "images"
        with Image.open(images / "1.jpg") as image:
            size = image.size
        Image.new("RGB", size, "white").save(images / "1.jpg")
        manifest_path = regions / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["pages"][1]["sha256"] = file_hash(images / "1.jpg")
        atomic_json(manifest_path, manifest)
        scan = Image.new("RGB", (size[0] + 1, size[1]), "white")
        ImageDraw.Draw(scan).rectangle((40, 100, 200, 300), fill=(230, 230, 230))
        faint = self.root / "faint-scan.jpg"
        scan.save(faint, quality=100)
        pages = [images / "0.jpg", faint, images / "0.jpg", images / "1.jpg"]
        provider = Mock()
        with patch("handwriting_grader.grading.render_pdf_to_images", return_value=pages):
            with self.assertRaisesRegex(ValueError, r"uncertain at PDF page 2 \(Script #1\).*fewer than three"):
                self.run_grading(provider)
        provider.assert_not_called()
        self.assertFalse((self.root / "output" / "grading").exists())

    def test_scanner_evidence_must_match_images_before_model_calls(self):
        def change_registered_page(*args):
            pages = render_scripts(*args)
            pages[-1].write_bytes(b"changed after registration")
            return pages

        provider = Mock()
        with patch("handwriting_grader.grading.render_scripts", side_effect=change_registered_page):
            with self.assertRaisesRegex(ValueError, "Scanner alignment evidence does not match"):
                self.run_grading(provider)
        provider.assert_not_called()
        self.assertFalse((self.root / "output" / "grading").exists())

    def test_scanner_evidence_changes_block_review_and_recovery(self):
        from handwriting_grader.grade_review import verify_grading_run

        target = self.run_grading()
        original = target / "original-images" / "0.jpg"
        saved = original.read_bytes()
        original.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "original scanner image changed"):
            verify_grading_run(self.config, self.root, self.exam)
        original.write_bytes(saved)
        (target / "scanner-alignment.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Scanner alignment evidence changed"):
            verify_grading_run(self.config, self.root, self.exam)

    def test_grading_still_validates_rendered_page_count_and_dimensions(self):
        images = self.root / "output" / "regions" / "images"
        bad_page = self.root / "wrong-size.jpg"
        Image.new("RGB", (10, 10), "white").save(bad_page)
        cases = [
            ([images / "0.jpg"], "Rendered PDF page count changed"),
            ([images / "0.jpg", images / "1.jpg", bad_page, images / "1.jpg"],
             "different dimensions"),
        ]
        for pages, error in cases:
            with self.subTest(error=error):
                provider = Mock()
                with patch("handwriting_grader.grading.render_pdf_to_images", return_value=pages):
                    with self.assertRaisesRegex(ValueError, error):
                        self.run_grading(provider)
                provider.assert_not_called()

    def test_failed_id_gate_preserves_checkpoint_and_resumes_only_bad_script(self):
        class BadIDGrader(FakeGrader):
            def __init__(self, *args):
                super().__init__(*args)
                self.ids = iter(["001", "999"])

            def grade(self, *args, **kwargs):
                raise AssertionError("Answers must not be processed before every ID passes")

        with self.assertRaisesRegex(StudentIDCheckFailed, r"PDF page 3 \(Script #2\)"):
            self.run_grading(BadIDGrader)
        target = self.root / "output" / "grading"
        results = json.loads((target / "results.json").read_text())
        self.assertEqual(len(results["scripts"]), 2)
        self.assertEqual(results["marks"], [])
        self.assertFalse(results["completed"])
        self.assertFalse((target / "review.xlsx").exists())
        self.assertFalse((target / "processing.lock").exists())
        report = json.loads((target / "id-check.json").read_text())
        self.assertFalse(report["passed"])
        self.assertEqual(report["issues"][0]["pdf_page"], 3)
        self.assertEqual(report["missing_roster_ids"], ["002"])

        fields = []

        class CorrectedIDGrader(FakeGrader):
            def __init__(self, *args):
                super().__init__(*args)
                self.ids = iter(["002"])

            def ocr(self, image, field):
                fields.append(field)
                return super().ocr(image, field)

        resume_grading(
            self.config, self.root, self.exam, self.summary, provider_factory=CorrectedIDGrader,
        )
        self.assertEqual(fields, ["ID", "CLASS", "NAME"])
        results = json.loads((target / "results.json").read_text())
        self.assertEqual([row["id_ocr"] for row in results["scripts"]], ["001", "002"])
        self.assertEqual(len(results["marks"]), 2)
        self.assertTrue(results["completed"])
        self.assertTrue(json.loads((target / "id-check.json").read_text())["passed"])

    def fill_review(self, path, *, flagged_override=1):
        book = load_workbook(path)
        scripts = book["Scripts"]
        for index, student in enumerate(("001", "002"), start=2):
            scripts.cell(index, 4, student)
            scripts.cell(index, 5, "yes")
        marks = book["Marks"]
        for row in range(2, 4):
            marks.cell(row, 12, "yes")
            if flagged_override is not None and marks.cell(row, 1).value == 0:
                marks.cell(row, 11, flagged_override)
            elif flagged_override is None and marks.cell(row, 1).value == 0:
                marks.cell(row, 11, None)
        book.save(path)
        book.close()

    def start_score_editor(self):
        self.score_server = ScoreServer(self.config, self.root, config_path=self.exam)
        thread = threading.Thread(target=self.score_server.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            self.score_server.shutdown()
            thread.join(timeout=5)
            self.score_server.server_close()

        self.addCleanup(cleanup)

    def score_request(self, path, body=None, *, token=True, origin=True, host=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {self.score_server.token}"
        if host is not None:
            headers["Host"] = host
        if body is not None:
            headers["Content-Type"] = "application/json"
            if origin:
                headers["Origin"] = self.score_server.origin
            body = json.dumps(body).encode()
        request = urllib.request.Request(self.score_server.origin + path, data=body, headers=headers)
        try:
            response = urllib.request.urlopen(request, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, response.read()

    def test_saved_clusters_do_not_override_current_threshold_answers_or_model(self):
        server = object.__new__(ScoreServer)
        server.allow_ai = True
        server.expected_revision = None
        server.embedding_tracker = None
        server.embedding_cache_enabled = False
        server.lock = threading.Lock()
        server.embedding_lock = threading.Lock()
        server.root = self.root
        server.shared_cache_path = self.root / "shared-embeddings.json"
        server.embedding_cache = {"first": [1, 0], "second": [0.9, 0.44]}
        server.precomputed_clusters = {"Q1": {
            "model": "old-model", "clusters": [{"rep_text": "Stale", "scripts": []}],
        }}
        from handwriting_grader.rubric import question_key
        key = question_key("Q1")
        marks = {(0, key): {"answer": "First"}, (1, key): {"answer": "Second"}}
        state = (self.root, "", [], [{"question_number": "Q1"}], {0: {}, 1: {}}, marks)
        client = Mock()
        client.models.embed_content.return_value = SimpleNamespace(embeddings=[SimpleNamespace(values=[1, 0])])
        with patch("handwriting_grader.score_editor.load_state", return_value=state), \
                patch.object(server, "get_embedding_client", return_value=(client, "current-model")):
            result = server.cluster_question(0, threshold=0.95)
            self.assertEqual(len(result["clusters"]), 2)
            self.assertEqual(result["model"], "current-model")
            client.models.embed_content.assert_not_called()
            marks[(0, key)]["answer"] = "Second"
            self.assertEqual(len(server.cluster_question(0)["clusters"]), 1)
            marks[(1, key)]["answer"] = ""
            self.assertTrue(any(c["rep_text"] == "(empty)" for c in server.cluster_question(0)["clusters"]))
            marks[(0, key)]["answer"] = "First"
            marks[(1, key)]["answer"] = "Second"
            server.embedding_cache.clear()
            self.assertEqual(len(server.cluster_question(0)["clusters"]), 1)
        self.assertEqual(client.models.embed_content.call_count, 2)

    def test_score_editor_security_concurrency_and_review_invalidation(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        self.assertEqual(self.score_request("/api/state", token=False)[0], 403)
        self.assertEqual(self.score_request("/api/state", host="evil.example")[0], 403)
        self.assertEqual(self.score_request("/api/save", {}, origin=False)[0], 403)
        status, content = self.score_request("/api/state")
        self.assertEqual(status, 200)
        state = json.loads(content)
        revision = state["revision"]
        self.assertEqual(state["marks"][0][0]["similarity_score"], 0.5)
        workbook_hash = file_hash(root / "review.xlsx")
        suggestion = {"revision": revision, "script_index": 0, "question_index": 0,
                      "threshold": ".8", "step": ".3"}
        status, content = self.score_request("/api/suggest", suggestion)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content)["suggestion"], "0.9")
        self.assertEqual(file_hash(root / "review.xlsx"), workbook_hash)
        self.assertEqual(self.score_request("/api/suggest", {**suggestion, "step": "0"})[0], 400)
        self.assertEqual(self.score_request("/api/suggest", {**suggestion, "step": "1e-999999"})[0], 400)
        status, image = self.score_request("/api/image/0/0")
        self.assertEqual(status, 200)
        self.assertEqual(image[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(self.score_request("/api/image/0/full-0")[1][:3], b"\xff\xd8\xff")
        self.assertEqual(self.score_request("/api/image/0/../../review.xlsx")[0], 404)
        change = {
            "revision": revision, "kind": "mark", "script_index": 0, "question_index": 0,
            "answer": "=1+1", "reasoning": "Reviewed", "manual_mark": "", "reviewed": True,
        }
        original_results = (root / "results.json").read_bytes()
        altered = json.loads(original_results)
        altered["marks"][0]["answer"] = "Changed outside the editor"
        (root / "results.json").write_text(json.dumps(altered))
        self.assertEqual(self.score_request("/api/save", change)[0], 409)
        (root / "results.json").write_bytes(original_results)
        self.assertEqual(self.score_request("/api/save", change)[0], 400)
        lock = root / ".score-review.lock"
        lock.write_text("test")
        self.assertEqual(self.score_request("/api/save", change)[0], 409)
        lock.unlink()
        change["manual_mark"] = "2"
        status, content = self.score_request("/api/save", change)
        self.assertEqual(status, 200, content)
        self.assertEqual(self.score_request("/api/save", change)[0], 409)
        self.assertEqual(file_hash(root / "review-history" / f"{workbook_hash}.xlsx"), workbook_hash)
        with self.assertRaisesRegex(ValueError, "changed since approval"):
            read_approved_grading(self.config, self.root, self.exam)
        book = load_workbook(root / "review.xlsx", data_only=False)
        try:
            self.assertEqual(book["Marks"]["D2"].value, "=1+1")
            self.assertEqual(book["Marks"]["D2"].data_type, "s")
        finally:
            book.close()
        state = json.loads(self.score_request("/api/state")[1])
        self.assertIn("has_clusters", state)
        self.assertFalse(state["has_clusters"])
        self.assertEqual(self.score_request("/api/suggest", {**suggestion, "revision": state["revision"]})[0], 400)
        self.assertEqual(self.score_request("/api/approve", {"revision": state["revision"]})[0], 400)
        self.assertEqual(self.score_request("/api/approve", {
            "revision": state["revision"], "confirmed": True,
        })[0], 200)
        self.assertEqual(read_approved_grading(self.config, self.root, self.exam)[2]["marks"][0]["answer"], "=1+1")

    def test_score_editor_save_batch_applies_multiple_items_atomically(self):
        self.run_grading()
        self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        batch_items = [
            {"script_index": 0, "kind": "script", "reviewed_id": "001", "reviewed": True},
            {"script_index": 1, "kind": "script", "reviewed_id": "002", "reviewed": True},
            {"script_index": 0, "kind": "mark", "question_index": 0, "answer": "A1", "reasoning": "R1", "manual_mark": "2", "reviewed": True},
            {"script_index": 1, "kind": "mark", "question_index": 0, "answer": "A2", "reasoning": "R2", "manual_mark": "1", "reviewed": True},
        ]
        status, body = self.score_request("/api/save-batch", {"revision": state["revision"], "items": batch_items})
        self.assertEqual(status, 200)
        self.assertIn("revision", json.loads(body))
        updated = json.loads(self.score_request("/api/state")[1])
        self.assertTrue(updated["scripts"][0]["reviewed"])
        self.assertTrue(updated["scripts"][1]["reviewed"])
        self.assertEqual(updated["scripts"][0]["reviewed_id"], "001")
        self.assertEqual(updated["marks"][0][0]["manual_mark"], 2)
        self.assertTrue(updated["marks"][0][0]["reviewed"])

    def test_score_editor_reset_review_backs_up_and_restores_fresh_state(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        self.assertTrue((root / "approval.json").is_file())
        self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        self.assertTrue(all(s["reviewed"] for s in state["scripts"]))
        self.assertEqual(self.score_request("/api/reset", {"revision": state["revision"], "confirmed": False})[0], 400)
        status, body = self.score_request("/api/reset", {"revision": state["revision"], "confirmed": True})
        self.assertEqual(status, 200)
        self.assertIn("revision", json.loads(body))
        self.assertFalse((root / "approval.json").exists())
        self.assertTrue(any((root / "review-history").glob("*.xlsx")))
        fresh = json.loads(self.score_request("/api/state")[1])
        self.assertTrue(all(not s["reviewed"] for s in fresh["scripts"]))
        self.assertTrue(all(not fresh["marks"][s["script_index"]][0]["reviewed"] for s in fresh["scripts"]))

    def test_score_editor_cli_starts_and_serves_review(self):
        self.run_grading()
        command = [sys.executable, "-c", "from handwriting_grader.cli import main; raise SystemExit(main())",
                   "review-grading", "--exam", str(self.exam)]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            if os.name == "nt":
                line = process.stdout.readline().strip()
            else:
                ready, _, _ = select.select([process.stdout], [], [], 15)
                self.assertTrue(ready, "CLI editor did not become ready")
                line = process.stdout.readline().strip()
            self.assertTrue(line.startswith("Open http://127.0.0.1:"), line)
            url, token = line.removeprefix("Open ").split("#", 1)
            request = urllib.request.Request(url + "api/state", headers={"Authorization": "Bearer " + token})
            with urllib.request.urlopen(request, timeout=15) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(len(json.load(response)["scripts"]), 2)
        finally:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=10)

    def test_score_editor_handles_older_results_without_similarity(self):
        root = self.run_grading()
        results = json.loads((root / "results.json").read_text())
        for mark in results["marks"]:
            del mark["similarity_score"]
        (root / "results.json").write_text(json.dumps(results))
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        self.assertIsNone(state["marks"][0][0]["similarity_score"])
        status, content = self.score_request("/api/suggest", {
            "revision": state["revision"], "script_index": 0, "question_index": 0,
            "threshold": ".8", "step": ".25",
        })
        self.assertEqual(status, 400)
        self.assertIn("Similarity is unavailable", json.loads(content)["error"])

    def test_bulk_similarity_preview_and_explicit_unreviewed_drafts(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        request = {"revision": state["revision"], "question_index": 0, "threshold": ".8", "step": ".25"}
        original_hash = file_hash(root / "review.xlsx")
        self.assertEqual(self.score_request("/api/bulk-apply", {**request, "confirmed": True})[0], 400)
        status, response = self.score_request("/api/bulk-preview", request)
        self.assertEqual(status, 200)
        preview = json.loads(response)
        self.assertEqual([x["suggestion"] for x in preview["suggestions"]], ["1.00", "1.00"])
        self.assertEqual(file_hash(root / "review.xlsx"), original_hash)
        selected = [{"script_index": 0, "suggestion": "1.00"}]
        apply = {**request, "preview_token": preview["preview_token"], "selected": selected, "confirmed": True}
        self.assertEqual(self.score_request("/api/bulk-apply", {**apply, "confirmed": False})[0], 400)
        self.assertEqual(self.score_request("/api/bulk-apply", {**apply, "selected": [
            {"script_index": 0, "suggestion": "2"}]})[0], 400)
        self.assertEqual(self.score_request("/api/bulk-apply", apply)[0], 200)
        self.assertEqual(file_hash(root / "review-history" / f"{original_hash}.xlsx"), original_hash)
        workbook = load_workbook(root / "review.xlsx")
        try:
            self.assertEqual(workbook["Marks"]["K2"].value, 1)
            self.assertIsNone(workbook["Marks"]["L2"].value)
            self.assertEqual(workbook["Marks"]["L3"].value, "yes")
        finally:
            workbook.close()
        with self.assertRaises(ValueError):
            read_approved_grading(self.config, self.root, self.exam)
        self.assertEqual(self.score_request("/api/bulk-apply", apply)[0], 400)
        new_state = json.loads(self.score_request("/api/state")[1])
        stale = {**request, "revision": new_state["revision"]}
        self.assertEqual(self.score_request("/api/bulk-preview", request)[0], 409)
        status, response = self.score_request("/api/bulk-preview", stale)
        self.assertEqual(status, 200)

    def test_bulk_similarity_excludes_corrected_answers(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        workbook = load_workbook(root / "review.xlsx")
        workbook["Marks"]["D3"] = "Corrected"
        workbook.save(root / "review.xlsx")
        workbook.close()
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        request = {"revision": state["revision"], "question_index": 0, "threshold": ".8", "step": ".25"}
        status, response = self.score_request("/api/bulk-preview", request)
        self.assertEqual(status, 200)
        preview = json.loads(response)
        self.assertIsNone(preview["suggestions"][1]["suggestion"])
        self.assertIn("original OCR", preview["suggestions"][1]["error"])
        before = file_hash(root / "review.xlsx")
        status, _ = self.score_request("/api/bulk-apply", {
            **request, "preview_token": preview["preview_token"], "confirmed": True,
            "selected": [{"script_index": 1, "suggestion": "1.00"}],
        })
        self.assertEqual(status, 400)
        self.assertEqual(file_hash(root / "review.xlsx"), before)

    def test_adjusted_crop_preview_is_bounded_and_read_only(self):
        root = self.run_grading()
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        before = {name: file_hash(root / name) for name in ("review.xlsx", "results.json", "manifest.json")}
        request = {"revision": state["revision"], "script_index": 0, "question_index": 0,
                   "x": 1, "y": 2, "width": 15, "height": 20}
        status, content = self.score_request("/api/preview-crop", request)
        self.assertEqual(status, 200)
        with Image.open(io.BytesIO(content)) as image:
            self.assertEqual(image.size, (15, 20))
        for invalid in ({"x": -1}, {"width": 0}, {"x": 999999}, {"height": 1.5}):
            self.assertEqual(self.score_request("/api/preview-crop", {**request, **invalid})[0], 400)
        self.assertEqual(self.score_request("/api/preview-crop", {**request, "revision": "stale"})[0], 409)
        self.assertEqual(before, {name: file_hash(root / name) for name in before})
        self.assertFalse((root / "approval.json").exists())

    @unittest.skipUnless(
        importlib.util.find_spec("playwright") and shutil.which("google-chrome"),
        "Playwright and Google Chrome are required",
    )
    def test_score_editor_browser_reviews_and_approves(self):
        from playwright.sync_api import sync_playwright

        self.run_grading()
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome"), headless=True)
            try:
                page = browser.new_page()
                page.on("dialog", lambda dialog: dialog.accept())
                page.goto(f"{self.score_server.origin}/?token={self.score_server.token}")
                self.assert_browser_status(page, "Review each identity and every mark before approval.")
                for index, student in enumerate(("001", "002")):
                    page.locator("#section").select_option("id")
                    page.locator("#marksheet-tbody select").nth(index).select_option(student)
                    self.assert_browser_status(page, f"Script #{index + 1} identity saved and reviewed.")
                page.get_by_role("button", name="Q1").click()
                page.locator("#inline-mark-0").fill("2")
                page.locator("#inline-mark-0").press("Enter")
                self.assert_browser_status(page, "Script #1 saved and reviewed.")
                page.locator("#inline-ans-0").fill("Corrected answer")
                page.locator("#inline-rev-0").click()
                self.assert_browser_status(page, "Script #1 saved and reviewed.")
                page.locator("#inline-rev-1").click()
                self.assert_browser_status(page, "Script #2 saved and reviewed.")
                page.keyboard.press("Alt+a")
                page.locator("#kb-confirm-ok").click()
                self.assert_browser_status(page, "Approved 2 students and 2 marks.")
                reviewed = read_approved_grading(self.config, self.root, self.exam)
                self.assertEqual(reviewed[2]["marks"][0]["answer"], "Corrected answer")
                self.assertEqual(reviewed[6][(0, "1")], 2)
            finally:
                browser.close()

    @unittest.skipUnless(
        importlib.util.find_spec("playwright") and shutil.which("google-chrome"),
        "Playwright and Google Chrome are required",
    )
    def test_marksheet_table_escapes_html_and_navigates_review(self):
        from playwright.sync_api import sync_playwright

        root = self.run_grading()
        self.fill_review(root / "review.xlsx", flagged_override=2)
        workbook = load_workbook(root / "review.xlsx")
        workbook["Marks"]["D3"] = '<img src=x onerror="window.injected=true">'
        workbook.save(root / "review.xlsx")
        workbook.close()
        before = file_hash(root / "review.xlsx")
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome"), headless=True)
            try:
                page = browser.new_page()
                page.goto(f"{self.score_server.origin}/#{self.score_server.token}")
                self.assert_browser_status(page, "Review each identity and every mark before approval.")
                page.get_by_role("button", name="Q1").click()
                self.assertEqual(page.locator("#marksheet-tbody tr:not(.group-divider)").count(), 2)
                self.assertIn('<img src=x', page.locator("#inline-ans-1").input_value())
                page.locator("#marksheet-tbody td strong", has_text="#2").click()
                self.assertEqual(page.locator("#script").input_value(), "1")
                self.assertEqual(page.locator("#section").input_value(), "0")
                self.assertIsNone(page.evaluate("window.injected"))
            finally:
                browser.close()
        self.assertEqual(file_hash(root / "review.xlsx"), before)
        self.assertFalse((root / "approval.json").exists())

    @unittest.skipUnless(
        importlib.util.find_spec("playwright") and shutil.which("google-chrome"),
        "Playwright and Google Chrome are required",
    )
    def test_browser_crop_adjustment_is_only_a_visual_preview(self):
        from playwright.sync_api import sync_playwright

        root = self.run_grading()
        before = file_hash(root / "review.xlsx")
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome"), headless=True)
            try:
                page = browser.new_page()
                page.goto(f"{self.score_server.origin}/#{self.score_server.token}")
                self.assert_browser_status(page, "Review each identity and every mark before approval.")
                page.get_by_role("button", name="Q1").click()
                page.locator("#marksheet-tbody img.answer-crop-img").first.click()
                page.locator("#image-modal[open]").wait_for()
                self.wait_for_browser(page, "() => document.querySelector('#modal-img').naturalWidth > 0")
            finally:
                browser.close()
        self.assertEqual(file_hash(root / "review.xlsx"), before)

    def assert_browser_status(self, page, text):
        from playwright.sync_api import expect

        expect(page.locator("#status")).to_have_text(text)

    def wait_for_browser(self, page, predicate):
        for _ in range(200):
            if page.evaluate(predicate):
                return
            page.wait_for_timeout(25)
        self.fail(f"Browser did not reach expected state: {predicate}")

    def test_preview_requires_consent_and_real_prerequisites(self):
        models = yaml.safe_load(self.models.read_text())
        models["caching"] = {"enabled": True, "scope": "shared", "agents": {"annotation": True}}
        self.models.write_text(yaml.safe_dump(models))
        arguments = [
            "grade", "--exam", str(self.exam), "--model-config", str(self.models),
            "--project", "test-project", "--location", "global",
        ]
        output = io.StringIO()
        with patch("handwriting_grader.grading.grade_exam") as run, redirect_stdout(output):
            self.assertEqual(main(arguments), 1)
            run.assert_not_called()
        self.assertIn("Cache: disabled; location=none", output.getvalue())
        self.assertIn("Up to 2 requests", output.getvalue())
        self.assertFalse((self.root / "output" / "grading").exists())

    def test_review_diagnostics_reports_multiple_issues_without_approval(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        workbook = load_workbook(root / "review.xlsx")
        workbook["Scripts"]["D3"] = "001"
        workbook["Marks"]["K2"] = None
        workbook["Marks"]["L3"] = None
        workbook.save(root / "review.xlsx")
        workbook.close()
        before = {name: file_hash(root / name) for name in ("review.xlsx", "results.json", "manifest.json")}
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(["check-grading-review", "--exam", str(self.exam)])
        self.assertEqual(result, 1)
        self.assertIn("duplicate roster ID", output.getvalue())
        self.assertIn("1 present roster ID(s) not assigned", output.getvalue())
        self.assertIn("manual mark required", output.getvalue())
        self.assertIn("mark not reviewed", output.getvalue())
        self.assertEqual(before, {name: file_hash(root / name) for name in before})
        self.assertFalse((root / "approval.json").exists())
        self.fill_review(root / "review.xlsx")
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["check-grading-review", "--exam", str(self.exam)]), 0)
        self.assertIn("explicit approval", output.getvalue())
        self.assertFalse((root / "approval.json").exists())

    def test_review_diagnostics_fails_closed_for_invalid_review_and_stale_inputs(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        workbook = load_workbook(root / "review.xlsx")
        workbook["Scripts"]["D2"] = "=1+1"
        workbook.save(root / "review.xlsx")
        workbook.close()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["check-grading-review", "--exam", str(self.exam)]), 1)
        self.assertIn("cannot contain formulas", output.getvalue())
        self.assertFalse((root / "approval.json").exists())
        self.models.write_text(self.models.read_text() + "\n# changed\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["check-grading-review", "--exam", str(self.exam)]), 1)

    def test_review_diagnostics_finds_missing_rows_and_out_of_range_marks(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        workbook = load_workbook(root / "review.xlsx")
        workbook["Scripts"]["D3"] = "unknown"
        workbook["Marks"]["K2"] = 3
        workbook["Marks"].delete_rows(3)
        workbook.save(root / "review.xlsx")
        workbook.close()
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["check-grading-review", "--exam", str(self.exam)]), 1)
        self.assertIn("missing or unknown roster ID", output.getvalue())
        self.assertIn("mark missing or outside allowed range", output.getvalue())
        self.assertIn("missing mark row", output.getvalue())

    def test_grading_review_approval_and_input_invalidation(self):
        root = self.run_grading()
        results = json.loads((root / "results.json").read_text())
        self.assertTrue(results["completed"])
        self.assertEqual(len(results["scripts"]), 2)
        self.assertTrue(all(script["name_ocr"] == "Example name" for script in results["scripts"]))
        self.assertEqual(json.loads((root / "manifest.json").read_text())["metadata_fields"], ["ID", "CLASS", "NAME"])
        self.assertEqual(len(results["marks"]), 2)
        self.assertTrue(all(mark["similarity_score"] == 0.5 for mark in results["marks"]))
        workbook = load_workbook(root / "review.xlsx")
        try:
            self.assertEqual(workbook["Scripts"]["F2"].value, "Example name")
            self.assertEqual(workbook["Marks"]["M2"].value, 0.5)
        finally:
            workbook.close()
        self.assertTrue(next(m for m in results["marks"] if m["script_index"] == 0)["moderator_flag"])
        with self.assertRaisesRegex(ValueError, "explicit human review"):
            validate_review(self.config, self.root, self.exam)
        self.fill_review(root / "review.xlsx", flagged_override=None)
        with self.assertRaisesRegex(ValueError, "manual mark"):
            validate_review(self.config, self.root, self.exam)
        self.fill_review(root / "review.xlsx", flagged_override=3)
        with self.assertRaisesRegex(ValueError, "outside"):
            validate_review(self.config, self.root, self.exam)
        self.fill_review(root / "review.xlsx")
        self.assertEqual(approve_grading(self.config, self.root, self.exam), (2, 2))
        validated = read_approved_grading(self.config, self.root, self.exam)
        self.assertEqual(validated[6][(0, "1")], 1)
        self.models.write_text("changed")
        with self.assertRaisesRegex(ValueError, "inputs or approvals changed"):
            read_approved_grading(self.config, self.root, self.exam)

    def test_corrected_answers_require_manual_marks_and_flow_into_reports_and_analysis(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        workbook = load_workbook(root / "review.xlsx")
        marks = workbook["Marks"]
        marks["D3"] = "Corrected answer"
        marks["G3"] = "Teacher reasoning"
        workbook.save(root / "review.xlsx")
        workbook.close()
        with self.assertRaisesRegex(ValueError, "corrected answer requires a manual mark"):
            approve_grading(self.config, self.root, self.exam)
        workbook = load_workbook(root / "review.xlsx")
        workbook["Marks"]["K3"] = 2
        workbook.save(root / "review.xlsx")
        workbook.close()
        approve_grading(self.config, self.root, self.exam)
        self.assertEqual(main(["report", "--exam", str(self.exam)]), 0)
        workbook = load_workbook(root.parent / "reports" / "details_score_report.xlsx", read_only=True)
        try:
            self.assertEqual(workbook["Answers"]["D3"].value, "Corrected answer")
            self.assertEqual(workbook["Reasoning"]["D3"].value, "Teacher reasoning")
            self.assertEqual(workbook["AnswersRaw"]["C3"].value, "Example answer")
            self.assertEqual(workbook["ReasoningRaw"]["C3"].value, "Example")
            self.assertEqual(workbook["ReasoningRaw"]["F3"].value, 0.5)
            self.assertEqual(workbook["Marks"]["D3"].value, 2)
        finally:
            workbook.close()
        raw = json.loads((root / "results.json").read_text())
        self.assertEqual(raw["marks"][1]["answer"], "Example answer")
        self.assertEqual(raw["marks"][1]["reasoning"], "Example")

        model = self.root / "analysis-models.yaml"
        model.write_text(yaml.safe_dump({"vertex_ai": {"use_vertexai": True}, "models": {"analytics": "gemini-4-argon"}}))

        class FakeAnalyst:
            calls = []

            def __init__(self, *args):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def analyze(self, task, data):
                self.calls.append((task, data))
                return "Feedback"

        create_analysis(self.config, self.root, self.exam, model, "test-project", "global",
                        provider_factory=FakeAnalyst)
        details = FakeAnalyst.calls[1][1]["questions"][0]
        self.assertEqual(details["answer"], "Corrected answer")
        self.assertEqual(details["reviewed_reasoning"], "Teacher reasoning")
        self.assertEqual(details["reviewed_mark"], 2)

    def test_cleared_answer_requires_manual_mark(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        workbook = load_workbook(root / "review.xlsx")
        workbook["Marks"]["D3"] = None
        workbook.save(root / "review.xlsx")
        workbook.close()
        with self.assertRaisesRegex(ValueError, "corrected answer requires a manual mark"):
            validate_review(self.config, self.root, self.exam)
        workbook = load_workbook(root / "review.xlsx")
        workbook["Marks"]["K3"] = 0
        workbook.save(root / "review.xlsx")
        workbook.close()
        result = validate_review(self.config, self.root, self.exam)
        self.assertEqual(result[2]["marks"][1]["answer"], "")

    def test_excel_review_rejects_text_that_would_be_truncated(self):
        workbook = Workbook()
        try:
            with self.assertRaisesRegex(ValueError, "32,767-character"):
                safe_append(workbook.active, ["a" * 32768])
        finally:
            workbook.close()

    def test_failed_grading_is_not_accepted_as_zero(self):
        class FailingGrader(FakeGrader):
            def grade(self, question, answer):
                raise RuntimeError("Model unavailable")
        root = self.run_grading(FailingGrader)
        rows = json.loads((root / "results.json").read_text())["marks"]
        self.assertTrue(all(row["grading_failed"] and row["raw_mark"] is None for row in rows))
        self.fill_review(root / "review.xlsx")
        with self.assertRaisesRegex(ValueError, "manual mark"):
            validate_review(self.config, self.root, self.exam)

    def test_interrupted_grading_resumes_without_repeating_checkpointed_marks(self):
        class InterruptedGrader(FakeGrader):
            calls = 0

            def grade(self, question, answer):
                type(self).calls += 1
                if self.calls == 2:
                    raise KeyboardInterrupt()
                return super().grade(question, answer)

        with self.assertRaises(KeyboardInterrupt):
            self.run_grading(InterruptedGrader)
        root = self.root / "output" / "grading"
        partial = json.loads((root / "results.json").read_text())
        self.assertEqual(len(partial["scripts"]), 2)
        self.assertEqual(len(partial["marks"]), 1)
        self.assertFalse((root / "processing.lock").exists())
        with patch("handwriting_grader.grading.resume_grading") as resume:
            self.assertEqual(main(["resume-grading", "--exam", str(self.exam)]), 1)
            resume.assert_not_called()

        class ResumingGrader(FakeGrader):
            calls = 0

            def grade(self, question, answer):
                type(self).calls += 1
                return super().grade(question, answer)

        resume_grading(self.config, self.root, self.exam, self.summary, provider_factory=ResumingGrader)
        self.assertEqual(ResumingGrader.calls, 1)
        self.assertTrue(json.loads((root / "results.json").read_text())["completed"])
        self.assertTrue((root / "review.xlsx").is_file())
        with self.assertRaisesRegex(ValueError, "already exists"):
            resume_grading(self.config, self.root, self.exam, self.summary, provider_factory=ResumingGrader)

    def test_interrupted_grading_refuses_changed_inputs_and_stale_lock(self):
        class InterruptedGrader(FakeGrader):
            def grade(self, question, answer):
                raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_grading(InterruptedGrader)
        root = self.root / "output" / "grading"
        (root / "processing.lock").write_text("stale")
        with self.assertRaisesRegex(ValueError, "lock"):
            resume_grading(self.config, self.root, self.exam, self.summary, provider_factory=FakeGrader)
        (root / "processing.lock").unlink()
        self.models.write_text("changed")
        with self.assertRaisesRegex(ValueError, "inputs or approvals changed"):
            resume_grading(self.config, self.root, self.exam, self.summary, provider_factory=FakeGrader)

    def test_legacy_checkpoint_resume_does_not_add_name_ocr_calls(self):
        class InterruptedGrader(FakeGrader):
            def grade(self, question, answer):
                raise KeyboardInterrupt()

        with self.assertRaises(KeyboardInterrupt):
            self.run_grading(InterruptedGrader)
        root = self.root / "output" / "grading"
        manifest = json.loads((root / "manifest.json").read_text())
        del manifest["metadata_fields"]
        atomic_json(root / "manifest.json", manifest)
        results = json.loads((root / "results.json").read_text())
        for script in results["scripts"]:
            script.pop("name_ocr", None)
        atomic_json(root / "results.json", results)

        class ResumingGrader(FakeGrader):
            fields = []

            def ocr(self, image, field):
                type(self).fields.append(field)
                return super().ocr(image, field)

        resume_grading(self.config, self.root, self.exam, self.summary, provider_factory=ResumingGrader)
        self.assertNotIn("NAME", ResumingGrader.fields)
        with patch("handwriting_grader.score_editor.shared_embedding_cache_path",
                   return_value=self.root / "shared_embed_cache.json"):
            self.start_score_editor()
        state = json.loads(self.score_request("/api/state")[1])
        self.assertTrue(all(script["name_ocr"] is None for script in state["scripts"]))

    def test_rubric_and_regions_must_match(self):
        region_dir = self.root / "output" / "regions"
        draft = json.loads((region_dir / "draft.json").read_text())
        draft["annotations"]["0"][-1]["label"] = "2"
        atomic_json(region_dir / "draft.json", draft)
        atomic_json(region_dir / "annotations.json", draft["annotations"])
        approval = json.loads((region_dir / "approval.json").read_text())
        approval["annotations_sha256"] = file_hash(region_dir / "annotations.json")
        atomic_json(region_dir / "approval.json", approval)
        with self.assertRaisesRegex(ValueError, "do not match"):
            approved_inputs(self.config, self.root, self.exam)

    def test_reports_require_approval_and_use_reviewed_marks(self):
        from handwriting_grader.moodle import export_moodle

        root = self.run_grading()
        self.fill_review(root / "review.xlsx", flagged_override=2)
        arguments = ["report", "--exam", str(self.exam)]
        self.assertEqual(main(arguments), 1)
        self.assertFalse((root.parent / "reports").exists())
        approve_grading(self.config, self.root, self.exam)
        image_hash = file_hash(root / "images" / "0.jpg")
        self.assertEqual(main(arguments), 0)
        reports = root.parent / "reports"
        book = load_workbook(reports / "score_report.xlsx", read_only=True)
        try:
            rows = list(book["Marks"].values)
            self.assertEqual(rows[1], ("001", "One", "A", 2, "pdfs/001_One_script-00001.pdf"))
            self.assertEqual(rows[2][3], 1)
        finally:
            book.close()
        book = load_workbook(reports / "details_score_report.xlsx", read_only=True)
        try:
            self.assertEqual(book.sheetnames, ["Marks", "Answers", "Reasoning", "AnswersRaw", "ReasoningRaw"])
            self.assertEqual(book["Marks"]["D2"].value, 2)
            self.assertEqual(book["Marks"]["F2"].value, "pdfs/001_One_script-00001.pdf")
            self.assertEqual(book["Answers"]["D2"].value, "Example answer")
        finally:
            book.close()
        self.assertEqual(len(PdfReader(reports / "pdfs" / "001_One_script-00001.pdf").pages), 2)
        self.assertEqual(len(PdfReader(reports / "all.pdf").pages), 4)
        self.assertEqual(file_hash(root / "images" / "0.jpg"), image_hash)
        manifest = json.loads((reports / "manifest.json").read_text())
        self.assertTrue(manifest["completed"])
        self.assertEqual(manifest["version"], 2)
        self.assertIn("pdfs/001_One_script-00001.pdf", manifest["script_pdf_sha256"])
        export_moodle(self.config, self.root, self.exam)
        self.assertEqual(
            (root.parent / "moodle" / "student_pdfs" / "001_One.pdf").read_bytes(),
            (reports / "pdfs" / "001_One_script-00001.pdf").read_bytes(),
        )
        self.assertEqual(main(arguments), 1)

    def test_report_paths_include_safe_unicode_identity_and_remain_unique(self):
        from handwriting_grader.rubric import question_key

        ids = ["00/1", "00:1", "003"]
        name = "Zo\u00eb \u674e\u5c0f\u660e / .."
        roster = {
            sid: {"name": name if index < 2 else "\u674e" * 100, "class": "A"}
            for index, sid in enumerate(ids)
        }
        identities = dict(enumerate(ids))
        results = {"marks": [{"script_index": index, "question": "Q1"} for index in identities]}
        marks = {(index, question_key("Q1")): 1 for index in identities}
        rows, _ = report_rows((None, None, results, [{"question_number": "Q1"}], roster, identities, marks))
        self.assertEqual(rows[0]["pdf"], "pdfs/00_1_Zo\u00eb_\u674e\u5c0f\u660e_script-00001.pdf")
        self.assertEqual(rows[1]["pdf"], "pdfs/00_1_Zo\u00eb_\u674e\u5c0f\u660e_script-00002.pdf")
        self.assertEqual(len({row["pdf"].casefold() for row in rows}), 3)
        for row in rows:
            path = Path(row["pdf"])
            self.assertEqual(path.parent, Path("pdfs"))
            self.assertLessEqual(len(path.name.encode("utf-8")), 255)
            self.assertEqual(row["name"], roster[row["id"]]["name"])

    def test_stale_review_cannot_generate_reports(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        self.fill_review(root / "review.xlsx", flagged_override=2)
        self.assertEqual(main(["report", "--exam", str(self.exam)]), 1)
        self.assertFalse((root.parent / "reports").exists())

    def test_analytics_uses_only_approved_reviewed_scores(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx", flagged_override=2)
        self.assertEqual(main(["analytics", "--exam", str(self.exam)]), 1)
        self.assertFalse((root.parent / "analytics").exists())
        approve_grading(self.config, self.root, self.exam)
        values = []
        boxplot = Axes.boxplot

        def capture(axis, data, **kwargs):
            values.append(data)
            return boxplot(axis, data, **kwargs)

        with patch.object(Axes, "boxplot", autospec=True, side_effect=capture):
            self.assertEqual(main(["analytics", "--exam", str(self.exam)]), 0)
        self.assertEqual(values, [[[2, 1]]])
        output = root.parent / "analytics"
        book = load_workbook(output / "statistics.xlsx", read_only=True)
        try:
            overall = list(book["Overall"].values)[1]
            self.assertEqual(overall[:3], (2, 1.5, 1.5))
            distribution = list(book["Distribution"].values)
            self.assertEqual(distribution[6][1], 1)
            self.assertEqual(distribution[10][1], 1)
            self.assertEqual(overall[6], 2)
            self.assertEqual(overall[7:], (0.8, True, 2, 100))
            question = list(book["Questions"].values)[1]
            self.assertEqual((question[0], question[2], question[7], question[8]), ("Q1", 1.5, 2, 75))
            self.assertEqual(question[9:], (None, None, None, None))
            cohort = list(book["Classes"].values)[1]
            self.assertEqual(cohort[:3], ("A", 2, 1.5))
            self.assertEqual(cohort[7:], (2, 100))
        finally:
            book.close()
        book = load_workbook(output / "statistics.xlsx")
        try:
            self.assertEqual(len(book["Questions"]._charts), 1)
            self.assertEqual(len(book["Distribution"]._charts), 1)
        finally:
            book.close()
        manifest = json.loads((output / "manifest.json").read_text())
        self.assertTrue(manifest["completed"])
        chart = manifest["question_boxplots"][0]
        self.assertEqual(chart["sha256"], file_hash(output / chart["path"]))
        with Image.open(output / chart["path"]) as image:
            self.assertEqual(image.format, "PNG")
            self.assertGreater(image.width, 100)
        self.assertEqual(main(["analytics", "--exam", str(self.exam)]), 1)

    def test_question_boxplots_handle_single_student_and_multiple_pages(self):
        questions = [{"question_number": f"Q{i}"} for i in range(21)]
        rows = [{"marks": list(range(21))}]
        paths = question_boxplots(self.root, rows, questions)
        self.assertEqual(paths, ["question-boxplots-001.png", "question-boxplots-002.png"])
        for path in paths:
            with Image.open(self.root / path) as image:
                self.assertEqual(image.format, "PNG")
                image.verify()

    def test_question_pass_thresholds_are_explicit_and_unambiguous(self):
        questions = [{"question_number": "Q1", "marks": 2}, {"question_number": "Q2", "marks": 3}]
        self.assertEqual(question_passing_policy({}, questions), ({}, None))
        config = {"reporting": {"question_pass_marks": {"Q1": 1.0}, "question_passing_includes_equal": True}}
        self.assertEqual(question_passing_policy(config, questions), ({"1": 1.0}, True))
        for invalid in (
            {"question_pass_marks": {"Q1": 1}},
            {"question_pass_marks": {"Q3": 1}, "question_passing_includes_equal": True},
            {"question_pass_marks": {"Q1": 3}, "question_passing_includes_equal": True},
            {"question_pass_marks": {"Q1": 1, "1": 1}, "question_passing_includes_equal": True},
        ):
            with self.assertRaises(ValueError):
                question_passing_policy({"reporting": invalid}, questions)

    def test_question_pass_rates_use_approved_marks_and_explicit_equality(self):
        self.config["reporting"] = {"question_pass_marks": {"Q1": 1},
                                    "question_passing_includes_equal": False}
        self.config["exam"]["output_dir"] = "policy-output"
        self.exam.write_text(yaml.safe_dump(self.config))
        import_rubric(self.config, self.root, self.exam)
        approve_rubric(self.config, self.root, self.exam)
        regions = prepare_regions(self.config, self.root, 2)
        _, manifest = verify_run(self.config, self.root, self.exam)
        draft = json.loads((self.root / "output" / "regions" / "draft.json").read_text())
        atomic_json(regions / "draft.json", draft)
        atomic_json(regions / "annotations.json", draft["annotations"])
        atomic_json(regions / "approval.json", {
            "annotations_sha256": file_hash(regions / "annotations.json"),
            "config_sha256": manifest["config_sha256"], "pdf_sha256": manifest["pdf_sha256"],
            "revision": draft["revision"],
        })
        root = self.run_grading()
        self.fill_review(root / "review.xlsx", flagged_override=2)
        approve_grading(self.config, self.root, self.exam)
        self.assertEqual(main(["analytics", "--exam", str(self.exam)]), 0)
        book = load_workbook(root.parent / "analytics" / "statistics.xlsx", read_only=True)
        try:
            question = list(book["Questions"].values)[1]
            self.assertEqual(question[9:], (1, False, 1, 50))
        finally:
            book.close()

    def test_analysis_cache_reuses_reviewed_inputs(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        model = self.root / "analysis-models.yaml"
        model.write_text(yaml.safe_dump({
            "vertex_ai": {"use_vertexai": True}, "models": {"analytics": "gemini-4-argon"},
            "caching": {"enabled": True, "scope": "shared", "directory": "shared",
                        "agents": {"analytics": True}},
        }))

        class FakeAnalyst:
            calls = []

            def __init__(self, *args):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def analyze(self, task, data):
                self.calls.append((task, data))
                return "Feedback"

        output = create_analysis(self.config, self.root, self.exam, model, "test-project", "global",
                                 provider_factory=FakeAnalyst)
        calls = len(FakeAnalyst.calls)
        self.assertGreater(calls, 0)
        output.rename(root.parent / "previous-analysis")
        create_analysis(self.config, self.root, self.exam, model, "test-project", "global",
                        provider_factory=FakeAnalyst)
        self.assertEqual(len(FakeAnalyst.calls), calls)

    def test_default_pass_policy_is_40_percent_inclusive_without_rounding_up(self):
        for maxima, threshold in (([10], 4), ([3], 1.2), ([2.5, 2.5], 2), ([0.1, 0.2], 0.12)):
            questions = [{"marks": marks} for marks in maxima]
            for config in ({}, {"reporting": {}}, {"reporting": None},
                           {"reporting": {"pass_mark": None, "passing_includes_equal": None}},
                           {"reporting": {"pass_mark": None, "passing_includes_equal": True}}):
                with self.subTest(maxima=maxima, config=config):
                    policy = passing_policy(config, questions)
                    self.assertEqual(policy, (threshold, True))
                    rows = [{"total": threshold - 0.001}, {"total": threshold}, {"total": threshold + 0.001}]
                    self.assertEqual(passing_rows(rows, *policy), rows[1:])

    def test_sampling_and_explicit_passing_policy(self):
        rows = [{"script_index": i, "total": i} for i in range(10)]
        selected = sample_rows(rows, 3)
        self.assertEqual([row["total"] for row in selected], [9, 8, 7, 6, 5, 4, 2, 1, 0])
        self.assertEqual(sample_rows(rows[:2], 3), [])
        questions = [{"marks": 10}]
        self.assertEqual(passing_policy({}, questions), (4, True))
        self.assertEqual(passing_policy({"reporting": {"pass_mark": 5, "passing_includes_equal": True}}, questions),
                         (5, True))
        self.assertEqual([row["total"] for row in passing_rows(rows, 5, True)], [5, 6, 7, 8, 9])
        self.assertEqual([row["total"] for row in passing_rows(rows, 5, False)], [6, 7, 8, 9])
        custom = passing_policy({"reporting": {"pass_mark": 5, "passing_includes_equal": False}}, questions)
        self.assertEqual(custom, (5, False))
        self.assertEqual([row["total"] for row in passing_rows(rows, *custom)], [6, 7, 8, 9])
        with self.assertRaisesRegex(ValueError, "pass_mark"):
            passing_policy({"reporting": {"pass_mark": 5}}, questions)

    def test_sample_pdf_inserts_section_dividers_and_excludes_zero_marks(self):
        from pypdf import PdfReader
        from handwriting_grader.reporting import _write_sample_set, _divider_page_pdf

        pdfs_dir = self.root / "pdfs"
        pdfs_dir.mkdir(parents=True, exist_ok=True)
        rows = []
        for idx, total in enumerate([0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9]):
            name = f"pdfs/s{idx}.pdf"
            (self.root / name).write_bytes(_divider_page_pdf(f"S{idx}").getvalue())
            rows.append({"script_index": idx, "total": total, "pdf": name})
        _write_sample_set(self.root, rows)
        nonzero = [r for r in rows if r["total"] > 0]
        _write_sample_set(self.root, nonzero, "_nonzero")
        reader_all = PdfReader(str(self.root / "sampleOf3.pdf"))
        reader_nz = PdfReader(str(self.root / "sampleOf3_nonzero.pdf"))
        self.assertEqual(len(reader_all.pages), 12)  # 3 dividers + 9 scripts
        self.assertEqual(len(reader_nz.pages), 12)
        self.assertFalse((self.root / "sampleOf5_nonzero.pdf").exists())

    def test_report_text_is_not_written_as_formulas(self):
        rows = [{"script_index": 0, "id": "=1+1", "name": "=2+2", "class": "A",
                 "marks": [1], "total": 1, "pdf": "pdfs/script-00001.pdf"}]
        questions = [{"question_number": "=Q", "marks": 2}]
        baselines = {(0, "=Q"): {"answer": "=3+3", "reasoning": "=4+4",
                                 "moderator_flag": False, "moderator_note": ""}}
        write_workbooks(self.root, rows, baselines, questions)
        workbook = load_workbook(self.root / "details_score_report.xlsx", data_only=False)
        try:
            for sheet, cell in [("Marks", "D1"), ("Marks", "A2"), ("Answers", "D2"),
                                ("Reasoning", "D2")]:
                self.assertEqual(workbook[sheet][cell].data_type, "s")
        finally:
            workbook.close()

    def test_vertex_sdk_grading_requests_against_fake_service(self):
        from google.genai import Client
        from google.oauth2.credentials import Credentials

        calls = []

        class FakeVertex(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.path, request))
                req_dump = json.dumps(request)
                if "gemini-4-argon" in self.path:
                    text = json.dumps({"items": [
                        {"script_index": i, "moderated_mark": 1, "flag": False, "note": ""}
                        for i in range(2)
                    ]})
                elif "gemini-3.8-flash" in self.path and '"students"' in req_dump:
                    text = json.dumps({"students": [
                        {"script_index": i, "id_ocr": f"00{i + 1}", "class_ocr": "A", "name_ocr": "Example"}
                        for i in range(2)
                    ]})
                elif "gemini-3.8-flash" in self.path and "marking" in req_dump.lower():
                    text = json.dumps({"answer": "Example answer", "mark": 1, "similarity_score": 0.5, "reasoning": "Example"})
                else:
                    text = "Example"
                body = json.dumps({"candidates": [{
                    "content": {"role": "model", "parts": [{"text": text}]},
                    "finishReason": "STOP",
                }]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        service = ThreadingHTTPServer(("127.0.0.1", 0), FakeVertex)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            def local_client(**kwargs):
                kwargs["http_options"].base_url = f"http://127.0.0.1:{service.server_port}"
                return Client(**kwargs, credentials=Credentials(token="local-test-token"))

            with patch("handwriting_grader.grading.genai.Client", side_effect=local_client):
                root = grade_exam(self.config, self.root, self.exam, self.models, "test-project", "global",
                                  self.summary, provider_factory=VertexGrader, mode="item")
            results = json.loads((root / "results.json").read_text())
            self.assertTrue(results["completed"])
            self.assertTrue(all(not row["grading_failed"] for row in results["marks"]))
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(script["name_ocr"] == "Example" for script in results["scripts"]))
            image_request = calls[0][1]
            self.assertTrue(any("inlineData" in part for content in image_request["contents"]
                                for part in content["parts"]))
            grade_request = next(body for path, body in calls if "gemini-3.8-flash" in path and "Answer" in json.dumps(body))
            self.assertEqual(grade_request["generationConfig"]["responseMimeType"], "application/json")
            self.assertIn("responseSchema", grade_request["generationConfig"])
        finally:
            service.shutdown()
            thread.join(timeout=5)
            service.server_close()

    def prepare_email(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        self.assertEqual(main(["report", "--exam", str(self.exam)]), 0)
        settings = self.root / "email-settings.yaml"
        settings.write_text(yaml.safe_dump({
            "sender": "teacher@example.test", "smtp_host": "smtp.example.test", "smtp_port": 587,
            "smtp_username": "teacher", "subject": "{exam} result",
            "body": "Dear {name}, your score is {marks}.",
        }))
        recipients = self.root / "recipients.csv"
        recipients.write_text("ID,EMAIL\n001,one@example.test\n002,two@example.test\n")
        return root, settings, recipients

    def test_email_preview_approval_and_single_send(self):
        root, settings, recipients = self.prepare_email()
        preview = ["preview-email", "--exam", str(self.exam), "--settings", str(settings),
                   "--recipients", str(recipients)]
        approve = ["approve-email", "--exam", str(self.exam)]
        send = ["send-email", "--exam", str(self.exam)]
        with patch("handwriting_grader.distribution.smtplib.SMTP") as smtp, \
             patch.dict(os.environ, {"HANDWRITING_SMTP_PASSWORD": "fake-secret"}):
            server = smtp.return_value.__enter__.return_value
            server.sendmail.return_value = {}
            self.assertEqual(main(preview), 0)
            self.assertEqual(main(approve), 1)
            self.assertEqual(main(send), 1)
            self.assertEqual(main(send + ["--confirm-send"]), 1)
            smtp.assert_not_called()
            self.assertEqual(main(approve + ["--confirm-reviewed"]), 0)
            self.assertEqual(main(send + ["--confirm-send"]), 0)
            self.assertEqual(server.sendmail.call_count, 2)
            self.assertEqual(server.sendmail.call_args_list[0].args[1], ["one@example.test"])
            self.assertIn(b"application/pdf", server.sendmail.call_args_list[0].args[2])
            self.assertIn(b"001_One_script-00001.pdf", server.sendmail.call_args_list[0].args[2])
            self.assertEqual(main(send + ["--confirm-send"]), 1)
            self.assertEqual(server.sendmail.call_count, 2)
        delivery = json.loads((root.parent / "email" / "delivery.json").read_text())
        self.assertEqual(delivery["status"], "completed")
        self.assertEqual(len(delivery["sent"]), 2)

    def test_legacy_report_paths_remain_usable_and_integrity_checked(self):
        from handwriting_grader.distribution import approved_report
        from handwriting_grader.moodle import export_moodle

        root, settings, recipients = self.prepare_email()
        _, rows, reports = approved_report(self.config, self.root, self.exam)
        manifest = json.loads((reports / "manifest.json").read_text())
        hashes = {}
        for row in rows:
            legacy = f"pdfs/script-{row['script_index'] + 1:05d}.pdf"
            (reports / row["pdf"]).rename(reports / legacy)
            hashes[legacy] = manifest["script_pdf_sha256"][row["pdf"]]
        manifest.update(version=1, script_pdf_sha256=hashes)
        atomic_json(reports / "manifest.json", manifest)
        _, legacy_rows, _ = approved_report(self.config, self.root, self.exam)
        self.assertEqual(legacy_rows[0]["pdf"], "pdfs/script-00001.pdf")
        self.assertEqual(main(["preview-email", "--exam", str(self.exam), "--settings", str(settings),
                               "--recipients", str(recipients)]), 0)
        export_moodle(self.config, self.root, self.exam)
        self.assertEqual(
            (root.parent / "moodle" / "student_pdfs" / "001_One.pdf").read_bytes(),
            (reports / "pdfs" / "script-00001.pdf").read_bytes(),
        )
        (reports / "pdfs" / "script-00001.pdf").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            approved_report(self.config, self.root, self.exam)

    def test_email_refuses_changed_recipients_or_attachment(self):
        root, settings, recipients = self.prepare_email()
        self.assertEqual(main(["preview-email", "--exam", str(self.exam), "--settings", str(settings),
                               "--recipients", str(recipients)]), 0)
        recipients.write_text("ID,EMAIL\n001,wrong@example.test\n002,two@example.test\n")
        self.assertEqual(main(["approve-email", "--exam", str(self.exam), "--confirm-reviewed"]), 1)
        self.assertFalse((root.parent / "email" / "approval.json").exists())
        recipients.write_text("ID,EMAIL\n001,one@example.test\n002,two@example.test\n")
        (root.parent / "reports" / "pdfs" / "001_One_script-00001.pdf").write_bytes(b"changed")
        self.assertEqual(main(["approve-email", "--exam", str(self.exam), "--confirm-reviewed"]), 1)

    def test_email_delivery_failure_is_not_retried_automatically(self):
        root, settings, recipients = self.prepare_email()
        self.assertEqual(main(["preview-email", "--exam", str(self.exam), "--settings", str(settings),
                               "--recipients", str(recipients)]), 0)
        self.assertEqual(main(["approve-email", "--exam", str(self.exam), "--confirm-reviewed"]), 0)
        with patch("handwriting_grader.distribution.smtplib.SMTP") as smtp, \
             patch.dict(os.environ, {"HANDWRITING_SMTP_PASSWORD": "fake-secret"}):
            server = smtp.return_value.__enter__.return_value
            server.sendmail.side_effect = OSError("ambiguous response")
            args = ["send-email", "--exam", str(self.exam), "--confirm-send"]
            self.assertEqual(main(args), 1)
            self.assertEqual(main(args), 1)
            self.assertEqual(server.sendmail.call_count, 1)
        journal = json.loads((root.parent / "email" / "delivery.json").read_text())
        self.assertEqual(journal["in_flight"], "message-00001.eml")

    def test_ai_analysis_requires_review_and_generates_office_reports(self):
        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        settings = yaml.safe_load(self.models.read_text())
        settings["models"]["analytics"] = "gemini-4-argon"
        # Model configuration is bound to the grading run, so provide separate settings for analytics.
        analytics_models = self.root / "analytics-models.yaml"
        analytics_models.write_text(yaml.safe_dump(settings))
        arguments = ["ai-analysis", "--exam", str(self.exam), "--model-config", str(analytics_models),
                     "--project", "test-project", "--location", "global"]
        with patch("handwriting_grader.advanced.create_analysis") as create:
            self.assertEqual(main(arguments), 1)
            create.assert_not_called()

        class FakeAnalyst:
            calls = []

            def __init__(self, model, project, location):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def analyze(self, task, data):
                self.calls.append((task, data))
                return "Reviewed feedback."

        output = create_analysis(self.config, self.root, self.exam, analytics_models, "test-project", "global",
                                 provider_factory=FakeAnalyst)
        self.assertEqual(len(FakeAnalyst.calls), 4)
        self.assertEqual(main(["report", "--exam", str(self.exam)]), 0)
        email_settings = self.root / "email-settings.yaml"
        email_settings.write_text(yaml.safe_dump({
            "sender": "teacher@example.test", "smtp_host": "smtp.example.test", "smtp_port": 587,
            "smtp_username": "teacher", "subject": "{exam} result", "body": "Hello {name}\n{feedback}",
        }))
        recipients = self.root / "recipients.csv"
        recipients.write_text("ID,EMAIL\n001,one@example.test\n002,two@example.test\n")
        preview = ["preview-email", "--exam", str(self.exam), "--settings", str(email_settings),
                   "--recipients", str(recipients)]
        self.assertEqual(main(preview), 1)
        self.assertEqual(main(["approve-analysis", "--exam", str(self.exam), "--confirm-reviewed"]), 1)
        book = load_workbook(output / "review.xlsx")
        for sheet in ("Students", "Questions", "Class"):
            for row in book[sheet].iter_rows(min_row=2):
                row[-1].value = "yes"
        book.save(output / "review.xlsx")
        book.close()
        self.assertEqual(main(["approve-analysis", "--exam", str(self.exam), "--confirm-reviewed"]), 0)
        self.assertEqual(main(preview), 0)
        mail = json.loads((root.parent / "email" / "preview.json").read_text())
        self.assertIn("Reviewed feedback.", mail["messages"][0]["body"])
        self.assertEqual(main(["approve-email", "--exam", str(self.exam), "--confirm-reviewed"]), 0)
        self.assertEqual(main(["advanced-report", "--exam", str(self.exam)]), 0)
        report = output / "reports"
        self.assertTrue(any("Reviewed feedback." in p.text for p in Document(report / "teacher-report.docx").paragraphs))
        self.assertEqual(len(Presentation(report / "class-presentation.pptx").slides), 3)
        self.assertTrue(json.loads((report / "manifest.json").read_text())["completed"])
        book = load_workbook(output / "review.xlsx")
        book["Class"]["A2"] = "Changed"
        book.save(output / "review.xlsx")
        book.close()
        self.assertEqual(main(["advanced-report", "--exam", str(self.exam)]), 1)
        self.assertEqual(main(["send-email", "--exam", str(self.exam), "--confirm-send"]), 1)

    def test_vertex_sdk_ai_analysis_against_local_fake_service(self):
        from google.genai import Client
        from google.oauth2.credentials import Credentials

        calls = []

        class FakeVertex(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = json.dumps({"candidates": [{
                    "content": {"role": "model", "parts": [{"text": "Feedback."}]},
                    "finishReason": "STOP",
                }], "usageMetadata": {
                    "promptTokenCount": 12, "candidatesTokenCount": 4, "totalTokenCount": 16,
                }}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        root = self.run_grading()
        self.fill_review(root / "review.xlsx")
        approve_grading(self.config, self.root, self.exam)
        settings = yaml.safe_load(self.models.read_text())
        settings["models"]["analytics"] = "gemini-4-argon"
        settings["pricing"] = {
            name: {"input": 2, "output": 8} for name in ("gemini-4-argon", settings["models"]["grading"])
        }
        model = self.root / "analytics-models.yaml"
        model.write_text(yaml.safe_dump(settings))
        service = ThreadingHTTPServer(("127.0.0.1", 0), FakeVertex)
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            def local_client(**kwargs):
                kwargs["http_options"].base_url = f"http://127.0.0.1:{service.server_port}"
                return Client(**kwargs, credentials=Credentials(token="local-test-token"))

            with patch("handwriting_grader.advanced.genai.Client", side_effect=local_client):
                self.assertEqual(main([
                    "ai-analysis", "--exam", str(self.exam), "--model-config", str(model),
                    "--project", "test-project", "--location", "global", "--confirm-cost",
                ]), 0)
            output = root.parent / "ai-analysis"
            self.assertEqual(len(calls), 4)
            self.assertIn("Example answer", json.dumps(calls[0]))
            self.assertTrue((output / "review.xlsx").is_file())
            traces = [json.loads(line) for line in (output / "telemetry" / "gemini_usage.jsonl").read_text().splitlines()]
            self.assertEqual(len(traces), 4)
            self.assertTrue(all(trace["cost_usd"] == 0.000056 for trace in traces))
            self.assertEqual(json.loads((output / "cost_summary.json").read_text())["total_cost_usd"], 0.00022)
        finally:
            service.shutdown()
            thread.join(timeout=5)
            service.server_close()


if __name__ == "__main__":
    unittest.main()
