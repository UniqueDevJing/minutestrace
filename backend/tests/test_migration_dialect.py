"""The migration must speak the SQL of the database it runs on.

Production runs MySQL 8; the development machine and the test suite run
SQLite.  A statement that is valid on one of them is not necessarily
valid on the other, and the difference only shows up on the server --
where a failed migration stops the service from booting.

The index cleanup is the sharpest example: SQLite spells it
``DROP INDEX name`` while MySQL requires ``DROP INDEX name ON table``.
Sending the SQLite spelling to MySQL aborts the boot with a syntax
error, and the exception it raises is not even one of the ones the
migration catches, so the service dies on every restart.
"""

from __future__ import annotations

from sqlalchemy.exc import ProgrammingError

from app.database import _drop_index_statement


def test_mysql_names_the_table_it_drops_the_index_from():
    """MySQL needs the table: "DROP INDEX i ON t"."""
    statement = _drop_index_statement("mysql", "ix_mt_search_posting_term", "mt_search_posting")
    assert statement == "DROP INDEX ix_mt_search_posting_term ON mt_search_posting"
    assert " ON " in statement


def test_sqlite_drops_the_index_without_the_table():
    """SQLite rejects the "ON" clause, so it must not be sent there."""
    statement = _drop_index_statement("sqlite", "ix_mt_search_posting_term", "mt_search_posting")
    assert statement == "DROP INDEX ix_mt_search_posting_term"
    assert " ON " not in statement


def test_every_dialect_the_product_supports_gets_a_statement():
    """The two databases the product runs on are the only two that matter."""
    for dialect in ("mysql", "sqlite"):
        statement = _drop_index_statement(dialect, "ix_x", "mt_x")
        assert statement.startswith("DROP INDEX ix_x")


def test_the_migration_catches_a_programming_error():
    """ProgrammingError is not an OperationalError -- it needs its own name.

    A dialect that rejects the statement raises ProgrammingError, and
    dropping an index is an optimisation rather than a correctness
    requirement: it must never abort the boot.
    """
    import inspect

    from sqlalchemy.exc import OperationalError

    assert not issubclass(ProgrammingError, OperationalError), (
        "如果 ProgrammingError 已经是 OperationalError 的子类，"
        "迁移就不必单独捕获它 -- 断言失败说明该改了"
    )

    from app import database as database_module

    source = inspect.getsource(database_module.apply_migrations)
    assert "ProgrammingError" in source, (
        "迁移没有捕获 ProgrammingError，索引清理失败会中断启动"
    )
