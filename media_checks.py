"""
Media Checks – for every image and video on the approval screen
===============================================================
  1. RERA visible: reads the RERA bar with Tesseract OCR (images: the bar; videos:
     one frame per second) and compares it with the project's RERA number.
  2. Nothing that isn't in the project: Gemini compares frames/images with the
     approved renders and lists anything added (buildings, floors, trees, paths,
     water, furniture, signage). People, festive decor, lighting and our own
     overlays are allowed.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image, ImageOps


@dataclass
class CheckResult:
    id: str                 # rera | invented
    label: str
    passed: Optional[bool]  # None = could not run
    detail: str = ""
    items: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ── RERA via OCR ──────────────────────────────────────────────────────────
def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def rera_similarity(seen: str, rera: str) -> float:
    """Best match of the RERA number inside the OCR text (0–1)."""
    a, b = _norm(seen), _norm(rera)
    if not a or not b:
        return 0.0
    if b in a:
        return 1.0
    best = 0.0
    for i in range(0, max(1, len(a) - len(b) + 1)):
        best = max(best, SequenceMatcher(None, a[i:i + len(b)], b).ratio())
    return best


def ocr_rera_band(img: Image.Image) -> str:
    """OCR the RERA bar at the bottom (white text on a semi-transparent dark bar).
    Tries the bar alone with the white text isolated, then the wider band; returns all text read."""
    import pytesseract

    w, h = img.size
    gray = img.convert("L")
    texts = []
    bar_h = max(int(h * 0.038), 36)
    bar = gray.crop((0, max(0, h - bar_h - 2), w, h))
    bar = bar.resize((bar.width * 4, bar.height * 4), Image.LANCZOS)
    # The bar darkens the scene to at most ~55 % brightness, so the white text is the only
    # near-white thing in it; try a few cut-offs because video compression softens the letters.
    for cut in (215, 185, 160):
        texts.append(pytesseract.image_to_string(bar.point(lambda v, c=cut: 0 if v > c else 255), config="--psm 7"))
    wide = gray.crop((0, int(h * 0.9), w, h))
    wide = ImageOps.autocontrast(ImageOps.invert(wide.resize((wide.width * 3, wide.height * 3), Image.LANCZOS)))
    texts.append(pytesseract.image_to_string(wide, config="--psm 6"))
    return "\n".join(texts)


def check_image_rera(path: str, rera: str, threshold: float = 0.85) -> CheckResult:
    try:
        seen = ocr_rera_band(Image.open(path))
        score = rera_similarity(seen, rera)
        best = max((ln.strip() for ln in seen.splitlines() if ln.strip()),
                   key=lambda ln: rera_similarity(ln, rera), default="")
        return CheckResult("rera", "RERA number readable", score >= threshold,
                           f"{score:.0%} match · read as \"{best[:70]}\"")
    except Exception as exc:
        return CheckResult("rera", "RERA number readable", None, f"OCR could not run: {exc}")


def _video_frames(video: str, every: float = 1.0) -> List[Path]:
    tmp = Path(tempfile.mkdtemp(prefix="rera_frames_"))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vf", f"fps=1/{every}",
                    str(tmp / "f_%03d.png")], check=True)
    return sorted(tmp.glob("f_*.png"))


def check_video_rera(video: str, rera: str, threshold: float = 0.85, min_share: float = 0.9) -> CheckResult:
    """RERA must be readable on at least 90% of one-per-second frames."""
    try:
        frames = _video_frames(video)
        scores = [rera_similarity(ocr_rera_band(Image.open(f)), rera) for f in frames]
        ok = [s >= threshold for s in scores]
        # Second opinion for frames Tesseract couldn't read (fast motion, bright scenes): Gemini reads the bar
        unread = [i for i, good in enumerate(ok) if not good]
        via_gemini = 0
        if unread:
            for i, seen in zip(unread, _gemini_read_bars([frames[i] for i in unread])):
                if rera_similarity(seen, rera) >= threshold:
                    ok[i] = True
                    via_gemini += 1
        missing = [f"{i}s" for i, good in enumerate(ok) if not good]
        share = sum(ok) / len(ok) if ok else 0.0
        extra = f" ({via_gemini} confirmed by Gemini)" if via_gemini else ""
        return CheckResult("rera", "RERA number readable", share >= min_share,
                           f"Readable on {sum(ok)}/{len(ok)} seconds{extra}", missing)
    except Exception as exc:
        return CheckResult("rera", "RERA number readable", None, f"OCR could not run: {exc}")


def _gemini_read_bars(frames: List[Path]) -> List[str]:
    """Ask Gemini to read the RERA bar text on each frame (bottom strip only). Empty strings on failure."""
    try:
        from gemini_text import credentials_available, generate_json

        if not frames or not credentials_available():
            return [""] * len(frames)
        strips = []
        for f in frames:
            im = Image.open(f)
            w, h = im.size
            strips.append((_jpeg(im.crop((0, int(h * 0.88), w, h)), max_side=1600), "image/jpeg"))
        prompt = (f"Each of the {len(strips)} images is the bottom strip of a video frame. Read the text in the "
                  "dark bar exactly as a viewer would see it (only if you can actually read it; otherwise empty). "
                  'Return ONLY JSON: {"texts": ["...", ...]} with one entry per image, in order.')
        data, _ = generate_json(prompt, images=strips, temperature=0.0, max_output_tokens=4096, timeout=120)
        texts = [str(t) for t in (data.get("texts") or [])] if isinstance(data, dict) else []
        return (texts + [""] * len(frames))[: len(frames)]
    except Exception:
        return [""] * len(frames)


# ── Nothing that isn't in the project (Gemini vision) ─────────────────────
INVENTED_PROMPT = """The first {n_ref} image(s) are the APPROVED RENDERS of a real-estate project.
The last {n_check} image(s) are from an AD made from them.

