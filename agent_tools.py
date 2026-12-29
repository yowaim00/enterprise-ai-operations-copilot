"""Typed, parameterized, read-only toolset for the operations copilot agent."""

from __future__ import annotations

import ast
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
import inspect
import json
import math
import re
from typing import Any

import psycopg

import database
from db_pool import get_connection
import policy_store
import sql_analytics

AVAILABLE_EMPLOYEE_COLUMNS = ("id", "name", "department")

MAX_CALC_EXPRESSION_LENGTH = 200
MAX_CALC_AST_NODES = 64
MAX_CALC_MAGNITUDE = 1e15
MAX_CLAIMS_COUNT = 50
MAX_POLICY_TOP_K = 4

_AGGREGATE_CAP_UNITS = frozenset({
    "per_year",
    "year",
    "yearly",
    "annual",
    "annually",
    "per_month",
    "month",
    "monthly",
    "total",
    "aggregate",
})

# Structured policy metadata extracted truthfully from policies/leave_policy.md
# and policies/expense_policy.pdf. No unstated rules are invented.
POLICY_RULES: dict[str, dict[str, Any]] = {
    "annual_leave": {
        "document": "leave_policy.md",
        "section": "Annual Leave",
        "amount": 18,
        "unit": "days_per_year",
        "paid": True,
        "eligibility": "full-time employees",
        "not_specified": [
            "carry_forward",
            "conversion_from_sick_leave",
            "part_time_pro_rata",
            "personal_used_or_remaining_balance",
        ],
    },
    "sick_leave": {
        "document": "leave_policy.md",
        "section": "Sick Leave",
        "amount": 10,
        "unit": "days_per_year",
        "paid": True,
        "eligibility": "full-time employees",
        "not_specified": [
            "family_or_caregiver_or_parent_illness",
            "conversion_to_annual_leave",
            "part_time_pro_rata",
            "personal_used_or_remaining_balance",
        ],
    },
    "travel_reimbursement": {
        "document": "expense_policy.pdf",
        "section": "Travel Reimbursement",
        "page": 1,
        "max_amount": 150,
        "unit": "per_trip",
        "annual_cap": None,
        "conditions": [
            "work-related travel",
            "itemized receipts",
        ],
    },
    "equipment_reimbursement": {
        "document": "expense_policy.pdf",
        "section": "Equipment Reimbursement",
        "page": 2,
        "max_amount": 100,
        "unit": "per_year",
        "conditions": [
            "approved work equipment",
            "manager approval before purchasing",
        ],
        "not_specified": [
            "specific_item_eligibility_e_g_monitor_chair_laptop",
            "year_definition",
            "personal_claim_history_or_dates",
        ],
    },
}

_RULES_BY_SECTION_KEY: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {
    (rule["document"].casefold(), rule["section"].casefold()): (rule_id, rule)
    for rule_id, rule in POLICY_RULES.items()
}


def _tool_result(
    *,
    ok: bool,
    summary: str,
    data: dict[str, Any] | None = None,
    sources: list[dict[str, Any]] | None = None,
    sql: str | None = None,
    rows: list[dict[str, Any]] | None = None,
    evidence_text: str = "",
) -> dict[str, Any]:
    return {
        "ok": ok,
        "summary": summary,
        "data": data if data is not None else {},
        "sources": sources if sources is not None else [],
        "sql": sql,
        "rows": rows if rows is not None else [],
        "evidence_text": evidence_text,
    }


def _normalize_optional_str(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"'{field_name}' must be a string or null.")
    cleaned = value.strip()
    return cleaned or None


def _normalize_str_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if not isinstance(value, (list, tuple, set)):
        raise ValueError(f"'{field_name}' must be a list of strings.")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"Each entry in '{field_name}' must be a string.")
        cleaned = item.strip()
        if cleaned:
            result.append(cleaned)
    return result


def _normalize_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"'{field_name}' must be a non-negative integer.")
    if value < 0:
        raise ValueError(f"'{field_name}' must be non-negative.")
    return value


def _normalize_number(value: Any, field_name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"'{field_name}' must be a finite number.")
    if not math.isfinite(float(value)):
        raise ValueError(f"'{field_name}' must be a finite number.")
    try:
        dec = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"'{field_name}' must be a valid number.") from error
    if dec < 0:
        raise ValueError(f"'{field_name}' must be non-negative.")
    return dec


def _decimal_to_num(value: Decimal) -> int | float:
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return int(normalized)
    return float(value.quantize(Decimal("0.01")) if value.as_tuple().exponent < -6 else normalized)


def _format_float(value: float, digits: int = 2) -> int | float:
    rounded = round(float(value), digits)
    if abs(rounded - round(rounded)) < 1e-9:
        return int(round(rounded))
    return rounded


def _ratio_string(left: int, right: int) -> str:
    if left == 0 and right == 0:
        return "0:0"
    if left == 0 or right == 0:
        return f"{left}:{right}"
    divisor = math.gcd(left, right)
    return f"{left // divisor}:{right // divisor}"


def format_headcount_ratio(counts: dict[str, int], departments: list[str]) -> str:
    """Keep the requested department order even if the larger team changes."""
    first, second = departments
    left, right = counts[first], counts[second]
    ratio = _ratio_string(left, right)
    return f"{first} {left}, {second} {right}. {first}:{second} ratio {ratio}."


