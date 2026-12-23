# 🛠️ ServiceNow Enterprise Creator (Full-Stack ITSM & CMDB Digital Twin)

<div align="center">
  <h2>🇮🇱 We stand with Israel 🇮🇱</h2>
</div>

A **plug-and-play** automated enterprise simulation engine that turns any fresh ServiceNow Personal Developer Instance (PDI) into a living, breathing, fully cross-linked enterprise IT environment—**running like clockwork out of the box.**

Just enter your instance name, username, and password in GitHub Secrets. **Zero manual setup, zero schema editing, works out of the box on any OOTB PDI.**

---

## 🌟 Everything It Creates & Progresses Automatically

Every run performs a pre-flight health check, idempotently bootstraps your enterprise foundation & CMDB (never duplicating), and progresses full ITIL lifecycles across **20+ ServiceNow tables** with rich, realistic fields and real cross-table relationships:

| Domain | ServiceNow Tables | What Gets Created & Linked |
| --- | --- | --- |
| **Organization & People** | `core_company`, `cmn_location`, `cmn_department`, `sys_user_group`, `sys_user`, `sys_user_grmember` | 4 Companies/Vendors, 4 Sites (with GPS, time zones, addresses), 6 Departments, 6 Assignment Groups + CAB, 12 detailed IT Engineers & VIP Executives (titles, employee numbers, managers, phones, buildings), and verified group memberships |
| **CMDB & Service Topology** | `cmdb_ci_service`, `cmdb_ci_linux_server`, `cmdb_ci_win_server`, `cmdb_ci_db_instance`, `cmdb_ci_netgear`, `cmdb_ci_appl`, `cmdb_rel_ci`, `cmdb_ci_outage` | 6 Business Services, 10 detailed Infrastructure CIs (FQDN, IP, MAC, CPU/RAM/Disk, OS, Serial, Asset Tag, Warranty), live Dependency View relationships (`cmdb_rel_ci`), and Planned/Degradation Service Outages |
| **Change Management** | `change_request`, `change_task`, `task_ci`, `sysapproval_approver` | 15 detailed Normal/Standard/Emergency Change catalogs spanning 3 hours to 5 days, every planning/risk/CAB/schedule field populated, **3 ordered Change Tasks** per change (Planning, Implementation, Verification), Affected CIs, automated CAB approvals, and full lifecycle (**New → Assess → Authorize → Scheduled → Implement → Review → Closed**) |
| **Incident Management** | `incident`, `incident_task` | 12 realistic P1–P4 enterprise Incident templates (Kubernetes, PostgreSQL, SSO/MFA, API Gateway, VPN, ESXi, Veeam, Nexus, SIEM) with full fields (`caller_id`, `cmdb_ci`, `business_service`, `business_impact`, `probable_cause`, `problem_id`, `rfc`, `watch_list`, SLA/durations), child **Incident Tasks**, and multi-step progression (**New → In Progress → On Hold / Resolved → Closed**) |
| **Problem Management** | `problem`, `problem_task` | 8 deep Root Cause Analysis (RCA) & Known Error templates with `workaround`, `cause_notes`, `fix_notes`, linked Incidents/Changes, **2 Problem Tasks** per problem (RCA + Permanent Fix), and full progression (**New → Assess → RCA → Fix in Progress → Resolved → Closed**) |
| **Service Catalog (REQ → RITM → SCTASK)** | `sc_request`, `sc_req_item`, `sc_task` | 10 realistic enterprise Request templates (MacBook Pro, Zero-Trust VPN, Kubernetes Namespace, PostgreSQL Read-Replica, Cloud Sandbox, JetBrains/Copilot License, Data Center Badge, Onboarding Bundle, SSL Cert, Shared Mailbox) creating full **REQ → RITM → 2 Catalog Tasks** chains linked to real `sc_cat_item` records, CIs, prices, and lifecycles |
| **Knowledge Management** | `kb_knowledge` | 6 structured HTML enterprise Runbooks & Known Error articles published automatically to your active Knowledge Base and linked to their CIs |

### Built-In Reliability & Operations Features
- **Dual-Language Catalogs (100% Parity):**
  - **Hebrew Edition (`ServiceNow Creator (Hebrew)`):** Natural Hebrew prose with authentic English IT terminology.
  - **English Edition (`ServiceNow Creator (English)`):** Pure English with zero Hebrew characters.
- **Off-Peak `:17` Hourly Scheduling + DST-Aware Shabbat Pause:** Runs at minute `:17` (avoiding GitHub Actions `:00` drops) Sunday–Thursday, Friday until 13:00 Israel Time, and Saturday from 21:00 Israel Time, enforced in `Asia/Jerusalem` across both winter and summer time.
- **Pre-Flight Health Check & Retries:** Verifies the PDI is awake (detecting hibernating HTML pages immediately) and retries transient 429/5xx/network errors automatically.
- **Executive Run Summary (`GITHUB_STEP_SUMMARY`):** Every run prints a clean Markdown breakdown of records created/progressed across every module plus the live list of currently running Changes.
- **60-Day Anti-Disable Keepalive Commit:** Automatically pushes an empty keepalive commit every 50+ days (`if: always()`) so GitHub never auto-disables the schedule.

---

## 📂 Repository Structure

