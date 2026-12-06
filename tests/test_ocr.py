"""Tests for ocr.py -- uses the REAL tesseract binary (skipped
entirely if it isn't installed in this environment), since a mocked
tesseract would only prove the mock was called correctly, not that the
actual fuzzy-matching logic in find_best_text_match works against real
OCR output, which is the part genuinely worth verifying here."""

import pytest

from memory_asst import ocr


def test_find_tesseract_returns_none_when_not_on_path_or_standard_location(monkeypatch):
    monkeypatch.setattr(ocr.shutil, "which", lambda name: None)
    monkeypatch.setattr(ocr.os.path, "isfile", lambda path: False)
    monkeypatch.setattr(ocr.sys, "platform", "win32")
    assert ocr.find_tesseract() is None


# -- _run_tesseract_tsv: the actual subprocess invocation -------------------
# Confirmed real, reported bug this exists to fix: pytesseract's own
# internal subprocess.Popen call doesn't suppress the console window it
# creates on Windows, and since OCR polls repeatedly during a live
# search, that window can pop up and steal foreground focus on every
# single poll -- plausibly derailing the very click/type sequence the
# search exists to set up, not just a cosmetic flash. Calling
# tesseract's own CLI directly (see this module's own docstring) is
# what lets creationflags be passed straight into this one call.

