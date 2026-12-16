# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for ScratchpadService."""

from unittest.mock import patch

import pytest

from gaia.scratchpad.service import ScratchpadService

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def scratchpad(tmp_path):
    """Create a ScratchpadService backed by a temp database."""
    db_path = str(tmp_path / "test_scratchpad.db")
    service = ScratchpadService(db_path=db_path)
    yield service
    service.close_db()


# ---------------------------------------------------------------------------
# Table creation tests
# ---------------------------------------------------------------------------


class TestCreateTable:
    """Tests for scratchpad table creation."""

    def test_create_table(self, scratchpad):
        """Create a table and verify it exists."""
        scratchpad.create_table("expenses", "date TEXT, amount REAL, note TEXT")

        tables = scratchpad.list_tables()
        assert len(tables) == 1
        assert tables[0]["name"] == "expenses"

    def test_create_table_returns_confirmation(self, scratchpad):
        """Check return message contains table name and columns."""
        result = scratchpad.create_table("sales", "product TEXT, quantity INTEGER")

        assert isinstance(result, str)
        assert "sales" in result
        assert "product TEXT, quantity INTEGER" in result

    @pytest.mark.parametrize(
        "constraint", ["CHECK(amount > 0)", "UNIQUE(product,amount)", "check (1)"]
    )
    def test_table_constraint_without_a_space_is_accepted(self, scratchpad, constraint):
        scratchpad.create_table("sales", f"product TEXT, amount REAL, {constraint}")

        assert scratchpad.list_tables()[0]["name"] == "sales"

    def test_create_table_rejects_invalid_name(self, scratchpad):
        """A name with punctuation is refused, not rewritten, and nothing is created."""
        with pytest.raises(ValueError, match=r"\[A-Za-z_\]\[A-Za-z0-9_\]\*"):
            scratchpad.create_table("my-data!@#table", "value TEXT")

        assert scratchpad.list_tables() == []

    def test_names_differing_only_by_punctuation_do_not_collide(self, scratchpad):
        """sales_2025 is created; sales-2025 is rejected instead of merging into it."""
        scratchpad.create_table("sales_2025", "amount REAL")
        scratchpad.insert_rows("sales_2025", [{"amount": 1.0}])

        with pytest.raises(ValueError, match="Invalid table name 'sales-2025'"):
            scratchpad.create_table("sales-2025", "amount REAL")
        with pytest.raises(ValueError, match="Invalid table name 'sales-2025'"):
            scratchpad.insert_rows("sales-2025", [{"amount": 2.0}])

        tables = scratchpad.list_tables()
        assert [(t["name"], t["rows"]) for t in tables] == [("sales_2025", 1)]

    def test_create_table_rejects_empty_columns(self, scratchpad):
        """Raises ValueError when columns string is empty."""
        with pytest.raises(ValueError, match="empty"):
            scratchpad.create_table("bad_table", "")

        with pytest.raises(ValueError, match="empty"):
            scratchpad.create_table("bad_table", "   ")

    def test_create_table_limit(self, scratchpad):
        """Creating more than MAX_TABLES raises ValueError."""
        # Temporarily set MAX_TABLES to 3 for speed
        with patch.object(ScratchpadService, "MAX_TABLES", 3):
            scratchpad.create_table("t1", "id INTEGER")
            scratchpad.create_table("t2", "id INTEGER")
            scratchpad.create_table("t3", "id INTEGER")

            with pytest.raises(ValueError, match="Table limit reached"):
                scratchpad.create_table("t4", "id INTEGER")

    def test_create_table_rejects_empty_name(self, scratchpad):
        """Raises ValueError when table name is empty or None."""
        with pytest.raises(ValueError, match="empty"):
            scratchpad.create_table("", "id INTEGER")

    def test_create_table_idempotent(self, scratchpad):
        """Creating the same table twice does not raise (CREATE IF NOT EXISTS)."""
        scratchpad.create_table("dup", "id INTEGER")
        result = scratchpad.create_table("dup", "id INTEGER")

        assert isinstance(result, str)
        tables = scratchpad.list_tables()
        assert len(tables) == 1

    def test_create_table_same_columns_says_already_exists(self, scratchpad):
        """Re-creating with the same columns is a no-op and says so."""
        first = scratchpad.create_table("dup", "id INTEGER, name TEXT")
        scratchpad.insert_rows("dup", [{"id": 1, "name": "a"}])
        second = scratchpad.create_table("dup", "id INTEGER, name TEXT")

        assert "created" in first
        assert "already exists" in second
        assert "created" not in second
        assert scratchpad.query_data("SELECT id FROM scratch_dup") == [{"id": 1}]

    def test_create_table_type_case_and_spacing_ignored(self, scratchpad):
        """The same types written in another case or spacing are not a conflict."""
        scratchpad.create_table("dup", "id INTEGER, code VARCHAR(10)")
        second = scratchpad.create_table("dup", "id integer, code varchar (10)")

        assert "already exists" in second

    def test_create_table_different_columns_refused(self, scratchpad):
        """Re-creating with other columns raises and leaves the table alone."""
        scratchpad.create_table("dup", "id INTEGER, name TEXT")

        with pytest.raises(ValueError, match="already exists with different columns"):
            scratchpad.create_table("dup", "id INTEGER, amount REAL")

        columns = [
            r["name"] for r in scratchpad.query("PRAGMA table_info(scratch_dup)")
        ]
        assert columns == ["id", "name"]


