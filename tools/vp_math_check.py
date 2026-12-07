#!/usr/bin/env python
"""
vp_math_check.py — Pure Python math verification tests (Phase 9.1).

Tests 1-4 from PLAN_BACKEND.md §9.1:
1. Project pitch template with known synthetic H, add 2px noise, assert line_fit_px in [1.0, 3.5]
2. Inject 10px outliers into smooth anchor series, assert Hampel flags every one and no clean samples
3. SG(13, 2) frequency response at 30 FPS: -3dB point between 2-8 Hz
4. H @ H_inv close to identity for 100 random valid H, tolerance 1e-6
"""
import numpy as np
import cv2
from scipy.signal import savgol_filter, freqz  # type: ignore
from scipy.stats import median_abs_deviation  # type: ignore
import sys
import importlib.util
from pathlib import Path
from typing import Callable, cast


def _load_vp_lines():
    """Load the sibling project module from the repository root."""
    module_path = Path(__file__).resolve().parent.parent / "vp_lines.py"
    spec = importlib.util.spec_from_file_location("vp_lines", module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load vp_lines from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ============================================================
# Test 1: line_fit_px with synthetic H + 2px noise
# ============================================================
def _synthetic_pitch_frame(H_pitch_to_img: np.ndarray, h_img: int, w_img: int, line_px: int = 3) -> np.ndarray:
    """Render the pitch template through H_pitch_to_img as white lines of ~line_px width on flat grass.

    The lines are drawn from the same template geometry that line_fit_px samples
    (dense, step 0.05 m), so the ground truth is exact: center circle and arcs become
    ellipses under the perspective, no int() truncation, nothing drawn twice.
    """
    vp_lines = _load_vp_lines()

    dense = vp_lines.generate_pitch_template_points(0.05)
    uv = vp_lines.project_points(dense, H_pitch_to_img)
    ij = np.rint(uv).astype(int)
    ok = (ij[:, 0] >= 0) & (ij[:, 0] < w_img) & (ij[:, 1] >= 0) & (ij[:, 1] < h_img)

    mask = np.zeros((h_img, w_img), dtype=np.uint8)
    mask[ij[ok, 1], ij[ok, 0]] = 255
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (line_px, line_px)))

    frame = np.full((h_img, w_img, 3), (30, 120, 30), dtype=np.uint8)  # grass, BGR (V=120)
    frame[mask > 0] = (255, 255, 255)
    return frame


def test_line_fit_px_synthetic():
    print("Test 1: line_fit_px with synthetic H + 2px noise...")

    line_fit_px = _load_vp_lines().line_fit_px

    h_img, w_img = 1080, 1920

    # Known pitch->image homography with real perspective (far touchline is shorter)
    pitch_corners = np.array([[0, 0], [105, 0], [105, 68], [0, 68]], dtype=np.float32)
    image_corners = np.array([[420, 170], [1500, 170], [1820, 980], [100, 980]], dtype=np.float32)
    H_true = cv2.getPerspectiveTransform(pitch_corners, image_corners).astype(np.float64)

    frame = _synthetic_pitch_frame(H_true, h_img, w_img, line_px=3)

    def shifted(dx: float, dy: float) -> np.ndarray:
        """H with an image-space error of (dx, dy) px."""
        T = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]])
        return T @ H_true

    # (a) perfect H must report ~0 (sanity: the metric is not saturated or inflated)
    med0, n0 = line_fit_px(frame, H_true, grass_hue=60.0)
    print(f"  perfect H        : median = {med0:.3f} px, n_points = {n0}")
    assert med0 is not None and n0 >= 120, f"perfect H not computable (n={n0})"
    assert med0 <= 0.5, f"perfect H gives {med0:.3f} px, expected <= 0.5"

    # (b) 2 px noise on each image axis, all four sign combinations
    results: list[float] = []
    for sx in (+2.0, -2.0):
        for sy in (+2.0, -2.0):
            med, n = line_fit_px(frame, shifted(sx, sy), grass_hue=60.0)
            print(f"  noise ({sx:+.0f},{sy:+.0f}) px: median = {med:.3f} px, n_points = {n}")
            assert med is not None, "line_fit_px returned None"
            results.append(med)
            assert n >= 120, f"Too few points: {n}"
            assert 1.0 <= med <= 3.5, f"line_fit_px={med:.3f} outside [1.0, 3.5]"

    # (c) the metric must grow with the error (a saturated metric cannot pass this)
    med6, _ = line_fit_px(frame, shifted(6.0, 6.0), grass_hue=60.0)
    print(f"  noise (+6,+6) px : median = {med6:.3f} px")
    assert med6 >= 4.0, f"6 px error only reports {med6:.3f} px"
    assert med6 > max(results), "metric does not increase with error"

    print("  PASS")
    return True


