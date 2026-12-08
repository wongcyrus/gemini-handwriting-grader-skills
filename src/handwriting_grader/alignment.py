"""Bounded offline scanner registration, based on the historical FFT aligner."""

import itertools
import math

import numpy as np
from PIL import Image


class ScannerAlignmentError(ValueError):
    """A page cannot be registered confidently without human correction."""


def _prepare_ink_map(image):
    width, height = image.size
    small = image.resize((max(1, width // 2), max(1, height // 2)), Image.Resampling.BILINEAR)
    ink = 255.0 - np.asarray(small.convert("L"), dtype=np.float32)
    ink[ink < 35.0] = 0.0
    return ink


def _phase_correlation(reference, current):
    height, width = reference.shape
    if min(height, width) < 16 or not reference.any() or not current.any():
        return 0.0, 0.0, 0.0
    window = np.hanning(height)[:, None] * np.hanning(width)[None, :]
    spectrum = np.fft.rfft2(reference * window) * np.conj(np.fft.rfft2(current * window))
    spectrum /= np.maximum(np.abs(spectrum), 1e-8)
    correlation = np.fft.irfft2(spectrum, s=reference.shape)
    y, x = np.unravel_index(np.argmax(correlation), correlation.shape)

    def offset(before, peak, after):
        curvature = before - 2 * peak + after
        return float(np.clip(0.5 * (before - after) / curvature, -0.5, 0.5)) if curvature else 0.0

    sub_x = offset(correlation[y, (x - 1) % width], correlation[y, x], correlation[y, (x + 1) % width])
    sub_y = offset(correlation[(y - 1) % height, x], correlation[y, x], correlation[(y + 1) % height, x])
    rows = (np.arange(y - 3, y + 4) % height)[:, None]
    cols = (np.arange(x - 3, x + 4) % width)[None, :]
    local_energy = float(np.sum(np.maximum(correlation[rows, cols], 0.0)))
    std = float(np.std(correlation))
    psr = (float(correlation[y, x]) - float(np.mean(correlation))) / std if std > 1e-8 else 0.0
    confidence = max(float(correlation[y, x]), local_energy if psr >= 5.0 else 0.0)
    return float(2 * ((x if x <= width // 2 else x - width) + sub_x)), \
        float(2 * ((y if y <= height // 2 else y - height) + sub_y)), confidence


def _estimate(reference, current, size):
    height, width = reference.shape
    full_width, full_height = size
    points = []
    for row, column in itertools.product(range(2), repeat=2):
        y0, y1 = row * (height // 2), (row + 1) * (height // 2)
        x0, x1 = column * (width // 2), (column + 1) * (width // 2)
        dx, dy, confidence = _phase_correlation(reference[y0:y1, x0:x1], current[y0:y1, x0:x1])
        if confidence >= 0.08:
            points.append(((column - 0.5) * full_width / 2,
                           (row - 0.5) * full_height / 2, dx, dy, confidence))
    if len(points) < 3:
        raise ScannerAlignmentError("fewer than three reliable printed-page landmarks")
    points = np.asarray(points)
    design, shifts = [], []
    for x, y, dx, dy, _ in points:
        design.extend(((1, 0, x, -y), (0, 1, y, x)))
        shifts.extend((dx, dy))
    design, shifts = np.asarray(design), np.asarray(shifts)
    tolerance = max(4.0, min(15.0, max(size) * 0.005))
    best = None
    # One handwritten quadrant may disagree; three must support the same motion.
    for subset in itertools.combinations(range(len(points)), 3):
        rows = [index for point in subset for index in (2 * point, 2 * point + 1)]
        parameters = np.linalg.lstsq(design[rows], shifts[rows], rcond=None)[0]
        residuals = np.linalg.norm((design @ parameters - shifts).reshape(-1, 2), axis=1)
        inliers = residuals <= tolerance
        rank = (int(inliers.sum()), -float(np.mean(residuals[inliers] ** 2)) if inliers.any() else -math.inf)
        if best is None or rank > best[0]:
            best = rank, inliers
    if best[0][0] < 3:
        raise ScannerAlignmentError("conflicting printed-page landmarks")
    rows = np.repeat(best[1], 2)
    parameters = np.linalg.lstsq(design[rows], shifts[rows], rcond=None)[0]
    return parameters, float(np.mean(points[best[1], 4]))


def _matrix(parameters):
    tx, ty, change, rotation = parameters
    return np.array([[1 + change, -rotation], [rotation, 1 + change]]), np.array([tx, ty])


def _warp(image, matrix, translation):
    inverse = np.linalg.inv(matrix)
    center = np.asarray(image.size) / 2
    offset = center - inverse @ (center + translation)
    a, b, d, e = inverse.ravel()
    return image.transform(image.size, Image.Transform.AFFINE,
                           (a, b, offset[0], d, e, offset[1]),
                           resample=Image.Resampling.BICUBIC, fillcolor="white")


def _similarity(reference, current):
    denominator = np.linalg.norm(reference) * np.linalg.norm(current)
    return float(np.sum(reference * current) / denominator) if denominator else 0.0


def align_page(image, reference):
    """Return a registered copy and evidence; never modify either input image."""
    original_size = image.size
    width, height = reference.size
    ratios = (width / image.width, height / image.height)
    if min(ratios) < 0.9 or max(ratios) > 1.1 or abs(ratios[0] / ratios[1] - 1) > 0.01:
        raise ScannerAlignmentError("different dimensions exceed the scanner-size/aspect-ratio bounds")
    normalized = image.convert("RGB")
    if image.size != reference.size:
        normalized = normalized.resize(reference.size, Image.Resampling.LANCZOS)
    ref = _prepare_ink_map(reference)
    cur = _prepare_ink_map(normalized)
    evidence = {"source_size": list(original_size), "reference_size": [width, height],
                "canvas_scale": list(ratios), "translation": [0.0, 0.0],
                "content_scale": 1.0, "rotation_degrees": 0.0}
    if np.array_equal(ref, cur):
        _, confidence = _estimate(ref, cur, reference.size)
        return normalized, {**evidence, "corrected": original_size != reference.size, "confidence": confidence}
    matrix, translation = np.eye(2), np.zeros(2)
    baseline = _similarity(ref, cur)
    aligned = normalized
    confidence = 0.0
    for _ in range(6):
        parameters, confidence = _estimate(ref, _prepare_ink_map(aligned), reference.size)
        update, shift = _matrix(parameters)
        if (np.max(np.abs(shift)) <= 0.8 and abs(parameters[2]) <= 0.001
                and abs(math.degrees(math.atan2(parameters[3], 1 + parameters[2]))) <= 0.05):
            break
        matrix, translation = update @ matrix, update @ translation + shift
        scale = float(np.hypot(matrix[0, 0], matrix[1, 0]))
        angle = math.degrees(math.atan2(matrix[1, 0], matrix[0, 0]))
        if not 0.90 <= scale <= 1.10 or abs(angle) > 5 or np.max(np.abs(translation)) > min(150, min(reference.size) * 0.1):
            raise ScannerAlignmentError("estimated correction exceeds safe shift, rotation or content-scale bounds")
        aligned = _warp(normalized, matrix, translation)
    else:
        raise ScannerAlignmentError("registration did not converge")
    similarity = _similarity(ref, _prepare_ink_map(aligned))
    if similarity < 0.6 or similarity + 0.01 < baseline:
        raise ScannerAlignmentError("insufficient agreement with the approved page after registration")
    corrected = original_size != reference.size or not np.array_equal(matrix, np.eye(2)) or translation.any()
    evidence.update({"corrected": bool(corrected), "confidence": confidence,
                     "similarity": similarity, "translation": translation.tolist(),
                     "content_scale": float(np.hypot(matrix[0, 0], matrix[1, 0])),
                     "rotation_degrees": math.degrees(math.atan2(matrix[1, 0], matrix[0, 0]))})
    return aligned, evidence