# ---------------------------------------------------------------------------
# Row insertion tests
# ---------------------------------------------------------------------------


class TestColumns:
    """Column order is the contract array rows map onto."""

    def test_columns_in_declared_order(self, scratchpad):
        """An INTEGER PRIMARY KEY keeps its declared position."""
        scratchpad.create_table(
            "orders", "id INTEGER PRIMARY KEY, date TEXT, amount REAL"
        )
        assert scratchpad.columns("orders") == ["id", "date", "amount"]

    def test_columns_missing_table(self, scratchpad):
        """A missing table names itself instead of returning no columns."""
        with pytest.raises(ValueError, match="does not exist"):
            scratchpad.columns("missing")


class TestInsertRows:
    """Tests for row insertion."""

    def test_insert_rows(self, scratchpad):
        """Create table, insert rows, verify count."""
        scratchpad.create_table("items", "name TEXT, price REAL")

        data = [
            {"name": "Apple", "price": 1.50},
            {"name": "Banana", "price": 0.75},
            {"name": "Cherry", "price": 3.00},
        ]
        count = scratchpad.insert_rows("items", data)

        assert count == 3

        tables = scratchpad.list_tables()
        assert tables[0]["rows"] == 3

    def test_insert_rows_nonexistent_table(self, scratchpad):
        """Raises ValueError for nonexistent table."""
        with pytest.raises(ValueError, match="does not exist"):
            scratchpad.insert_rows("ghost_table", [{"val": 1}])

    def test_insert_rows_empty_list(self, scratchpad):
        """Inserting empty list returns 0."""
        scratchpad.create_table("empty_test", "val INTEGER")

        count = scratchpad.insert_rows("empty_test", [])
        assert count == 0

    def test_insert_rows_large_batch(self, scratchpad):
        """Insert a larger batch of rows successfully."""
        scratchpad.create_table("batch", "idx INTEGER, label TEXT")

        data = [{"idx": i, "label": f"row_{i}"} for i in range(100)]
        count = scratchpad.insert_rows("batch", data)

        assert count == 100

        tables = scratchpad.list_tables()
        assert tables[0]["rows"] == 100


# ---------------------------------------------------------------------------
# Query tests
# ---------------------------------------------------------------------------


