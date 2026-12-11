# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
# pylint: disable=protected-access

"""
Data Scratchpad Tools for structured data analysis.

Provides SQLite working memory tools that allow agents to accumulate,
transform, and query structured data extracted from documents. Enables
multi-document analysis workflows like financial analysis, tax preparation,
and research reviews.
"""

import json
from typing import Any, Dict, List, Optional

from gaia.logger import get_logger

logger = get_logger(__name__)

# Upper bound on the JSON string the LLM may pass to insert_data in a single
# call. The scratchpad's own MAX_ROWS_PER_TABLE caps the *row* count, but
# json.loads still parses the full string before we see it — so a 500 MB
# JSON blob OOMs before any row counting. 10 MB is ~10× larger than a
# reasonable bulk insert but small enough to parse safely.
_MAX_INSERT_JSON_BYTES = 10 * 1024 * 1024
_MAX_INSERT_ROWS_PER_CALL = 10_000


class ScratchpadToolsMixin:
    """SQLite scratchpad tools for structured data analysis.

    Gives the agent working memory to accumulate, transform, and query
    data extracted from documents. Enables multi-document analysis
    workflows like financial analysis, tax preparation, research reviews.

    Tool registration follows GAIA pattern: register_scratchpad_tools() method.

    The mixin expects self._scratchpad to be set to a ScratchpadService instance
    before tools are used. If not set, tools return helpful error messages.
    """

    _scratchpad = None  # ScratchpadService instance, set by agent init

    def register_scratchpad_tools(self) -> None:
        """Register scratchpad tools for structured data analysis."""
        from gaia.agents.base.tools import tool

        mixin = self  # Capture self for nested functions

        def _ensure_scratchpad() -> bool:
            """Check that scratchpad service is available."""
            if mixin._scratchpad is None:
                return False
            return True

        @tool(atomic=True)
        def create_table(
            table_name: str,
            columns: str,
        ) -> str:
            """Create a table in the scratchpad database for extracted data.

            Set up the table before processing documents into it, then fill it
            with insert_data.

            Args:
                table_name: Letters, digits and underscores, not starting
                    with a digit (e.g. "sales_2025"); other names are rejected
                columns: SQLite column definitions, e.g. "date TEXT,
                    description TEXT, amount REAL, source_file TEXT"
            """
            if not _ensure_scratchpad():
                return (
                    "Error: Scratchpad service not initialized. Cannot create tables."
                )

            try:
                result = mixin._scratchpad.create_table(table_name, columns)
                return result
            except ValueError as e:
                return f"Error: {e}"
            except Exception as e:
                logger.error(f"Error creating scratchpad table: {e}")
                return f"Error creating table '{table_name}': {e}"

        @tool(atomic=True)
        def insert_data(
            table_name: str,
            data: str,
        ) -> str:
            """Insert rows into a scratchpad table.

            Use after extracting structured data from a document.

            Args:
                table_name: Name of the scratchpad table to insert into
                data: JSON array of rows: objects keyed by column, or value
                    arrays in column order; one value per column, null for
                    an auto-assigned INTEGER PRIMARY KEY.
            """
            if not _ensure_scratchpad():
                return "Error: Scratchpad service not initialized."

            try:
                # Parse JSON data
                if isinstance(data, str):
                    # Guard against OOM: json.loads materializes the whole
                    # payload before we can inspect it. Refuse blobs larger
                    # than the 10 MB cap up-front with a clear message.
                    payload_size = len(data.encode("utf-8", errors="replace"))
                    if payload_size > _MAX_INSERT_JSON_BYTES:
                        return (
                            f"Error: JSON payload too large "
                            f"({payload_size / (1024 * 1024):.1f} MB). "
                            f"Max: {_MAX_INSERT_JSON_BYTES // (1024 * 1024)} MB. "
                            "Split the insert into smaller batches."
                        )
                    try:
                        parsed = json.loads(data)
                    except json.JSONDecodeError as e:
                        return f"Error: Invalid JSON data. {e}"
                else:
                    parsed = data

                if not isinstance(parsed, list):
                    return "Error: Data must be a JSON array of rows."

                if not parsed:
                    return "Error: Data array is empty."

                # Per-call row-count cap. ScratchpadService enforces a global
                # MAX_ROWS_PER_TABLE (1M), but we want to fail fast in the
                # tool layer when a single call is unreasonable (the LLM
                # should batch large inserts).
                if len(parsed) > _MAX_INSERT_ROWS_PER_CALL:
                    return (
                        f"Error: Too many rows in one insert "
                        f"({len(parsed)}). Max per call: "
                        f"{_MAX_INSERT_ROWS_PER_CALL}. Split into batches."
                    )

                # Rows arrive either as objects keyed by column name or as
                # value arrays in the table's declared column order. Read the
                # columns once, lazily, so object-only inserts keep their
                # existing path and error messages.
                column_names: Optional[List[str]] = None
                rows: List[Dict[str, Any]] = []
                for i, item in enumerate(parsed):
                    if isinstance(item, dict):
                        rows.append(item)
                        continue
                    if not isinstance(item, (list, tuple)):
                        return (
                            f"Error: Item {i} is not a JSON object (dict) or "
                            "an array of values. Each item must be a dict "
                            "keyed by column name or an array in column order."
                        )
                    if column_names is None:
                        column_names = mixin._scratchpad.columns(table_name)
                    if len(item) != len(column_names):
                        expected = ", ".join(column_names)
                        return (
                            f"Error: Item {i} has {len(item)} value(s), but "
                            f"table '{table_name}' has {len(column_names)} "
                            f"columns: {expected}. Array rows need one value "
                            "per column, in that order; pass null for an "
                            "INTEGER PRIMARY KEY that SQLite should assign."
                        )
                    rows.append(dict(zip(column_names, item)))

                count = mixin._scratchpad.insert_rows(table_name, rows)
                # The total shows rows an earlier batch or session left there.
                try:
                    held = mixin._scratchpad.row_count(table_name)
                except Exception as e:  # the rows are in; never report them lost
                    logger.error(
                        f"Inserted into '{table_name}' but could not count rows: {e}"
                    )
                    return (
                        f"Inserted {count} row(s) into '{table_name}'; "
                        f"its total row count could not be read: {e}"
                    )
                return (
                    f"Inserted {count} row(s) into '{table_name}'; "
                    f"it now holds {held} row(s)."
                )

            except ValueError as e:
                return f"Error: {e}"
            except Exception as e:
                logger.error(f"Error inserting data: {e}")
                return f"Error inserting data into '{table_name}': {e}"

        @tool(atomic=True)
        def query_data(
            sql: str,
        ) -> str:
            """Run a SQL SELECT against the scratchpad database.

            Full SQLite: aggregates, GROUP BY, JOINs, subqueries. Table names
            take a 'scratch_' prefix — a table created as 'transactions' is
            queried as 'scratch_transactions'.

            Args:
                sql: SELECT query, e.g. "SELECT category, SUM(amount) AS total
                    FROM scratch_transactions GROUP BY category"
            """
            if not _ensure_scratchpad():
                return "Error: Scratchpad service not initialized."

            try:
                results = mixin._scratchpad.query_data(sql)

                if not results:
                    return "Query returned no results."

                # Format results as a readable table
                columns = list(results[0].keys())

                # Calculate column widths
                col_widths = {col: len(col) for col in columns}
                for row in results[:100]:  # Use first 100 rows for width calc
                    for col in columns:
                        val = str(row.get(col, ""))
                        col_widths[col] = max(col_widths[col], min(len(val), 40))

                # Build table output
                lines = []

                # Header
                header = " | ".join(col.ljust(col_widths[col])[:40] for col in columns)
                lines.append(header)
                lines.append("-+-".join("-" * col_widths[col] for col in columns))

                # Rows
                for row in results:
                    row_str = " | ".join(
                        str(row.get(col, ""))[:40].ljust(col_widths[col])
                        for col in columns
                    )
                    lines.append(row_str)

                output = "\n".join(lines)

                # Add summary
                output += (
                    f"\n\n({len(results)} row"
                    f"{'s' if len(results) != 1 else ''} returned)"
                )

                return output

            except ValueError as e:
                return f"Error: {e}"
            except Exception as e:
                logger.error(f"Error querying data: {e}")
                return f"Error executing query: {e}"

        @tool(atomic=True)
        def list_tables() -> str:
            """List all tables in the scratchpad database with their schemas and row counts.

            Use this to see what data has been accumulated so far.
            Shows table names, column definitions, and row counts.
            """
            if not _ensure_scratchpad():
                return "Error: Scratchpad service not initialized."

            try:
                tables = mixin._scratchpad.list_tables()

                if not tables:
                    return (
                        "No scratchpad tables exist yet. "
                        "Use create_table() to create one."
                    )

                lines = ["Scratchpad Tables:\n"]
                for t in tables:
                    cols_str = ", ".join(
                        f"{c['name']} ({c['type']})" for c in t["columns"]
                    )
                    lines.append(f"  {t['name']} ({t['rows']} rows)")
                    lines.append(f"    Columns: {cols_str}")
                    lines.append("")

                return "\n".join(lines)

            except Exception as e:
                logger.error(f"Error listing tables: {e}")
                return f"Error listing tables: {e}"

        @tool(atomic=True)
        def drop_table(table_name: str) -> str:
            """Remove a scratchpad table when analysis is complete.

            Use this to clean up after a task is done. The data will be permanently deleted.

            Args:
                table_name: Name of the scratchpad table to drop
            """
            if not _ensure_scratchpad():
                return "Error: Scratchpad service not initialized."

            try:
                result = mixin._scratchpad.drop_table(table_name)
                return result
            except Exception as e:
                logger.error(f"Error dropping table: {e}")
                return f"Error dropping table '{table_name}': {e}"