def _compare_two_departments(counts: dict[str, int]) -> dict[str, Any]:
    items = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0].casefold()))
    (first_dept, first_count), (second_dept, second_count) = items[0], items[1]
    difference = first_count - second_count
    pct_more_over_lower = (
        round((difference * 100.0) / second_count, 2) if second_count > 0 else None
    )
    pct_smaller_than_higher = (
        round((difference * 100.0) / first_count, 2) if first_count > 0 else None
    )
    ratio = _ratio_string(first_count, second_count)
    if difference == 0:
        return {
            "higher": None,
            "lower": None,
            "tied": True,
            "departments": [first_dept, second_dept],
            "difference": 0,
            "pct_more_over_lower": 0.0,
            "pct_smaller_than_higher": 0.0,
            "ratio": ratio,
        }
    return {
        "higher": first_dept,
        "lower": second_dept,
        "tied": False,
        "difference": difference,
        "pct_more_over_lower": pct_more_over_lower,
        "pct_smaller_than_higher": pct_smaller_than_higher,
        "ratio": ratio,
    }


def _describe_employee_query(
    *,
    department: str | None = None,
    name: str | None = None,
    exclude_names: list[str] | None = None,
    exclude_departments: list[str] | None = None,
    name_prefix: str | None = None,
) -> str:
    clauses = []
    if department:
        clauses.append("LOWER(department) = LOWER(%s)")
    if name:
        clauses.append("LOWER(name) = LOWER(%s)")
    if exclude_names:
        clauses.append(f"LOWER(name) NOT IN ({', '.join(['LOWER(%s)'] * len(exclude_names))})")
    if exclude_departments:
        clauses.append(
            f"LOWER(department) NOT IN ({', '.join(['LOWER(%s)'] * len(exclude_departments))})"
        )
    if name_prefix:
        clauses.append("LOWER(name) LIKE LOWER(%s) ESCAPE '\\'")
    sql = "SELECT id, name, department FROM public.employees"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    return sql + " ORDER BY id LIMIT 100"


def _build_citation(document: str, section: str, page: int | None = None) -> dict[str, Any]:
    citation: dict[str, Any] = {"document": document, "section": section}
    if page:
        citation["page"] = int(page)
    return citation


def _resolve_dept_key(target: str, counts: dict[str, int]) -> str:
    target_low = target.casefold()
    for existing in counts:
        if existing.casefold() == target_low:
            return existing
    return target


def _snapshot_counts(counts: dict[str, int], pair_order: list[str] | None = None) -> dict[str, Any]:
    ordered = {dept: counts[dept] for dept in sorted(counts)}
    total = sum(ordered.values())
    shares_pct = {
        dept: round((count * 100.0) / total, 2) if total > 0 else 0.0
        for dept, count in ordered.items()
    }
    snapshot: dict[str, Any] = {
        "counts": ordered,
        "total": total,
        "shares_pct": shares_pct,
    }
    if pair_order and len(pair_order) == 2:
        left_dept, right_dept = pair_order
        left_count = ordered.get(left_dept, 0)
        right_count = ordered.get(right_dept, 0)
        snapshot["ordered_ratio_label"] = f"{left_dept}:{right_dept}"
        snapshot["ordered_ratio"] = _ratio_string(left_count, right_count)
        snapshot["ratio"] = _ratio_string(max(left_count, right_count), min(left_count, right_count))
        snapshot["comparison"] = _compare_two_departments({left_dept: left_count, right_dept: right_count})
    elif len(ordered) == 2:
        snapshot["comparison"] = _compare_two_departments(ordered)
        snapshot["ratio"] = snapshot["comparison"]["ratio"]
    return snapshot


def _format_snapshot(label: str, snapshot: dict[str, Any]) -> str:
    parts = [
        f"{dept}={count} ({_format_float(snapshot['shares_pct'][dept])}%)"
        for dept, count in snapshot["counts"].items()
    ]
    text = f"{label}: " + (", ".join(parts) if parts else "no recorded employees")
    text += f", total={snapshot['total']}"
    if "ordered_ratio_label" in snapshot and "ordered_ratio" in snapshot:
        text += f", ratio {snapshot['ordered_ratio_label']}={snapshot['ordered_ratio']}"
    elif "ratio" in snapshot:
        text += f", ratio={snapshot['ratio']}"
    return text


