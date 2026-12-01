# Research: getting data out of SolarWinds and into Dynatrace

## 1. Which "SolarWinds"?

SolarWinds sells two observability products with completely different data access:

| Product | Where it runs | Data access | Covered by this extension |
|---|---|---|---|
| **SolarWinds Platform** (formerly *Orion*; NPM, SAM, SRM, VMAN, NCM, IPAM, UDT, Log Analyzer, …; also sold as *Hybrid Cloud Observability*, HCO) | On-premises, Windows + SQL Server | **SWIS REST API + SWQL** (also SNMP/syslog forwarding, direct SQL) | **Yes** |
| **SolarWinds Observability SaaS** (SWO, formerly AppOptics/Papertrail/Pingdom) | SolarWinds cloud | Public REST API (`https://api.<dc>.cloud.solarwinds.com/v1/...`, API token) for entities, metrics and logs | No (see §6) |

Most enterprises that ask for "SolarWinds data" mean the on-prem SolarWinds Platform, so that is what we built for.

## 2. Options to tap SolarWinds Platform data

| Option | How | Pros | Cons | Verdict |
|---|---|---|---|---|
| **SWIS REST API (SWQL)** | `POST https://<server>:17774/SolarWinds/InformationService/v3/Json/Query` with `{"query": "<SWQL>", "parameters": {...}}`, HTTP Basic auth with an Orion web console account | Official, supported, read-only, works for every module, respects Orion account limitations, no DB credentials needed, paging (`WITH ROWS`), parameters (`@x`) | Data is "current value" for most entities (poll results, not raw time series). History needs `Orion.*Statistics` tables | **Chosen** |
| SWIS SOAP / Orion SDK (PowerShell `SwisPowerShell`, Python `orionsdk`) | Same service, different client libraries | Convenient for scripting | `orionsdk` is a thin wrapper over the same REST call; adding a dependency doesn't help | Not needed; we call REST directly |
| Direct SQL against the Orion database | ODBC to `SolarWindsOrion` DB | Fast, full history | Unsupported schema that changes between versions, needs DB credentials and firewall to SQL Server, bypasses account limitations | Rejected |
| SolarWinds alert actions (send HTTP request / syslog / SNMP trap) | Configure an alert action that POSTs to Dynatrace's Log/Event API | Push, real-time | Must edit every alert definition in SolarWinds; one-way, alerts only | Complementary: works alongside this extension if push is needed |
| Syslog/trap forwarding | Point devices (or SolarWinds) at a Dynatrace syslog/SNMP trap ingest | Real-time | Raw device data only, not SolarWinds' enriched view | Complementary |
| Scraping the web console | — | — | Fragile | Rejected |

### SWIS details relevant for the design

* **Endpoint**: every SolarWinds main polling engine (and Additional Web Server / Additional Polling Engine) runs SWIS. REST/JSON listens on **TCP 17774** (SWIS v3). The default certificate is self-signed, hence the "Verify TLS certificate" option.
* **Auth**: HTTP Basic with any SolarWinds Platform web console account (local or AD `DOMAIN\user`). A dedicated read-only account is sufficient; account *limitations* (e.g. restrict to a group/vendor) are honoured by SWIS, which is a convenient second filtering layer.
* **SWQL**: SQL-like, read-only. Supports `TOP`, `WHERE`, `JOIN`, `GROUP BY`, sub-queries in `IN (...)`, parameters (`@lastId`), navigation properties (`i.Node.Caption`, `n.CustomProperties.City`) and paging (`ORDER BY x WITH ROWS 1 TO 5000`).
* **Tooling**: *SWQL Studio* (part of the free Orion SDK on GitHub, `solarwinds/OrionSDK`) to explore entities and test queries before pasting them into the custom-query UI.
* **Conventions**: SolarWinds returns `-1`/`-2` for "no data" on statistic columns. Status values are the shared `Orion.StatusInfo` codes (1 Up, 2 Down, 3 Warning, 9 Unmanaged, 12 Unreachable, 14 Critical, …).

### Useful SWIS entities

