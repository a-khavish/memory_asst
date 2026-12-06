"""
OCR-based text recognition -- the "OCR Text" step type (see events.py's
OcrTextEvent). Complementary to Screen IR's own pixel-template matching
(see that class's own docstring for the fuller "when to use which"
story), not a replacement for it -- this module handles the "read text
off the live screen and fuzzy-match it against a recorded target
string" half of that.

Calls the tesseract OCR ENGINE (a separate binary this package does
not install or bundle) directly via subprocess -- same "optional
external tool, checked on PATH, clear error if missing" pattern
already established for ffmpeg (see screen_recorder.py's find_ffmpeg).

Deliberately does NOT use the pytesseract package to make that call,
even though it's a thinner wrapper -- confirmed as a real, reported
problem, not a theoretical one: pytesseract's own internal
subprocess.Popen call doesn't suppress the console window it creates
on Windows. Since a live OCR search polls repeatedly (see player.py's
own _find_ocr_text_match, which can call this many times over a multi-
second timeout), that isn't a single cosmetic flash -- a window
popping up and stealing foreground focus on every single poll can
plausibly derail the very click/type sequence the search exists to set
up, which is exactly what was reported: actions replaying incorrectly
right after an OCR step, alongside a console window repeatedly
appearing during it. Calling tesseract's own CLI directly (writing the
image to a temp file, parsing its own tsv output format) instead lets
creationflags=CREATE_NO_WINDOW be passed straight into this one call,
which is also fully thread-safe -- unlike patching subprocess.Popen
globally would be, which this app cannot do safely given screen
recording (ffmpeg) and other subprocess-using code can run
concurrently on other threads.
"""

from __future__ import annotations

import difflib
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple


def find_tesseract() -> Optional[str]:
    """Path to the tesseract binary, or None if it isn't installed/on
    PATH. Checks, in order: a previously self-installed copy under
    this app's own TESSERACT_DIR (see tesseract_installer.py), then
    PATH, then the one standard install location tesseract's own
    official Windows installer uses by default (since, unlike many
    Windows installers, it does not automatically add itself to PATH).

    An EXPLICIT, opt-in "Download Tesseract" button (see
    tesseract_installer.py, wired into webui_app.py/index.html the
    same way ffmpeg's own download button already is) is now offered
    -- but this function itself still never fetches or installs
    anything on its own; it only ever looks for a binary that already
    exists by one of the three means above. See tesseract_installer.py's
    own module docstring for the fuller "why this differs from
    ffmpeg's own install story" reasoning, including the real,
    previously-hit HTTP 403 risk on the installer URL it uses -- worth
    restating here too: this checks for tesseract, it doesn't assume
    a download button will always succeed in getting one there."""
    try:
        from . import tesseract_installer as _tesseract_installer
        bundled = _tesseract_installer.find_bundled_tesseract()
        if bundled is not None:
            return str(bundled)
    except Exception:
        pass
    found = shutil.which("tesseract")
    if found:
        return found
    if sys.platform == "win32":
        for candidate in (
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ):
            if os.path.isfile(candidate):
                return candidate
    return None


def _normalize(s: str) -> str:
    """Lowercase, collapse whitespace -- OCR output and a recorded
    target string rarely agree on exact spacing/case even when they're
    unambiguously "the same text" to a person reading them."""
    return " ".join(s.lower().split())


def _run_tesseract_tsv(image_path: str, tesseract_path: str, psm: Optional[int] = None) -> str:
    """Runs tesseract directly on `image_path`, requesting its own tsv
    output format on stdout -- see this module's own top-level
    docstring for why this calls tesseract's CLI directly rather than
    going through pytesseract's own internal subprocess call.
    creationflags is Windows-only (the flag doesn't exist on other
    platforms, and this whole class of "child process gets its own
    visible console" problem is Windows-specific to begin with -- a
    GUI-less parent process's child never behaves this way on
    Linux/macOS). stdin is also explicitly redirected to DEVNULL
    (Windows only, alongside creationflags) -- a leftover, unredirected
    stdin handle on a child process is a second, independent way
    Windows can still decide to allocate a console for it even with
    CREATE_NO_WINDOW set, so both are set together, not just one.

    psm (None by default -- tesseract's own default, page segmentation
    mode 3, "fully automatic page segmentation") lets a caller request
    a different mode. See extract_word_boxes's own
    optimize_for_ui_text docstring for why callers here almost always
    pass 11 ("sparse text -- find as much text as possible in no
    particular order") instead: mode 3 is tuned for a whole printed
    page/document, and noticeably under-detects the scattered,
    short, non-paragraph text runs (a button label, a menu item, a
    status line) a Screen IR/OCR Text region typically contains.
    """
    kwargs: Dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        kwargs["stdin"] = subprocess.DEVNULL
    cmd = [tesseract_path, image_path, "stdout", "tsv"]
    if psm is not None:
        cmd += ["--psm", str(psm)]
    result = subprocess.run(
        cmd, capture_output=True, timeout=30, **kwargs)
    return result.stdout.decode("utf-8", errors="replace")