def get_employees(
    department: str | None = None,
    name: str | None = None,
    exclude_names: list[str] | str | None = None,
    exclude_departments: list[str] | str | None = None,
    name_prefix: str | None = None,
) -> dict[str, Any]:
    """Fetch employees with safe parameterized filters and share/fraction calculations."""
    dept = _normalize_optional_str(department, "department")
    nm = _normalize_optional_str(name, "name")
    excl_names = _normalize_str_list(exclude_names, "exclude_names")
    excl_depts = _normalize_str_list(exclude_departments, "exclude_departments")
    prefix = _normalize_optional_str(name_prefix, "name_prefix")

    has_any_filter = any((dept, nm, excl_names, excl_depts, prefix))
    has_non_prefix_filter = any((dept, nm, excl_names, excl_depts))

    matched = database.fetch_employees(
        department=dept,
        name=nm,
        exclude_names=excl_names or None,
        exclude_departments=excl_depts or None,
        name_prefix=prefix,
    )

    if not has_any_filter:
        all_rows = matched
        subset_rows = matched
    elif prefix:
        subset_rows = database.fetch_employees(
            department=dept,
            name=nm,
            exclude_names=excl_names or None,
            exclude_departments=excl_depts or None,
        )
        all_rows = subset_rows if not has_non_prefix_filter else database.fetch_employees()
    else:
        all_rows = database.fetch_employees()
        subset_rows = all_rows

    matched_count = len(matched)
    total_employees = max(len(all_rows), matched_count)
    share_of_total_pct = (
        round((matched_count * 100.0) / total_employees, 2) if total_employees > 0 else 0.0
    )
    fraction_of_total = f"{matched_count}/{total_employees}"

    notes: list[str] = []
    data: dict[str, Any] = {
        "employees": matched,
        "count": matched_count,
        "total_employees": total_employees,
        "fraction_of_total": fraction_of_total,
        "share_of_total_pct": share_of_total_pct,
        "available_columns": list(AVAILABLE_EMPLOYEE_COLUMNS),
    }

    if nm is not None:
        data["found"] = matched_count > 0
        if matched_count == 0:
            if dept is not None or excl_depts:
                actual = database.fetch_employees(name=nm)
                if actual:
                    actual_record = actual[0]
                    data["actual_record"] = actual_record
                    data["exists_in_db"] = True
                    actual_name = actual_record["name"]
                    actual_dept = actual_record["department"]
                    if dept is not None and actual_dept.casefold() != dept.casefold():
                        notes.append(
                            f"{actual_name} is actually recorded in department '{actual_dept}', "
                            f"not '{dept}'."
                        )
                    elif excl_depts:
                        notes.append(
                            f"{actual_name} is actually recorded in department '{actual_dept}', "
                            "which was excluded by the department filter."
                        )
                    else:
                        notes.append(
                            f"{actual_name} is recorded in department '{actual_dept}', "
                            "though filtered out by the other criteria."
                        )
                else:
                    notes.append(
                        f"No employee named '{nm}' is present in current records. "
                        "Absence from current records does not prove whether they worked here previously."
                    )
            else:
                notes.append(
                    f"No employee named '{nm}' is present in current records. "
                    "Absence from current records does not prove whether they worked here previously."
                )

    if dept is not None and nm is None and prefix is None and matched_count == 0:
        notes.append(
            f"0 recorded employees in department '{dept}'. "
            "Zero recorded rows does not prove that the department does not exist."
        )

    if prefix is not None:
        subset_count = max(len(subset_rows), matched_count)
        matched_fraction_pct = (
            round((matched_count * 100.0) / subset_count, 2) if subset_count > 0 else 0.0
        )
        data["subset_count"] = subset_count
        data["matched_fraction"] = f"{matched_count}/{subset_count}"
        data["matched_fraction_pct"] = matched_fraction_pct

    if matched_count == 0 and not notes:
        notes.append("No matching employee records were found.")

    if notes:
        data["note"] = " ".join(notes)

    if matched:
        listed = ", ".join(f"{row['name']} ({row['department']})" for row in matched)
        summary = (
            f"Found {matched_count} of {total_employees} employees "
            f"({_format_float(share_of_total_pct)}%): {listed}."
        )
        if prefix is not None:
            summary += (
                f" Within the filtered subset of {data['subset_count']}, "
                f"{data['matched_fraction']} ({_format_float(data['matched_fraction_pct'])}%) "
                f"have names starting with '{prefix}'."
            )
    else:
        summary = f"Found 0 of {total_employees} employees (0%). " + " ".join(notes)

    sql = _describe_employee_query(
        department=dept,
        name=nm,
        exclude_names=excl_names,
        exclude_departments=excl_depts,
        name_prefix=prefix,
    )
    evidence_parts = [json.dumps(matched, default=str), summary]
    return _tool_result(
        ok=True,
        summary=summary,
        data=data,
        sources=[],
        sql=sql,
        rows=matched,
        evidence_text="\n".join(evidence_parts),
    )


def get_headcount(
    departments: list[str] | str | None = None,
    exclude_names: list[str] | str | None = None,
    exclude_departments: list[str] | str | None = None,
) -> dict[str, Any]:
    """Return exact department headcounts, shares, and two-department comparisons."""
    requested_depts = _normalize_str_list(departments, "departments")
    excl_names = _normalize_str_list(exclude_names, "exclude_names")
    excl_depts = _normalize_str_list(exclude_departments, "exclude_departments")

    has_exclusions = bool(excl_names or excl_depts)
    base_dept_rows = database.fetch_department_counts()
    total_employees = sum(int(row["count"]) for row in base_dept_rows)

    if has_exclusions:
        filtered_employees = database.fetch_employees(
            exclude_names=excl_names or None,
            exclude_departments=excl_depts or None,
        )
        pool_counts: dict[str, int] = {}
        for row in filtered_employees:
            dept_name = row["department"]
            pool_counts[dept_name] = pool_counts.get(dept_name, 0) + 1
        sql = _describe_employee_query(
            exclude_names=excl_names,
            exclude_departments=excl_depts,
        )
    else:
        pool_counts = {row["department"]: int(row["count"]) for row in base_dept_rows}
        sql = (
            "SELECT department, COUNT(*) AS count "
            "FROM public.employees GROUP BY department ORDER BY department LIMIT 100"
        )

    zero_count_notes: list[str] = []
    selected_counts: dict[str, int] = {}
    if requested_depts:
        seen_keys: set[str] = set()
        for req in requested_depts:
            canonical = _resolve_dept_key(req, pool_counts)
            if canonical.casefold() in seen_keys:
                continue
            seen_keys.add(canonical.casefold())
            count = pool_counts.get(canonical, 0)
            selected_counts[canonical] = count
            if count == 0:
                zero_count_notes.append(
                    f"{canonical}: 0 recorded employees (does not prove the department does not exist)."
                )
    else:
        selected_counts = {dept: pool_counts[dept] for dept in sorted(pool_counts)}

    filtered_count = sum(selected_counts.values())
    share_of_total_pct = (
        round((filtered_count * 100.0) / total_employees, 2) if total_employees > 0 else 0.0
    )
    department_shares_of_total_pct = {
        dept: round((count * 100.0) / total_employees, 2) if total_employees > 0 else 0.0
        for dept, count in selected_counts.items()
    }
    department_shares_of_filtered_pct = {
        dept: round((count * 100.0) / filtered_count, 2) if filtered_count > 0 else 0.0
        for dept, count in selected_counts.items()
    }

    rows = [{"department": dept, "count": count} for dept, count in selected_counts.items()]
    data: dict[str, Any] = {
        "counts": selected_counts,
        "total_employees": total_employees,
        "filtered_count": filtered_count,
        "share_of_total_pct": share_of_total_pct,
        "department_shares_of_total_pct": department_shares_of_total_pct,
        "department_shares_of_filtered_pct": department_shares_of_filtered_pct,
        "available_columns": list(AVAILABLE_EMPLOYEE_COLUMNS),
    }

    if zero_count_notes:
        data["zero_count_notes"] = zero_count_notes

    summary_parts = [
        ", ".join(
            f"{dept}: {count} ({_format_float(department_shares_of_total_pct[dept])}% of total)"
            for dept, count in selected_counts.items()
        )
        or "No recorded employees."
    ]
    summary_parts.append(f"Total recorded employees: {total_employees}.")
    if has_exclusions or requested_depts:
        summary_parts.append(
            f"Filtered headcount: {filtered_count} ({_format_float(share_of_total_pct)}% of total)."
        )

    if len(selected_counts) == 2:
        comparison = _compare_two_departments(selected_counts)
        data["comparison"] = comparison
        data.update(
            {
                "higher": comparison["higher"],
                "lower": comparison["lower"],
                "difference": comparison["difference"],
                "pct_more_over_lower": comparison["pct_more_over_lower"],
                "pct_smaller_than_higher": comparison["pct_smaller_than_higher"],
                "ratio": comparison["ratio"],
            }
        )
        if comparison["tied"]:
            summary_parts.append(
                f"Both departments have the same headcount (ratio {comparison['ratio']})."
            )
        else:
            unit = "employee" if comparison["difference"] == 1 else "employees"
            comp_text = (
                f"{comparison['higher']} has {comparison['difference']} more {unit} "
                f"than {comparison['lower']}"
            )
            if comparison["pct_more_over_lower"] is not None:
                comp_text += f" ({_format_float(comparison['pct_more_over_lower'])}% more)"
            if comparison["pct_smaller_than_higher"] is not None:
                comp_text += (
                    f"; {comparison['lower']} is "
                    f"{_format_float(comparison['pct_smaller_than_higher'])}% smaller "
                    f"than {comparison['higher']}"
                )
            comp_text += f" (ratio {comparison['ratio']})."
            summary_parts.append(comp_text)

    if zero_count_notes:
        summary_parts.extend(zero_count_notes)

    summary = " ".join(summary_parts)
    evidence_text = f"{json.dumps(rows, default=str)}\n{summary}"
    return _tool_result(
        ok=True,
        summary=summary,
        data=data,
        sources=[],
        sql=sql,
        rows=rows,
        evidence_text=evidence_text,
    )


