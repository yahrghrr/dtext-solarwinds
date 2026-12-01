from __future__ import annotations

import json
from pathlib import Path

import pytest

from solarwinds_orion.custom import CustomQuery
from solarwinds_orion.logs import AlertStream, EventLogStream, SyslogStream, TrapStream
from solarwinds_orion.metrics import INTERFACES, NODES, MetricCollector
from solarwinds_orion.swis import SwisClient, SwisError, build_base_url
from solarwinds_orion.util import parse_swis_datetime, sanitize_key, to_number
from tests import mock_swis

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def swis():
    server, orion = mock_swis.start()
    client = SwisClient(f"http://127.0.0.1:{server.server_port}", mock_swis.USER, mock_swis.PASSWORD)
    yield client, orion
    client.close()
    server.shutdown()


class Recorder:
    def __init__(self):
        self.metrics: list[tuple[str, float, dict[str, str]]] = []
        self.logs: list[dict] = []

    def report(self, key, value, dims):
        self.metrics.append((key, value, dims))

    def sink(self, events):
        self.logs.extend(events)

    def find(self, key, **dims):
        return [m for m in self.metrics if m[0] == key and all(m[2].get(k) == v for k, v in dims.items())]


# --- helpers -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "port", "expected"),
    [
        ("orion", 17774, "https://orion:17774"),
        ("orion.example.com:443", 17774, "https://orion.example.com:443"),
        ("https://orion/", None, "https://orion:17774"),
        ("http://127.0.0.1", 8080, "http://127.0.0.1:8080"),
        ("[fe80::1]", 17774, "https://[fe80::1]:17774"),
    ],
)
def test_build_base_url(host, port, expected):
    assert build_base_url(host, port) == expected


def test_value_helpers():
    assert to_number(-2) is None  # SolarWinds 'no data'
    assert to_number("12.5") == 12.5
    assert to_number(True) is None
    assert sanitize_key("In Bps!") == "in_bps"
    assert sanitize_key("1abc") == "x1abc"
    ts = parse_swis_datetime("2026-12-01T02:03:04.1234567Z")
    assert ts.isoformat() == "2026-12-01T02:03:04.123456+00:00"
    assert parse_swis_datetime("2026-12-01T02:03:04").tzinfo is not None
    assert parse_swis_datetime("garbage") is None


# --- SWIS client --------------------------------------------------------------------------------


def test_auth_error(swis):
    client, _ = swis
    bad = SwisClient(client.base_url, "x", "y")
    with pytest.raises(SwisError) as err:
        bad.test_connection()
    assert err.value.is_auth_error


def test_paging(swis):
    client, orion = swis
    rows = list(client.query_paged("SELECT n.NodeID AS NodeID FROM Orion.Nodes n", "n.NodeID", page_size=2))
    assert [r["NodeID"] for r in rows] == [1, 2, 3]
    assert sum("WITH ROWS" in q for q in orion.queries) == 2


# --- metrics ------------------------------------------------------------------------------------


def test_node_metrics(swis):
    client, _ = swis
    rec = Recorder()
    collector = MetricCollector(client, rec.report, {"solarwinds.server": "lab"}, custom_properties=("City",))
    assert collector.collect_entities(NODES) == 3

    cpu = rec.find("solarwinds.node.cpu_load", **{"solarwinds.node.name": "web-01"})
    assert cpu[0][1] == 91
    assert cpu[0][2]["solarwinds.server"] == "lab"
    assert cpu[0][2]["solarwinds.node.cp.city"] == "Sydney"
    # -2 means "no data" in SolarWinds and must not be reported
    assert not rec.find("solarwinds.node.cpu_load", **{"solarwinds.node.name": "edge-rtr-02"})
    assert rec.find("solarwinds.node.up", **{"solarwinds.node.name": "edge-rtr-02"})[0][1] == 0
    status = rec.find("solarwinds.node.status", **{"solarwinds.node.name": "web-01"})[0]
    assert status[1] == 3 and status[2]["solarwinds.status"] == "Warning"


def test_node_filter_and_custom_properties_in_swql():
    swql = INTERFACES.build_swql("Vendor = 'Cisco'", ("City",))
    assert "i.Node.CustomProperties.City AS cp_City" in swql
    assert "WHERE (i.NodeID IN (SELECT NodeID FROM Orion.Nodes WHERE Vendor = 'Cisco'))" in swql


def test_alert_counts(swis):
    client, _ = swis
    rec = Recorder()
    MetricCollector(client, rec.report, {}).collect_alert_counts()
    by_sev = {m[2]["solarwinds.alert.severity"]: m[1] for m in rec.metrics}
    assert by_sev == {"Informational": 0, "Warning": 0, "Critical": 1, "Serious": 0, "Notice": 0}


# --- logs ---------------------------------------------------------------------------------------


def test_incremental_streams_only_send_new_records(swis):
    client, orion = swis
    rec = Recorder()
    streams = [
        cls(client, rec.sink, {"solarwinds.server": "lab"})
        for cls in (EventLogStream, SyslogStream, TrapStream)
    ]
    for s in streams:
        assert s.poll() == 0  # baseline, history is not sent
    orion.tick()  # one new event and one new syslog message
    orion.traps.append({**orion.traps[0], "TrapID": 2})
    orion.varbinds.append({"TrapID": 2, "OIDName": "ifIndex", "OIDValue": "7"})
    assert [s.poll() for s in streams] == [1, 1, 1]
    assert [s.poll() for s in streams] == [0, 0, 0]

    event, syslog, trap = rec.logs
    assert event["log.source"] == "solarwinds.events"
    assert event["solarwinds.event.id"] == "3"
    assert event["solarwinds.node.name"] == "web-01"
    assert event["solarwinds.server"] == "lab"
    assert event["timestamp"].endswith("Z")
    assert syslog["loglevel"] == "INFO" and syslog["host.name"] == "core-sw-01"
    assert trap["content"] == "IF-MIB:linkDown | ifIndex=7"


