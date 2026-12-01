"""A tiny fake SolarWinds Information Service for tests and local `dt-sdk run` simulation.

It is NOT a SWQL engine: it recognises the entity in the FROM clause, honours
'WITH ROWS a TO b' paging and the @lastId/@fromId/@toId parameters, and returns canned rows.

    python tests/mock_swis.py --port 17774          # user dynatrace-ro / password change-me
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

USER, PASSWORD = "dynatrace-ro", "change-me"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f0Z")


class FakeOrion:
    def __init__(self):
        self.lock = threading.Lock()
        self.queries: list[str] = []
        self.nodes = [
            {
                "NodeID": 1,
                "Caption": "core-sw-01",
                "IPAddress": "10.0.0.1",
                "DNS": "core-sw-01.lab",
                "Vendor": "Cisco",
                "MachineType": "Cisco Catalyst 9300",
                "PollingMethod": "SNMP",
                "Status": 1,
                "CPULoad": 23,
                "PercentMemoryUsed": 41.5,
                "ResponseTime": 2,
                "PercentLoss": 0,
                "cp_City": "Singapore",
                "CPUCount": 4,
            },
            {
                "NodeID": 2,
                "Caption": "web-01",
                "IPAddress": "10.0.1.10",
                "DNS": "web-01.lab",
                "Vendor": "Windows",
                "MachineType": "Windows 2022 Server",
                "PollingMethod": "WMI",
                "Status": 3,
                "CPULoad": 91,
                "PercentMemoryUsed": 77.0,
                "ResponseTime": 5,
                "PercentLoss": 0,
                "cp_City": "Sydney",
                "CPUCount": 8,
            },
            {
                "NodeID": 3,
                "Caption": "edge-rtr-02",
                "IPAddress": "10.0.0.2",
                "DNS": None,
                "Vendor": "Juniper",
                "MachineType": "MX204",
                "PollingMethod": "SNMP",
                "Status": 2,
                "CPULoad": -2,
                "PercentMemoryUsed": -2,
                "ResponseTime": -1,
                "PercentLoss": 100,
                "cp_City": None,
                "CPUCount": 2,
            },
        ]
        self.interfaces = [
            {
                "InterfaceID": 10,
                "Caption": "Gi1/0/1 - uplink",
                "NodeID": 1,
                "NodeCaption": "core-sw-01",
                "NodeIP": "10.0.0.1",
                "Status": 1,
                "InBps": 125000000.0,
                "OutBps": 98000000.0,
                "InPercentUtil": 12.5,
                "OutPercentUtil": 9.8,
                "InErrorsToday": 0,
                "OutErrorsToday": 3,
                "InDiscardsToday": 10,
                "OutDiscardsToday": 0,
            },
            {
                "InterfaceID": 11,
                "Caption": "Gi1/0/2",
                "NodeID": 1,
                "NodeCaption": "core-sw-01",
                "NodeIP": "10.0.0.1",
                "Status": 2,
                "InBps": 0,
                "OutBps": 0,
                "InPercentUtil": 0,
                "OutPercentUtil": 0,
                "InErrorsToday": 0,
                "OutErrorsToday": 0,
                "InDiscardsToday": 0,
                "OutDiscardsToday": 0,
            },
        ]
        self.volumes = [
            {
                "VolumeID": 100,
                "Caption": "C:\\ Label:OS",
                "VolumeType": "Fixed Disk",
                "NodeID": 2,
                "NodeCaption": "web-01",
                "NodeIP": "10.0.1.10",
                "Status": 1,
                "VolumePercentUsed": 63.2,
                "VolumeSpaceUsed": 67860000000.0,
                "VolumeSize": 107374182400.0,
            },
        ]
        self.applications = [
            {
                "ApplicationID": 7,
                "Name": "IIS",
                "NodeID": 2,
                "NodeCaption": "web-01",
                "NodeIP": "10.0.1.10",
                "Status": 14,
            },
        ]
        self.alerts = {
            501: {
                "AlertActiveID": 501,
                "TriggeredDateTime": "2026-12-01T01:00:00.0000000Z",
                "TriggeredMessage": "Node edge-rtr-02 is down.",
                "Acknowledged": False,
                "AcknowledgedBy": None,
                "AcknowledgedDateTime": None,
                "AcknowledgedNote": None,
                "AlertObjectID": 9,
                "EntityCaption": "edge-rtr-02",
                "EntityType": "Orion.Nodes",
                "EntityDetailsUrl": "/Orion/View.aspx?NetObject=N:3",
                "RelatedNodeId": 3,
                "RelatedNodeCaption": "edge-rtr-02",
                "AlertID": 1,
                "AlertName": "Node is down",
                "Severity": 2,
            },
        }
        self.events = [
            {
                "EventID": i,
                "EventTime": _now(),
                "Message": f"historic event {i}",
                "EventType": 1,
                "EventTypeName": "Node Down",
                "NetObjectType": "N",
                "NetObjectID": 3,
                "NodeID": 3,
                "NodeCaption": "edge-rtr-02",
                "NodeIP": "10.0.0.2",
                "Acknowledged": False,
            }
            for i in (1, 2)
        ]
        self.syslog = [
            {
                "MessageID": 1,
                "DateTime": _now(),
                "IPAddress": "10.0.0.1",
                "Hostname": "core-sw-01",
                "NodeID": 1,
                "Facility": 23,
                "Severity": 3,
                "Tag": "LINK",
                "Message": "%LINK-3-UPDOWN: Interface Gi1/0/2, changed state to down",
            }
        ]
        self.traps = [
            {
                "TrapID": 1,
                "DateTime": _now(),
                "IPAddress": "10.0.0.1",
                "Hostname": "core-sw-01",
                "NodeID": 1,
                "TrapType": "IF-MIB:linkDown",
                "Tag": "",
            }
        ]
        self.varbinds = [{"TrapID": 1, "OIDName": "ifIndex", "OIDValue": "10102"}]
        self.fail_entities: set[str] = set()

    # Simulate activity so that a long-running `dt-sdk run` shows new log records.
    def tick(self) -> None:
        with self.lock:
            next_event = self.events[-1]["EventID"] + 1
            self.events.append(
                {
                    **self.events[-1],
                    "EventID": next_event,
                    "EventTime": _now(),
                    "Message": f"Node web-01 rebooted (event {next_event})",
                    "EventType": 14,
                    "EventTypeName": "Node Rebooted",
                    "NodeID": 2,
                    "NodeCaption": "web-01",
                }
            )
            next_msg = self.syslog[-1]["MessageID"] + 1
            self.syslog.append(
                {
                    **self.syslog[-1],
                    "MessageID": next_msg,
                    "DateTime": _now(),
                    "Severity": 6,
                    "Message": f"%SYS-6-LOGGINGHOST_STARTSTOP: message {next_msg}",
                }
            )

    def rows_for(self, swql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        entity = re.search(r"\bFROM\s+([\w.]+)", swql, re.IGNORECASE).group(1)
        if entity in self.fail_entities:
            raise LookupError(f"Source entity [{entity}] not found in catalog")
        last_id = params.get("lastId", 0)
        upper = swql.upper()
        with self.lock:
            if entity == "Orion.Nodes" and "MAX(" not in upper:
                return [dict(n) for n in self.nodes]
            if entity == "Orion.NPM.Interfaces":
                return [dict(i) for i in self.interfaces]
            if entity == "Orion.Volumes":
                return [dict(v) for v in self.volumes]
            if entity == "Orion.APM.Application":
                return [dict(a) for a in self.applications]
            if entity == "Orion.AlertActive":
                if "GROUP BY" in upper:
                    counts: dict[int, int] = {}
                    for a in self.alerts.values():
                        counts[a["Severity"]] = counts.get(a["Severity"], 0) + 1
                    return [{"Severity": s, "ActiveCount": c} for s, c in counts.items()]
                return [dict(a) for a in self.alerts.values()]
            tables = {
                "Orion.Events": (self.events, "EventID"),
                "Orion.SysLog": (self.syslog, "MessageID"),
                "Orion.Traps": (self.traps, "TrapID"),
            }
            if entity in tables:
                rows, id_field = tables[entity]
                if "MAX(" in upper:
                    return [{"MaxID": max((r[id_field] for r in rows), default=None)}]
                top = re.search(r"\bTOP\s+(\d+)", swql, re.IGNORECASE)
                selected = [dict(r) for r in rows if r[id_field] > last_id]
                return selected[: int(top.group(1))] if top else selected
            if entity == "Orion.TrapVarbinds":
                return [dict(v) for v in self.varbinds if params["fromId"] <= v["TrapID"] <= params["toId"]]
        return []

    def query(self, swql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        self.queries.append(swql)
        rows = self.rows_for(swql, params)
        paging = re.search(r"WITH ROWS\s+(\d+)\s+TO\s+(\d+)", swql, re.IGNORECASE)
        if paging:
            start, end = int(paging.group(1)), int(paging.group(2))
            rows = rows[start - 1 : end]
        return rows


def make_handler(orion: FakeOrion):
    expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep test output quiet
            pass

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802
            if self.headers.get("Authorization") != expected:
                self._send(401, {"Message": "Login failed"})
                return
            if self.path != "/SolarWinds/InformationService/v3/Json/Query":
                self._send(404, {"Message": "Not found"})
                return
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            try:
                rows = orion.query(body["query"], body.get("parameters") or {})
            except LookupError as e:
                self._send(400, {"Message": str(e)})
                return
            self._send(200, {"results": rows})

    return Handler


def start(port: int = 0) -> tuple[ThreadingHTTPServer, FakeOrion]:
    orion = FakeOrion()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(orion))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, orion


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=17774)
    parser.add_argument("--tick", type=int, default=20, help="seconds between simulated new events")
    args = parser.parse_args()
    srv, fake = start(args.port)
    print(f"Mock SWIS listening on http://127.0.0.1:{srv.server_port} (user {USER} / password {PASSWORD})")
    import time

    while True:
        time.sleep(args.tick)
        fake.tick()