def simulate_headcount_change(
    move_from: str | None = None,
    move_to: str | None = None,
    move_count: int = 1,
    add_to: str | None = None,
    add_count: int = 0,
    employee_name: str | None = None,
) -> dict[str, Any]:
    """Read-only hypothetical headcount simulator. Never modifies the database."""
    src_dept_input = _normalize_optional_str(move_from, "move_from")
    dst_dept_input = _normalize_optional_str(move_to, "move_to")
    add_dept_input = _normalize_optional_str(add_to, "add_to")
    emp_name = _normalize_optional_str(employee_name, "employee_name")
    mv_count = _normalize_non_negative_int(move_count, "move_count")
    ad_count = _normalize_non_negative_int(add_count, "add_count")

    all_employees = database.fetch_employees()
    actual_counts: dict[str, int] = {}
    for row in all_employees:
        dept = row["department"]
        actual_counts[dept] = actual_counts.get(dept, 0) + 1

    hypothetical_counts = dict(actual_counts)
    notes: list[str] = ["Hypothetical simulation only; the database was NOT modified."]
    actual_employee: dict[str, Any] | None = None
    changes: list[dict[str, Any]] = []
    pair_order: list[str] | None = None

    effective_move_from = src_dept_input
    effective_move_to = dst_dept_input

    if emp_name is not None:
        matched_emp = next(
            (row for row in all_employees if row["name"].casefold() == emp_name.casefold()),
            None,
        )
        if matched_emp is None:
            msg = (
                f"Hypothetical only (database NOT modified): employee '{emp_name}' was not found "
                "in current records, so their actual department could not be confirmed."
            )
            return _tool_result(
                ok=False,
                summary=msg,
                data={
                    "hypothetical": True,
                    "db_modified": False,
                    "actual_employee": None,
                    "actual": _snapshot_counts(actual_counts),
                    "hypothetical_result": _snapshot_counts(actual_counts),
                    "available_columns": list(AVAILABLE_EMPLOYEE_COLUMNS),
                },
                rows=all_employees,
                sql="SELECT id, name, department FROM public.employees ORDER BY id LIMIT 100",
                evidence_text=msg,
            )

        actual_employee = {
            "id": matched_emp["id"],
            "name": matched_emp["name"],
            "department": matched_emp["department"],
        }
        notes.append(f"{matched_emp['name']} is actually recorded in {matched_emp['department']}.")

        if effective_move_from is not None and effective_move_from.casefold() != matched_emp["department"].casefold():
            msg = (
                f"Hypothetical only (database NOT modified): {matched_emp['name']} is currently "
                f"recorded in {matched_emp['department']}, not {effective_move_from}."
            )
            return _tool_result(
                ok=False,
                summary=msg,
                data={
                    "hypothetical": True,
                    "db_modified": False,
                    "actual_employee": actual_employee,
                    "actual": _snapshot_counts(actual_counts),
                    "hypothetical_result": _snapshot_counts(actual_counts),
                },
                rows=[matched_emp],
                sql="SELECT id, name, department FROM public.employees ORDER BY id LIMIT 100",
                evidence_text=msg,
            )

        if effective_move_to is not None:
            if mv_count != 1:
                raise ValueError("When specifying 'employee_name', 'move_count' must be 1.")
            effective_move_from = matched_emp["department"]

    if (effective_move_from is None) != (effective_move_to is None):
        raise ValueError("Both 'move_from' and 'move_to' are required to simulate a move.")

    if effective_move_from is not None and effective_move_to is not None:
        from_key = _resolve_dept_key(effective_move_from, hypothetical_counts)
        to_key = _resolve_dept_key(effective_move_to, hypothetical_counts)
        if mv_count > hypothetical_counts.get(from_key, 0):
            msg = (
                f"Hypothetical only (database NOT modified): cannot simulate moving {mv_count} "
                f"from {from_key} because only {hypothetical_counts.get(from_key, 0)} are recorded there."
            )
            return _tool_result(
                ok=False,
                summary=msg,
                data={
                    "hypothetical": True,
                    "db_modified": False,
                    "actual_employee": actual_employee,
                    "actual": _snapshot_counts(actual_counts),
                    "hypothetical_result": _snapshot_counts(actual_counts),
                },
                rows=[{"department": d, "count": c} for d, c in sorted(actual_counts.items())],
                sql="SELECT id, name, department FROM public.employees ORDER BY id LIMIT 100",
                evidence_text=msg,
            )
        if from_key == to_key or mv_count == 0:
            notes.append(f"Moving {mv_count} within/from {from_key} leaves counts unchanged.")
        else:
            hypothetical_counts[from_key] -= mv_count
            hypothetical_counts[to_key] = hypothetical_counts.get(to_key, 0) + mv_count
            changes.append(
                {
                    "type": "move",
                    "from": from_key,
                    "to": to_key,
                    "count": mv_count,
                    "employee_name": actual_employee["name"] if actual_employee else None,
                }
            )
            pair_order = [from_key, to_key]

    if add_dept_input is not None and ad_count > 0:
        add_key = _resolve_dept_key(add_dept_input, hypothetical_counts)
        hypothetical_counts[add_key] = hypothetical_counts.get(add_key, 0) + ad_count
        changes.append({"type": "add", "to": add_key, "count": ad_count})
        if pair_order is None and len(hypothetical_counts) == 2:
            other_key = next(k for k in sorted(hypothetical_counts) if k != add_key)
            pair_order = [add_key, other_key]
    elif add_dept_input is not None and ad_count == 0 and not changes:
        notes.append("No headcount change requested (add_count=0).")

    if pair_order is None and len(actual_counts) == 2 and len(hypothetical_counts) == 2:
        pair_order = sorted(actual_counts)

    actual_snapshot = _snapshot_counts(actual_counts, pair_order=pair_order)
    hypothetical_snapshot = _snapshot_counts(hypothetical_counts, pair_order=pair_order)

    actual_text = _format_snapshot("Actual", actual_snapshot)
    hyp_text = _format_snapshot("Hypothetical", hypothetical_snapshot)
    summary = " ".join(notes) + f" {actual_text}. {hyp_text}."

    rows = [
        {
            "department": dept,
            "actual_count": actual_snapshot["counts"].get(dept, 0),
            "hypothetical_count": hypothetical_snapshot["counts"].get(dept, 0),
        }
        for dept in sorted(set(actual_snapshot["counts"]) | set(hypothetical_snapshot["counts"]))
    ]
    data: dict[str, Any] = {
        "hypothetical": True,
        "db_modified": False,
        "actual_employee": actual_employee,
        "changes": changes,
        "actual": actual_snapshot,
        "hypothetical_result": hypothetical_snapshot,
    }
    return _tool_result(
        ok=True,
        summary=summary,
        data=data,
        sources=[],
        sql="SELECT id, name, department FROM public.employees ORDER BY id LIMIT 100",
        rows=rows,
        evidence_text=summary,
    )


