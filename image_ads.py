"""
Image Ads – 4–6 approved renders in landscape, square and portrait
==================================================================
Each image ad is the real render (cropped to shape, nothing added) with the same
legal layer as the videos: RERA bar + disclaimer, "Artist's impression" and the logo.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from PIL import Image

from overlays import render_overlay_layer, render_scene_badge_layer
from planner import resolve_disclaimers
from project_data import ProjectData, RenderInfo

SHAPES = {
    "landscape": (1200, 628),    # Demand Gen / Display 1.91:1
    "square": (1080, 1080),      # 1:1
    "portrait": (1080, 1350),    # 4:5
}
FOCUS_X = {"left": 0.25, "center": 0.5, "centre": 0.5, "right": 0.75}


@dataclass
class ImageAd:
    path: str
    render_path: str
    render_type: str
    shape: str
    size: tuple


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def pick_renders(renders: List[RenderInfo], n_min: int = 4, n_max: int = 6) -> tuple:
    """Pick 4–6 approved renders: exteriors first, then amenities, then interiors.
    Returns (picked, note)."""
    usable = [r for r in renders if r.approved and not r.needs_review]
    order = {"exterior": 0, "amenity": 1, "interior": 2}
    picked = sorted(usable, key=lambda r: order.get(r.render_type, 3))[:n_max]
    note = "" if len(picked) >= n_min else (
        f"Only {len(picked)} approved render(s) – the plan asks for {n_min}–{n_max}. Ask the developer for more.")
    return picked, note


def crop_to(img: Image.Image, size: tuple, focus: str = "center") -> Image.Image:
    """Crop the real image to the target shape (no padding, nothing invented), then resize."""
    tw, th = size
    target = tw / th
    w, h = img.size
    if w / h > target:
        nw = int(round(h * target))
        cx = FOCUS_X.get((focus or "center").lower(), 0.5) * w
        x0 = int(min(max(cx - nw / 2, 0), w - nw))
        img = img.crop((x0, 0, x0 + nw, h))
    elif w / h < target:
        nh = int(round(w / target))
        y0 = int(min(max(0.45 * h - nh / 2, 0), h - nh))
        img = img.crop((0, y0, w, y0 + nh))
    return img.resize(size, Image.LANCZOS)


def make_image_ad(render: RenderInfo, shape: str, project: ProjectData, out_dir: Path,
                  logo_path: Optional[str] = None) -> ImageAd:
    size = SHAPES[shape]
    base = crop_to(Image.open(render.filepath).convert("RGB"), size, getattr(render, "focus", "center")).convert("RGBA")
    has_price = bool(project.lowest_price_inr)
    legal = render_overlay_layer(size[0], size[1], project, disclaimers=resolve_disclaimers(project, has_price),
                                 show_price_asterisk=has_price)
    badge = render_scene_badge_layer(size[0], size[1], "Artist's impression", None, logo_path)
    out = Image.alpha_composite(Image.alpha_composite(base, legal), badge).convert("RGB")
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"{slug(Path(render.filepath).stem)}_{shape}.png"
    out.save(dest, optimize=True)
    return ImageAd(str(dest), render.filepath, render.render_type, shape, size)


def make_image_ads(project: ProjectData, renders: List[RenderInfo], out_root: Path = Path("output/image_ads"),
                   logo_path: Optional[str] = None, shapes: Optional[List[str]] = None) -> tuple:
    """All shapes for 4–6 picked renders. Returns (ads, note)."""
    picked, note = pick_renders(renders)
    out_dir = out_root / slug(project.name)
    ads = [make_image_ad(r, s, project, out_dir, logo_path) for r in picked for s in (shapes or list(SHAPES))]
    return ads, note