def test_stream_filter_is_applied(swis):
    client, orion = swis
    stream = EventLogStream(client, lambda _e: None, {}, swql_filter="e.EventType = 1", max_records=5)
    stream.poll()
    stream.poll()
    assert "WHERE e.EventID > @lastId AND (e.EventType = 1) ORDER BY e.EventID" in orion.queries[-1]
    assert "TOP 5" in orion.queries[-1]


def test_alert_lifecycle(swis):
    client, orion = swis
    rec = Recorder()
    stream = AlertStream(client, rec.sink, {}, web_console_url="https://orion.example.com/")
    assert stream.poll() == 0  # already active at start, not sent by default

    new = {
        **orion.alerts[501],
        "AlertActiveID": 502,
        "Severity": 1,
        "AlertName": "High CPU",
        "TriggeredMessage": "CPU on web-01 is 91%",
        "EntityCaption": "web-01",
    }
    orion.alerts[502] = new
    assert stream.poll() == 1
    triggered = rec.logs[-1]
    assert triggered["solarwinds.alert.state"] == "TRIGGERED"
    assert triggered["loglevel"] == "WARN"
    assert triggered["solarwinds.entity.url"] == "https://orion.example.com/Orion/View.aspx?NetObject=N:3"

    orion.alerts[502] = {**new, "Acknowledged": True, "AcknowledgedBy": "ops"}
    assert stream.poll() == 1
    assert rec.logs[-1]["solarwinds.alert.state"] == "ACKNOWLEDGED"

    del orion.alerts[502]
    assert stream.poll() == 1
    assert rec.logs[-1]["solarwinds.alert.state"] == "RESET"
    assert rec.logs[-1]["content"].startswith("[RESET]")


def test_alerts_send_existing(swis):
    client, _ = swis
    rec = Recorder()
    assert AlertStream(client, rec.sink, {}, send_existing_on_start=True).poll() == 1
    assert rec.logs[0]["loglevel"] == "ERROR"


# --- custom queries -----------------------------------------------------------------------------


def test_custom_metric_query(swis):
    client, _ = swis
    rec = Recorder()
    q = CustomQuery(
        {
            "name": "CPU count",
            "swql": "SELECT n.Caption, n.CPUCount FROM Orion.Nodes n",
            "valueColumns": "cpucount",
            "dimensionColumns": "Caption",
        },
        client,
        rec.report,
        rec.sink,
        {"solarwinds.server": "lab"},
    )
    assert q.run() == 3
    key, value, dims = rec.metrics[0]
    assert key == "solarwinds.custom.cpu_count.cpucount"
    assert value == 4
    assert dims == {"solarwinds.server": "lab", "solarwinds.query": "CPU count", "caption": "core-sw-01"}


def test_custom_log_query_incremental(swis):
    client, orion = swis
    rec = Recorder()
    q = CustomQuery(
        {
            "name": "events",
            "outputType": "LOG",
            "contentColumn": "Message",
            "timestampColumn": "EventTime",
            "idColumn": "EventID",
            "swql": "SELECT TOP 100 EventID, EventTime, Message FROM Orion.Events "
            "WHERE EventID > @lastId ORDER BY EventID",
        },
        client,
        rec.report,
        rec.sink,
        {},
    )
    assert q.run() == 0
    orion.tick()
    assert q.run() == 1
    assert rec.logs[0]["content"].startswith("Node web-01 rebooted")
    assert rec.logs[0]["solarwinds.eventid"] == "3"
    assert q.run() == 0


def test_custom_query_validation(swis):
    client, _ = swis
    with pytest.raises(ValueError, match="value columns"):
        CustomQuery({"name": "x", "swql": "SELECT 1"}, client, None, None, {})
    with pytest.raises(ValueError, match="@lastId"):
        CustomQuery(
            {"name": "x", "swql": "SELECT 1", "outputType": "LOG", "idColumn": "ID"}, client, None, None, {}
        )


# --- packaging consistency ----------------------------------------------------------------------


def test_extension_yaml_and_schema_are_consistent():
    yaml = pytest.importorskip("yaml")
    ext = yaml.safe_load((ROOT / "extension" / "extension.yaml").read_text())
    declared = {m["key"] for m in ext["metrics"]}
    in_feature_sets = {m["key"] for fs in ext["python"]["featureSets"] for m in fs["metrics"]}
    assert in_feature_sets <= declared

    from solarwinds_orion.metrics import ENTITY_QUERIES

    produced = {"solarwinds.alerts.active", "solarwinds.server.reachable", "solarwinds.server.poll_duration"}
    for q in ENTITY_QUERIES:
        produced |= set(q.metrics.values()) | {f"{q.status_prefix}.status", f"{q.status_prefix}.up"}
    assert produced == declared
    assert {q.feature_set for q in ENTITY_QUERIES} | {"alerts"} == {
        fs["featureSet"] for fs in ext["python"]["featureSets"]
    }

    schema = json.loads((ROOT / "extension" / "activationSchema.json").read_text())
    remote = schema["types"]["pythonRemote"]["properties"]
    assert set(remote) == {"endpoints", "polling", "filters", "logs", "customQueries"}
    # every $ref must resolve
    refs = []

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                refs.append(node["$ref"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    for ref in refs:
        _, section, name = ref.split("/")
        assert name in schema[section], ref
