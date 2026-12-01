"""SolarWinds data that is forwarded to Dynatrace as log records.

* Alerts  - Orion.AlertActive (+ AlertObjects / AlertConfigurations). Emits one record when an
            alert triggers, and optionally when it is acknowledged and when it resets.
* Events  - Orion.Events (the SolarWinds event log: node down/up, interface changes, ...).
* Syslog  - Orion.SysLog (legacy Syslog Viewer storage).
* Traps   - Orion.Traps + Orion.TrapVarbinds (legacy Trap Viewer storage).

Events/syslog/traps are read incrementally using their monotonically increasing ID column as a
checkpoint, so each record is sent exactly once while the extension keeps running. On (re)start
the checkpoint is set to the current maximum ID, i.e. only new records are forwarded.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .swis import SwisClient
from .util import ALERT_SEVERITY, SYSLOG_SEVERITY, iso_utc, parse_swis_datetime

LogSink = Callable[[list[dict[str, Any]]], None]


def _put(event: dict[str, Any], key: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return
    elif isinstance(value, bool):
        value = "true" if value else "false"
    else:
        value = str(value)
    event[key] = value


class LogStream:
    name = "base"

    def __init__(
        self,
        client: SwisClient,
        sink: LogSink,
        base_attributes: dict[str, str],
        max_records: int = 1000,
        swql_filter: str = "",
        use_source_timestamp: bool = True,
        logger: logging.Logger | None = None,
    ):
        self.client = client
        self.sink = sink
        self.base_attributes = base_attributes
        self.max_records = max_records
        self.swql_filter = (swql_filter or "").strip()
        self.use_source_timestamp = use_source_timestamp
        self.logger = logger or logging.getLogger(__name__)
        self._lock = threading.Lock()

    def poll(self) -> int:
        """Fetch new records and send them. Returns the number of records sent."""
        if not self._lock.acquire(blocking=False):
            self.logger.warning(f"{self.name}: previous poll still running, skipping")
            return 0
        try:
            events = self._collect()
            if events:
                self.sink(events)
            return len(events)
        finally:
            self._lock.release()

    def _collect(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _new_event(self, content: str, timestamp: Any, level: str) -> dict[str, Any]:
        event: dict[str, Any] = {
            "content": content or "",
            "log.source": f"solarwinds.{self.name}",
            "loglevel": level,
        }
        event.update(self.base_attributes)
        ts = parse_swis_datetime(timestamp) if self.use_source_timestamp else None
        event["timestamp"] = iso_utc(ts or datetime.now(timezone.utc))
        return event


@dataclass(frozen=True)
class IncrementalSpec:
    id_field: str
    baseline_swql: str
    # Must contain {top} and {filter} placeholders and use @lastId
    fetch_swql: str


class IncrementalLogStream(LogStream):
    spec: IncrementalSpec

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_id: int | None = None

    def _collect(self) -> list[dict[str, Any]]:
        if self.last_id is None:
            rows = self.client.query(self.spec.baseline_swql)
            self.last_id = int((rows[0].get("MaxID") if rows else None) or 0)
            self.logger.info(f"{self.name}: starting after ID {self.last_id}")
            return []

        swql = self.spec.fetch_swql.format(
            top=int(self.max_records), filter=f" AND ({self.swql_filter})" if self.swql_filter else ""
        )
        rows = self.client.query(swql, {"lastId": self.last_id})
        if not rows:
            return []
        if len(rows) >= self.max_records:
            self.logger.warning(
                f"{self.name}: fetched the maximum of {self.max_records} records; the rest will be "
                "fetched on the next poll. Consider increasing 'Max records per poll' or adding a filter."
            )
        events = self._to_events(rows)
        self.last_id = max(int(r[self.spec.id_field]) for r in rows)
        return events

    def _to_events(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [self._to_event(row) for row in rows]

    def _to_event(self, row: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


class EventLogStream(IncrementalLogStream):
    name = "events"
    spec = IncrementalSpec(
        id_field="EventID",
        baseline_swql="SELECT MAX(e.EventID) AS MaxID FROM Orion.Events e",
        fetch_swql=(
            "SELECT TOP {top} e.EventID AS EventID, e.EventTime AS EventTime, e.Message AS Message, "
            "e.EventType AS EventType, et.Name AS EventTypeName, e.NetObjectType AS NetObjectType, "
            "e.NetObjectID AS NetObjectID, e.NetworkNode AS NodeID, n.Caption AS NodeCaption, "
            "n.IPAddress AS NodeIP, e.Acknowledged AS Acknowledged "
            "FROM Orion.Events e "
            "LEFT JOIN Orion.EventTypes et ON e.EventType = et.EventType "
            "LEFT JOIN Orion.Nodes n ON e.NetworkNode = n.NodeID "
            "WHERE e.EventID > @lastId{filter} ORDER BY e.EventID"
        ),
    )

    def _to_event(self, row: dict[str, Any]) -> dict[str, Any]:
        type_name = row.get("EventTypeName") or ""
        lowered = type_name.lower()
        level = "WARN" if ("down" in lowered or "fail" in lowered or "critical" in lowered) else "INFO"
        event = self._new_event(row.get("Message"), row.get("EventTime"), level)
        _put(event, "solarwinds.event.id", row.get("EventID"))
        _put(event, "solarwinds.event.type", row.get("EventType"))
        _put(event, "solarwinds.event.type_name", type_name)
        _put(event, "solarwinds.event.acknowledged", row.get("Acknowledged"))
        _put(event, "solarwinds.netobject.type", row.get("NetObjectType"))
        _put(event, "solarwinds.netobject.id", row.get("NetObjectID"))
        _put(event, "solarwinds.node.id", row.get("NodeID"))
        _put(event, "solarwinds.node.name", row.get("NodeCaption"))
        _put(event, "solarwinds.node.ip", row.get("NodeIP"))
        return event


class SyslogStream(IncrementalLogStream):
    name = "syslog"
    spec = IncrementalSpec(
        id_field="MessageID",
        baseline_swql="SELECT MAX(s.MessageID) AS MaxID FROM Orion.SysLog s",
        fetch_swql=(
            "SELECT TOP {top} s.MessageID AS MessageID, s.DateTime AS DateTime, s.IPAddress AS IPAddress, "
            "s.Hostname AS Hostname, s.NodeID AS NodeID, s.SysLogFacility AS Facility, "
            "s.SysLogSeverity AS Severity, s.SysLogTag AS Tag, s.Message AS Message "
            "FROM Orion.SysLog s WHERE s.MessageID > @lastId{filter} ORDER BY s.MessageID"
        ),
    )

    def _to_event(self, row: dict[str, Any]) -> dict[str, Any]:
        try:
            level = SYSLOG_SEVERITY.get(int(row.get("Severity")), "INFO")
        except (TypeError, ValueError):
            level = "INFO"
        event = self._new_event(row.get("Message"), row.get("DateTime"), level)
        _put(event, "solarwinds.syslog.id", row.get("MessageID"))
        _put(event, "syslog.facility", row.get("Facility"))
        _put(event, "syslog.severity", row.get("Severity"))
        _put(event, "syslog.tag", row.get("Tag"))
        _put(event, "host.name", row.get("Hostname"))
        _put(event, "device.address", row.get("IPAddress"))
        _put(event, "solarwinds.node.id", row.get("NodeID"))
        return event


class TrapStream(IncrementalLogStream):
    name = "traps"
    spec = IncrementalSpec(
        id_field="TrapID",
        baseline_swql="SELECT MAX(t.TrapID) AS MaxID FROM Orion.Traps t",
        fetch_swql=(
            "SELECT TOP {top} t.TrapID AS TrapID, t.DateTime AS DateTime, t.IPAddress AS IPAddress, "
            "t.Hostname AS Hostname, t.NodeID AS NodeID, t.TrapType AS TrapType, t.Tag AS Tag "
            "FROM Orion.Traps t WHERE t.TrapID > @lastId{filter} ORDER BY t.TrapID"
        ),
    )
    varbinds_swql = (
        "SELECT v.TrapID AS TrapID, v.OIDName AS OIDName, v.OIDValue AS OIDValue "
        "FROM Orion.TrapVarbinds v WHERE v.TrapID >= @fromId AND v.TrapID <= @toId"
    )

    def _to_events(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        varbinds: dict[int, list[str]] = {}
        ids = [int(r["TrapID"]) for r in rows]
        try:
            for vb in self.client.query(self.varbinds_swql, {"fromId": min(ids), "toId": max(ids)}):
                varbinds.setdefault(int(vb["TrapID"]), []).append(f"{vb.get('OIDName')}={vb.get('OIDValue')}")
        except Exception as e:  # varbinds are a nice-to-have; never lose the traps themselves
            self.logger.warning(f"traps: could not read trap varbinds: {e}")
        events = []
        for row in rows:
            binds = varbinds.get(int(row["TrapID"]), [])
            content = str(row.get("TrapType") or "SNMP trap")
            if binds:
                content += " | " + "; ".join(binds)
            event = self._new_event(content, row.get("DateTime"), "INFO")
            _put(event, "solarwinds.trap.id", row.get("TrapID"))
            _put(event, "snmp.trap.type", row.get("TrapType"))
            _put(event, "snmp.trap.tag", row.get("Tag"))
            _put(event, "host.name", row.get("Hostname"))
            _put(event, "device.address", row.get("IPAddress"))
            _put(event, "solarwinds.node.id", row.get("NodeID"))
            events.append(event)
        return events


class AlertStream(LogStream):
    """Diff-based stream over the currently active alerts."""

    name = "alerts"
    swql = (
        "SELECT aa.AlertActiveID AS AlertActiveID, aa.TriggeredDateTime AS TriggeredDateTime, "
        "aa.TriggeredMessage AS TriggeredMessage, aa.Acknowledged AS Acknowledged, "
        "aa.AcknowledgedBy AS AcknowledgedBy, aa.AcknowledgedDateTime AS AcknowledgedDateTime, "
        "aa.AcknowledgedNote AS AcknowledgedNote, ao.AlertObjectID AS AlertObjectID, "
        "ao.EntityCaption AS EntityCaption, ao.EntityType AS EntityType, "
        "ao.EntityDetailsUrl AS EntityDetailsUrl, ao.RelatedNodeId AS RelatedNodeId, "
        "ao.RelatedNodeCaption AS RelatedNodeCaption, ac.AlertID AS AlertID, ac.Name AS AlertName, "
        "ac.Severity AS Severity "
        "FROM Orion.AlertActive aa "
        "INNER JOIN Orion.AlertObjects ao ON aa.AlertObjectID = ao.AlertObjectID "
        "INNER JOIN Orion.AlertConfigurations ac ON ao.AlertID = ac.AlertID"
    )

    def __init__(
        self,
        *args,
        send_existing_on_start: bool = False,
        send_resets: bool = True,
        send_acknowledgements: bool = True,
        web_console_url: str = "",
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.send_existing_on_start = send_existing_on_start
        self.send_resets = send_resets
        self.send_acknowledgements = send_acknowledgements
        self.web_console_url = web_console_url.rstrip("/")
        self.active: dict[int, dict[str, Any]] | None = None

    def _collect(self) -> list[dict[str, Any]]:
        swql = self.swql + (f" WHERE ({self.swql_filter})" if self.swql_filter else "")
        rows = self.client.query(swql)
        current = {int(r["AlertActiveID"]): r for r in rows}
        events: list[dict[str, Any]] = []

        if self.active is None:
            self.logger.info(f"alerts: {len(current)} alerts active at start-up")
            if self.send_existing_on_start:
                events = [self._to_event(r, "TRIGGERED") for r in current.values()]
            self.active = current
            return events

        for alert_id, row in current.items():
            previous = self.active.get(alert_id)
            if previous is None:
                events.append(self._to_event(row, "TRIGGERED"))
            elif self.send_acknowledgements and row.get("Acknowledged") and not previous.get("Acknowledged"):
                events.append(self._to_event(row, "ACKNOWLEDGED", timestamp=row.get("AcknowledgedDateTime")))
        if self.send_resets:
            now = iso_utc(datetime.now(timezone.utc))
            for alert_id, row in self.active.items():
                if alert_id not in current:
                    events.append(self._to_event(row, "RESET", timestamp=now))
        self.active = current
        return events

    def _to_event(self, row: dict[str, Any], state: str, timestamp: Any = None) -> dict[str, Any]:
        try:
            severity_name, level = ALERT_SEVERITY.get(int(row.get("Severity")), ("Unknown", "INFO"))
        except (TypeError, ValueError):
            severity_name, level = "Unknown", "INFO"
        if state == "RESET":
            level = "INFO"
        message = row.get("TriggeredMessage") or f"{row.get('AlertName')} on {row.get('EntityCaption')}"
        if state != "TRIGGERED":
            message = f"[{state}] {message}"
        event = self._new_event(message, timestamp or row.get("TriggeredDateTime"), level)
        _put(event, "solarwinds.alert.state", state)
        _put(event, "solarwinds.alert.name", row.get("AlertName"))
        _put(event, "solarwinds.alert.id", row.get("AlertID"))
        _put(event, "solarwinds.alert.active_id", row.get("AlertActiveID"))
        _put(event, "solarwinds.alert.severity", severity_name)
        _put(event, "solarwinds.alert.triggered", row.get("TriggeredDateTime"))
        _put(event, "solarwinds.alert.acknowledged", row.get("Acknowledged"))
        _put(event, "solarwinds.alert.acknowledged_by", row.get("AcknowledgedBy"))
        _put(event, "solarwinds.alert.acknowledged_note", row.get("AcknowledgedNote"))
        _put(event, "solarwinds.entity.name", row.get("EntityCaption"))
        _put(event, "solarwinds.entity.type", row.get("EntityType"))
        details = row.get("EntityDetailsUrl")
        if details and self.web_console_url and details.startswith("/"):
            details = self.web_console_url + details
        _put(event, "solarwinds.entity.url", details)
        _put(event, "solarwinds.node.id", row.get("RelatedNodeId"))
        _put(event, "solarwinds.node.name", row.get("RelatedNodeCaption"))
        return event