def test_run_tesseract_tsv_suppresses_console_window_on_windows(monkeypatch):
    captured = {}

    def _fake_run(cmd, capture_output=None, timeout=None, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs

        class _Result:
            stdout = b"level\ttext\n1\t\n"
        return _Result()

    monkeypatch.setattr(ocr.sys, "platform", "win32")
    # CREATE_NO_WINDOW is a real Windows-only subprocess constant --
    # doesn't exist as an attribute at all on this (Linux) test
    # environment's own subprocess module, so it's patched in here to
    # simulate what's genuinely true on a real Windows machine, rather
    # than this test failing on an AttributeError that would never
    # happen there.
    monkeypatch.setattr(ocr.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(ocr.subprocess, "run", _fake_run)
    ocr._run_tesseract_tsv("/tmp/fake.png", "/usr/bin/tesseract")

    assert captured["kwargs"].get("creationflags") == 0x08000000
    assert captured["cmd"] == ["/usr/bin/tesseract", "/tmp/fake.png", "stdout", "tsv"]


def test_run_tesseract_tsv_no_creationflags_on_non_windows(monkeypatch):
    """CREATE_NO_WINDOW doesn't exist as a concept outside Windows --
    confirms this doesn't get passed (and wouldn't crash if it tried
    to be) on Linux/macOS."""
    captured = {}

    def _fake_run(cmd, capture_output=None, timeout=None, **kwargs):
        captured["kwargs"] = kwargs

        class _Result:
            stdout = b"level\ttext\n1\t\n"
        return _Result()

    monkeypatch.setattr(ocr.sys, "platform", "linux")
    monkeypatch.setattr(ocr.subprocess, "run", _fake_run)
    ocr._run_tesseract_tsv("/tmp/fake.png", "/usr/bin/tesseract")

    assert "creationflags" not in captured["kwargs"]


# -- "Optimize for UI text": --psm 11 + small-crop upscaling -----------------
# See ocr.py's own module-level comment right above _prepare_image_for_ocr
# for the full "why bundle these two together, on by default" reasoning.

def test_run_tesseract_tsv_omits_psm_flag_by_default():
    """psm=None (the default) must reproduce tesseract's own plain
    default behavior exactly -- no --psm flag on the command line at
    all, not even a literal "3" (tesseract's own default mode) passed
    explicitly, since that's a meaningfully different assertion (proves
    this is truly a no-op, not just numerically equivalent by
    coincidence)."""
    captured = {}

    def _fake_run(cmd, capture_output=None, timeout=None, **kwargs):
        captured["cmd"] = cmd

        class _Result:
            stdout = b""
        return _Result()

    import unittest.mock
    with unittest.mock.patch.object(ocr.subprocess, "run", _fake_run):
        ocr._run_tesseract_tsv("/tmp/fake.png", "/usr/bin/tesseract")
    assert "--psm" not in captured["cmd"]


def test_run_tesseract_tsv_adds_psm_flag_when_given():
    captured = {}

    def _fake_run(cmd, capture_output=None, timeout=None, **kwargs):
        captured["cmd"] = cmd

        class _Result:
            stdout = b""
        return _Result()

    import unittest.mock
    with unittest.mock.patch.object(ocr.subprocess, "run", _fake_run):
        ocr._run_tesseract_tsv("/tmp/fake.png", "/usr/bin/tesseract", psm=11)
    assert captured["cmd"] == ["/usr/bin/tesseract", "/tmp/fake.png", "stdout", "tsv", "--psm", "11"]


def test_extract_word_boxes_uses_ui_text_psm_by_default(monkeypatch):
    """optimize_for_ui_text defaults to True -- extract_word_boxes must
    request page-segmentation mode 11 ("sparse text") unless a caller
    explicitly opts out, since that's the whole point of the default
    being on."""
    captured = {}

    def _fake_tsv(path, tess, psm=None):
        captured["psm"] = psm
        return ""

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", _fake_tsv)
    from PIL import Image
    img = Image.new("RGB", (200, 200))  # tall enough to skip upscaling entirely
    ocr.extract_word_boxes(img, "/usr/bin/tesseract")
    assert captured["psm"] == ocr._UI_TEXT_PSM


def test_extract_word_boxes_omits_psm_when_optimize_disabled(monkeypatch):
    captured = {}

    def _fake_tsv(path, tess, psm=None):
        captured["psm"] = psm
        return ""

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", _fake_tsv)
    from PIL import Image
    img = Image.new("RGB", (200, 200))
    ocr.extract_word_boxes(img, "/usr/bin/tesseract", optimize_for_ui_text=False)
    assert captured["psm"] is None


def test_extract_word_boxes_upscales_small_crop_by_default(monkeypatch):
    """A crop shorter than _UPSCALE_TRIGGER_HEIGHT_PX must actually be
    upscaled before reaching tesseract -- confirmed by checking the
    dimensions of the image tesseract itself would have received, not
    just that some resize call happened somewhere."""
    seen_sizes = []
    orig_run = ocr._run_tesseract_tsv

    def _spying_tsv(path, tess, psm=None):
        from PIL import Image
        with Image.open(path) as saved:
            seen_sizes.append(saved.size)
        return ""

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", _spying_tsv)
    from PIL import Image
    img = Image.new("RGB", (100, 20))  # 20px tall -- well under the trigger
    ocr.extract_word_boxes(img, "/usr/bin/tesseract")
    assert len(seen_sizes) == 1
    saved_w, saved_h = seen_sizes[0]
    assert saved_h > 20  # actually upscaled, not passed through unchanged
    assert saved_h <= 20 * ocr._UPSCALE_MAX_FACTOR + 1  # but capped, not unbounded


def test_extract_word_boxes_does_not_upscale_already_large_crop(monkeypatch):
    seen_sizes = []

    def _spying_tsv(path, tess, psm=None):
        from PIL import Image
        with Image.open(path) as saved:
            seen_sizes.append(saved.size)
        return ""

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", _spying_tsv)
    from PIL import Image
    img = Image.new("RGB", (300, 200))  # already well above the trigger height
    ocr.extract_word_boxes(img, "/usr/bin/tesseract")
    assert seen_sizes[0] == (300, 200)


def test_extract_word_boxes_scales_coordinates_back_to_original_space(monkeypatch):
    """When a crop IS upscaled internally, the word boxes returned must
    still be in the ORIGINAL (pre-upscale) image's own coordinate
    space -- every caller downstream (find_best_text_match, and
    everything in player.py/overlay.py built on it) works in real
    captured-region pixels, not this function's own internal working
    copy."""
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"

    def _fake_tsv(path, tess, psm=None):
        from PIL import Image
        with Image.open(path) as saved:
            w, h = saved.size
        # A word covering the full (upscaled) saved image -- in
        # ORIGINAL 100x20 space this must come back as (0, 0, 100, 20).
        row = f"5\t1\t1\t1\t1\t1\t0\t0\t{w}\t{h}\t95.0\tHello"
        return "\n".join([header, row])

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", _fake_tsv)
    from PIL import Image
    img = Image.new("RGB", (100, 20))
    words = ocr.extract_word_boxes(img, "/usr/bin/tesseract")
    assert len(words) == 1
    assert words[0]["left"] == 0
    assert words[0]["top"] == 0
    assert words[0]["width"] == 100
    assert words[0]["height"] == 20


def test_find_text_on_image_passes_optimize_flag_through(monkeypatch):
    captured = {}

    def _fake_extract(image, tesseract_path, optimize_for_ui_text=True):
        captured["optimize_for_ui_text"] = optimize_for_ui_text
        return []

    monkeypatch.setattr(ocr, "extract_word_boxes", _fake_extract)
    from PIL import Image
    img = Image.new("RGB", (50, 50))
    ocr.find_text_on_image(img, "hello", "/usr/bin/tesseract", optimize_for_ui_text=False)
    assert captured["optimize_for_ui_text"] is False


# -- extract_word_boxes: tsv parsing robustness ------------------------------

def test_extract_word_boxes_handles_empty_tsv_output(monkeypatch):
    monkeypatch.setattr(ocr, "_run_tesseract_tsv", lambda path, tess, psm=None: "")
    from PIL import Image
    img = Image.new("RGB", (10, 10))
    assert ocr.extract_word_boxes(img, "/usr/bin/tesseract") == []


def test_extract_word_boxes_handles_header_only_tsv(monkeypatch):
    monkeypatch.setattr(
        ocr, "_run_tesseract_tsv",
        lambda path, tess, psm=None: "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n")
    from PIL import Image
    img = Image.new("RGB", (10, 10))
    assert ocr.extract_word_boxes(img, "/usr/bin/tesseract") == []


def test_extract_word_boxes_handles_unexpected_header_missing_columns(monkeypatch):
    """An unexpected/unsupported tesseract build's own tsv header
    missing a column this app relies on -- must degrade to an empty
    result, not crash."""
    monkeypatch.setattr(ocr, "_run_tesseract_tsv", lambda path, tess, psm=None: "level\ttext\n1\thello\n")
    from PIL import Image
    img = Image.new("RGB", (10, 10))
    assert ocr.extract_word_boxes(img, "/usr/bin/tesseract") == []


def test_extract_word_boxes_skips_malformed_rows_not_the_whole_result(monkeypatch):
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    good_row = "5\t1\t1\t1\t1\t1\t10\t20\t30\t40\t95.5\tHello"
    malformed_row = "5\t1\t1\t1\t1\t2\tnotanumber\t20\t30\t40\t95.5\tWorld"
    short_row = "5\t1\t1"
    tsv = "\n".join([header, good_row, malformed_row, short_row])
    monkeypatch.setattr(ocr, "_run_tesseract_tsv", lambda path, tess, psm=None: tsv)
    from PIL import Image
    img = Image.new("RGB", (10, 10))
    # optimize_for_ui_text=False -- this test is about TSV-parsing
    # robustness, not the upscaling feature; leaving it on would scale
    # the literal coordinate values asserted below by whatever factor
    # this tiny 10x10 test image happens to get upscaled by.
    words = ocr.extract_word_boxes(img, "/usr/bin/tesseract", optimize_for_ui_text=False)
    assert len(words) == 1
    assert words[0]["text"] == "Hello"
    assert words[0]["left"] == 10
    assert words[0]["line_key"] == (1, 1, 1)


def test_extract_word_boxes_cleans_up_temp_file_even_on_failure(monkeypatch):
    """The temp image file must not be left behind if tesseract itself
    fails/raises mid-call."""
    from PIL import Image
    written_paths = []

    class _TrackedImage(Image.Image):
        pass

    img = Image.new("RGB", (10, 10))
    orig_save = img.save

    def _tracking_save(path, *a, **kw):
        written_paths.append(path)
        return orig_save(path, *a, **kw)

    monkeypatch.setattr(img, "save", _tracking_save)

    def _raising_run(path, tess, psm=None):
        raise RuntimeError("tesseract exploded")

    monkeypatch.setattr(ocr, "_run_tesseract_tsv", _raising_run)

    # optimize_for_ui_text=False -- otherwise this tiny 10x10 image
    # gets upscaled into a NEW Image object internally, and it's that
    # copy's own (real, unpatched) .save that would get called instead
    # of the monkeypatched one above, defeating this test's own
    # written_paths tracking.
    with pytest.raises(RuntimeError):
        ocr.extract_word_boxes(img, "/usr/bin/tesseract", optimize_for_ui_text=False)

    assert len(written_paths) == 1
    assert not ocr.os.path.exists(written_paths[0])


pytestmark = pytest.mark.skipif(
    ocr.find_tesseract() is None, reason="tesseract not installed in this environment")


def _rendered_text_image():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (800, 400), color="white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
    except Exception:
        font = ImageFont.load_default()
    draw.text((300, 150), "Submit Order", fill="black", font=font)
    draw.text((50, 50), "Cancel", fill="black", font=font)
    return img


def test_find_tesseract_returns_a_real_path():
    path = ocr.find_tesseract()
    assert path is not None
    assert len(path) > 0


def test_extract_word_boxes_detects_both_labels():
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract())
    texts = [w["text"] for w in words]
    assert "Cancel" in texts
    assert "Submit" in texts
    assert "Order" in texts


def test_find_best_text_match_exact_multiword():
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract())
    match = ocr.find_best_text_match(words, "Submit Order")
    assert match is not None
    x, y, w, h, score = match
    assert score > 0.95
    # Bounding box spans both words, not just one.
    assert w > 150


