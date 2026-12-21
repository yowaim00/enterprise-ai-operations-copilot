import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError


ALLOWED_SCHEMA = {
    "employees": {
        "id": "integer",
        "name": "text",
        "department": "text"
    }
}

FORBIDDEN_NODES = (
    exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Alter,
    exp.Create, exp.TruncateTable, exp.Command, exp.Into,
    exp.Merge, exp.Grant, exp.Copy, exp.Set, exp.Transaction,
    exp.Commit, exp.Rollback, exp.Lock, exp.Dot,
)

ALLOWED_FUNCTIONS = {
    "COUNT", "SUM", "AVG", "MIN", "MAX", "ROUND",
    "ABS", "LOWER", "UPPER", "COALESCE", "CASE", "IF",
}
MAX_ROWS = 100
WRITE_INTENT = re.compile(
    r"\b(?:delete|drop|truncate|insert|update|alter|remove|erase|wipe|purge|grant|revoke)\b|"
    r"\badd\s+(?:(?:a|an|new)\s+)*(?:employees?|rows?|records?|columns?)\b|"
    r"\b(?:change|modify|set|rename|raise|increase|decrease)\b.{0,60}"
    r"\b(?:salary|salaries|department|role|name|budget|record)\b",
    re.IGNORECASE | re.DOTALL,
)


def is_write_request(question):
    return bool(WRITE_INTENT.search(question))


def schema_prompt():
    lines = []

    for table, columns in ALLOWED_SCHEMA.items():
        lines.append(f"TABLE public.{table}")

        for column, data_type in columns.items():
            lines.append(f"  {column}: {data_type}")

    return "\n".join(lines)


def parse_select(query):
    if not isinstance(query, str) or not query.strip():
        return None

    try:
        statements = sqlglot.parse(query, read="postgres")
    except SqlglotError:
        return None

    if len(statements) != 1:
        return None

    if not isinstance(statements[0], exp.Select):
        return None

    return statements[0]


def validate_schema(tree):
    tables = list(tree.find_all(exp.Table))
    if not tables:
        return False

    allowed_columns = set()
    for table in tables:
        name = table.name.lower()
        if table.catalog or table.db.lower() not in ("", "public"):
            return False
        if name not in ALLOWED_SCHEMA:
            return False
        allowed_columns.update(ALLOWED_SCHEMA[name])

    aliases = {alias.alias.lower() for alias in tree.find_all(exp.Alias)}
    for column in tree.find_all(exp.Column):
        name = column.name.lower()
        if name in allowed_columns or name == "*":
            continue
        if not column.table and name in aliases and column.find_ancestor(exp.Order, exp.Group):
            continue
        return False

    return True


def validate_operations(tree):
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            return False

        if isinstance(node, exp.Func) and not isinstance(node, (exp.And, exp.Or)):
            name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            if name.upper() not in ALLOWED_FUNCTIONS:
                return False

    return True


def validate_sql(query):
    tree = parse_select(query)
    if tree is None:
        return None
    if not validate_operations(tree) or not validate_schema(tree):
        return None

    for table in tree.find_all(exp.Table):
        if not table.db:
            table.set("db", exp.to_identifier("public"))

    limit = tree.args.get("limit")
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if not isinstance(value, exp.Literal) or not value.is_int or not 0 <= int(value.this) <= MAX_ROWS:
        tree.limit(MAX_ROWS, copy=False)

    return tree.sql(dialect="postgres", comments=False)


if __name__ == "__main__":
    print(schema_prompt())
