# SolarWinds Platform (Orion) → Dynatrace extension

A Dynatrace **Extensions 2.0 (Python)** extension that runs on an **Environment ActiveGate** and works with **Dynatrace SaaS and Dynatrace Managed**. It polls the SolarWinds Platform (Orion: NPM, SAM, …) through the **SolarWinds Information Service (SWIS) REST API** using SWQL. Results go to Dynatrace as **metrics** and **logs**. What to collect is chosen in the standard Dynatrace monitoring configuration UI.

**New here? Follow the step-by-step [Setup guide](docs/SETUP_GUIDE.md).**

See [docs/RESEARCH.md](docs/RESEARCH.md) for how SolarWinds data can be accessed (API, SWQL, alternatives) and why this design was chosen.

```
 SolarWinds Platform (Orion)                  Dynatrace SaaS / Managed
 ┌──────────────────────────┐   HTTPS 17774   ┌────────────────────────────────┐
 │ SWIS REST API (SWQL)     │◄────────────────┤ Environment ActiveGate         │
 │  Orion.Nodes, Interfaces │   read-only     │  EEC + this Python extension   │──► Metrics  solarwinds.*
 │  Volumes, APM, Alerts,   │   account       │  (config from the Dynatrace UI)│──► Logs     log.source=solarwinds.*
 │  Events, SysLog, Traps…  │                 └────────────────────────────────┘
 └──────────────────────────┘
```

## What you can select in the UI

| UI section | Options | Sent as |
|---|---|---|
| **Feature sets** (checkboxes) | `nodes`, `interfaces`, `volumes`, `applications` (SAM), `alerts` | Metrics |
| **SolarWinds servers** | One or more SWIS endpoints (host, port 17774, user, password, TLS verification, timeout) | |
| **Polling** | Metric interval (min), log interval (s), page size | |
| **Filters** | SWQL node filter (e.g. `Vendor = 'Cisco'`), node custom properties as dimensions | |
| **Logs** | Alerts (trigger / acknowledge / reset), Events, Syslog, SNMP traps, each with an optional SWQL filter | Logs |
| **Custom SWQL queries** | Any SWQL query, output *Metrics* (value + dimension columns) or *Logs* (content, timestamp, incremental ID column), own interval | Metrics or Logs |

### Metrics

Every metric has the dimension `solarwinds.server` (the configured server name).

| Feature set | Metrics | Main dimensions |
|---|---|---|
| *(always)* | `solarwinds.server.reachable`, `solarwinds.server.poll_duration` | |
| nodes | `solarwinds.node.{status,up,cpu_load,memory_used,response_time,packet_loss}` | `solarwinds.node.{id,name,ip,dns,vendor,machine_type,polling_method}`, `solarwinds.node.cp.<custom property>` |
| interfaces | `solarwinds.interface.{status,up,in_bps,out_bps,in_utilization,out_utilization,in/out_errors_today,in/out_discards_today}` | `solarwinds.interface.{id,name}` + node dims |
| volumes | `solarwinds.volume.{status,up,used_percent,used_bytes,size_bytes}` | `solarwinds.volume.{id,name,type}` + node dims |
| applications | `solarwinds.application.{status,up}` | `solarwinds.application.{id,name}` + node dims |
| alerts | `solarwinds.alerts.active` | `solarwinds.alert.severity` |
| custom query | `<prefix>.<value column>` (default prefix `solarwinds.custom.<query name>`) | `solarwinds.query` + configured dimension columns |

`*.status` is the SolarWinds status code with its name in the `solarwinds.status` dimension. `*.up` is 1 for Up/Warning/Critical and 0 for Down/Unreachable. It is not reported for unmanaged/unknown objects.

### Logs

| `log.source` | Content | Key attributes |
|---|---|---|
| `solarwinds.alerts` | Alert message | `solarwinds.alert.{state,name,severity,acknowledged_by}`, `solarwinds.entity.{name,type,url}`, `solarwinds.node.*` |
| `solarwinds.events` | Event message | `solarwinds.event.{id,type,type_name}`, `solarwinds.node.*` |
| `solarwinds.syslog` | Syslog message | `syslog.{facility,severity,tag}`, `host.name`, `device.address` |
| `solarwinds.traps` | Trap type + varbinds | `snmp.trap.type`, `host.name`, `device.address` |
| `solarwinds.custom` | Content column or row as JSON | `solarwinds.query`, `solarwinds.<column>` |

`loglevel` is derived from the alert severity / syslog severity. Example DQL (SaaS/Grail):

```
fetch logs | filter log.source == "solarwinds.alerts" and solarwinds.alert.state == "TRIGGERED"
```

On Managed (classic Log Monitoring), add the `solarwinds.*` attributes you want to search by under *Settings → Log Monitoring → Log custom attributes*.

## Prerequisites

* Dynatrace SaaS or Managed, version **1.285+**.
* An **Environment ActiveGate** (Linux or Windows) with the Extensions 2.0 module (enabled by default). It needs network access to the SolarWinds server on **TCP 17774**. Put it in an ActiveGate group for HA.
* A SolarWinds web console account with read access (a dedicated read-only account is recommended; SolarWinds *account limitations* are honoured).
* Optional modules: NPM for interfaces, SAM for applications. Missing modules are detected and skipped automatically.

