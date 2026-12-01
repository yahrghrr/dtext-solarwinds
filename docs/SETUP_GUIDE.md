# Setup guide: SolarWinds → Dynatrace extension

A step-by-step guide from zero to SolarWinds data in Dynatrace. Each step says **who** usually does it and **where**. The steps are the same for **Dynatrace SaaS** and **Dynatrace Managed** unless marked otherwise.

**Time needed:** about 1 hour the first time.

---

## Before you start: checklist

| # | You need | Why |
|---|---|---|
| 1 | Dynatrace SaaS or Managed, **version 1.285 or newer** | Python extensions need it |
| 2 | Admin rights in Dynatrace (to upload extensions and create API tokens) | To install the extension |
| 3 | An **Environment ActiveGate** (Linux or Windows) | This is where the extension runs |
| 4 | Network: ActiveGate → SolarWinds server on **TCP 17774** | That is the SolarWinds API port |
| 5 | Admin rights in the SolarWinds web console | To create a read-only account |
| 6 | A workstation with **Python 3.10+** and **git** | To build the extension package |

---

## Step 1: Create a read-only account in SolarWinds

*Who: SolarWinds admin. Where: SolarWinds web console.*

1. Log in to the SolarWinds web console.
2. Go to **Settings → All Settings → Manage Accounts → Add New Account**.
3. Choose **SolarWinds individual account** (or a Windows/AD account if you prefer).
4. Name it, for example, `dynatrace-ro`, and set a strong password.
5. Leave all admin rights **off** (no "Allow Administrator Rights", no "Allow Node Management"). Read-only is enough.
6. *Optional:* use **Account Limitations** to restrict which nodes this account can see. The extension will only see those nodes.
7. Save.

## Step 2: Check the network path

*Who: network / ActiveGate admin. Where: ActiveGate host.*

From the ActiveGate host, test that the SolarWinds API answers. Replace the host name, user and password.

**Linux ActiveGate:**

```bash
curl -k -u 'dynatrace-ro:PASSWORD' -H "Content-Type: application/json" -d '{"query":"SELECT TOP 1 NodeID, Caption FROM Orion.Nodes"}' https://SOLARWINDS-HOST:17774/SolarWinds/InformationService/v3/Json/Query
```

**Windows ActiveGate (PowerShell):**

```powershell
curl.exe -k -u "dynatrace-ro:PASSWORD" -H "Content-Type: application/json" -d '{\"query\":\"SELECT TOP 1 NodeID, Caption FROM Orion.Nodes\"}' https://SOLARWINDS-HOST:17774/SolarWinds/InformationService/v3/Json/Query
```

| You see | Meaning |
|---|---|
| `{"results":[{"NodeID":1,"Caption":"..."}]}` | ✅ All good, continue |
| Timeout / connection refused | ❌ Firewall: open TCP 17774 from the ActiveGate to SolarWinds |
| HTTP 401 / "Login failed" | ❌ Wrong user name or password |

## Step 3: Build the extension package

*Who: whoever deploys the extension. Where: your workstation.*

1. Get the code and install the build tools:

   ```bash
   git clone https://github.com/yahrghrr/dtext-solarwinds.git
   ```

   ```bash
   cd dtext-solarwinds
   ```

   ```bash
   pip install -e ".[dev]"
   ```