# ============================================================
# Test 2: Hampel filter on anchor series with 10px outliers
# ============================================================
def hampel_filter(series: np.ndarray, window: int = 15, n_sigma: float = 3.5, min_thresh: float = 0.4) -> np.ndarray:
    """Hampel filter returning boolean mask (True = outlier).
    Uses the formula from PLAN: |x - med| > 3.5 * 1.4826 * MAD + 0.4
    """
    n = len(series)
    outliers = np.zeros(n, dtype=bool)
    half_win = window // 2

    for i in range(n):
        lo = max(0, i - half_win)
        hi = min(n, i + half_win + 1)
        window_vals = series[lo:hi]
        if len(window_vals) < 3:
            continue
        med = np.median(window_vals)
        mad = np.median(np.abs(window_vals - med))  # raw MAD
        if mad == 0:
            mad = min_thresh / 1.4826
        # PLAN formula: 3.5 * 1.4826 * MAD + 0.4
        thresh = n_sigma * 1.4826 * mad + min_thresh
        if abs(series[i] - med) > thresh:
            outliers[i] = True
    return outliers


def test_hampel_outliers():
    print("Test 2: Hampel filter flags 10px outliers, no false positives...")

    np.random.seed(42)
    n = 200
    # Simulate anchor positions in PIXELS (since line_fit_px works in pixels)
    # Anchors are nearly constant with small jitter (camera shake ~1-2px)
    clean = 500.0 + np.random.normal(0, 1.0, n)  # ~1px std noise

    # Inject 10px outliers at known positions (simulating bad homography frames)
    outlier_indices = [20, 50, 80, 110, 140, 170]
    noisy = clean.copy()
    for idx in outlier_indices:
        noisy[idx] += 10.0  # 10px positive spike

    outliers = hampel_filter(noisy, window=15, n_sigma=3.5, min_thresh=0.4)

    # Check all injected outliers are flagged
    flagged_outliers = np.sum(outliers[outlier_indices])
    print(f"  Injected outliers flagged: {flagged_outliers}/{len(outlier_indices)}")

    # Check no false positives on clean regions (away from outliers)
    clean_mask = np.ones(n, dtype=bool)
    for idx in outlier_indices:
        clean_mask[max(0, idx - 2):min(n, idx + 3)] = False
    false_positives = np.sum(outliers[clean_mask])
    print(f"  False positives on clean data: {false_positives}")

    assert flagged_outliers == len(outlier_indices), f"Not all outliers flagged: {flagged_outliers}/{len(outlier_indices)}"
    assert false_positives == 0, f"False positives detected: {false_positives}"

    print("  PASS")
    return True