class TestQueryData:
    """Tests for query_data with SELECT and security restrictions."""

    def test_query_data_select(self, scratchpad):
        """Create table, insert data, query with SELECT."""
        scratchpad.create_table("orders", "product TEXT, qty INTEGER, price REAL")
        scratchpad.insert_rows(
            "orders",
            [
                {"product": "Widget", "qty": 10, "price": 5.0},
                {"product": "Gadget", "qty": 3, "price": 15.0},
                {"product": "Widget", "qty": 7, "price": 5.0},
            ],
        )

        results = scratchpad.query_data(
            "SELECT * FROM scratch_orders WHERE product = 'Widget'"
        )
        assert len(results) == 2
        assert all(r["product"] == "Widget" for r in results)

    def test_query_data_aggregation(self, scratchpad):
        """Test SUM, COUNT, GROUP BY queries."""
        scratchpad.create_table("sales", "region TEXT, amount REAL")
        scratchpad.insert_rows(
            "sales",
            [
                {"region": "North", "amount": 100.0},
                {"region": "North", "amount": 200.0},
                {"region": "South", "amount": 150.0},
            ],
        )

        # COUNT
        results = scratchpad.query_data("SELECT COUNT(*) AS cnt FROM scratch_sales")
        assert results[0]["cnt"] == 3

        # SUM + GROUP BY
        results = scratchpad.query_data(
            "SELECT region, SUM(amount) AS total "
            "FROM scratch_sales GROUP BY region ORDER BY region"
        )
        assert len(results) == 2
        assert results[0]["region"] == "North"
        assert results[0]["total"] == 300.0
        assert results[1]["region"] == "South"
        assert results[1]["total"] == 150.0

    def test_query_data_rejects_insert(self, scratchpad):
        """INSERT statement raises ValueError."""
        scratchpad.create_table("safe", "val TEXT")

        with pytest.raises(ValueError, match="Only SELECT"):
            scratchpad.query_data("INSERT INTO scratch_safe VALUES ('hack')")

    def test_query_data_rejects_drop(self, scratchpad):
        """DROP statement raises ValueError."""
        scratchpad.create_table("safe", "val TEXT")

        with pytest.raises(ValueError, match="Only SELECT"):
            scratchpad.query_data("DROP TABLE scratch_safe")

    def test_query_data_rejects_delete(self, scratchpad):
        """DELETE statement raises ValueError."""
        scratchpad.create_table("safe", "val TEXT")

        with pytest.raises(ValueError, match="Only SELECT"):
            scratchpad.query_data("DELETE FROM scratch_safe WHERE 1=1")

    def test_query_data_rejects_update(self, scratchpad):
        """UPDATE statement raises ValueError."""
        scratchpad.create_table("safe", "val TEXT")

        with pytest.raises(ValueError, match="Only SELECT"):
            scratchpad.query_data("UPDATE scratch_safe SET val='hacked'")

    def test_query_data_rejects_dangerous_in_subquery(self, scratchpad):
        """Dangerous keywords embedded in SELECT are blocked."""
        scratchpad.create_table("safe", "val TEXT")

        with pytest.raises(ValueError, match="disallowed keyword"):
            scratchpad.query_data("SELECT * FROM scratch_safe; DROP TABLE scratch_safe")

    def test_query_data_rejects_alter(self, scratchpad):
        """ALTER statement raises ValueError."""
        with pytest.raises(ValueError, match="Only SELECT"):
            scratchpad.query_data("ALTER TABLE scratch_safe ADD COLUMN hack TEXT")


# ---------------------------------------------------------------------------
# Table listing tests
# ---------------------------------------------------------------------------


class TestListTables:
    """Tests for list_tables."""

    def test_list_tables(self, scratchpad):
        """Create multiple tables, verify list."""
        scratchpad.create_table("alpha", "val TEXT")
        scratchpad.create_table("beta", "val INTEGER")
        scratchpad.create_table("gamma", "val REAL")

        tables = scratchpad.list_tables()
        assert len(tables) == 3

        table_names = {t["name"] for t in tables}
        assert table_names == {"alpha", "beta", "gamma"}

    def test_list_tables_empty(self, scratchpad):
        """Empty scratchpad returns empty list."""
        tables = scratchpad.list_tables()
        assert tables == []

    def test_list_tables_includes_schema(self, scratchpad):
        """list_tables returns column schema information."""
        scratchpad.create_table("typed", "name TEXT, age INTEGER, score REAL")

        tables = scratchpad.list_tables()
        assert len(tables) == 1

        columns = tables[0]["columns"]
        col_names = [c["name"] for c in columns]
        assert "name" in col_names
        assert "age" in col_names
        assert "score" in col_names

    def test_list_tables_includes_row_count(self, scratchpad):
        """list_tables returns correct row count."""
        scratchpad.create_table("counted", "val INTEGER")
        scratchpad.insert_rows("counted", [{"val": i} for i in range(5)])

        tables = scratchpad.list_tables()
        assert tables[0]["rows"] == 5


# ---------------------------------------------------------------------------
# Table dropping tests
# ---------------------------------------------------------------------------