2. Create your signing certificates. You only do this **once**. Press Enter to accept the defaults:

   ```bash
   dt-sdk gencerts
   ```

   This creates the files in `~/.dynatrace/certificates/` (on Windows: `C:\Users\<you>\.dynatrace\certificates\`):
   * `ca.pem`: the public certificate. You upload it in Steps 4 and 5.
   * `ca.key` and `developer.pem`: private keys. **Keep them safe and never share them.** You need them again to build future versions.

3. Build the package:

   ```bash
   dt-sdk build . -p 3.10 -p 3.14 -e win_amd64
   ```

   The result is `dist/custom_solarwinds-orion-1.0.0.zip`. This is the file you upload to Dynatrace.

## Step 4: Tell Dynatrace to trust your certificate

*Who: Dynatrace admin. Where: Dynatrace web UI.*

1. Open **Credential Vault**: search "Credential vault" in the Dynatrace menu.
2. Click **Add new credential**.
3. Set:
   * **Credential type:** *Public certificate*
   * **Credential scope:** *Extension validation*
   * **Name:** `SolarWinds extension CA`
4. Upload or paste the contents of **`ca.pem`**.
5. Save.

## Step 5: Tell the ActiveGate to trust your certificate

*Who: ActiveGate admin. Where: every ActiveGate that will run the extension.*

Copy **`ca.pem`** into the ActiveGate's certificate folder (create the folder if it doesn't exist):

| ActiveGate OS | Folder |
|---|---|
| Linux | `/var/lib/dynatrace/remotepluginmodule/agent/conf/certificates/` |
| Windows | `C:\ProgramData\dynatrace\remotepluginmodule\agent\conf\certificates\` |

No restart is needed.

## Step 6: Put the ActiveGate in a group

*Who: Dynatrace admin. Where: Dynatrace web UI.*

The extension is assigned to an **ActiveGate group**, not to a single ActiveGate.

1. Go to **Deployment Status → ActiveGates** and open your ActiveGate.
2. Check its **ActiveGate group**. If it has none, set a group (for example `solarwinds`) in the ActiveGate's `custom.properties` file:

   ```
   [collector]
   group = solarwinds
   ```

   Then restart the ActiveGate service.
3. Make sure the **Extensions 2.0** module shows as enabled. It is on by default for Environment ActiveGates.

> **Tip:** put 2 ActiveGates in the same group for high availability. If one fails, the other takes over.

## Step 7: Upload the extension

*Who: Dynatrace admin. Where: Dynatrace web UI.*

Pick **one** way:

**Option A: through the UI**
* **SaaS:** **Hub → Manage** (or **Extensions**) → **Upload custom Extension 2.0**, then select the zip from Step 3.
* **Managed:** **Settings → Monitored technologies → Custom extensions → Upload custom Extension 2.0**, then select the zip.

**Option B: from the command line**

1. In Dynatrace, create an **API token** (**Access tokens → Generate new token**) with the scope **`extensions.write`** (add `extensions.read` too).
2. Upload:

   ```bash
   dt-sdk upload dist/custom_solarwinds-orion-1.0.0.zip --tenant-url https://YOUR-TENANT --api-token YOUR-TOKEN
   ```

   | Deployment | Tenant URL looks like |
   |---|---|
   | SaaS | `https://abc12345.live.dynatrace.com` |
   | Managed | `https://your-cluster/e/ENVIRONMENT-ID` |

If the upload says the **signature is invalid**, Step 4 is missing or used the wrong file.

## Step 8: Configure what to collect

*Who: Dynatrace admin. Where: Dynatrace web UI.*

1. Open the uploaded extension **`custom:solarwinds-orion`** (in **Extensions**, or **Settings → Monitored technologies → Custom extensions** on Managed).
2. Click **Add monitoring configuration**.
3. **Choose the ActiveGate group** from Step 6.
4. **Feature sets:** tick the metric groups you want:

   | Tick | You get |
   |---|---|
   | `nodes` | Node status, CPU, memory, response time, packet loss |
   | `interfaces` | Interface status, traffic, utilisation, errors (needs SolarWinds NPM) |
   | `volumes` | Disk usage |
   | `applications` | SAM application status (needs SolarWinds SAM) |
   | `alerts` | Number of active alerts by severity |

5. **SolarWinds servers:** click **Add SolarWinds server** and fill in:
   * **Name:** a friendly label, e.g. `SolarWinds-Prod`
   * **Host:** the SolarWinds server name (same as in Step 2)
   * **SWIS port:** `17774`
   * **User / Password:** the account from Step 1
   * **Verify TLS certificate:** leave **off** unless your SolarWinds server has a trusted certificate
6. **Logs:** switch on what you want sent to Dynatrace Logs:
   * **Forward alerts** (on by default): an entry when an alert triggers, is acknowledged, or clears
   * **Forward events:** the SolarWinds event log
   * **Forward syslog** / **Forward SNMP traps:** messages stored in SolarWinds
7. *Optional:* **Filters**
   * **Node filter:** only monitor some nodes, e.g. `Vendor = 'Cisco'`
   * **Node custom properties:** e.g. `City`, `Department`, added as dimensions on the metrics
8. *Optional:* **Custom SWQL queries:** for any other SolarWinds data. See the examples in the [README](../README.md#custom-query-examples).
9. Click **Save / Activate**.

## Step 9: Check that data arrives

*Wait 2–3 minutes after activating.*

1. **Extension status:** open the extension. The monitoring configuration should show **OK** (green).
   * `AUTHENTICATION_ERROR`: wrong SolarWinds user name or password (Step 1)
   * `DEVICE_CONNECTION_ERROR`: the ActiveGate can't reach SolarWinds (Step 2)
   * `WARNING`: some data types failed. The message says which; often a SolarWinds module isn't installed.
2. **Metrics:** open **Data Explorer** (or a Notebook on SaaS) and search for `solarwinds.`. Start with `solarwinds.server.reachable`, which should be `1`.
3. **Logs:**
   * **SaaS (Grail):** in a Notebook or Logs, run:

     ```
     fetch logs | filter startsWith(log.source, "solarwinds")
     ```

   * **Managed:** go to **Logs** and filter on `log.source` = `solarwinds.alerts` (or `.events`, `.syslog`, `.traps`).

   With only alerts enabled, you see logs only after a **new** alert triggers. Alerts already active at start-up are skipped unless you turn on *Send alerts already active at start-up*.

## Step 10 (optional): Make it useful

* **Alerting:** create a **metric event** on `solarwinds.node.up` = 0 to get a Dynatrace problem when a node goes down. Do the same with `solarwinds.interface.up` or `solarwinds.volume.used_percent` > 90.
* **Dashboards:** chart `solarwinds.node.cpu_load` and `solarwinds.interface.in_utilization`, split by `solarwinds.node.name`.
* **Managed only:** to filter logs by SolarWinds fields, add attributes such as `solarwinds.alert.name`, `solarwinds.alert.severity` and `solarwinds.node.name` under **Settings → Log Monitoring → Log custom attributes**.

---

## Updating to a new version

1. Change `version:` in `extension/extension.yaml` (e.g. `1.0.0` → `1.0.1`). Dynatrace refuses a version it already has.
2. Repeat **Step 3.3** (build) and **Step 7** (upload). Use the **same** certificates, so don't repeat Steps 4–5.
3. In the extension page, switch the active version to the new one. Your configuration is kept.

## Troubleshooting

| Problem | Fix |
|---|---|
| Upload fails: invalid signature | `ca.pem` not in the Credential Vault (Step 4) |
| Status error mentions a certificate / signature on the ActiveGate | `ca.pem` not on the ActiveGate (Step 5) |
| ActiveGate group not listed in Step 8 | ActiveGate has no group, or Extensions 2.0 is disabled (Step 6) |
| `AUTHENTICATION_ERROR` | Check the SolarWinds account; test with the `curl` command from Step 2 |
| `DEVICE_CONNECTION_ERROR` / timeout | Firewall between ActiveGate and SolarWinds on TCP 17774 |
| Interfaces or applications missing | SolarWinds NPM / SAM not installed. The extension skips them automatically |
| Metrics arrive but no logs | Only *new* records are sent after start. Trigger a test alert in SolarWinds |
| Too many logs | Add an SWQL filter for the log type, e.g. syslog filter `s.SysLogSeverity <= 4` (warnings and worse) |
| Need more detail | ActiveGate extension logs: Linux `/var/lib/dynatrace/remotepluginmodule/log/extensions/datasources/`, Windows `C:\ProgramData\dynatrace\remotepluginmodule\log\extensions\datasources\` |