# ============================================================
# Test 3: SG(13, 2) frequency response at 30 FPS
# ============================================================
def test_sg_frequency_response():
    print("Test 3: SG(13, 2) frequency response -3dB point...")

    fs = 30.0  # Hz
    window = 13
    polyorder = 2

    # Get SG filter coefficients
    from scipy.signal import savgol_coeffs  # type: ignore[reportMissingTypeStubs]
    raw_coeffs = cast(np.ndarray, savgol_coeffs(window, polyorder, deriv=0, delta=1.0, use='dot'))
    coeffs: np.ndarray = np.asarray(
        raw_coeffs,
        dtype=np.float64,
    )

    # Frequency response
    w, h = cast(tuple[np.ndarray, np.ndarray], freqz(coeffs, worN=8000, fs=fs))
    mag_db = 20 * np.log10(np.abs(h) + 1e-12)

    # Find -3dB point (where magnitude drops to -3dB)
    # Start from DC (0 Hz) and find first crossing below -3dB
    neg3_idx = np.where(mag_db <= -3.0)[0]
    if len(neg3_idx) > 0:
        f_3db = w[neg3_idx[0]]
    else:
        f_3db = fs / 2  # Nyquist if never crosses

    print(f"  SG({window}, {polyorder}) -3dB frequency: {f_3db:.2f} Hz")

    assert 2.0 <= f_3db <= 8.0, f"-3dB point {f_3db:.2f} Hz outside [2, 8] Hz"

    print("  PASS")
    return True


# ============================================================
# Test 4: H @ H_inv ≈ Identity for random valid homographies
# ============================================================
def random_homography() -> np.ndarray:
    """Generate a random but valid homography (pitch -> image)."""
    # Random projective transform: start with affine + small perspective
    H = np.eye(3, dtype=np.float64)
    # Random scale (0.5 to 2.0)
    sx = np.random.uniform(0.5, 2.0)
    sy = np.random.uniform(0.5, 2.0)
    # Random rotation (-15 to 15 deg)
    theta = np.random.uniform(-np.pi/12, np.pi/12)
    c, s = np.cos(theta), np.sin(theta)
    # Random translation
    tx = np.random.uniform(-100, 100)
    ty = np.random.uniform(-100, 100)
    # Small perspective terms
    p1 = np.random.uniform(-1e-4, 1e-4)
    p2 = np.random.uniform(-1e-4, 1e-4)

    H[0, 0] = sx * c
    H[0, 1] = -sy * s
    H[0, 2] = tx
    H[1, 0] = sx * s
    H[1, 1] = sy * c
    H[1, 2] = ty
    H[2, 0] = p1
    H[2, 1] = p2
    H[2, 2] = 1.0

    return H


def test_h_hinv_identity():
    print("Test 4: H @ H_inv ≈ Identity (100 random H)...")

    max_err = 0.0
    for i in range(100):
        H = random_homography()
        try:
            H_inv = np.linalg.inv(H)
            prod = H @ H_inv
            err = np.max(np.abs(prod - np.eye(3)))
            max_err = max(max_err, err)
            if err > 1e-6:
                print(f"  H[{i}] error = {err:.2e} > 1e-6")
        except np.linalg.LinAlgError:
            print(f"  H[{i}] singular")
            return False

    print(f"  Max |H @ H_inv - I| = {max_err:.2e}")
    assert max_err <= 1e-6, f"Max error {max_err:.2e} > 1e-6"

    print("  PASS")
    return True


# ============================================================
# Main
# ============================================================
def main():
    print("=" * 60)
    print("vp_math_check.py — Phase 9.1 Math Verification Tests")
    print("=" * 60)

    tests: list[tuple[str, Callable[[], bool]]] = [
        ("Test 1: line_fit_px synthetic", test_line_fit_px_synthetic),
        ("Test 2: Hampel outliers", test_hampel_outliers),
        ("Test 3: SG(13,2) freq response", test_sg_frequency_response),
        ("Test 4: H @ H_inv identity", test_h_hinv_identity),
    ]

    passed = 0
    failed = 0

    for name, test_fn in tests:
        try:
            print(f"\n{name}...")
            test_fn()
            passed += 1
        except Exception as e:
            print(f"  FAIL: {e}")
            failed += 1

    print("\n" + "=" * 60)
    print(f"Results: {passed} passed, {failed} failed")
    print("=" * 60)

    if failed > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()