# -- "Optimize for UI text" (see extract_word_boxes below) -----------------
#
# Three independent accuracy improvements bundled behind one on-by-
# default toggle, since all three address the same underlying gap --
# plain `tesseract image.png` (mode 3, no upscaling, no binarization)
# is tuned for a scanned printed page, not a small screenshot crop of
# a button/label/status line -- and a person configuring a step has no
# realistic way to know which of the three would actually help their
# specific target, so there's little value in exposing them as
# separate, harder-to-explain switches. Kept as plain module
# constants, not magic numbers inline, so the actual thresholds are
# visible/tunable in one place:
#
# - _UI_TEXT_PSM: page segmentation mode 11, "sparse text: find as
#   much text as possible in no particular order" -- doesn't assume
#   the target is one aligned paragraph/block the way mode 3 does,
#   which matters for a region that might contain an icon plus a
#   label, or several short unrelated lines.
# - Upscaling: tesseract's own accuracy drops sharply below roughly
#   20-25px of capital-letter height, which is common for compact UI
#   text (a lot of real-world button/menu text renders well under
#   that). Small crops are upscaled with a high-quality resampling
#   filter (LANCZOS -- noticeably cleaner edges on upscaled text than
#   the faster BILINEAR/NEAREST filters, and cheap enough at these
#   crop sizes that the difference in runtime is not worth trading
#   away) before ever reaching tesseract, rather than asking tesseract
#   to somehow do better on a genuinely too-small source image.
# - Sharpen + binarize: confirmed as a real, reproducible accuracy gap
#   (not just a theoretical one) -- a region that's ALREADY been
#   enlarged before this app ever captured it (someone zoomed a
#   picture/screenshot, or a display's own zoom feature was active)
#   arrives already past _UPSCALE_TRIGGER_HEIGHT_PX, so the upscale
#   step above never engages, and the interpolation blur that
#   enlarging introduced reaches tesseract completely unaddressed --
#   confirmed directly: a rendered "Submit Now" degraded with
#   interpolation-then-blur went from perfectly readable to
#   completely undetected, with NUMBERS to back it up, not a guess.
#   An unsharp mask FIRST (recovers edge contrast the blur
#   suppressed -- thresholding alone cannot recover information a
#   low-pass blur genuinely removed, confirmed directly: plain
#   Otsu without sharpening first still failed on the same case),
#   THEN Otsu's method (a single global threshold computed from the
#   image's own histogram) to binarize -- confirmed, head to head
#   against local/adaptive thresholding, as the better choice for
#   THIS app's actual input shape (a screenshot crop against a
#   fairly uniform background, not a photograph with real lighting
#   gradients, where local thresholding's own strength would matter
#   more): local thresholding actively hallucinated noise from blur
#   artifacts on the confirmed-failing case where Otsu recovered the
#   correct text outright.
_UI_TEXT_PSM = 11
_UPSCALE_TRIGGER_HEIGHT_PX = 60   # crops shorter than this get upscaled
_UPSCALE_TARGET_HEIGHT_PX = 120   # ...up toward roughly this tall
_UPSCALE_MAX_FACTOR = 3.0         # ...but never by more than this much
_UNSHARP_RADIUS = 4               # unsharp mask (sharpen) applied before binarizing
_UNSHARP_PERCENT = 200
_UNSHARP_THRESHOLD = 2


