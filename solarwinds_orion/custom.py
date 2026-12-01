"""User-defined SWQL queries, configured in the monitoring configuration UI.

Each query can be sent to Dynatrace either as metrics or as log records, which lets users pull
any SolarWinds entity (UDT, IPAM, VNQM, NCM, SRM, custom pollers, ...) without code changes.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable
from typing import Any

from .logs import LogSink, _put
from .metrics import Reporter
from .swis import SwisClient
from .util import dimension_value, iso_utc, parse_swis_datetime, sanitize_key, to_number

OUTPUT_METRIC = "METRIC"
OUTPUT_LOG = "LOG"
_METRIC_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_\-]*(\.[a-z0-9_\-]+)*$")


def _split(value: Any) -> list[str]:
    items = value if isinstance(value, list) else str(value or "").split(",")
    return [str(i).strip() for i in items if str(i).strip()]


def _get_ci(row: dict[str, Any], column: str) -> Any:
    """Case-insensitive column lookup (SWIS preserves the case used in the query)."""
    if column in row:
        return row[column]
    lowered = column.lower()
    for key, value in row.items():
        if key.lower() == lowered:
            return value
    return None


class CustomQuery:
    def __init__(
        self,
        config: dict[str, Any],
        client: SwisClient,
        report: Reporter,
        sink: LogSink,
        base_dimensions: dict[str, str],
        logger: logging.Logger | None = None,
    ):
        self.name = (config.get("name") or "custom").strip()
        self.swql = (config.get("swql") or "").strip()
        self.output = (config.get("outputType") or OUTPUT_METRIC).upper()
        self.interval_minutes = max(1, int(config.get("intervalMinutes") or 1))
        self.client = client
        self.report = report
        self.sink = sink
        self.base_dimensions = base_dimensions
        self.logger = logger or logging.getLogger(__name__)
        self._lock = threading.Lock()

        # metric options
        prefix = (config.get("metricKeyPrefix") or "").strip().lower()
        self.metric_prefix = (
            prefix if _METRIC_PREFIX_RE.match(prefix) else f"solarwinds.custom.{sanitize_key(self.name)}"
        )
        self.value_columns = _split(config.get("valueColumns"))
        self.dimension_columns = _split(config.get("dimensionColumns"))

        # log options
        self.content_column = (config.get("contentColumn") or "").strip()
        self.timestamp_column = (config.get("timestampColumn") or "").strip()
        self.id_column = (config.get("idColumn") or "").strip()
        self.log_level = (config.get("logLevel") or "INFO").upper()
        self.last_id: float | None = None

        if not self.swql:
            msg = f"Custom query '{self.name}' has no SWQL"
            raise ValueError(msg)
        if self.output == OUTPUT_METRIC and not self.value_columns:
            msg = f"Custom query '{self.name}' outputs metrics but no value columns are configured"
            raise ValueError(msg)
        if self.id_column and "@lastId" not in self.swql:
            msg = (
                f"Custom query '{self.name}' has an ID column for incremental reads, so its SWQL must "
                "contain a filter like 'WHERE MyID > @lastId'"
            )
            raise ValueError(msg)

    def run(self) -> int:
        if not self._lock.acquire(blocking=False):
            self.logger.warning(f"custom query '{self.name}': previous run still in progress, skipping")
            return 0
        try:
            if self.output == OUTPUT_LOG:
                return self._run_log()
            return self._run_metric()
        finally:
            self._lock.release()

    def _dimensions(self, row: dict[str, Any]) -> dict[str, str]:
        dims = {**self.base_dimensions, "solarwinds.query": self.name}
        for column in self.dimension_columns:
            value = dimension_value(_get_ci(row, column))
            if value is not None:
                dims[sanitize_key(column)] = value
        return dims

    def _run_metric(self) -> int:
        count = 0
        for row in self.client.query(self.swql):
            dims = self._dimensions(row)
            for column in self.value_columns:
                value = to_number(_get_ci(row, column))
                if value is not None:
                    self.report(f"{self.metric_prefix}.{sanitize_key(column)}", value, dims)
                    count += 1
        return count

    def _run_log(self) -> int:
        params: dict[str, Any] = {}
        if self.id_column:
            if self.last_id is None:
                # First run: establish the checkpoint without sending history.
                params["lastId"] = 0
                rows = self.client.query(self.swql, params)
                ids = [to_number(_get_ci(r, self.id_column)) for r in rows]
                self.last_id = max([i for i in ids if i is not None], default=0)
                self.logger.info(
                    f"custom query '{self.name}': starting after {self.id_column}={self.last_id}"
                )
                return 0
            params["lastId"] = int(self.last_id) if float(self.last_id).is_integer() else self.last_id

        rows = self.client.query(self.swql, params)
        events = []
        for row in rows:
            content = _get_ci(row, self.content_column) if self.content_column else None
            if content is None:
                content = json.dumps(row, default=str)
            ts = parse_swis_datetime(_get_ci(row, self.timestamp_column)) if self.timestamp_column else None
            event: dict[str, Any] = {
                "content": str(content),
                "log.source": "solarwinds.custom",
                "loglevel": self.log_level,
                "solarwinds.query": self.name,
                **self.base_dimensions,
            }
            if ts:
                event["timestamp"] = iso_utc(ts)
            for column, value in row.items():
                if column != self.content_column:
                    _put(event, f"solarwinds.{sanitize_key(column)}", value)
            events.append(event)
            if self.id_column:
                row_id = to_number(_get_ci(row, self.id_column))
                if row_id is not None and row_id > (self.last_id or 0):
                    self.last_id = row_id
        if events:
            self.sink(events)
        return len(events)


def build_custom_queries(
    configs: list[dict[str, Any]],
    client: SwisClient,
    report: Reporter,
    sink: LogSink,
    base_dimensions: dict[str, str],
    logger: logging.Logger,
    on_error: Callable[[str], None] | None = None,
) -> list[CustomQuery]:
    queries = []
    for config in configs or []:
        if config.get("enabled") is False:
            continue
        try:
            queries.append(CustomQuery(config, client, report, sink, base_dimensions, logger))
        except (ValueError, TypeError) as e:
            logger.error(str(e))
            if on_error:
                on_error(str(e))
    return queries
