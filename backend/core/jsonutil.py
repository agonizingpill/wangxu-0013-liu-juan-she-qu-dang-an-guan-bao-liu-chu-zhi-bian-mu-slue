"""Convert domain payloads to JSON-native values before they are stored as JSONB."""
from datetime import date, datetime
from decimal import Decimal
from typing import Any


def json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    # numpy scalars (the model layer may return them in future payloads).
    if type(value).__module__ == "numpy" and hasattr(value, "item"):
        return json_safe(value.item())
    return value