def search_policy(query: str, top_k: int = 2, rule_id: str | None = None) -> dict[str, Any]:
    """Retrieve semantic policy excerpts with strict per-section structured rule metadata."""
    cleaned_query = _normalize_optional_str(query, "query")
    if not cleaned_query:
        raise ValueError("'query' must be a non-empty string.")
    limit = _normalize_non_negative_int(top_k, "top_k")
    if limit < 1 or limit > MAX_POLICY_TOP_K:
        raise ValueError(f"'top_k' must be between 1 and {MAX_POLICY_TOP_K}.")
    if rule_id is not None and rule_id not in POLICY_RULES:
        raise ValueError("Unsupported policy rule.")

    try:
        with get_connection(connect_timeout=5) as connection:
            if rule_id is None:
                rows = policy_store.retrieve_semantic_sections(cleaned_query, connection, top_k=limit)
            else:
                rule = POLICY_RULES[rule_id]
                rows = connection.execute(
                    "SELECT document, section, body, page FROM public.policy_sections "
                    "WHERE document = %s AND section = %s AND page = %s",
                    (rule["document"], rule["section"], rule.get("page", 0)),
                ).fetchall()
    except psycopg.Error:
        return _tool_result(
            ok=False,
            summary="The policy store is temporarily unavailable.",
            data={"query": cleaned_query, "sections": [], "rules": {}},
        )

    if not rows:
        return _tool_result(
            ok=True,
            summary="No matching policy sections were found.",
            data={"query": cleaned_query, "sections": [], "rules": {}, "not_specified": {}},
        )

    sources: list[dict[str, Any]] = []
    evidence_blocks: list[str] = []
    sections: list[dict[str, Any]] = []
    attached_rules: dict[str, dict[str, Any]] = {}
    not_specified_map: dict[str, list[str]] = {}
    seen_keys: set[tuple[str, str, int | None]] = set()

    for row in rows:
        document, section, body, page = row[0], row[1], row[2], row[3] or None
        distance = float(row[4]) if len(row) > 4 and row[4] is not None else None
        key = (document, section, page)
        if key in seen_keys:
            continue
        seen_keys.add(key)

        sources.append(_build_citation(document, section, page))
        evidence_blocks.append(str(body))

        entry: dict[str, Any] = {
            "document": document,
            "section": section,
            "page": page,
            "body": str(body),
        }
        if distance is not None:
            entry["distance"] = round(distance, 4)

        rule_match = _RULES_BY_SECTION_KEY.get((str(document).casefold(), str(section).casefold()))
        if rule_match is not None:
            matched_id, rule_data = rule_match
            rule_copy = dict(rule_data)
            entry["rule_id"] = matched_id
            attached_rules[matched_id] = rule_copy
            if rule_copy.get("not_specified"):
                not_specified_map[matched_id] = list(rule_copy["not_specified"])
            if "annual_cap" in rule_copy and rule_copy["annual_cap"] is None:
                not_specified_map.setdefault(matched_id, []).append("annual_cap")

        sections.append(entry)

    labels = [
        f"{src['document']} — {src['section']}" + (f" (p.{src['page']})" if src.get("page") else "")
        for src in sources
    ]
    summary = f"Found {len(sources)} policy section(s): " + "; ".join(labels) + "."
    if not_specified_map:
        summary += " Note unstated limits/rules in attached rule metadata; do not invent missing policy terms."

    return _tool_result(
        ok=True,
        summary=summary,
        data={
            "query": cleaned_query,
            "sections": sections,
            "rules": attached_rules,
            "not_specified": not_specified_map,
        },
        sources=sources,
        sql=None,
        rows=[],
        evidence_text="\n\n".join(evidence_blocks),
    )


