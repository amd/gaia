# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tools provided by the ``report-from-sources`` starter skill.

Three calls a small model gets wrong when it improvises them in ``run_python``:

- ``inventory_data_files``: what each data file in a folder covers, through
  which period, and which file is the newest copy of each dataset;
- ``series_from_workbook``: named series for chosen periods, matched by label
  (ambiguity reported, never guessed), values exactly as stored, every value
  cited to its cell;
- ``chart_into_workbook``: the same series written into an .xlsx as a table
  plus a native Excel chart, reread and compared before it reports success.

The logic lives in ``report_from_sources_lib`` beside this file and is
unit-tested there. Inputs are only read. ``chart_into_workbook`` writes the one
file it is given and refuses to write over a source.

Path scope: every path goes through the agent's allowed-folders check
(``gaia.skills.context``), the one ``read_file`` and ``write_file`` use, so a
folder the user approved this session works and secret files are refused.
``folder``, ``file_path`` and ``output_path`` are read-checked before a tool
runs; ``chart_into_workbook`` write-checks its output when it saves, after the
series lookup, so the user is never asked to replace a file for a call that
then fails.

The tools read time series only: a table needs period labels. A table by
category or row-level records gets an error pointing at ``run_python``.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from report_from_sources_lib.periods import PeriodSpecError
from report_from_sources_lib.series import (
    SeriesLookupError,
    chart_names,
    extract_series,
    inventory_folder,
)
from report_from_sources_lib.tables import DataFileError
from report_from_sources_lib.xlsx_chart import ChartWriteError, write_workbook_chart

from gaia.agents.base.tools import tool
from gaia.logger import get_logger
from gaia.skills import context as skill_context
from gaia.skills.errors import SkillPermissionError
from gaia.skills.saves import SavesFiles

log = get_logger(__name__)


class _PathRefused(ValueError):
    pass


def _guard(text: str) -> Path:
    """The resolved path, or :class:`_PathRefused` saying why it may not be read."""
    if not text or not str(text).strip():
        raise _PathRefused("No path given.")
    raw = os.path.expanduser(str(text).strip().strip('"'))
    if not os.path.isabs(raw):
        raise _PathRefused(
            f"{text!r} is not an absolute path. Pass the full path, e.g. C:\\Users\\me\\Documents\\data.xlsx."
        )
    try:
        return skill_context.check_read(raw)
    except SkillPermissionError as e:
        raise _PathRefused(str(e)) from e


def _may_read(path: Path) -> bool:
    """Whether a file met in the inventoried folder may be read (never asks)."""
    from gaia.agents.tools.path_access import readable_entry

    return readable_entry(skill_context.current().agent, path)


def _error(message: str, **extra: Any) -> Dict[str, Any]:
    return {"status": "error", "error": message, **extra}