def test_find_best_text_match_is_case_and_whitespace_fuzzy():
    """OCR output and a recorded target string rarely agree on exact
    case/spacing even when they're unambiguously the same text --
    confirms the normalization actually makes a difference, not just
    that an exact match works."""
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract())
    match = ocr.find_best_text_match(words, "submit   order")
    assert match is not None
    assert match[4] > 0.95


def test_find_best_text_match_isolates_single_word_target():
    """A single-word target must match ONLY that word's own box, not
    accidentally span into unrelated nearby text."""
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract())
    match = ocr.find_best_text_match(words, "Cancel")
    assert match is not None
    x, y, w, h, score = match
    assert score > 0.95
    assert x < 150  # "Cancel" was drawn at x=50, "Submit Order" at x=300


def test_find_best_text_match_scores_low_for_genuine_non_match():
    """Always returns its best guess (same philosophy as
    cv2.matchTemplate's own always-returns-a-score behavior for image
    matching) -- but a genuinely absent target must score low, not a
    false positive near 1.0."""
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract())
    match = ocr.find_best_text_match(words, "Completely Unrelated Text")
    assert match is not None
    assert match[4] < 0.6


def test_find_best_text_match_returns_none_for_no_words():
    assert ocr.find_best_text_match([], "Submit") is None