class TestDropTable:
    """Tests for drop_table and clear_all."""

    def test_drop_table(self, scratchpad):
        """Create then drop, verify gone."""
        scratchpad.create_table("temp", "val TEXT")
        assert len(scratchpad.list_tables()) == 1

        result = scratchpad.drop_table("temp")
        assert "dropped" in result.lower()
        assert len(scratchpad.list_tables()) == 0

    def test_drop_nonexistent_table(self, scratchpad):
        """Returns message, no error."""
        result = scratchpad.drop_table("nonexistent")
        assert isinstance(result, str)
        assert "does not exist" in result.lower()

    def test_clear_all(self, scratchpad):
        """Create multiple tables, clear_all, verify empty."""
        scratchpad.create_table("t1", "val TEXT")
        scratchpad.create_table("t2", "val TEXT")
        scratchpad.create_table("t3", "val TEXT")

        assert len(scratchpad.list_tables()) == 3

        result = scratchpad.clear_all()
        assert "3" in result
        assert len(scratchpad.list_tables()) == 0

    def test_clear_all_empty(self, scratchpad):
        """clear_all on empty scratchpad returns zero count."""
        result = scratchpad.clear_all()
        assert "0" in result


# ---------------------------------------------------------------------------
# Name sanitization tests
# ---------------------------------------------------------------------------


class TestValidateName:
    """Tests for _validate_name."""

    @pytest.mark.parametrize(
        "name, suggestion",
        [
            ("hello-world", "hello_world"),
            ("my table!", "my_table_"),
            ("test@#$%", "test____"),
            ("123abc", "t_123abc"),
            ("1-2-3", "t_1_2_3"),
            ("!", "_"),
        ],
    )
    def test_invalid_names_rejected_with_rule_and_example(
        self, scratchpad, name, suggestion
    ):
        """The error names the allowed characters, the pattern and a valid example."""
        with pytest.raises(ValueError) as exc:
            scratchpad._validate_name(name)
        message = str(exc.value)
        assert f"Invalid table name {name!r}" in message
        assert "letters, digits and underscores" in message
        assert "[A-Za-z_][A-Za-z0-9_]*" in message
        assert f"For example: '{suggestion}'" in message
        assert "db_tables" not in message

    def test_valid_names_unchanged(self, scratchpad):
        """Valid identifiers pass through exactly as given."""
        for name in ("my_table", "TestData", "a1b2c3", "_private", "t_123abc"):
            assert scratchpad._validate_name(name) == name

    def test_empty_raises(self, scratchpad):
        """Empty or None name raises ValueError."""
        with pytest.raises(ValueError, match="empty"):
            scratchpad._validate_name("")

        with pytest.raises(ValueError, match="empty"):
            scratchpad._validate_name(None)

    def test_long_names_rejected_not_truncated(self, scratchpad):
        """Truncation would also merge distinct names, so long names are refused."""
        assert scratchpad._validate_name("a" * 64) == "a" * 64
        with pytest.raises(ValueError, match="limit is 64"):
            scratchpad._validate_name("a" * 65)

    def test_table_created_by_old_rewrite_still_reachable(self, scratchpad):
        """Stored names from the old rewrite (e.g. t_2025) are valid identifiers."""
        scratchpad.execute("CREATE TABLE scratch_t_2025 (amount REAL)")
        assert scratchpad.insert_rows("t_2025", [{"amount": 3.0}]) == 1
        assert scratchpad.drop_table("t_2025") == "Table 't_2025' dropped."


# ---------------------------------------------------------------------------
# Table prefix isolation tests
# ---------------------------------------------------------------------------


class TestTablePrefixIsolation:
    """Tests verifying that scratchpad tables use scratch_ prefix in actual DB."""

    def test_table_prefix_isolation(self, scratchpad):
        """Verify tables use scratch_ prefix in actual DB."""
        scratchpad.create_table("mydata", "val TEXT")

        # The actual SQLite table should be named 'scratch_mydata'
        assert scratchpad.table_exists("scratch_mydata")

        # But list_tables should show the user-facing name without prefix
        tables = scratchpad.list_tables()
        assert len(tables) == 1
        assert tables[0]["name"] == "mydata"

    def test_prefix_does_not_collide_with_other_tables(self, scratchpad):
        """Non-scratch_ tables in the same DB are not listed."""
        # Create a non-scratch table directly
        scratchpad.execute("CREATE TABLE IF NOT EXISTS other_data (id INTEGER)")

        # list_tables should not include it
        tables = scratchpad.list_tables()
        assert len(tables) == 0

        # Create a scratch table and verify only it shows
        scratchpad.create_table("real", "val TEXT")
        tables = scratchpad.list_tables()
        assert len(tables) == 1
        assert tables[0]["name"] == "real"