| Data | Entity | Notes |
|---|---|---|
| Nodes (status, CPU, memory, latency, loss) | `Orion.Nodes` | Current values from the last poll |
| Interfaces (traffic, utilisation, errors) | `Orion.NPM.Interfaces` | Requires NPM |
| Volumes | `Orion.Volumes` | |
| SAM applications | `Orion.APM.Application` | Requires SAM |
| Active alerts | `Orion.AlertActive` + `Orion.AlertObjects` + `Orion.AlertConfigurations` | |
| Alert history | `Orion.AlertHistory` | Usable through a custom query |
| Event log | `Orion.Events` + `Orion.EventTypes` | Monotonic `EventID` |
| Syslog / traps (legacy viewers) | `Orion.SysLog`, `Orion.Traps`, `Orion.TrapVarbinds` | Monotonic IDs |
| Log Analyzer (2020.2+) | `Orion.OLM.LogEntry` | Use a custom query (log output, incremental ID) |
| Historical statistics | `Orion.CPULoad`, `Orion.ResponseTime`, `Orion.NPM.InterfaceTraffic`, … | Use a custom query if needed |
| Containers/groups | `Orion.Container`, `Orion.ContainerMembers` | Custom query |
| UDT / IPAM / NCM / VNQM / SRM / VMAN | `Orion.UDT.*`, `IPAM.*`, `NCM.*`, `Orion.IpSla.*`, `Orion.SRM.*`, `Orion.VIM.*` | Custom query |

## 3. Dynatrace side: how the extension is delivered

* **Framework**: Dynatrace **Extensions 2.0, Python data source** (`dt-extensions-sdk`). The same signed extension package runs on **Dynatrace SaaS and Dynatrace Managed** (Managed/SaaS version ≥ 1.285 for Python extensions). The configuration UI comes from the extension's `activationSchema.json` and is rendered natively by Dynatrace in both deployments (*Extensions → SolarWinds → Add monitoring configuration*). No separate UI app needed, and it works on Managed, which has no AppEngine.
* **Where it runs**: *remote* activation on an **Environment ActiveGate group** with the *Extensions 2.0* module enabled (on by default for environment ActiveGates). The ActiveGate needs network access to SolarWinds on TCP 17774; nothing is installed on the SolarWinds server.
* **Selecting what to collect** (in the Dynatrace UI):
  * **Feature sets** (standard Dynatrace checkboxes) choose metric groups: `nodes`, `interfaces`, `volumes`, `applications`, `alerts`.
  * **Logs** section toggles alerts / events / syslog / traps forwarding, each with an optional SWQL filter.
  * **Filters**: SWQL node filter and node custom properties to use as dimensions.
  * **Custom SWQL queries**: any query, sent as metrics or logs, with its own interval.
* **Delivery**:
  * Metrics → `report_metric` → EEC → Metrics API (MINT). Metric metadata (units, names) is declared in `extension.yaml`.
  * Logs → `report_log_events` → EEC → Log ingest. Works with Grail (SaaS) and with classic Log Monitoring (Managed). On classic log storage, add `solarwinds.*` attributes as *log custom attributes* to make them searchable.

## 4. Alternatives considered on the Dynatrace side

| Option | Why not |
|---|---|
| Dynatrace App (AppEngine) with a custom UI | SaaS-only (not available on Managed), and still needs something on-prem to reach SolarWinds |
| OneAgent / local extension on the SolarWinds server | Requires installing on the SolarWinds server; remote ActiveGate polling is less intrusive |
| Standalone script pushing to Metrics/Log APIs | No central config UI, no lifecycle/HA management, token handling in scripts |
| Extensions 2.0 *SQL* data source against the Orion DB | Couples to an unsupported DB schema; see §2 |

## 5. Design decisions

* **Status as metrics**: `*.status` carries the raw code plus a `solarwinds.status` name dimension; `*.up` is a clean 0/1 availability signal for alerting (not reported for unmanaged/unknown objects to avoid false alerts).
* **Incremental logs** use the monotonically increasing ID of each table (`EventID`, `MessageID`, `TrapID`) as a checkpoint, not timestamps. That avoids clock-skew and time zone issues. On start the checkpoint is the current max ID, so a restart doesn't replay history. Records created while the extension is stopped are not sent.
* **Alerts** are diffed against the previous poll to produce `TRIGGERED`, `ACKNOWLEDGED` and `RESET` records, plus an `solarwinds.alerts.active` gauge by severity.
* **Missing modules** (e.g. no SAM licence) make SWIS answer "entity not found in catalog"; that collector is then disabled for the server and the others keep running.
* **Large estates**: entity queries are paged (`WITH ROWS`) and the node filter is applied server-side in SWQL.

## 6. SolarWinds Observability SaaS (future option)

SWO exposes a REST API (`/v1/entities`, `/v1/metrics/{name}/measurements`, `/v1/logs`) authenticated with an API token. Supporting it would mean a second endpoint type in `activationSchema.json` with a different client (`swo.py`) feeding the same reporters. The metric/log mapping layer in this repo is client-agnostic, so this can be added without restructuring.
