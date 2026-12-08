import unittest

import numpy as np
from PIL import Image, ImageDraw

from handwriting_grader.alignment import ScannerAlignmentError, align_page


def form_image():
    image = Image.new("RGB", (800, 1000), "white")
    draw = ImageDraw.Draw(image)
    for box, label in (
        ((40, 40, 320, 140), "HEADER LEFT FORM"),
        ((480, 40, 740, 140), "ID NAME CLASS"),
        ((40, 700, 320, 880), "QUESTION ONE"),
        ((480, 700, 740, 880), "QUESTION TWO"),
    ):
        draw.rectangle(box, outline="black", width=3)
        draw.text((box[0] + 15, box[1] + 15), label, fill="black")
    draw.line((40, 750, 320, 820), fill="black", width=3)
    draw.ellipse((520, 730, 700, 850), outline="black", width=3)
    return image


class AlignmentTests(unittest.TestCase):
    def test_identical_pages_with_landmarks_are_unchanged(self):
        image = form_image()
        aligned, evidence = align_page(image, image.copy())
        self.assertFalse(evidence["corrected"])
        np.testing.assert_array_equal(np.asarray(aligned), np.asarray(image))

    def test_equal_ink_maps_without_landmarks_stop_instead_of_claiming_confidence(self):
        reference = Image.new("RGB", (800, 1000), "white")
        for size, faint in (((800, 1000), False), ((801, 1000), False),
                            ((800, 1000), True), ((801, 1000), True)):
            with self.subTest(size=size, faint=faint):
                scan = Image.new("RGB", size, "white")
                if faint:
                    ImageDraw.Draw(scan).rectangle((300, 300, 500, 700), fill=(230, 230, 230))
                with self.assertRaisesRegex(ScannerAlignmentError, "fewer than three reliable"):
                    align_page(scan, reference)

    def test_recovers_shift_without_changing_original(self):
        reference = form_image()
        shifted = reference.transform(reference.size, Image.Transform.AFFINE,
                                      (1, 0, -10, 0, 1, -18), fillcolor="white")
        original = shifted.tobytes()
        aligned, evidence = align_page(shifted, reference)
        self.assertTrue(evidence["corrected"])
        self.assertAlmostEqual(evidence["translation"][0], -10, delta=3)
        self.assertAlmostEqual(evidence["translation"][1], -18, delta=3)
        self.assertEqual(shifted.tobytes(), original)
        self.assertLess(np.abs(np.asarray(aligned, dtype=float) - np.asarray(reference)).mean(), 2)

    def test_recovers_rotation_and_content_scale_on_same_canvas(self):
        reference = form_image()
        for scale, angle in ((0.94, 0), (0.98, 0), (1.02, 0), (1.06, 0), (1, 1), (0.99, 0.6)):
            with self.subTest(scale=scale, angle=angle):
                distorted = reference.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor="white")
                distorted = distorted.resize((round(800 * scale), round(1000 * scale)), Image.Resampling.BICUBIC)
                page = Image.new("RGB", reference.size, "white")
                page.paste(distorted, ((800 - distorted.width) // 2, (1000 - distorted.height) // 2))
                aligned, evidence = align_page(page, reference)
                self.assertTrue(evidence["corrected"])
                self.assertAlmostEqual(evidence["content_scale"], 1 / scale, delta=0.01)
                self.assertAlmostEqual(abs(evidence["rotation_degrees"]), angle, delta=0.3)
                self.assertLess(np.abs(np.asarray(aligned, dtype=float) - np.asarray(reference)).mean(), 3)

    def test_normalizes_small_scanner_canvas_size_differences(self):
        reference = form_image()
        for size in ((801, 1000), (816, 1020), (784, 980)):
            with self.subTest(size=size):
                scanned = reference.resize(size, Image.Resampling.LANCZOS)
                aligned, evidence = align_page(scanned, reference)
                self.assertEqual(aligned.size, reference.size)
                self.assertTrue(evidence["corrected"])
                self.assertEqual(evidence["source_size"], list(size))
                self.assertLess(np.abs(np.asarray(aligned, dtype=float) - np.asarray(reference)).mean(), 2)

    def test_rejects_large_size_or_aspect_ratio_changes(self):
        reference = form_image()
        for size in ((10, 10), (1600, 2000), (850, 1000)):
            with self.subTest(size=size), self.assertRaisesRegex(ScannerAlignmentError, "different dimensions"):
                align_page(reference.resize(size), reference)

    def test_stops_on_blank_or_unrelated_content_instead_of_guessing(self):
        reference = form_image()
        unrelated = Image.new("RGB", reference.size, "white")
        for x in range(0, 800, 15):
            ImageDraw.Draw(unrelated).line((x, 0, x, 1000), fill="black", width=3)
        for image in (Image.new("RGB", reference.size, "white"), unrelated, reference.rotate(180)):
            with self.subTest(image=image), self.assertRaises(ScannerAlignmentError):
                align_page(image, reference)

    def test_conflicting_answer_panels_do_not_move_a_correct_identity(self):
        reference = form_image()
        page = reference.copy()
        page.paste("white", (0, 500, 800, 1000))
        page.paste(reference.crop((0, 500, 400, 1000)), (100, 420))
        page.paste(reference.crop((400, 500, 800, 1000)), (400, 620))
        with self.assertRaises(ScannerAlignmentError):
            align_page(page, reference)

    def test_one_heavily_written_quadrant_does_not_override_printed_landmarks(self):
        reference = form_image()
        page = reference.copy()
        draw = ImageDraw.Draw(page)
        for y in range(600, 920, 12):
            draw.line((420, y, 770, y + 15), fill="black", width=3)
        shifted = page.transform(page.size, Image.Transform.AFFINE,
                                 (1, 0, -10, 0, 1, -18), fillcolor="white")
        _, evidence = align_page(shifted, reference)
        self.assertAlmostEqual(evidence["translation"][0], -10, delta=3)
        self.assertAlmostEqual(evidence["translation"][1], -18, delta=3)