```text
Create-New-Stuff-in-ServiceNow/
├── .github/workflows/
│   ├── servicenow_creator.yml      # Hebrew edition workflow
│   └── servicenow_creator_en.yml   # English edition workflow
├── servicenow_creator/
│   ├── servicenow_core.py          # Core REST engine, bootstrap, ITSM lifecycles & quotas
│   ├── catalog_he.py               # Hebrew (with English IT terms) enterprise data catalogs
│   ├── catalog_en.py               # Pure-English enterprise data catalogs
│   ├── create_records.py           # Hebrew edition entry point
│   ├── create_records_en.py        # English edition entry point
│   ├── requirements.txt            # Runtime dependencies (requests, pytz)
│   ├── requirements-dev.txt        # Dev/test dependencies (pytest, pyyaml)
│   └── tests/
│       ├── test_records.py         # Full mocked end-to-end & language purity tests
│       └── test_workflows.py       # Workflow YAML & trigger tests
├── LICENSE
└── README.md
```

---

## 🚀 Plug-and-Play Setup (3 Minutes)

### Step 1: Fork the Repository
Click **Fork** at the top right to copy this repository to your GitHub account.

### Step 2: Add Your 3 ServiceNow Secrets
Go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret | Example | Notes |
| --- | --- | --- |
| `SN_INSTANCE` *(or `SN_INSTANCE_URL`)* | `dev12345` or `https://dev12345.service-now.com` | Any format works automatically |
| `SN_USERNAME` | `admin` | Default PDI `admin` user recommended |
| `SN_PASSWORD` | `your_password` | Your ServiceNow instance password |

### Step 3: Enable Workflow Write Permissions & Pick Your Language
1. Go to **Settings → Actions → General → Workflow permissions**, select **Read and write permissions**, and click **Save** *(required for the 50-day keepalive commit)*.
2. Open the **Actions** tab and enable workflows if prompted.
3. Choose which language runs hourly:
   - **Hebrew only:** Leave **ServiceNow Creator (Hebrew)** enabled; open **ServiceNow Creator (English)** → **`...`** → **Disable workflow**.
   - **English only:** Leave **ServiceNow Creator (English)** enabled; open **ServiceNow Creator (Hebrew)** → **`...`** → **Disable workflow**.
   - **Both:** Leave both enabled (they share a concurrency group so they never overlap).
4. Click **Run workflow** once manually to seed your entire enterprise org, CMDB, Knowledge Base, and active ITSM queues immediately!

### Manual Run Modes (`workflow_dispatch`)
When triggering manually via **Run workflow**, you can choose:
- `full` *(default)* — Seeds Org/Users/CMDB/KB (idempotently) and runs all ITSM lifecycles & quotas.
- `bootstrap_only` — Only seeds Organization, Users, Groups, CMDB CIs, Business Services, Relationships, and Knowledge Base.
- `lifecycle_only` — Skips bootstrap and only progresses/creates active Changes, Incidents, Problems, and RITMs.
- `force_run` — Checked by default on manual runs so you can test anytime (including during Shabbat).

---

## 💻 Local Execution & Automated Tests

```bash
pip install -r servicenow_creator/requirements.txt

# Configure via .env (or export SN_INSTANCE, SN_USERNAME, SN_PASSWORD)
cat << 'EOF' > .env
SN_INSTANCE=dev12345
SN_USERNAME=admin
SN_PASSWORD=your_password
EOF

# Run Hebrew edition
python3 servicenow_creator/create_records.py

# Run English edition
python3 servicenow_creator/create_records_en.py

# Run full unit test suite (all REST calls mocked — never touches a live instance)
python3 -m unittest discover -s servicenow_creator/tests -v
```

---

## 🛑 Removing a Shut-Down Instance (Stop All Workflows)

If your ServiceNow instance has been shut down or reclaimed and you want to keep this repository alive without continuing to run workflows for no reason:

1. **Disable both workflows in GitHub Actions:**
   - Go to **Actions** → **ServiceNow Creator (Hebrew)** → **`...`** (top right) → **Disable workflow**.
   - Go to **Actions** → **ServiceNow Creator (English)** → **`...`** (top right) → **Disable workflow**.
   - If any workflow run is currently queued or in progress, open it and click **Cancel workflow**.
2. **Delete the old instance secrets:**
   - Go to **Settings → Secrets and variables → Actions**.
   - Delete `SN_INSTANCE` (or `SN_INSTANCE_URL`), `SN_USERNAME`, and `SN_PASSWORD`.
3. **Optional (in code):** Comment out the `schedule:` blocks in `.github/workflows/servicenow_creator.yml` and `.github/workflows/servicenow_creator_en.yml` if you want extra protection against accidental re-enabling.

## 🔄 Re-Enabling with a New Instance

1. Add your new instance credentials (`SN_INSTANCE` or `SN_INSTANCE_URL`, `SN_USERNAME`, `SN_PASSWORD`) under **Settings → Secrets and variables → Actions**.
2. Go to **Actions**, select **ServiceNow Creator (Hebrew)** and/or **ServiceNow Creator (English)**, and click **Enable workflow**.
3. Click **Run workflow** (`mode: full`) to immediately populate your new PDI from scratch!

---

## 🤝 Contributing
Feel free to open issues or submit pull requests to add new ServiceNow modules, templates, or lifecycle behaviors.