# ---------------------------------------------------------------------------
# Size estimation tests
# ---------------------------------------------------------------------------


class TestGetSizeBytes:
    """Tests for get_size_bytes estimation."""

    def test_get_size_bytes_empty(self, scratchpad):
        """A fresh scratchpad is a few pages, not zero and not a row estimate."""
        size = scratchpad.get_size_bytes()
        assert 0 <= size < 64 * 1024

    def test_get_size_bytes_with_data(self, scratchpad):
        """Size is the real database size and grows with the stored data."""
        scratchpad.create_table("sized", "val TEXT")
        baseline = scratchpad.get_size_bytes()
        scratchpad.insert_rows("sized", [{"val": "x" * 1000} for _ in range(100)])

        # 100 KB of text cannot fit in less than 100 KB of pages.
        assert scratchpad.get_size_bytes() - baseline >= 100 * 1000

    def test_get_size_bytes_excludes_freed_pages(self, scratchpad):
        """Dropping a table stops its pages counting before any VACUUM."""
        scratchpad.create_table("sized", "val TEXT")
        baseline = scratchpad.get_size_bytes()
        scratchpad.insert_rows("sized", [{"val": "x" * 1000} for _ in range(100)])
        scratchpad.drop_table("sized")

        assert scratchpad.get_size_bytes() < baseline + 8 * 1024


# ---------------------------------------------------------------------------
# Insert-row key validation (defense-in-depth, #495 bulletproofing)
# ---------------------------------------------------------------------------


class TestInsertRowsKeyValidation:
    """insert_rows must reject dict keys that aren't safe SQL identifiers."""

    def test_insert_rejects_injection_in_key(self, scratchpad):
        """A dict key containing SQL punctuation is rejected up-front."""
        scratchpad.create_table("txn", "id INTEGER, amount REAL")
        with pytest.raises(ValueError, match="invalid column name"):
            scratchpad.insert_rows(
                "txn", [{"id); DROP TABLE scratch_txn; --": 1, "amount": 0.5}]
            )
        # Table survives — injection blocked at validation, not at SQL layer.
        names = [t["name"] for t in scratchpad.list_tables()]
        assert "txn" in names

    def test_insert_rejects_non_string_key(self, scratchpad):
        """Non-string dict keys (e.g. int) are rejected."""
        scratchpad.create_table("t", "id INTEGER")
        with pytest.raises(ValueError, match="invalid column name"):
            scratchpad.insert_rows("t", [{1: 42}])  # int key

    def test_insert_rejects_non_dict_row(self, scratchpad):
        """A row that is not a dict is rejected with a clear message."""
        scratchpad.create_table("t", "id INTEGER")
        with pytest.raises(ValueError, match="not a dict"):
            scratchpad.insert_rows("t", [[1, 2]])  # list, not dict

    def test_insert_accepts_normal_keys(self, scratchpad):
        """Snake_case identifiers are accepted as before."""
        scratchpad.create_table("t", "id INTEGER, name TEXT")
        count = scratchpad.insert_rows("t", [{"id": 1, "name": "alice"}])
        assert count == 1


class TestTotalSizeLimit:
    """#495 bulletproofing: MAX_TOTAL_SIZE_BYTES must be enforced on insert."""

    def test_insert_refused_when_total_size_exceeded(self, scratchpad, monkeypatch):
        """When the scratchpad exceeds MAX_TOTAL_SIZE_BYTES, inserts fail loudly.

        Previously this constant existed but was never checked — an agent
        could accumulate up to 100 tables * 1M rows (≈20 GB) while staying
        under each individual cap. Make the cap real.
        """
        # 1 MB cap; 50 rows of 100 KB is ~5 MB of real data, ~500 times the
        # old 200-bytes-per-row guess (10 KB).
        monkeypatch.setattr(scratchpad, "MAX_TOTAL_SIZE_BYTES", 1024 * 1024)
        scratchpad.create_table("big", "val TEXT")
        scratchpad.insert_rows("big", [{"val": "x" * 100_000} for _ in range(50)])

        # Next insert should be rejected.
        with pytest.raises(ValueError, match="size limit reached"):
            scratchpad.insert_rows("big", [{"val": "more"}])


