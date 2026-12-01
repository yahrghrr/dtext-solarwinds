"""Dynatrace Extensions 2.0 (Python) extension that polls the SolarWinds Platform (Orion) via SWIS.

Runs remotely on an Environment ActiveGate (Dynatrace SaaS and Managed). For every configured
SolarWinds server it:

* reports metrics for the feature sets selected in the monitoring configuration
  (nodes, interfaces, volumes, SAM applications, active alert counts),
* forwards alerts / events / syslog / traps as log records (toggles in the configuration UI),
* runs any user-defined SWQL queries and sends their results as metrics or logs.
"""

from __future__ import annotations

import time
from typing import Any

from dynatrace_extension import Extension, Status, StatusValue

from .custom import build_custom_queries
from .logs import AlertStream, EventLogStream, LogStream, SyslogStream, TrapStream
from .metrics import ENTITY_QUERIES, FS_ALERTS, EntityQuery, MetricCollector
from .swis import SwisClient, SwisError, is_safe_identifier

DEFAULT_METRICS_INTERVAL_MIN = 1
DEFAULT_LOGS_INTERVAL_SEC = 60


def _as_bool(value: Any, default: bool) -> bool:
    return default if value is None else bool(value)


def _as_int(value: Any, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    number = max(minimum, number)
    return min(number, maximum) if maximum else number


class EndpointRunner:
    """Holds everything that is polled from one SolarWinds server."""

    def __init__(self, ext: SolarWindsExtension, endpoint: dict[str, Any], config: dict[str, Any]):
        self.ext = ext
        self.logger = ext.logger
        self.label = (endpoint.get("name") or endpoint.get("host") or "solarwinds").strip()
        self.client = SwisClient(
            host=endpoint.get("host", ""),
            port=_as_int(endpoint.get("port"), 17774, 1, 65535),
            user=endpoint.get("user", ""),
            password=endpoint.get("password", ""),
            verify_ssl=_as_bool(endpoint.get("verifySsl"), False),
            timeout=_as_int(endpoint.get("timeoutSeconds"), 60, 5, 600),
            logger=self.logger,
        )
        self.base_dims = {"solarwinds.server": self.label}

        polling = config.get("polling") or {}
        filters = config.get("filters") or {}
        logs = config.get("logs") or {}

        custom_properties = []
        for cp in filters.get("nodeCustomProperties") or []:
            if is_safe_identifier(cp):
                custom_properties.append(cp)
            else:
                self.logger.error(f"[{self.label}] ignoring invalid custom property name '{cp}'")

        self.metrics = MetricCollector(
            self.client,
            self._report,
            self.base_dims,
            node_filter=filters.get("nodeFilter") or "",
            custom_properties=tuple(custom_properties),
            page_size=_as_int(polling.get("pageSize"), 5000, 100, 50000),
            logger=self.logger,
        )
        self.disabled_queries: set[str] = set()

        common = {
            "client": self.client,
            "sink": self._send_logs,
            "base_attributes": self.base_dims,
            "max_records": _as_int(logs.get("maxRecordsPerPoll"), 1000, 1, 10000),
            "use_source_timestamp": _as_bool(logs.get("useSourceTimestamp"), True),
            "logger": self.logger,
        }
        self.log_streams: list[LogStream] = []
        if _as_bool(logs.get("alerts"), True):
            self.log_streams.append(
                AlertStream(
                    swql_filter=logs.get("alertsFilter") or "",
                    send_existing_on_start=_as_bool(logs.get("alertsSendExisting"), False),
                    send_resets=_as_bool(logs.get("alertsSendResets"), True),
                    send_acknowledgements=_as_bool(logs.get("alertsSendAcknowledgements"), True),
                    web_console_url=endpoint.get("webConsoleUrl") or "",
                    **common,
                )
            )
        if _as_bool(logs.get("events"), False):
            self.log_streams.append(EventLogStream(swql_filter=logs.get("eventsFilter") or "", **common))
        if _as_bool(logs.get("syslog"), False):
            self.log_streams.append(SyslogStream(swql_filter=logs.get("syslogFilter") or "", **common))
        if _as_bool(logs.get("traps"), False):
            self.log_streams.append(TrapStream(swql_filter=logs.get("trapsFilter") or "", **common))

        self.config_errors: list[str] = []
        self.custom_queries = build_custom_queries(
            config.get("customQueries") or [],
            self.client,
            self._report,
            self._send_logs,
            self.base_dims,
            self.logger,
            on_error=self.config_errors.append,
        )

    # --- sinks -----------------------------------------------------------------------------------

    def _report(self, key: str, value: float, dimensions: dict[str, str]) -> None:
        self.ext.report_metric(key, value, dimensions=dimensions)

    def _send_logs(self, events: list[dict[str, Any]]) -> None:
        self.ext.report_log_events(events)

    # --- scheduled callbacks ---------------------------------------------------------------------

    def poll_metrics(self) -> Status:
        enabled = set(self.ext.enabled_feature_sets_names)
        started = time.monotonic()
        errors: list[str] = []
        auth_failed = False
        ran = 0

        queries: list[EntityQuery] = [q for q in ENTITY_QUERIES if q.feature_set in enabled]
        for query in queries:
            if query.entity in self.disabled_queries:
                continue
            ran += 1
            try:
                rows = self.metrics.collect_entities(query)
                self.logger.debug(f"[{self.label}] {query.entity}: {rows} rows")
            except SwisError as e:
                auth_failed |= e.is_auth_error
                errors.append(f"{query.entity}: {e}")
                if "not found in catalog" in str(e).lower():
                    # The SolarWinds module (e.g. NPM, SAM) is not installed on this server.
                    self.disabled_queries.add(query.entity)
                    self.logger.warning(f"[{self.label}] {query.entity} not available, disabling it")

        if FS_ALERTS in enabled:
            ran += 1
            try:
                self.metrics.collect_alert_counts()
            except SwisError as e:
                auth_failed |= e.is_auth_error
                errors.append(f"alert counts: {e}")

        reachable = not (ran and len(errors) == ran)
        self._report("solarwinds.server.reachable", 1 if reachable else 0, self.base_dims)
        self._report("solarwinds.server.poll_duration", round(time.monotonic() - started, 3), self.base_dims)
        return self._status(errors, ran, auth_failed)

    def poll_logs(self) -> Status:
        errors: list[str] = []
        auth_failed = False
        for stream in self.log_streams:
            try:
                sent = stream.poll()
                if sent:
                    self.logger.info(f"[{self.label}] {stream.name}: sent {sent} log records")
            except SwisError as e:
                auth_failed |= e.is_auth_error
                errors.append(f"{stream.name}: {e}")
        return self._status(errors, len(self.log_streams), auth_failed)

    def run_custom_query(self, query) -> Status:
        try:
            count = query.run()
            self.logger.debug(f"[{self.label}] custom query '{query.name}': {count} values/records")
            return Status(StatusValue.OK)
        except SwisError as e:
            return self._status([f"custom query '{query.name}': {e}"], 1, e.is_auth_error)

    def _status(self, errors: list[str], attempted: int, auth_failed: bool) -> Status:
        if not errors:
            return Status(StatusValue.OK)
        message = f"[{self.label}] " + " | ".join(errors)
        self.logger.error(message)
        if auth_failed:
            return Status(StatusValue.AUTHENTICATION_ERROR, message)
        if len(errors) >= attempted:
            return Status(StatusValue.DEVICE_CONNECTION_ERROR, message)
        return Status(StatusValue.WARNING, message)


class SolarWindsExtension(Extension):
    def initialize(self):
        config = self.activation_config
        self.runners: list[EndpointRunner] = []

        polling = config.get("polling") or {}
        metrics_interval = (
            _as_int(polling.get("metricsIntervalMinutes"), DEFAULT_METRICS_INTERVAL_MIN, 1, 60) * 60
        )
        logs_interval = _as_int(polling.get("logsIntervalSeconds"), DEFAULT_LOGS_INTERVAL_SEC, 30, 3600)

        endpoints = [e for e in (config.get("endpoints") or []) if e.get("enabled", True)]
        if not endpoints:
            return Status(StatusValue.INVALID_CONFIG_ERROR, "No SolarWinds server configured")

        for endpoint in endpoints:
            runner = EndpointRunner(self, endpoint, config)
            self.runners.append(runner)
            self.schedule(runner.poll_metrics, metrics_interval)
            if runner.log_streams:
                self.schedule(runner.poll_logs, logs_interval)
            for query in runner.custom_queries:
                self.schedule(runner.run_custom_query, query.interval_minutes * 60, args=(query,))
            self.logger.info(
                f"[{runner.label}] polling {runner.client.base_url}; feature sets: "
                f"{self.enabled_feature_sets_names}; log streams: {[s.name for s in runner.log_streams]}; "
                f"custom queries: {[q.name for q in runner.custom_queries]}"
            )
        # Custom queries are shared by all endpoints, so the first runner's errors cover them all.
        if self.runners[0].config_errors:
            return Status(StatusValue.INVALID_CONFIG_ERROR, "; ".join(self.runners[0].config_errors))
        return None

    def fastcheck(self) -> Status:
        """Verify this ActiveGate can reach and authenticate against every SolarWinds server."""
        problems = []
        status_value = StatusValue.OK
        for endpoint in self.activation_config.get("endpoints") or []:
            if not endpoint.get("enabled", True):
                continue
            client = SwisClient(
                host=endpoint.get("host", ""),
                port=_as_int(endpoint.get("port"), 17774, 1, 65535),
                user=endpoint.get("user", ""),
                password=endpoint.get("password", ""),
                verify_ssl=_as_bool(endpoint.get("verifySsl"), False),
                timeout=_as_int(endpoint.get("timeoutSeconds"), 60, 5, 600),
                logger=self.logger,
            )
            try:
                client.test_connection()
            except (SwisError, ValueError) as e:
                problems.append(str(e))
                auth = isinstance(e, SwisError) and e.is_auth_error
                status_value = (
                    StatusValue.AUTHENTICATION_ERROR if auth else StatusValue.DEVICE_CONNECTION_ERROR
                )
            finally:
                client.close()
        if problems:
            return Status(status_value, " | ".join(problems))
        return Status(StatusValue.OK)


def main():
    SolarWindsExtension(name="solarwinds_orion").run()


if __name__ == "__main__":
    main()