def _labels(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [p.strip() for p in value.replace("\n", ";").split(";") if p.strip()]
    return [str(v).strip() for v in value if str(v).strip()]


@tool(timeout=600, display_label="Inventorying data files")
def inventory_data_files(folder: str, recursive: bool = False) -> dict:
    """List a folder's time-series data files and name the newest copy of each dataset. Call this first.

    Read summary and datasets: datasets[].newest is the file to use. Per
    spreadsheet, CSV and JSON file: sheets, units, periods covered and series
    names. Documents come back as narrative_sources to read with read_file. A
    large result is cut to fit; truncated says what was cut.

    Args:
        folder: Absolute path of the folder, or of one data file for its full detail.
        recursive: Also look in subfolders.
    """
    try:
        path = _guard(folder)
        if path.is_file():
            return inventory_folder(path.parent, may_read=_may_read, only=[path])
        if not path.is_dir():
            return _error(
                f"{path} is not a folder. Pass the folder that holds the files."
            )
        return inventory_folder(path, recursive=bool(recursive), may_read=_may_read)
    except (_PathRefused, SkillPermissionError) as e:
        return _error(str(e))
    except (DataFileError, OSError) as e:
        return _error(str(e))


@tool(timeout=600, display_label="Reading series")
def series_from_workbook(
    file_path: str,
    labels: List[str],
    sheet: str = "",
    periods: str = "last 12",
    orientation: str = "auto",
    filters: str = "",
) -> dict:
    """Read named time series from a spreadsheet, CSV or JSON file for chosen periods, cited to their cells.

    Time series only: the table needs period labels (years, quarters, months,
    dates). Echoes matched_label; an ambiguous label lists candidates, a
    missing one the nearest. Values come back as stored with cells, units and
    a provenance line; periods_available counts every period with data.
    A list like "2025Q1, 2025" reads both the quarter and the annual total.
    Mixed frequencies return chart_error and need separate charts.

    Args:
        file_path: Absolute path of the .xlsx/.xlsm/.csv/.tsv/.json file.
        labels: Series names, e.g. ["Net revenue", "Operating costs"]. Use
            "Section > Label" when the same label sits under two sections.
        sheet: Sheet name; empty searches every sheet.
        periods: Default "last 12"; also "all", "2024Q1:2026Q2", "2023..2025" or "2025Q4, 2026Q1".
        orientation: "auto", "periods_in_columns" or "periods_in_rows".
        filters: "region=East" for a long table split by other columns; "header=Budget"
            when one period has several columns.
    """
    try:
        path = _guard(file_path)
        if not path.is_file():
            return _error(
                f"{path} does not exist. Run inventory_data_files on its folder to see what is there."
            )
        return extract_series(
            path,
            _labels(labels),
            sheet=sheet or None,
            periods=periods,
            orientation=orientation,
            filters=filters or None,
        )
    except (_PathRefused, SkillPermissionError) as e:
        return _error(str(e))
    except SeriesLookupError as e:
        return _error(str(e), **e.payload)
    except (DataFileError, PeriodSpecError, OSError) as e:
        return _error(str(e))


def _workbook_to_save(args: Dict[str, Any]) -> List[Path]:
    return [Path(os.path.expanduser(str(args["output_path"]).strip().strip('"')))]


@tool(
    timeout=600,
    display_label="Charting into workbook",
    preflight=SavesFiles("chart_into_workbook", _workbook_to_save),
)
def chart_into_workbook(
    output_path: str,
    file_path: str,
    labels: List[str],
    sheet: str = "",
    periods: str = "last 12",
    chart_type: str = "line",
    title: str = "",
    y_axis_title: str = "",
    number_format: str = "",
    secondary_labels: Optional[List[str]] = None,
    source_note: str = "",
    filters: str = "",
    orientation: str = "auto",
) -> dict:
    """Chart named time series from a source file into an .xlsx as a native Excel chart, checked on reopen.

    Time series only. Reads the series as series_from_workbook does, writes a
    table and chart with a source and period footnote to a new sheet, then
    reopens the file and confirms the chart's values equal the source.

    Args:
        output_path: Absolute path of the .xlsx to create, or one to add a sheet to.
        file_path: Absolute path of the source data file.
        labels: Series names to chart, as for series_from_workbook.
        sheet: Source sheet; empty searches every sheet.
        periods: As for series_from_workbook; default "last 12".
        chart_type: line, column, bar, stacked_column, stacked_bar, area or combo.
        title: Chart and sheet title.
        y_axis_title: Value axis title, e.g. "$ millions".
        number_format: Excel number format, e.g. "#,##0.0"; empty picks one from the data.
        secondary_labels: For combo: the series drawn as lines on the right axis.
        source_note: Extra text for the footnote; the source file, sheet and period are always added.
        filters: As for series_from_workbook.
        orientation: As for series_from_workbook.
    """
    try:
        src = _guard(file_path)
        out = _guard(output_path)
        if not src.is_file():
            return _error(f"{src} does not exist.")
        if out == src:
            return _error(
                "output_path is the source file; sources are never written. Choose a new file name."
            )
        if out.suffix.lower() != ".xlsx":
            return _error(f"{out.name}: write the chart to an .xlsx file.")
        if not out.parent.is_dir():
            return _error(f"The folder {out.parent} does not exist.")
        # Read first: the save asks before replacing a workbook, and a call
        # whose lookup fails must not get that far.
        result = extract_series(
            src,
            _labels(labels),
            sheet=sheet or None,
            periods=periods,
            orientation=orientation,
            filters=filters or None,
        )
        if result.get("chart_error"):
            return _error(result["chart_error"], notes=result["notes"])
        for entry in result["series"]:
            if not any(v is not None for v in entry["values"]) and result.get("notes"):
                return _error(
                    f"Series {entry['matched_label']!r} has no values to chart. "
                    + " ".join(result["notes"]),
                    notes=result["notes"],
                )
        names = chart_names(result["series"])
        series = dict(zip(names, (e["values"] for e in result["series"])))
        wanted_secondary = _labels(secondary_labels)
        secondary = []
        for label in wanted_secondary:
            hit = [
                n
                for n, e in zip(names, result["series"])
                if label in (e["query"], e["matched_label"], n)
            ]
            if not hit:
                return _error(
                    f"secondary_labels {label!r} is not one of the charted series: {names}."
                )
            secondary.extend(hit)
        note = result["provenance"] + (
            f". {source_note.strip()}" if source_note and source_note.strip() else ""
        )
        from gaia.agents.base.file_snapshots import before_change

        written = write_workbook_chart(
            out,
            result["periods"],
            series,
            chart_type=chart_type,
            title=title,
            y_axis_title=y_axis_title or (result["series"][0].get("units") or ""),
            number_format=number_format,
            source_note=note,
            secondary=secondary,
            before_save=lambda path: before_change(path, "chart_into_workbook"),
        )
        written["source"] = {
            "provenance": result["provenance"],
            "series": [
                {
                    "query": e["query"],
                    "matched_label": e["matched_label"],
                    "cell_range": e.get("cell_range"),
                    "sheet": e["sheet"],
                }
                for e in result["series"]
            ],
        }
        if result.get("notes"):
            written["notes"] = result["notes"]
        return written
    except (_PathRefused, SkillPermissionError) as e:
        return _error(str(e))
    except SeriesLookupError as e:
        return _error(str(e), **e.payload)
    except (
        DataFileError,
        PeriodSpecError,
        ChartWriteError,
        OSError,
        zipfile.BadZipFile,
    ) as e:
        return _error(str(e))
