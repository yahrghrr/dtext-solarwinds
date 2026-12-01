"""Built-in SolarWinds metric collectors.

Every collector belongs to a Dynatrace *feature set* (declared in extension.yaml). Users pick the
feature sets they want in the monitoring configuration UI (SaaS and Managed alike), and the
extension only runs the SWQL queries whose feature set is enabled.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .swis import SwisClient
from .util import (
    ALERT_SEVERITY,
    NOT_MONITORED_STATUSES,
    UP_STATUSES,
    dimension_value,
    sanitize_key,
    status_name,
    to_number,
)

# report(key, value, dimensions)
Reporter = Callable[[str, float, dict[str, str]], None]

FS_NODES = "nodes"
FS_INTERFACES = "interfaces"
FS_VOLUMES = "volumes"
FS_APPLICATIONS = "applications"
FS_ALERTS = "alerts"


@dataclass(frozen=True)
class EntityQuery:
    """Describes one SWQL entity query and how its columns map to metrics and dimensions."""

    feature_set: str
    entity: str
    alias: str
    id_column: str
    # Path from this entity to its node, used for node filters and custom properties.
    node_path: str
    # SWQL select expression -> result column name
    columns: dict[str, str]
    # result column -> dimension key
    dimensions: dict[str, str]
    # result column -> metric key
    metrics: dict[str, str]
    # prefix for <prefix>.status and <prefix>.up metrics, derived from the Status column
    status_prefix: str
    extra_where: str = ""

    def build_swql(self, node_filter: str = "", custom_properties: tuple[str, ...] = ()) -> str:
        a = self.alias
        select = [f"{expr} AS {name}" for expr, name in self.columns.items()]
        select += [f"{self.node_path}CustomProperties.{cp} AS cp_{cp}" for cp in custom_properties]
        where = []
        if self.extra_where:
            where.append(self.extra_where)
        if node_filter:
            where.append(f"{a}.NodeID IN (SELECT NodeID FROM Orion.Nodes WHERE {node_filter})")
        swql = f"SELECT {', '.join(select)} FROM {self.entity} {a}"
        if where:
            swql += " WHERE " + " AND ".join(f"({w})" for w in where)
        return swql


NODES = EntityQuery(
    feature_set=FS_NODES,
    entity="Orion.Nodes",
    alias="n",
    id_column="n.NodeID",
    node_path="n.",
    columns={
        "n.NodeID": "NodeID",
        "n.Caption": "Caption",
        "n.IPAddress": "IPAddress",
        "n.DNS": "DNS",
        "n.Vendor": "Vendor",
        "n.MachineType": "MachineType",
        "n.ObjectSubType": "PollingMethod",
        "n.Status": "Status",
        "n.CPULoad": "CPULoad",
        "n.PercentMemoryUsed": "PercentMemoryUsed",
        "n.ResponseTime": "ResponseTime",
        "n.PercentLoss": "PercentLoss",
    },
    dimensions={
        "NodeID": "solarwinds.node.id",
        "Caption": "solarwinds.node.name",
        "IPAddress": "solarwinds.node.ip",
        "DNS": "solarwinds.node.dns",
        "Vendor": "solarwinds.node.vendor",
        "MachineType": "solarwinds.node.machine_type",
        "PollingMethod": "solarwinds.node.polling_method",
    },
    metrics={
        "CPULoad": "solarwinds.node.cpu_load",
        "PercentMemoryUsed": "solarwinds.node.memory_used",
        "ResponseTime": "solarwinds.node.response_time",
        "PercentLoss": "solarwinds.node.packet_loss",
    },
    status_prefix="solarwinds.node",
)

INTERFACES = EntityQuery(
    feature_set=FS_INTERFACES,
    entity="Orion.NPM.Interfaces",
    alias="i",
    id_column="i.InterfaceID",
    node_path="i.Node.",
    columns={
        "i.InterfaceID": "InterfaceID",
        "i.Caption": "Caption",
        "i.NodeID": "NodeID",
        "i.Node.Caption": "NodeCaption",
        "i.Node.IPAddress": "NodeIP",
        "i.Status": "Status",
        "i.InBps": "InBps",
        "i.OutBps": "OutBps",
        "i.InPercentUtil": "InPercentUtil",
        "i.OutPercentUtil": "OutPercentUtil",
        "i.InErrorsToday": "InErrorsToday",
        "i.OutErrorsToday": "OutErrorsToday",
        "i.InDiscardsToday": "InDiscardsToday",
        "i.OutDiscardsToday": "OutDiscardsToday",
    },
    dimensions={
        "InterfaceID": "solarwinds.interface.id",
        "Caption": "solarwinds.interface.name",
        "NodeID": "solarwinds.node.id",
        "NodeCaption": "solarwinds.node.name",
        "NodeIP": "solarwinds.node.ip",
    },
    metrics={
        "InBps": "solarwinds.interface.in_bps",
        "OutBps": "solarwinds.interface.out_bps",
        "InPercentUtil": "solarwinds.interface.in_utilization",
        "OutPercentUtil": "solarwinds.interface.out_utilization",
        "InErrorsToday": "solarwinds.interface.in_errors_today",
        "OutErrorsToday": "solarwinds.interface.out_errors_today",
        "InDiscardsToday": "solarwinds.interface.in_discards_today",
        "OutDiscardsToday": "solarwinds.interface.out_discards_today",
    },
    status_prefix="solarwinds.interface",
)

VOLUMES = EntityQuery(
    feature_set=FS_VOLUMES,
    entity="Orion.Volumes",
    alias="v",
    id_column="v.VolumeID",
    node_path="v.Node.",
    columns={
        "v.VolumeID": "VolumeID",
        "v.Caption": "Caption",
        "v.VolumeType": "VolumeType",
        "v.NodeID": "NodeID",
        "v.Node.Caption": "NodeCaption",
        "v.Node.IPAddress": "NodeIP",
        "v.Status": "Status",
        "v.VolumePercentUsed": "VolumePercentUsed",
        "v.VolumeSpaceUsed": "VolumeSpaceUsed",
        "v.VolumeSize": "VolumeSize",
    },
    dimensions={
        "VolumeID": "solarwinds.volume.id",
        "Caption": "solarwinds.volume.name",
        "VolumeType": "solarwinds.volume.type",
        "NodeID": "solarwinds.node.id",
        "NodeCaption": "solarwinds.node.name",
        "NodeIP": "solarwinds.node.ip",
    },
    metrics={
        "VolumePercentUsed": "solarwinds.volume.used_percent",
        "VolumeSpaceUsed": "solarwinds.volume.used_bytes",
        "VolumeSize": "solarwinds.volume.size_bytes",
    },
    status_prefix="solarwinds.volume",
)

APPLICATIONS = EntityQuery(
    feature_set=FS_APPLICATIONS,
    entity="Orion.APM.Application",
    alias="a",
    id_column="a.ApplicationID",
    node_path="a.Node.",
    columns={
        "a.ApplicationID": "ApplicationID",
        "a.Name": "Name",
        "a.NodeID": "NodeID",
        "a.Node.Caption": "NodeCaption",
        "a.Node.IPAddress": "NodeIP",
        "a.Status": "Status",
    },
    dimensions={
        "ApplicationID": "solarwinds.application.id",
        "Name": "solarwinds.application.name",
        "NodeID": "solarwinds.node.id",
        "NodeCaption": "solarwinds.node.name",
        "NodeIP": "solarwinds.node.ip",
    },
    metrics={},
    status_prefix="solarwinds.application",
)

ENTITY_QUERIES: tuple[EntityQuery, ...] = (NODES, INTERFACES, VOLUMES, APPLICATIONS)

ALERT_COUNT_SWQL = (
    "SELECT ac.Severity AS Severity, COUNT(aa.AlertActiveID) AS ActiveCount "
    "FROM Orion.AlertActive aa "
    "INNER JOIN Orion.AlertObjects ao ON aa.AlertObjectID = ao.AlertObjectID "
    "INNER JOIN Orion.AlertConfigurations ac ON ao.AlertID = ac.AlertID "
    "GROUP BY ac.Severity"
)


class MetricCollector:
    def __init__(
        self,
        client: SwisClient,
        report: Reporter,
        base_dimensions: dict[str, str],
        node_filter: str = "",
        custom_properties: tuple[str, ...] = (),
        page_size: int = 5000,
        logger: logging.Logger | None = None,
    ):
        self.client = client
        self.report = report
        self.base_dimensions = base_dimensions
        self.node_filter = node_filter.strip()
        self.custom_properties = custom_properties
        self.page_size = page_size
        self.logger = logger or logging.getLogger(__name__)

    def collect_entities(self, query: EntityQuery) -> int:
        swql = query.build_swql(self.node_filter, self.custom_properties)
        count = 0
        for row in self.client.query_paged(swql, query.id_column, self.page_size):
            self._report_row(query, row)
            count += 1
        return count

    def _report_row(self, query: EntityQuery, row: dict[str, Any]) -> None:
        dims = dict(self.base_dimensions)
        for column, dim_key in query.dimensions.items():
            value = dimension_value(row.get(column))
            if value is not None:
                dims[dim_key] = value
        for cp in self.custom_properties:
            value = dimension_value(row.get(f"cp_{cp}"))
            if value is not None:
                dims[f"solarwinds.node.cp.{sanitize_key(cp)}"] = value

        status = row.get("Status")
        if status is not None:
            try:
                code = int(status)
            except (TypeError, ValueError):
                code = 0
            self.report(
                f"{query.status_prefix}.status", code, {**dims, "solarwinds.status": status_name(code)}
            )
            if code not in NOT_MONITORED_STATUSES:
                self.report(f"{query.status_prefix}.up", 1 if code in UP_STATUSES else 0, dims)

        for column, key in query.metrics.items():
            value = to_number(row.get(column))
            if value is not None:
                self.report(key, value, dims)

    def collect_alert_counts(self) -> None:
        counts = dict.fromkeys(range(5), 0)
        for row in self.client.query(ALERT_COUNT_SWQL):
            try:
                counts[int(row.get("Severity"))] = int(row.get("ActiveCount") or 0)
            except (TypeError, ValueError):
                continue
        for sev, count in counts.items():
            name = ALERT_SEVERITY.get(sev, (str(sev), "INFO"))[0]
            self.report(
                "solarwinds.alerts.active", count, {**self.base_dimensions, "solarwinds.alert.severity": name}
            )