def test_find_best_text_match_returns_none_for_blank_target():
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract())
    assert ocr.find_best_text_match(words, "") is None
    assert ocr.find_best_text_match(words, "   ") is None


def test_find_text_on_image_convenience_wrapper_matches_direct_calls():
    img = _rendered_text_image()
    direct = ocr.find_best_text_match(
        ocr.extract_word_boxes(img, ocr.find_tesseract()), "Submit Order")
    wrapped = ocr.find_text_on_image(img, "Submit Order", ocr.find_tesseract())
    assert direct == wrapped


def test_find_text_on_image_never_raises_on_bad_input():
    """A missing/failed OCR pass degrades this one step to its
    fallback_actions, not the whole playback run -- confirms this at
    the ocr.py level, not just trusting player.py's own try/except to
    paper over it."""
    result = ocr.find_text_on_image(object(), "Submit", ocr.find_tesseract())
    assert result is None


# -- Sharpen + binarize preprocessing ("optimize_for_ui_text"'s own third --
# improvement) -- see ocr.py's own module-level comment above
# _prepare_image_for_ocr for the full feature and the reasoning behind
# choosing unsharp-mask-then-Otsu specifically. Real tesseract calls
# throughout (this whole file is skipped if it's not installed -- see
# pytestmark above), and a genuinely reproduced failure case, not a
# synthetic assertion about what SHOULD happen.

