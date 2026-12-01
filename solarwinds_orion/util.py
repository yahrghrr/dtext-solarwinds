from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

# SolarWinds Platform status codes (Orion.StatusInfo). Shared by nodes, interfaces, volumes and
# SAM applications.
STATUS_NAMES: dict[int, str] = {
    0: "Unknown",
    1: "Up",
    2: "Down",
    3: "Warning",
    4: "Shutdown",
    5: "Testing",
    6: "Dormant",
    7: "Not Present",
    8: "Lower Layer Down",
    9: "Unmanaged",
    10: "Unplugged",
    11: "External",
    12: "Unreachable",
    14: "Critical",
    15: "Partly Available",
    16: "Misconfigured",
    17: "Undefined",
    19: "Unconfirmed",
    22: "Active",
    24: "Inactive",
    25: "Expired",
    26: "Monitoring Disabled",
    27: "Disabled",
    28: "Not Licensed",
    29: "Other",
    30: "Not Running",
    31: "Online",
    32: "On Battery",
    33: "On Smart Boost",
    34: "On Smart Trim",
}

# Statuses for which the object is reachable/running (possibly with threshold breaches).
UP_STATUSES = frozenset({1, 3, 14, 15, 22, 31, 32, 33, 34})
# Statuses for which an availability (up/down) value would be misleading.
NOT_MONITORED_STATUSES = frozenset({0, 9, 11, 17, 26, 27, 28})

# Orion.AlertConfigurations.Severity
ALERT_SEVERITY: dict[int, tuple[str, str]] = {
    0: ("Informational", "INFO"),
    1: ("Warning", "WARN"),
    2: ("Critical", "ERROR"),
    3: ("Serious", "ERROR"),
    4: ("Notice", "INFO"),
}

# RFC 5424 syslog severities -> Dynatrace log levels
SYSLOG_SEVERITY: dict[int, str] = {
    0: "EMERGENCY",
    1: "ALERT",
    2: "CRITICAL",
    3: "ERROR",
    4: "WARN",
    5: "NOTICE",
    6: "INFO",
    7: "DEBUG",
}

_MAX_DIMENSION_LEN = 250
_KEY_SANITIZE_RE = re.compile(r"[^a-z0-9_.\-]+")
_FRACTION_RE = re.compile(r"\.(\d+)")


def status_name(code: Any) -> str:
    try:
        return STATUS_NAMES.get(int(code), str(code))
    except (TypeError, ValueError):
        return "Unknown"


def to_number(value: Any) -> float | None:
    """Convert a SWIS value to a number. SolarWinds uses negative values (-1, -2) for 'no data'."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 0:
        return None
    return number


def dimension_value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        value = "true" if value else "false"
    text = str(value).strip()
    if not text:
        return None
    return text[:_MAX_DIMENSION_LEN]


def sanitize_key(name: str) -> str:
    """Make a string usable as part of a Dynatrace metric key, dimension key or log attribute."""
    key = _KEY_SANITIZE_RE.sub("_", (name or "").strip().lower()).strip("._-")
    if not key:
        return "value"
    if not key[0].isalpha():
        key = f"x{key}"
    return key


def parse_swis_datetime(value: Any, naive_is_utc: bool = True) -> datetime | None:
    """Parse the ISO-8601 timestamps SWIS returns (e.g. '2026-12-01T02:00:00.1234567Z')."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python < 3.11 only accepts up to 6 fractional digits; .NET emits 7.
    text = _FRACTION_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text, count=1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        if not naive_is_utc:
            return parsed.astimezone(timezone.utc)  # interpret as local time of the ActiveGate
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
