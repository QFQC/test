import re
from pathlib import Path

from ashare.database import Base, PROJECT_ROOT


def _table_body(sql: str, table_name: str) -> str:
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS\\s+{re.escape(table_name)}\\s*\\(",
        sql,
        flags=re.IGNORECASE,
    )
    assert match is not None, f"MySQL bootstrap is missing table {table_name}"
    start = match.end()
    depth = 1
    quote = None
    index = start
    while index < len(sql) and depth:
        char = sql[index]
        if quote:
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in ("'", '"', "`"):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        index += 1
    assert depth == 0, f"Unclosed CREATE TABLE for {table_name}"
    return sql[start:index - 1]


def _top_level_definitions(body: str) -> list[str]:
    definitions = []
    start = 0
    depth = 0
    quote = None
    index = 0
    while index < len(body):
        char = body[index]
        if quote:
            if char == quote:
                if index + 1 < len(body) and body[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in ("'", '"', "`"):
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            definitions.append(body[start:index].strip())
            start = index + 1
        index += 1
    definitions.append(body[start:].strip())
    return [item for item in definitions if item]


def test_mysql_bootstrap_contains_every_orm_column():
    sql = (PROJECT_ROOT / "sql" / "v1.2.0_init_mysql.sql").read_text(encoding="utf-8")
    constraint_words = {"PRIMARY", "UNIQUE", "KEY", "INDEX", "CONSTRAINT", "FOREIGN", "CHECK"}
    missing = {}
    for table_name, table in Base.metadata.tables.items():
        body = _table_body(sql, table_name)
        actual = set()
        for definition in _top_level_definitions(body):
            first = definition.split(None, 1)[0].strip("`").upper()
            if first not in constraint_words:
                actual.add(definition.split(None, 1)[0].strip("`"))
        expected = set(table.columns.keys())
        absent = sorted(expected - actual)
        if absent:
            missing[table_name] = absent
    assert not missing, f"MySQL DDL missing ORM columns: {missing}"