## Build and deploy

```bash
pip install -e ".[dev]"
```

Create a signing CA + developer certificate (once). Keep the CA key safe:

```bash
dt-sdk gencerts
```

Build and sign. This bundles wheels for Linux and Windows ActiveGates on Python 3.10 (older ActiveGates) and 3.14 (current):

```bash
dt-sdk build . -p 3.10 -p 3.14 -e win_amd64
```

The output is `dist/custom_solarwinds-orion-<version>.zip`.

Then, the same steps for SaaS and Managed:

1. **Trust the certificate.** Upload `~/.dynatrace/certificates/ca.pem`:
   * to the Dynatrace **Credential Vault** (type *Public certificate*, scope *Extension validation*), and
   * to every ActiveGate that runs the extension, in its certificates folder (Linux: `/var/lib/dynatrace/remotepluginmodule/agent/conf/certificates/`; Windows: `C:\ProgramData\dynatrace\remotepluginmodule\agent\conf\certificates\`).
2. **Upload the extension**: *Extensions* (SaaS: *Hub → Extensions → Upload custom extension*; Managed: *Settings → Monitored technologies → Custom extensions*). Or use the API:
   ```bash
   dt-sdk upload dist/custom_solarwinds-orion-1.0.0.zip --tenant-url https://<tenant> --api-token <token with extensions.write>
   ```
   Managed tenant URL: `https://<cluster>/e/<environment-id>`.
3. **Activate**: open the extension, choose *Add monitoring configuration*, pick the **ActiveGate group**, select the **feature sets**, add the SolarWinds server(s), and choose logs / filters / custom queries.

Bump `version` in `extension/extension.yaml` for every new upload.

## Custom query examples

Test queries in **SWQL Studio** (from the free [Orion SDK](https://github.com/solarwinds/OrionSDK)) first.

| Purpose | Output | SWQL | Settings |
|---|---|---|---|
| CPU count per node | Metric | `SELECT n.Caption AS Caption, n.CPUCount AS CPUCount FROM Orion.Nodes n` | value `CPUCount`, dims `Caption` |
| SAM component status | Metric | `SELECT c.ComponentID, c.Name, c.Application.Name AS App, c.Status FROM Orion.APM.Component c` | value `Status`, dims `Name,App` |
| Group status | Metric | `SELECT c.Name, c.Status FROM Orion.Container c` | value `Status`, dims `Name` |
| Log Analyzer entries | Log | `SELECT TOP 1000 l.LogEntryID, l.DateTime, l.Message, l.Level FROM Orion.OLM.LogEntry l WHERE l.LogEntryID > @lastId ORDER BY l.LogEntryID` | content `Message`, timestamp `DateTime`, ID `LogEntryID` |
| Alert history | Log | `SELECT TOP 500 h.AlertHistoryID, h.TimeStamp, h.Message FROM Orion.AlertHistory h WHERE h.AlertHistoryID > @lastId ORDER BY h.AlertHistoryID` | content `Message`, timestamp `TimeStamp`, ID `AlertHistoryID` |

With an *Incremental ID column*, the query must contain `> @lastId`. The first run only records the current maximum ID and sends nothing, so always use `TOP`.

## Local development

```bash
pip install -e ".[dev]"
pytest -q
```

Run the extension locally against the bundled mock SWIS server. Start the mock first (user `dynatrace-ro` / `change-me`):

```bash
python tests/mock_swis.py --port 17774 &
```

Create the local secrets file (it is git-ignored):

```bash
cp secrets.example.json secrets.json
```

Run the extension with `activation.json`; it prints metrics and log events to stdout:

```bash
dt-sdk run
```

Project layout:

```
extension/extension.yaml        metrics metadata + feature sets
extension/activationSchema.json the monitoring configuration UI
solarwinds_orion/__main__.py    extension entry point, scheduling, status
solarwinds_orion/swis.py        SWIS REST client (SWQL, paging, auth errors)
solarwinds_orion/metrics.py     built-in metric queries (feature sets)
solarwinds_orion/logs.py        alerts / events / syslog / traps log streams
solarwinds_orion/custom.py      user-defined SWQL queries
tests/                          unit tests + mock SWIS server
docs/SETUP_GUIDE.md             step-by-step setup guide
docs/RESEARCH.md                research and design notes
```

## Known limitations

* The SWQL entity/column names follow the published SWIS schema but are **not yet verified against a live SolarWinds server**. Validate in a lab first; individual column names can differ between SolarWinds versions. A failing collector is reported in the extension status and doesn't stop the others.
* Log checkpoints are kept in memory. Records created while the extension is stopped or moving between ActiveGates are not sent.
* SWIS timestamps without a time zone are treated as UTC (disable *Use SolarWinds timestamps* to use ingest time instead).
* No Dynatrace topology (custom entities) or dashboards yet. All data is dimensioned, so it can be charted and alerted on with metric events / DQL.
* SolarWinds Observability **SaaS** (SWO) is not supported; see `docs/RESEARCH.md` §6.
