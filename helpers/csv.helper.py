"""CSV generation helpers for lead export."""

from __future__ import annotations

import csv
import io
import json
from typing import Any, Iterable

CSV_COLUMNS: tuple[str, ...] = (
    "id",
    "company_name",
    "website",
    "tech_stack",
    "recent_news",
    "decision_maker",
    "fit_score",
    "flag",
    "reasoning",
    "opener_line",
)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def lead_to_row(lead: Any) -> dict[str, str]:
    """Map a Lead model (or dict-like) to CSV row values."""
    if isinstance(lead, dict):
        getter = lead.get
    else:

        def getter(key: str, default: Any = None) -> Any:
            return getattr(lead, key, default)

    return {col: _cell(getter(col)) for col in CSV_COLUMNS}


def leads_to_csv(leads: Iterable[Any]) -> str:
    """Return a UTF-8 CSV document (with header) for the given leads."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for lead in leads:
        writer.writerow(lead_to_row(lead))
    return buffer.getvalue()
