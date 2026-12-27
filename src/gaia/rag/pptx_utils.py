#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
PowerPoint (.pptx) extraction utilities for multi-modal RAG.

Extracts text, tables, speaker notes, and embedded images from PPTX slides.
Images go through ``pdf_utils.prepare_image_for_vlm``, same as PDF images.
"""

from __future__ import annotations

import logging
import os
import platform
import subprocess
import tempfile
import uuid

from gaia.env import child_env
from gaia.rag.docx_math import equation_text
from gaia.utils.process_tree import taskkill_exe

logger = logging.getLogger(__name__)

MAX_GROUP_DEPTH = 5

_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_A14 = "{http://schemas.microsoft.com/office/drawing/2010/main}"


def extract_images_from_slide(
    slide, slide_num: int, *, skipped_vectors: list[int] | None = None
) -> list[dict]:
    """
    Extract embedded images from a PPTX slide.

    Iterates picture shapes, extracts image blobs, and prepares them for the VLM
    (resize / compress) identically to ``pdf_utils.extract_images_from_page_pdfium``.

    Args:
        slide: A ``pptx.slide.Slide`` object.
        slide_num: Slide number (1-indexed, for logging).

    Returns:
        List of image dicts::

            [{"image_bytes": bytes, "width": int, "height": int,
              "format": "png" or "jpeg", "size_kb": float}, ...]
    """
    images: list[dict] = []

    try:
        from gaia.rag.pdf_utils import prepare_image_for_vlm
    except ImportError:
        logger.error("Pillow not installed. Install: uv pip install Pillow")
        return images

    for shape_index, shape in enumerate(_iter_shapes(slide.shapes)):
        if not hasattr(shape, "image"):
            continue

        try:
            image_blob = shape.image.blob

            image = prepare_image_for_vlm(image_blob)
            images.append(image)

            logger.debug(
                "Extracted image %d from slide %d: %dx%d, %.1fKB",
                shape_index + 1,
                slide_num,
                image["width"],
                image["height"],
                image["size_kb"],
            )

        except Exception as e:
            # A renderer that lacks metafile support will skip the same picture
            # every time. Other decode errors may clear on the next read.
            if skipped_vectors is not None:
                try:
                    if shape.image.ext.lower() in {"wmf", "emf"}:
                        skipped_vectors.append(slide_num)
                except (AttributeError, OSError, ValueError) as kind_error:
                    logger.debug(
                        "Could not identify the skipped picture: %s", kind_error
                    )
            logger.warning(
                "Failed to extract image %d from slide %d: %s",
                shape_index + 1,
                slide_num,
                e,
            )
            continue

    return images


def count_images_in_slide(slide) -> tuple[bool, int]:
    """
    Fast check for embedded image presence without extraction.

    Args:
        slide: A ``pptx.slide.Slide`` object.

    Returns:
        ``(has_images, count)`` tuple.
    """
    count = 0
    for shape in _iter_shapes(slide.shapes):
        if hasattr(shape, "image"):
            count += 1
    return (count > 0, count)


def extract_text_from_slide(slide, slide_num: int) -> str:
    """
    Extract all native text from a PPTX slide.

    Handles text frames, tables (formatted as markdown), and group shapes
    (recursed up to :data:`MAX_GROUP_DEPTH` levels). Equations are written on
    one line (``(a+b)/c``, ``x^2``).

    Args:
        slide: A ``pptx.slide.Slide`` object.
        slide_num: Slide number (1-indexed, for logging).

    Returns:
        Concatenated slide text with paragraph boundaries.
    """
    logger.debug("Extracting text from slide %d", slide_num)
    parts: list[str] = []

    _expose_equations(slide)
    for shape in _iter_shapes(slide.shapes):
        # Table shapes — format as markdown
        if shape.has_table:
            table_md = _table_to_markdown(shape.table)
            if table_md:
                parts.append(table_md)
        # Text-bearing shapes (text boxes, titles, subtitles, etc.)
        elif shape.has_text_frame:
            text = _text_frame_to_str(shape.text_frame)
            if text:
                parts.append(text)

    return "\n\n".join(parts)


def extract_notes_from_slide(slide) -> str:
    """
    Extract speaker notes from a slide.

    Args:
        slide: A ``pptx.slide.Slide`` object.

    Returns:
        Notes text, or empty string if none.
    """
    try:
        if not slide.has_notes_slide:
            return ""
        notes_slide = slide.notes_slide
        _expose_equations(notes_slide)
        if notes_slide and notes_slide.notes_text_frame:
            text = notes_slide.notes_text_frame.text
            return text.replace("\v", "\n").strip() if text else ""
    except Exception as e:
        logger.debug("Could not extract notes from slide: %s", e)
    return ""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _expose_equations(slide) -> None:
    """Rewrite the slide, or its notes, in memory so python-pptx sees its equations.

    PowerPoint wraps the whole shape that holds an equation in
    ``mc:AlternateContent``, next to a picture for older versions. python-pptx
    ignores that wrapper, so the shape's ordinary text would be lost too.
    """
    for wrapper in list(slide.element.iter(f"{_MC}AlternateContent")):
        choice = wrapper.find(f"{_MC}Choice")
        # Leave ink, 3D models and so on hidden: python-pptx can't read them.
        if choice is not None and next(choice.iter(f"{_A14}m"), None) is not None:
            for shape in list(choice):
                wrapper.addprevious(shape)
            wrapper.getparent().remove(wrapper)
    for math in list(slide.element.iter(f"{_A14}m")):
        run = math.makeelement(f"{_A}r")
        text = math.makeelement(f"{_A}t")
        text.text = "\n".join(equation_text(child) for child in math)
        run.append(text)
        math.getparent().replace(math, run)


def _iter_shapes(shapes, depth: int = 0):
    """Yield all leaf shapes, recursing into group shapes up to *MAX_GROUP_DEPTH*.

    Group shapes themselves are never yielded — only their children.  When the
    depth limit is reached the group is silently skipped (its children are not
    visited) to prevent stack overflow on pathological files.
    """
    from pptx.enum.shapes import MSO_SHAPE_TYPE  # lazy import

    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            if depth < MAX_GROUP_DEPTH:
                yield from _iter_shapes(shape.shapes, depth + 1)
            else:
                logger.warning(
                    "Group shape nesting exceeds MAX_GROUP_DEPTH (%d); skipping children",
                    MAX_GROUP_DEPTH,
                )
        else:
            yield shape


def _text_frame_to_str(text_frame) -> str:
    """Join paragraphs from a text frame, preserving line breaks."""
    # python-pptx writes a line break (Shift+Enter) as a vertical tab.
    paragraphs = (p.text.replace("\v", "\n").strip() for p in text_frame.paragraphs)
    lines = [text for text in paragraphs if text]
    return "\n".join(lines)


def _table_to_markdown(table) -> str:
    """Convert a ``pptx.table.Table`` to a markdown table string."""
    rows = []
    for row in table.rows:
        # On one line: a new line would end the row.
        cells = [" ".join(cell.text.split()).replace("|", "\\|") for cell in row.cells]
        rows.append("| " + " | ".join(cells) + " |")

    if not rows:
        return ""

    # Insert header separator after first row
    num_cols = len(table.rows[0].cells)
    separator = "| " + " | ".join(["---"] * num_cols) + " |"
    rows.insert(1, separator)

    return "\n".join(rows)


# ---------------------------------------------------------------------------
# PPTX → PDF conversion (Windows only, requires PowerPoint)
# ---------------------------------------------------------------------------

# Paths reach PowerShell through the child's environment, never as text inside
# ``-Command``: a "'" in a filename would close the string literal and the rest
# of the name would be parsed as PowerShell.  ``$env:`` reads are values, not
# code, so ``PPTX_TO_PDF_PS_SCRIPT`` stays a constant no input can alter.
PPTX_IN_ENV_VAR = "GAIA_PPTX_CONVERT_IN"
PDF_OUT_ENV_VAR = "GAIA_PPTX_CONVERT_OUT"
PID_FILE_ENV_VAR = "GAIA_PPTX_CONVERT_PIDFILE"

# PowerPoint is single-instance: when the user already has it open, COM hands
# us *their* process.  ``$owned`` records whether GAIA started it, so only a
# PowerPoint GAIA launched is quit — or, on timeout, killed by the PID the
# script writes to the PID file.
#
# MsoTriState values are raw integers to avoid needing the Office interop
# assembly: msoTrue = -1, msoFalse = 0, ppSaveAsPDF = 32.
PPTX_TO_PDF_PS_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    f"$in = $env:{PPTX_IN_ENV_VAR}; "
    f"$out = $env:{PDF_OUT_ENV_VAR}; "
    "$ppt = $null; "
    "$pres = $null; "
    "$owned = $false; "
    "try { "
    "  $owned = -not (Get-Process POWERPNT -ErrorAction SilentlyContinue); "
    "  $ppt = New-Object -ComObject PowerPoint.Application; "
    "  if ($owned) { "
    "    $p = Get-Process POWERPNT -ErrorAction SilentlyContinue | Select-Object -First 1; "
    f"    if ($p) {{ Set-Content -LiteralPath $env:{PID_FILE_ENV_VAR} -Value $p.Id }} "
    "  } "
    "  $pres = $ppt.Presentations.Open($in, "
    "    [int]-1, "  # ReadOnly = msoTrue
    "    [int]0, "  # Untitled = msoFalse
    "    [int]0"  # WithWindow = msoFalse
    "  ); "
    "  $pres.SaveAs($out, 32); "  # 32 = ppSaveAsPDF
    "} finally { "
    "  if ($pres) { try { $pres.Close() } catch { } }; "
    # The user may have opened a deck in our instance meanwhile; leave it be.
    "  if ($ppt -and $owned -and $ppt.Presentations.Count -eq 0) { $ppt.Quit() } "
    "}"
)

CONVERT_TIMEOUT_S = 120


def _kill_owned_powerpoint(pid_file: str) -> None:
    """Kill the PowerPoint this conversion started, and nothing else.

    A deck the user opened in that same instance while it converted goes with
    it: PowerPoint is single-instance, and from here the two can't be told
    apart. That window is the conversion's own, at most ``CONVERT_TIMEOUT_S``.
    """
    try:
        with open(pid_file, encoding="utf-8") as f:
            pid = f.read().strip()
    except FileNotFoundError:
        logger.warning(
            "PPTX→PDF conversion timed out before GAIA recorded a PowerPoint it "
            "started (it was already running, or its launch hung); leaving "
            "PowerPoint open. Close any stuck dialog or hidden POWERPNT.EXE manually."
        )
        return
    except OSError as e:
        logger.warning(
            "PPTX→PDF: could not read PID file %s (%s); leaving PowerPoint running.",
            pid_file,
            e,
        )
        return
    if not pid.isdigit():
        logger.warning("PPTX→PDF: PID file %s holds %r, not a PID", pid_file, pid)
        return
    try:
        # The image-name filter stops a recycled PID from killing another program.
        result = subprocess.run(
            [taskkill_exe(), "/f", "/pid", pid, "/fi", "IMAGENAME eq POWERPNT.EXE"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(
            "Could not stop the PowerPoint (PID %s) GAIA started for PPTX→PDF: %s",
            pid,
            e,
        )
        return
    if result.returncode != 0:
        logger.warning(
            "Could not stop the PowerPoint (PID %s) GAIA started for PPTX→PDF: %s",
            pid,
            (result.stderr or result.stdout or "").strip()[:200],
        )


def convert_pptx_to_pdf(pptx_path: str, output_dir: str) -> str | None:
    """Convert a PPTX file to PDF using PowerPoint COM automation.

    Only works on Windows with Microsoft PowerPoint installed.  Returns the
    path to the generated PDF on success, or ``None`` if conversion is not
    possible (wrong OS, PowerPoint not installed, timeout, etc.).

    This function never raises — the caller should fall back to python-pptx
    native extraction when ``None`` is returned.

    Args:
        pptx_path: Absolute path to the ``.pptx`` file.
        output_dir: Directory where the PDF will be written.

    Returns:
        Absolute path to the generated PDF, or ``None``.
    """
    if platform.system() != "Windows":
        logger.debug(
            "PPTX→PDF conversion requires Windows (current: %s)", platform.system()
        )
        return None

    from pathlib import Path  # already available, but keep import local for clarity

    pptx_abs = str(Path(pptx_path).resolve())
    pdf_name = Path(pptx_path).stem + ".pdf"
    pdf_abs = str(Path(output_dir).resolve() / pdf_name)

    # Created by the script only when it starts PowerPoint itself.
    pid_file = os.path.join(tempfile.gettempdir(), f"gaia-pptx-{uuid.uuid4().hex}.pid")
    ps_env = child_env(
        {
            PPTX_IN_ENV_VAR: pptx_abs,
            PDF_OUT_ENV_VAR: pdf_abs,
            PID_FILE_ENV_VAR: pid_file,
        }
    )

    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", PPTX_TO_PDF_PS_SCRIPT],
            capture_output=True,
            text=True,
            timeout=CONVERT_TIMEOUT_S,
            check=False,
            env=ps_env,
        )

        if result.returncode == 0 and os.path.exists(pdf_abs):
            logger.info("PPTX→PDF conversion succeeded: %s", pdf_abs)
            return pdf_abs

        logger.debug(
            "PPTX→PDF conversion failed (rc=%d): %s",
            result.returncode,
            result.stderr.strip()[:200] if result.stderr else "(no stderr)",
        )
        return None

    except subprocess.TimeoutExpired:
        logger.warning("PPTX→PDF conversion timed out after %ds", CONVERT_TIMEOUT_S)
        _kill_owned_powerpoint(pid_file)
        return None
    except FileNotFoundError:
        logger.debug("PowerShell not found on PATH")
        return None
    except Exception as e:
        logger.debug("PPTX→PDF conversion failed: %s", e)
        return None
    finally:
        try:
            os.unlink(pid_file)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning("PPTX→PDF: could not remove PID file %s: %s", pid_file, e)
