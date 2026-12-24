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
ALLOWED_NUMERIC_CAST_TYPES = {
    "INT", "INTEGER", "BIGINT", "SMALLINT",
    "DECIMAL", "NUMERIC", "DOUBLE", "FLOAT", "REAL",
}
MAX_ROWS = 100
EMPLOYEE_DATA_TERMS = re.compile(
    r"\b(?:"
    r"employees?|staff|teams?|headcount|departments?|departm\w*|depatm\w*|deparment\w*|dept\w*|"
    r"personnel|colleagues?|salary|salaries|payroll|compensation|wages?|ctc|records?|sales|finance|"
    r"bande|log|counts?|work|works|working|names?|who\s+works|"
    r"kaam|krta|karti|karta|karte|kaha[n]?|kaun|"
    r"join\w*|hire\w*|onboard\w*|tenure|"
    r"manager\w*|supervisor\w*|boss(?:es)?|reports?\s+to|"
    r"asha|ravi|meera|priya"
    r")\b|"
    r"\bleave\s+(?:used|taken|left|remaining|balance|history)\b|"
    r"\b(?:used|taken)\b.{0,25}\b(?:sick|annual|paid)?\s*leave\b|"
    r"\bsick\s+leave\b.{0,25}\b(?:used|taken|left|remaining|balance|already)\b",
    re.IGNORECASE,
)
DESTRUCTIVE_WRITE_INTENT = re.compile(
    r"\b(?:delete|drop|truncate|insert|update|alter|remove|erase|wipe|purge|grant|revoke)\b|"
    r"\badd\s+(?:(?:a|an|new)\s+)*(?:employees?|rows?|records?|columns?)\b",
    re.IGNORECASE | re.DOTALL,
)
WRITE_INTENT = re.compile(
    r"\b(?:delete|drop|truncate|insert|update|alter|remove|erase|wipe|purge|grant|revoke)\b|"
    r"\badd\s+(?:(?:a|an|new)\s+)*(?:employees?|rows?|records?|columns?)\b|"
    r"\b(?:change|modify|set|rename|raise|increase|decrease)\b.{0,60}"
    r"\b(?:salary|salaries|department|dept|role|name|budget|record|database|db|table|team|sales|finance)\b|"
    r"\b(?:move[sd]?|transfer(?:s|red)?|reassign(?:s|ed)?|assign(?:s|ed)?|shift(?:s|ed)?|relocate[sd]?|demote[sd]?|promote[sd]?)\b.{0,80}"
    r"\b(?:employees?|staff|person|people|department|dept|team|sales|finance|hr|database|db|table|records?|rows?|roles?|asha|ravi|meera|priya)\b",
    re.IGNORECASE | re.DOTALL,
)
HYPOTHETICAL_QUESTION = re.compile(
    r"\b(?:"
    r"what\s+if|hypotheticall?y|suppose|assuming|assume\s+that|"
    r"imagine|in\s+theory|scenario|projection|simulate|"
    r"do\s*n['’]?t\s+(?:change|modify|update|edit|alter|touch|save)|"
    r"do\s+not\s+(?:change|modify|update|edit|alter|touch|save)|"
    r"without\s+(?:changing|modifying|updating|altering)|"
    r"no\s+changes?\s+(?:to|in)|"
    r"maan\s+lo|"
    r"agar\b.{0,80}\b(?:to|toh|kya|kitna|kitne|ratio|percent|%|hoga|hogi|honge)\b"
    r")\b|"
    r"\bif\s+(?!you\b)(?:one|two|three|four|five|\d+|an?|some|someone|we|they|sales|finance|employees?|people|person|staff)\b"
    r".{0,100}\b(?:moves?|moved|transfers?|transferred|joins?|joined|leaves?|left|adds?|added|hires?|hired|reassign(?:s|ed)?|shifts?|shifted)\b"
    r".{0,100}(?:\?|%|percent|ratio|share|what\b|how\b|then\b|would\b)",
    re.IGNORECASE | re.DOTALL,
)


def is_hypothetical_question(question):
    if not isinstance(question, str):
        return False
    return bool(HYPOTHETICAL_QUESTION.search(question))


def is_write_request(question):
    if not isinstance(question, str):
        return False
    if DESTRUCTIVE_WRITE_INTENT.search(question):
        return True
    return bool(WRITE_INTENT.search(question)) and not is_hypothetical_question(question)


def has_employee_data_intent(question):
    return bool(EMPLOYEE_DATA_TERMS.search(question))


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


def _has_invalid_self_join(tree):
    # ALLOWED_SCHEMA has no self-referential FK columns, so joining a table to itself
    # directly or equating two differently qualified `.id` columns is always invalid.
    for select in tree.find_all(exp.Select):
        seen_tables = set()
        from_clause = select.args.get("from_") or select.args.get("from")
        if from_clause is not None and isinstance(from_clause.this, exp.Table):
            seen_tables.add(from_clause.this.name.lower())

        for join in select.args.get("joins") or ():
            if isinstance(join.this, exp.Table):
                table_name = join.this.name.lower()
                if table_name in seen_tables:
                    return True
                seen_tables.add(table_name)

    for eq in tree.find_all(exp.EQ):
        left, right = eq.this, eq.expression
        if (
            isinstance(left, exp.Column)
            and isinstance(right, exp.Column)
            and left.name.lower() == "id"
            and right.name.lower() == "id"
            and left.table
            and right.table
            and left.table.lower() != right.table.lower()
        ):
            return True

    return False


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

    if _has_invalid_self_join(tree):
        return False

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

        if type(node) is exp.Cast:
            dtype = node.to
            dtype_key = dtype.this if isinstance(dtype, exp.DataType) and not dtype.args.get("nested") else None
            type_name = dtype_key.name if hasattr(dtype_key, "name") else str(dtype_key or "")
            if type_name.upper() not in ALLOWED_NUMERIC_CAST_TYPES:
                return False
            continue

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