def reimbursement_limit(policy: dict[str, Any], rule_id: str) -> int | float | None:
    """Read the cap from the cited text, even if the policy has changed."""
    if not policy.get("ok") or not policy.get("sources"):
        return None
    period = POLICY_RULES[rule_id]["unit"].replace("_", " ")
    for section in policy["data"].get("sections", []):
        if section.get("rule_id") != rule_id:
            continue
        match = re.search(
            rf"\bup to\s*\$(\d+(?:\.\d{{1,2}})?)\s+{period}\b",
            section.get("body", ""), re.I,
        )
        if match:
            return _decimal_to_num(Decimal(match.group(1)))
    return None


_BIN_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
}


def _check_safe_magnitude(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("Calculation produced a non-finite result.")
    if abs(value) > MAX_CALC_MAGNITUDE:
        raise ValueError("Calculation magnitude exceeds safe limit.")
    return value


def _eval_ast_node(node: ast.AST) -> float:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("Only numeric constants are allowed.")
        return _check_safe_magnitude(float(node.value))

    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        operand = _eval_ast_node(node.operand)
        return _check_safe_magnitude(_UNARY_OPS[type(node.op)](operand))

    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast_node(node.left)
        right = _eval_ast_node(node.right)
        if isinstance(node.op, ast.Div) and right == 0:
            raise ZeroDivisionError("Division by zero is not allowed.")
        return _check_safe_magnitude(_BIN_OPS[type(node.op)](left, right))

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise ValueError("Only simple calls to min, max, round, abs are allowed.")
        func_name = node.func.id
        if func_name not in {"min", "max", "round", "abs"}:
            raise ValueError(f"Function '{func_name}' is not allowed.")
        if func_name == "abs":
            if len(node.args) != 1:
                raise ValueError("abs() takes exactly 1 argument.")
            return _check_safe_magnitude(abs(_eval_ast_node(node.args[0])))
        if func_name == "round":
            if len(node.args) not in (1, 2):
                raise ValueError("round() takes 1 or 2 arguments.")
            target = _eval_ast_node(node.args[0])
            if len(node.args) == 1:
                return _check_safe_magnitude(float(round(target)))
            ndigits_node = node.args[1]
            if (
                not isinstance(ndigits_node, ast.Constant)
                or isinstance(ndigits_node.value, bool)
                or not isinstance(ndigits_node.value, int)
                or not (-6 <= ndigits_node.value <= 12)
            ):
                raise ValueError("round() ndigits must be an integer between -6 and 12.")
            return _check_safe_magnitude(float(round(target, ndigits_node.value)))
        if not node.args:
            raise ValueError(f"{func_name}() requires at least 1 argument.")
        values = [_eval_ast_node(arg) for arg in node.args]
        chosen = min(values) if func_name == "min" else max(values)
        return _check_safe_magnitude(chosen)

    raise ValueError(f"Disallowed expression syntax: {type(node).__name__}.")


def calculate(expression: str) -> dict[str, Any]:
    """Safely evaluate simple arithmetic expressions using an AST allowlist (no eval)."""
    cleaned = _normalize_optional_str(expression, "expression")
    if not cleaned:
        raise ValueError("'expression' must be a non-empty string.")
    if len(cleaned) > MAX_CALC_EXPRESSION_LENGTH:
        raise ValueError(f"'expression' must be at most {MAX_CALC_EXPRESSION_LENGTH} characters.")

    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as error:
        raise ValueError("Invalid arithmetic expression syntax.") from error

    if sum(1 for _ in ast.walk(tree)) > MAX_CALC_AST_NODES:
        raise ValueError("Expression is too complex.")

    raw_result = _eval_ast_node(tree.body)
    if abs(raw_result - round(raw_result)) < 1e-12:
        result: int | float = int(round(raw_result))
    else:
        result = round(raw_result, 6)

    summary = f"{cleaned} = {result}"
    return _tool_result(
        ok=True,
        summary=summary,
        data={"expression": cleaned, "result": result},
        evidence_text=f"Calculation: {summary}",
    )


def evaluate_capped_claims(
    claims: list[int | float],
    cap_per_unit: int | float,
    unit: str = "per_trip",
) -> dict[str, Any]:
    """Calculate maximum reimbursable amounts under a per-claim or aggregate period cap."""
    if not isinstance(claims, (list, tuple)) or not claims:
        raise ValueError("'claims' must be a non-empty list of numbers.")
    if len(claims) > MAX_CLAIMS_COUNT:
        raise ValueError(f"'claims' supports at most {MAX_CLAIMS_COUNT} items.")

    unit_clean = _normalize_optional_str(unit, "unit") or "per_trip"
    cap_dec = _normalize_number(cap_per_unit, "cap_per_unit")
    claim_decs = [_normalize_number(item, "claims") for item in claims]

    is_aggregate = unit_clean.casefold() in _AGGREGATE_CAP_UNITS
    capped_decs: list[Decimal] = []
    if is_aggregate:
        remaining = cap_dec
        for claim in claim_decs:
            approved = min(claim, remaining)
            capped_decs.append(approved)
            remaining -= approved
        cap_mode = "aggregate"
    else:
        capped_decs = [min(claim, cap_dec) for claim in claim_decs]
        cap_mode = "per_claim"

    claimed_total_dec = sum(claim_decs, Decimal("0"))
    max_reimb_dec = sum(capped_decs, Decimal("0"))
    over_limit_dec = claimed_total_dec - max_reimb_dec

    claimed_total = _decimal_to_num(claimed_total_dec)
    capped_claims = [_decimal_to_num(value) for value in capped_decs]
    max_reimbursable_total = _decimal_to_num(max_reimb_dec)
    amount_over_limit = _decimal_to_num(over_limit_dec)
    cap_num = _decimal_to_num(cap_dec)
    caveat = "conditional on eligibility & policy requirements; not guaranteed"

    summary = (
        f"With cap {cap_num} ({unit_clean}, {cap_mode}): claimed_total={claimed_total}, "
        f"capped_claims={capped_claims}, max_reimbursable_total={max_reimbursable_total}, "
        f"amount_over_limit={amount_over_limit}. ({caveat})"
    )
    return _tool_result(
        ok=True,
        summary=summary,
        data={
            "claims": [_decimal_to_num(value) for value in claim_decs],
            "cap_per_unit": cap_num,
            "unit": unit_clean,
            "cap_mode": cap_mode,
            "claimed_total": claimed_total,
            "capped_claims": capped_claims,
            "max_reimbursable_total": max_reimbursable_total,
            "amount_over_limit": amount_over_limit,
            "caveat": caveat,
        },
        evidence_text=summary,
    )


def get_capabilities() -> dict[str, Any]:
    """Return exact truthful capabilities and limitations of this copilot."""
    capabilities = {
        "employee_data_read": {
            "columns": list(AVAILABLE_EMPLOYEE_COLUMNS),
            "operations": [
                "list/filter employees by department, exact name, excluded names/departments, or name prefix",
                "department headcounts, total shares, differences, percent more/smaller, and ratios",
                "read-only hypothetical headcount simulations (never modifies database)",
            ],
        },
        "policy_search": [
            "Annual Leave (leave_policy.md)",
            "Sick Leave (leave_policy.md)",
            "Travel Reimbursement (expense_policy.pdf, p.1)",
            "Equipment Reimbursement (expense_policy.pdf, p.2)",
        ],
        "calculators": [
            "safe arithmetic calculator (+, -, *, /, min, max, round, abs)",
            "capped reimbursement claim calculator (per_trip / per_year)",
        ],
        "not_supported": [
            "database writes, inserts, updates, deletes, transfers, or reassignments",
            "salary, payroll, bonus, or compensation data",
            "joining date, hire date, start date, or tenure data",
            "manager, supervisor, or reporting line data",
            "personal leave usage or remaining leave balance",
            "personal expense claim history or dates",
            "attendance or timesheet records",
            "policy rules not written in the documents (carry-forward, leave conversion, part-time pro-rata, parent/family illness coverage, specific equipment item eligibility, annual travel cap)",
        ],
    }
    summary = (
        "Read-only operations copilot: employee lookups/headcounts/comparisons/hypotheticals "
        "(only id, name, department are stored), policy search for annual/sick leave and "
        "travel/equipment reimbursement, and deterministic arithmetic/cap calculators. "
        "Cannot modify records or access salary, join dates, managers, personal leave usage, "
        "claim history, attendance, or payroll."
    )
    return _tool_result(
        ok=True,
        summary=summary,
        data=capabilities,
        evidence_text=summary,
    )


def query_employees_sql(question: str) -> dict[str, Any]:
    """Last-resort guarded read-only SQL analytics fallback."""
    cleaned = _normalize_optional_str(question, "question")
    if not cleaned:
        raise ValueError("'question' must be a non-empty string.")

    result = sql_analytics.run_sql_analytics(cleaned)
    rows = list(result.get("rows") or [])
    answer = str(result.get("answer") or "")
    executed = bool(result.get("executed"))
    evidence = json.dumps(rows, default=str) if rows else answer
    return _tool_result(
        ok=executed,
        summary=answer,
        data={"executed": executed, "answer": answer, "row_count": len(rows)},
        sources=[],
        sql=result.get("sql"),
        rows=rows,
        evidence_text=evidence,
    )


TOOL_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "get_employees": get_employees,
    "get_headcount": get_headcount,
    "simulate_headcount_change": simulate_headcount_change,
    "search_policy": search_policy,
    "calculate": calculate,
    "evaluate_capped_claims": evaluate_capped_claims,
    "get_capabilities": get_capabilities,
    "query_employees_sql": query_employees_sql,
}


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_employees",
        "description": (
            "Read-only employee lookup (columns: id, name, department). "
            "Filter by department, exact name, exclude_names, exclude_departments, or name_prefix. "
            "Computes share_of_total_pct, fraction_of_total, and matched_fraction_pct for prefix filters."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "department": {"type": "string", "description": "Department name (case-insensitive)."},
                "name": {"type": "string", "description": "Exact employee name (case-insensitive)."},
                "exclude_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Employee names to exclude.",
                },
                "exclude_departments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Departments to exclude.",
                },
                "name_prefix": {"type": "string", "description": "Filter names starting with this prefix."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_headcount",
        "description": (
            "Return department headcounts, total_employees, filtered_count, shares, and for 2 departments "
            "returns higher, lower, difference, pct_more_over_lower, pct_smaller_than_higher, and ratio."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "departments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Departments to include or compare (omit for all departments).",
                },
                "exclude_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Employee names to exclude from counts.",
                },
                "exclude_departments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Departments to exclude from counts.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "simulate_headcount_change",
        "description": (
            "Read-only hypothetical headcount simulator (NEVER modifies the database). "
            "Pass EITHER move_from/move_to/move_count (for transfers between departments) "
            "OR add_to/add_count (for new hires joining a department) — do NOT populate both "
            "unless the user explicitly asks for both in one turn. "
            "Reports actual and hypothetical counts, shares, and ratios."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "move_from": {"type": "string", "description": "Source department for a hypothetical move."},
                "move_to": {"type": "string", "description": "Destination department for a hypothetical move."},
                "move_count": {"type": "integer", "minimum": 0, "default": 1},
                "add_to": {"type": "string", "description": "Department receiving hypothetical new hires."},
                "add_count": {"type": "integer", "minimum": 0, "default": 0},
                "employee_name": {"type": "string", "description": "Optional employee name to ground actual department."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "search_policy",
        "description": (
            "Search official company policy excerpts (annual leave, sick leave, travel reimbursement, "
            "equipment reimbursement). Returns citations, verbatim evidence, and strict rule metadata including not_specified limits."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Policy topic or question."},
                "top_k": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_POLICY_TOP_K,
                    "default": 2,
                    "description": "Number of sections to retrieve (use 4 when spanning 3+ policies).",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "calculate",
        "description": (
            "Safely evaluate arithmetic expressions using +, -, *, /, min, max, round, abs. "
            "Use for exact sums, differences, products, and percentages."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "Arithmetic expression, e.g. '4 * 150' or '18 - 10'."},
            },
            "required": ["expression"],
            "additionalProperties": False,
        },
    },
    {
        "name": "evaluate_capped_claims",
        "description": (
            "Compute deterministic capped reimbursement totals. Uses per-claim caps for units like 'per_trip' "
            "and aggregate period caps for units like 'per_year'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "claims": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Claimed amounts, e.g. [90, 210, 150].",
                },
                "cap_per_unit": {"type": "number", "description": "Policy cap amount, e.g. 150 or 100."},
                "unit": {
                    "type": "string",
                    "default": "per_trip",
                    "description": "Cap unit: 'per_trip' (per claim) or 'per_year' (aggregate annual cap).",
                },
            },
            "required": ["claims", "cap_per_unit"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_capabilities",
        "description": "Return exact supported read-only capabilities and unsupported data/actions.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "query_employees_sql",
        "description": (
            "Last-resort guarded read-only SQL analytics fallback. "
            "Prefer get_employees, get_headcount, or simulate_headcount_change whenever possible."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Standalone employee analytics question."},
            },
            "required": ["question"],
            "additionalProperties": False,
        },
    },
]