def _degraded_zoomed_text_image(blur_radius=5.0):
    """A small, real, rendered "Submit Now" that's then zoomed
    (bicubic-resized larger, the actual interpolation operation a
    person zooming a picture performs) and blurred -- reproduces the
    real reported failure mode (zooming introduces blur; the blur
    survives into the region this app actually captures) rather than
    a synthetic image that happens to be hard for some unrelated
    reason. Bold font + blur=5.0 (this function's own default) is a
    confirmed, reliable split: completely undetected without the new
    binarization step, perfectly recovered with it -- swept
    deliberately to land here, not picked arbitrarily."""
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    small = Image.new("RGB", (70, 16), (235, 235, 235))
    draw = ImageDraw.Draw(small)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 10)
    draw.text((2, 1), "Submit Now", fill=(60, 60, 60), font=font)
    zoomed = small.resize((420, 96), Image.BICUBIC)
    return zoomed.filter(ImageFilter.GaussianBlur(radius=blur_radius))


def test_extract_word_boxes_recovers_text_from_zoomed_blurred_image():
    """The actual, confirmed-and-fixed bug: a region that's already
    been zoomed (and is therefore already past
    _UPSCALE_TRIGGER_HEIGHT_PX, so the existing upscale step never
    engages) previously reached tesseract with its interpolation blur
    completely unaddressed and went undetected entirely. Confirmed
    directly, before this fix existed, that this exact image produced
    an empty word list -- this test is that same case, now passing."""
    img = _degraded_zoomed_text_image(blur_radius=5.0)
    words = ocr.extract_word_boxes(img, ocr.find_tesseract(), optimize_for_ui_text=True)
    texts = [w["text"] for w in words]
    assert "Submit" in texts
    assert "Now" in texts


def test_extract_word_boxes_optimize_off_still_fails_on_the_same_image():
    """Confirms the fix is genuinely coming from optimize_for_ui_text's
    own new binarization step, not some unrelated factor -- the exact
    same degraded image, with the flag OFF, must still fail the way it
    always did (this isn't testing that the image somehow got easier,
    it's testing that turning the improvement off turns the improvement
    off)."""
    img = _degraded_zoomed_text_image(blur_radius=5.0)
    words = ocr.extract_word_boxes(img, ocr.find_tesseract(), optimize_for_ui_text=False)
    texts = [w["text"] for w in words]
    assert texts == []


def test_extract_word_boxes_binarization_does_not_regress_clean_text():
    """The other half of confirming this is a real improvement, not a
    trade-off -- ordinary, undegraded rendered text must still be
    detected correctly with the new binarization step included."""
    img = _rendered_text_image()
    words = ocr.extract_word_boxes(img, ocr.find_tesseract(), optimize_for_ui_text=True)
    texts = [w["text"] for w in words]
    assert "Cancel" in texts
    assert "Submit" in texts
    assert "Order" in texts


def test_extract_word_boxes_binarization_does_not_regress_gradient_background():
    """Uneven lighting/background (a gradient) is a real, different
    failure mode from blur -- confirms the new step doesn't trade one
    problem for another."""
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np

    img = Image.new("RGB", (200, 40), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
    draw.text((5, 3), "Submit Now", fill=(30, 30, 30), font=font)
    arr = np.array(img).astype(np.float32)
    h, w = arr.shape[:2]
    gradient = np.tile(np.linspace(-60, 60, w), (h, 1))
    for c in range(3):
        arr[:, :, c] = np.clip(arr[:, :, c] + gradient, 0, 255)
    gradient_img = Image.fromarray(arr.astype("uint8"))

    words = ocr.extract_word_boxes(gradient_img, ocr.find_tesseract(), optimize_for_ui_text=True)
    texts = [w["text"] for w in words]
    assert "Submit" in texts
    assert "Now" in texts


def test_binarize_for_ocr_returns_original_image_when_cv2_unavailable(monkeypatch):
    """Never raises, never silently produces a broken image, when the
    optional cv2/numpy dependency isn't importable -- degrades back to
    the unbinarized image exactly as documented."""
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "cv2":
            raise ImportError("simulated missing cv2")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    from PIL import Image
    img = Image.new("RGB", (50, 50), (100, 100, 100))
    result = ocr._binarize_for_ocr(img)
    assert result is img


def test_binarize_for_ocr_returns_a_pil_image_on_success():
    from PIL import Image
    img = Image.new("RGB", (50, 50), (100, 100, 100))
    result = ocr._binarize_for_ocr(img)
    assert isinstance(result, Image.Image)
    assert result.size == (50, 50)