List anything in the ad images that is NOT in any approved render and could be mistaken for part
of the property: extra buildings or floors, changed tower shape or facade, new trees or plants,
new paths, paving or stepping stones, water bodies, furniture, signage or readable text in the scene.

IGNORE (allowed): people, festive decorations (lights, diyas, lanterns, rangoli, garlands), sky,
lighting and time of day, camera angle and crop, motion blur, and the ad's own overlays (logo in a
corner, "Artist's impression" label, RERA bar and disclaimer at the bottom, end card).

Return ONLY JSON: {{"verdict": "ok|issues", "invented": ["short description of each added thing"]}}"""


def _jpeg(path_or_img, max_side: int = 1024) -> bytes:
    img = path_or_img if isinstance(path_or_img, Image.Image) else Image.open(path_or_img)
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def check_invented(check_images: List[Any], reference_renders: List[str], api_key: Optional[str] = None) -> CheckResult:
    label = "Nothing that isn't in the project"
    refs = [r for r in reference_renders if r and Path(r).exists()][:4]
    if not refs:
        return CheckResult("invented", label, None, "No source renders to compare with")
    try:
        from gemini_text import credentials_available, generate_json

        if not credentials_available(api_key):
            return CheckResult("invented", label, None, "No Gemini credentials – check skipped")
        images = [(_jpeg(r), "image/jpeg") for r in refs] + [(_jpeg(c), "image/jpeg") for c in check_images]
        data, used = generate_json(INVENTED_PROMPT.format(n_ref=len(refs), n_check=len(check_images)),
                                   images=images, temperature=0.0, max_output_tokens=8192, timeout=180)
        if isinstance(data, list):
            data = data[0] if data else {}
        invented = [str(x) for x in (data.get("invented") or []) if str(x).strip()]
        ok = str(data.get("verdict", "")).lower() == "ok" and not invented
        return CheckResult("invented", label, ok, "Matches the renders" if ok else f"{len(invented)} possible addition(s)",
                           invented)
    except Exception as exc:
        return CheckResult("invented", label, None, f"Check could not run: {exc}")


def video_sample_frames(video: str, skip_end: float = 4.0, n: int = 4) -> List[Image.Image]:
    """n frames spread over the scenes (the end card at the end is skipped)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                         capture_output=True, text=True, check=True)
    dur = float(out.stdout.strip())
    span = max(1.0, dur - skip_end)
    frames = []
    for k in range(n):
        t = span * (0.15 + 0.7 * k / max(1, n - 1))
        res = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1",
                              "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, check=True)
        frames.append(Image.open(BytesIO(res.stdout)))
    return frames


def check_video(video: str, rera: str, renders: List[str], endcard_seconds: float = 4.0) -> List[CheckResult]:
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        rera_f = pool.submit(check_video_rera, video, rera)
        inv_f = pool.submit(lambda: check_invented(video_sample_frames(video, skip_end=endcard_seconds), renders))
        return [rera_f.result(), inv_f.result()]


def check_image(path: str, rera: str, render: str) -> List[CheckResult]:
    return [check_image_rera(path, rera), check_invented([path], [render])]