def execute_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and execute a registered read-only tool, never leaking secrets."""
    if not isinstance(name, str) or name not in TOOL_REGISTRY:
        return _tool_result(
            ok=False,
            summary=f"Unknown tool: {name!r}.",
            data={"error": "unknown_tool", "available_tools": list(TOOL_REGISTRY.keys())},
        )

    if arguments is None:
        args: dict[str, Any] = {}
    elif isinstance(arguments, dict):
        args = arguments
    else:
        return _tool_result(
            ok=False,
            summary=f"Tool '{name}' arguments must be a JSON object.",
            data={"error": "invalid_arguments"},
        )

    func = TOOL_REGISTRY[name]
    sig = inspect.signature(func)
    sanitized: dict[str, Any] = {}
    for key, value in args.items():
        if key == "reason" and key not in sig.parameters:
            continue
        is_empty = (
            value is None
            or value == ""
            or value == []
            or (isinstance(value, str) and not value.strip())
        )
        if is_empty and (
            key not in sig.parameters
            or sig.parameters[key].default is not inspect.Parameter.empty
        ):
            continue
        sanitized[key] = value

    if name == "get_headcount" and "department" in sanitized and "departments" not in sanitized:
        sanitized["departments"] = sanitized.pop("department")

    unexpected = sorted(set(sanitized.keys()) - set(sig.parameters.keys()))
    if unexpected:
        return _tool_result(
            ok=False,
            summary=f"Unexpected argument(s) for '{name}': {', '.join(unexpected)}.",
            data={"error": "unexpected_arguments", "unexpected": unexpected},
        )

    try:
        return func(**sanitized)
    except (ValueError, TypeError, ZeroDivisionError) as error:
        return _tool_result(
            ok=False,
            summary=f"Invalid input for '{name}': {error}",
            data={"error": "invalid_input", "error_type": type(error).__name__},
        )
    except psycopg.Error:
        return _tool_result(
            ok=False,
            summary=f"Tool '{name}' failed because the database is temporarily unavailable.",
            data={"error": "database_unavailable"},
        )
    except Exception as error:
        return _tool_result(
            ok=False,
            summary=f"Tool '{name}' failed due to an unexpected error.",
            data={"error": "internal_error", "error_type": type(error).__name__},
        )
