"""Cross-platform Unicode Tamil font registration helper for ReportLab PDF exports."""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

logger = logging.getLogger(__name__)

_FONT_CANDIDATES: tuple[tuple[str, int], ...] = (
    ("/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf", -1),
    ("/usr/share/fonts/truetype/noto/NotoSansTamilUI-Regular.ttf", -1),
    ("/usr/share/fonts/truetype/lohit-tamil/Lohit-Tamil.ttf", -1),
    ("C:/Windows/Fonts/Nirmala.ttc", 0),
    ("C:/Windows/Fonts/latha.ttf", -1),
)


@lru_cache(maxsize=1)
def get_pdf_fonts() -> tuple[str, str, str, bool]:
    """Return (regular, bold, italic, tamil_supported) ReportLab font names."""
    env_path = os.getenv("PDF_TAMIL_FONT_PATH", "").strip()
    candidates: list[tuple[str, int]] = []
    if env_path:
        sub = 0 if env_path.lower().endswith(".ttc") else -1
        candidates.append((env_path, sub))
    candidates.extend(_FONT_CANDIDATES)

    for font_path, subfont_index in candidates:
        p = Path(font_path)
        if not p.is_file():
            continue
        try:
            reg_name = "SevaTamil"
            if reg_name not in pdfmetrics.getRegisteredFontNames():
                kwargs = {"subfontIndex": subfont_index} if subfont_index >= 0 else {}
                pdfmetrics.registerFont(TTFont(reg_name, str(p), **kwargs))
            # Check if a matching bold TTC subfont (Nirmala UI Bold = index 1)
            # or sibling *-Bold.ttf (e.g. NotoSansTamil-Bold.ttf) is available.
            bold_name = reg_name
            if p.suffix.lower() == ".ttc":
                try:
                    bn = "SevaTamilBold"
                    if bn not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont(bn, str(p), subfontIndex=1))
                    bold_name = bn
                except Exception:
                    bold_name = reg_name
            elif p.name.endswith("-Regular.ttf"):
                bold_candidate = p.with_name(p.name.replace("-Regular.ttf", "-Bold.ttf"))
                if bold_candidate.is_file():
                    try:
                        bn = "SevaTamilBold"
                        if bn not in pdfmetrics.getRegisteredFontNames():
                            pdfmetrics.registerFont(TTFont(bn, str(bold_candidate)))
                        bold_name = bn
                    except Exception:
                        bold_name = reg_name
            return reg_name, bold_name, reg_name, True
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.warning("Failed to register PDF font %s: %s", font_path, exc)
    return "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", False