class TestReadOnlyAndFailLoud:
    """query_data runs under the SQLite read-only authorizer; errors surface."""

    def test_query_data_uses_readonly_authorizer(self, scratchpad):
        scratchpad.create_table("t", "val TEXT")
        with patch.object(
            scratchpad, "query_readonly", side_effect=PermissionError("blocked")
        ) as readonly:
            with pytest.raises(ValueError, match="blocked"):
                scratchpad.query_data("SELECT * FROM scratch_t")
        readonly.assert_called_once()

    def test_query_data_still_returns_rows(self, scratchpad):
        scratchpad.create_table("t", "val TEXT")
        scratchpad.insert_rows("t", [{"val": "a"}])
        assert scratchpad.query_data("SELECT val FROM scratch_t") == [{"val": "a"}]

    def test_get_size_bytes_does_not_hide_errors(self, scratchpad):
        with patch.object(scratchpad, "query", side_effect=RuntimeError("io")):
            with pytest.raises(RuntimeError, match="io"):
                scratchpad.get_size_bytes()

    def test_insert_refused_when_size_check_fails(self, scratchpad):
        """A failing size check stops the insert instead of waving it through."""
        scratchpad.create_table("t", "val TEXT")
        with patch.object(scratchpad, "get_size_bytes", side_effect=RuntimeError("io")):
            with pytest.raises(RuntimeError, match="io"):
                scratchpad.insert_rows("t", [{"val": "a"}])
        assert scratchpad.query_data("SELECT val FROM scratch_t") == []


class TestOpenOrRebuild:
    """Only real corruption rebuilds the file; a lock or I/O error does not."""

    def test_garbage_file_is_rebuilt(self, tmp_path):
        db_path = tmp_path / "scratch.db"
        db_path.write_bytes(b"this is not a sqlite database" * 100)
        service = ScratchpadService(db_path=str(db_path))
        try:
            service.create_table("ok", "val TEXT")
            assert [t["name"] for t in service.list_tables()] == ["ok"]
        finally:
            service.close_db()

    def test_operational_error_keeps_the_file(self, tmp_path):
        import sqlite3

        db_path = tmp_path / "scratch.db"
        first = ScratchpadService(db_path=str(db_path))
        first.create_table("keep", "val TEXT")
        first.close_db()

        class _Locked:
            def execute(self, *_args, **_kwargs):
                raise sqlite3.OperationalError("database is locked")

        service = ScratchpadService.__new__(ScratchpadService)
        service._db = _Locked()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            service._open_or_rebuild(str(db_path))
        assert db_path.exists()

        reopened = ScratchpadService(db_path=str(db_path))
        try:
            assert [t["name"] for t in reopened.list_tables()] == ["keep"]
        finally:
            reopened.close_db()


class TestReusedTableSaysWhatItHolds:
    """Tables outlive a session, so a reused one may not be empty."""

    def test_a_reused_table_with_rows_says_so(self, scratchpad):
        scratchpad.create_table("sales", "product TEXT, revenue REAL")
        scratchpad.insert_rows("sales", [{"product": "Pro", "revenue": 7200.0}])
        again = scratchpad.create_table("sales", "product TEXT, revenue REAL")
        assert "already holds 1 row(s)" in again
        assert "drop_table" in again

    def test_a_reused_empty_table_adds_no_note(self, scratchpad):
        scratchpad.create_table("sales", "product TEXT, revenue REAL")
        again = scratchpad.create_table("sales", "product TEXT, revenue REAL")
        assert again == (
            "Table 'sales' already exists with columns: product TEXT, revenue REAL."
        )


def test_row_count_is_the_tables_rows_now(tmp_path):
    service = ScratchpadService(db_path=str(tmp_path / "scratch.db"))
    service.create_table("sales", "region TEXT, amount REAL")
    assert service.row_count("sales") == 0
    service.insert_rows("sales", [{"region": "east", "amount": 1.0}] * 3)
    assert service.row_count("sales") == 3
