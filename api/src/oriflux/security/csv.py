"""CSV remains inert when opened in spreadsheet applications."""

from typing import Any


def safe_csv_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            key: (
                "'" + value
                if isinstance(value, str)
                and (
                    value.lstrip().startswith(("=", "+", "-", "@"))
                    or value.startswith(("\t", "\r", "\n"))
                )
                else value
            )
            for key, value in row.items()
        }
        for row in rows
    ]