def _binarize_for_ocr(image):
    """Sharpens then binarizes `image` -- see the module-level comment
    above for the full "why" and the confirmed before/after evidence.
    Returns the ORIGINAL image, completely unchanged, if cv2/numpy
    aren't importable, or if anything else about this step fails for
    any reason -- a missing optional dependency, or a degenerate/
    corrupt image, degrades this one step back to whatever
    unbinarized image the caller already had, never the whole search.

    Local import (matching player.py's own established pattern for
    this exact same optional dependency) -- keeps cv2/numpy off the
    import path for anything that loads this module but never
    actually runs an OCR search."""
    try:
        import cv2
        import numpy as np
        from PIL import Image as _PILImage, ImageFilter as _ImageFilter
    except Exception:
        return image
    try:
        sharpened = image.filter(_ImageFilter.UnsharpMask(
            radius=_UNSHARP_RADIUS, percent=_UNSHARP_PERCENT, threshold=_UNSHARP_THRESHOLD))
        arr = np.array(sharpened.convert("L"))
        _, binarized = cv2.threshold(arr, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        return _PILImage.fromarray(binarized)
    except Exception:
        return image


def _prepare_image_for_ocr(image, optimize_for_ui_text: bool):
    """Returns (possibly-upscaled-and-binarized) image, psm -- see the
    module-level comment above this function for what "optimize for
    UI text" means and why all three live behind one flag. Never
    raises: a resize failure (corrupt/degenerate image) just means the
    original image and no special psm are used, the same as if this
    whole feature were off -- OCR accuracy degrading is never worth
    this step failing outright over."""
    if not optimize_for_ui_text:
        return image, None
    try:
        w, h = image.size
        if h > 0 and h < _UPSCALE_TRIGGER_HEIGHT_PX:
            scale = min(_UPSCALE_MAX_FACTOR, max(1.0, _UPSCALE_TARGET_HEIGHT_PX / h))
            if scale > 1.01:
                from PIL import Image as _PILImage
                new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
                image = image.resize(new_size, _PILImage.LANCZOS)
    except Exception:
        pass
    # Sharpen + binarize AFTER upscaling, deliberately -- upscaling a
    # continuous-tone (not-yet-binarized) image with LANCZOS produces
    # smooth, high-quality edges for the sharpen/threshold step below
    # to work with; doing it in the other order would upscale an
    # already-binary image, producing blocky/jagged edges with no
    # continuous-tone information left to interpolate smoothly.
    image = _binarize_for_ocr(image)
    return image, _UI_TEXT_PSM


def extract_word_boxes(image, tesseract_path: str,
                        optimize_for_ui_text: bool = True) -> List[Dict[str, Any]]:
    """Every word tesseract detects on `image` (a PIL Image), as a
    list of dicts: text/left/top/width/height/conf/line_key. line_key
    groups words tesseract itself considers part of the same line
    (its own block_num/par_num/line_num) -- used by
    find_best_text_match below so it only ever joins words that were
    actually recognized as sitting on one line together, never words
    from unrelated parts of the screen that happen to individually
    score well.

    optimize_for_ui_text (True by default) applies the page-
    segmentation-mode and small-crop-upscaling improvements described
    in this module's own comment right above _prepare_image_for_ocr --
    on by default since it's a strict accuracy improvement for this
    app's own actual use case (compact UI text, not printed documents)
    with no real downside for a larger/already-readable region; off
    reproduces tesseract's plain default behavior exactly, as an
    escape hatch for the rare region this somehow regresses on.
    left/top/width/height below are reported in the ORIGINAL image's
    own coordinate space regardless of any internal upscaling, since
    every caller (find_best_text_match, and everything downstream of
    it in player.py/overlay.py) needs coordinates relative to the
    region actually captured, not to a resized copy only this function
    ever sees.

    Returns [] (not an exception) if OCR genuinely finds nothing --
    an empty result is a normal, expected outcome (nothing was on
    screen yet, or nothing matched), not a failure this caller needs
    to handle specially."""
    prepared_image, psm = _prepare_image_for_ocr(image, optimize_for_ui_text)
    scale_x = image.size[0] / prepared_image.size[0] if prepared_image.size[0] else 1.0
    scale_y = image.size[1] / prepared_image.size[1] if prepared_image.size[1] else 1.0

    fd, tmp_path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        prepared_image.save(tmp_path)
        tsv_output = _run_tesseract_tsv(tmp_path, tesseract_path, psm=psm)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    words: List[Dict[str, Any]] = []
    lines = tsv_output.splitlines()
    if len(lines) < 2:
        return words
    header = lines[0].split("\t")
    try:
        idx = {name: header.index(name) for name in
               ("text", "left", "top", "width", "height", "conf",
                "block_num", "par_num", "line_num")}
    except ValueError:
        # tesseract's own tsv header didn't have the columns expected
        # -- an unexpected/unsupported tesseract build, not something
        # worth raising over (see find_text_on_image's own "degrades
        # to fallback_actions, not the whole playback run" philosophy).
        return words

    for line in lines[1:]:
        fields = line.split("\t")
        if len(fields) != len(header):
            continue
        text = fields[idx["text"]].strip()
        if not text:
            continue
        try:
            conf = float(fields[idx["conf"]])
        except ValueError:
            conf = -1.0
        try:
            words.append({
                "text": text,
                # Scaled back from prepared_image's own (possibly
                # upscaled) pixel space into the ORIGINAL image's --
                # see this function's own docstring for why every
                # caller needs coordinates relative to the real region
                # captured, not to a resized copy only this function
                # ever constructs. scale_x/scale_y are both exactly
                # 1.0 whenever optimize_for_ui_text didn't upscale
                # anything, so this is a no-op in that case.
                "left": round(int(fields[idx["left"]]) * scale_x),
                "top": round(int(fields[idx["top"]]) * scale_y),
                "width": round(int(fields[idx["width"]]) * scale_x),
                "height": round(int(fields[idx["height"]]) * scale_y),
                "conf": conf,
                "line_key": (int(fields[idx["block_num"]]), int(fields[idx["par_num"]]),
                             int(fields[idx["line_num"]])),
            })
        except ValueError:
            continue
    return words


def find_best_text_match(words: List[Dict[str, Any]], target_text: str,
                          max_span: int = 6) -> Optional[Tuple[int, int, int, int, float]]:
    """Best-matching (x, y, w, h, score) for `target_text` among
    `words` (see extract_word_boxes), or None if `words` is empty or
    `target_text` is blank. score is a 0.0-1.0 fuzzy similarity ratio
    (difflib.SequenceMatcher) -- deliberately not an exact-match
    requirement, since OCR output for the same real text is rarely
    pixel-perfect from one render to the next; tolerating a misread
    character or two is essential, not a nicety.

    Only ever joins words that share the same line_key into one
    multi-word candidate -- never words from unrelated lines, however
    well an accidental combination of them might happen to score, so
    a match can never straddle two unrelated parts of the screen.

    max_span caps how many consecutive words get tried joined into one
    candidate -- purely a performance bound (this is otherwise an
    O(n^2)-per-line comparison), set high enough to comfortably cover
    any realistic UI label/button text without needing to be tuned."""
    target_norm = _normalize(target_text)
    if not target_norm or not words:
        return None

    by_line: Dict[tuple, List[Dict[str, Any]]] = {}
    for w in words:
        by_line.setdefault(w["line_key"], []).append(w)
    for line_words in by_line.values():
        line_words.sort(key=lambda w: w["left"])

    best: Optional[Tuple[int, int, int, int, float]] = None
    for line_words in by_line.values():
        n = len(line_words)
        for start in range(n):
            joined_text = ""
            x0 = y0 = x1 = y1 = None
            span_limit = min(max_span, n - start)
            for span in range(1, span_limit + 1):
                w = line_words[start + span - 1]
                joined_text = f"{joined_text} {w['text']}".strip() if joined_text else w["text"]
                wx0, wy0 = w["left"], w["top"]
                wx1, wy1 = w["left"] + w["width"], w["top"] + w["height"]
                x0 = wx0 if x0 is None else min(x0, wx0)
                y0 = wy0 if y0 is None else min(y0, wy0)
                x1 = wx1 if x1 is None else max(x1, wx1)
                y1 = wy1 if y1 is None else max(y1, wy1)
                score = difflib.SequenceMatcher(None, _normalize(joined_text), target_norm).ratio()
                if best is None or score > best[4]:
                    best = (x0, y0, x1 - x0, y1 - y0, score)
    return best


def find_all_text_matches(words: List[Dict[str, Any]], target_text: str, confidence: float,
                           max_span: int = 6) -> List[Tuple[int, int, int, int, float]]:
    """Like find_best_text_match above, but returns EVERY distinct
    (x, y, w, h, score) span scoring at or above `confidence`, not
    just the single best -- see events.py's own match_mode docstring
    for the feature this supports (a specific numbered occurrence, or
    every occurrence). Same span-search shape as find_best_text_match
    (never joins words across different lines, same max_span
    performance bound) -- just collecting every qualifying candidate
    along the way instead of tracking only the best.

    Several different SPAN LENGTHS on the same line can each
    independently score above confidence for the same real occurrence
    ("Submit" and "Submit Order" both scoring high against a target of
    "Submit", say) -- collapsed via simple greedy overlap suppression:
    sorted by score descending, a candidate is dropped if its own box
    overlaps an already-kept, higher-scoring candidate's box by more
    than half of either one's own area, so the longer/shorter variant
    of the same real span doesn't count as two separate occurrences.

    Sorted in READING ORDER (top-to-bottom, then left-to-right) before
    returning, not by score -- same reasoning as
    _match_template_multiscale_all's own identical choice in player.py:
    the more natural, predictable ordering for "the 2nd occurrence" to
    mean for a person specifying it.

    Returns [] for every "nothing to report" case (empty words/target,
    or genuinely nothing cleared confidence) -- never None, so a
    caller never needs a separate check."""
    target_norm = _normalize(target_text)
    if not target_norm or not words:
        return []

    by_line: Dict[tuple, List[Dict[str, Any]]] = {}
    for w in words:
        by_line.setdefault(w["line_key"], []).append(w)
    for line_words in by_line.values():
        line_words.sort(key=lambda w: w["left"])

    candidates: List[Tuple[int, int, int, int, float]] = []
    for line_words in by_line.values():
        n = len(line_words)
        for start in range(n):
            joined_text = ""
            x0 = y0 = x1 = y1 = None
            span_limit = min(max_span, n - start)
            for span in range(1, span_limit + 1):
                w = line_words[start + span - 1]
                joined_text = f"{joined_text} {w['text']}".strip() if joined_text else w["text"]
                wx0, wy0 = w["left"], w["top"]
                wx1, wy1 = w["left"] + w["width"], w["top"] + w["height"]
                x0 = wx0 if x0 is None else min(x0, wx0)
                y0 = wy0 if y0 is None else min(y0, wy0)
                x1 = wx1 if x1 is None else max(x1, wx1)
                y1 = wy1 if y1 is None else max(y1, wy1)
                score = difflib.SequenceMatcher(None, _normalize(joined_text), target_norm).ratio()
                if score >= confidence:
                    candidates.append((x0, y0, x1 - x0, y1 - y0, score))

    if not candidates:
        return []

    def _overlap_fraction(a, b):
        ax0, ay0, aw, ah, _ = a
        bx0, by0, bw, bh, _ = b
        ix0, iy0 = max(ax0, bx0), max(ay0, by0)
        ix1, iy1 = min(ax0 + aw, bx0 + bw), min(ay0 + ah, by0 + bh)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        inter = (ix1 - ix0) * (iy1 - iy0)
        smaller = min(aw * ah, bw * bh)
        return inter / smaller if smaller > 0 else 0.0

    candidates.sort(key=lambda c: c[4], reverse=True)
    kept: List[Tuple[int, int, int, int, float]] = []
    for cand in candidates:
        if any(_overlap_fraction(cand, k) > 0.5 for k in kept):
            continue
        kept.append(cand)

    kept.sort(key=lambda c: (round(c[1] / max(1.0, c[3] * 0.5)), c[0]))
    return kept


def find_text_on_image(image, target_text: str, tesseract_path: str,
                        max_span: int = 6, optimize_for_ui_text: bool = True
                        ) -> Optional[Tuple[int, int, int, int, float]]:
    """Convenience wrapper: extract_word_boxes + find_best_text_match
    in one call, for callers (see player.py's own
    _find_ocr_text_match) that don't need the intermediate word list
    for anything else. Returns None on any OCR failure (a corrupt/
    unreadable image, tesseract itself erroring) rather than raising
    -- a missing/failed OCR pass degrades this one step to its
    fallback_actions, not the whole playback run, the same fail-safe
    philosophy _find_image_recognition_match already follows.

    optimize_for_ui_text: see extract_word_boxes's own docstring --
    threaded straight through unchanged."""
    try:
        words = extract_word_boxes(image, tesseract_path, optimize_for_ui_text=optimize_for_ui_text)
    except Exception:
        return None
    return find_best_text_match(words, target_text, max_span=max_span)
