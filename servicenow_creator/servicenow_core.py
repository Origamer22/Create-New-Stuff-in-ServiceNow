"""
Shared ServiceNow Enterprise Digital Twin & Full-ITSM Simulation Engine.

All REST API calls, pre-flight health checks, retries, idempotent organization
and CMDB seeding, Knowledge Base publishing, and end-to-end ITIL lifecycle
progression live here:
- Organization & People: Companies, Locations, Departments, Groups, Users, Group Memberships
- CMDB & Service Mapping: Business Services, Linux/Windows/DB/Network/App CIs, CI Relationships, Outages
- Change Management: Normal/Standard/Emergency Change Requests, Child Change Tasks, Affected CIs, Approvals
- Incident Management: P1-P4 Incidents, Multi-Step Lifecycle, Child Incident Tasks, Cross-Links to Problems/Changes
- Problem Management: Problems, Known Errors, Workarounds, Root Cause & Fix Problem Tasks
- Service Catalog Fulfillment: Requests (REQ) -> Requested Items (RITM) -> Catalog Tasks (SCTASK)
- Knowledge Management: Structured HTML Runbooks & Known Error Articles (kb_knowledge)

The language-specific entry points (create_records.py for Hebrew with English
IT terms, create_records_en.py for pure English) supply a LanguagePack and call
run(pack).
"""
import os
import sys
import time
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta

import requests
import pytz

# Ensure stdout and stderr handle UTF-8 Hebrew characters safely
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


REQUEST_TIMEOUT = 30
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 2.0
FMT = "%Y-%m-%d %H:%M:%S"


@dataclass(frozen=True)
class LanguagePack:
    """All user-visible text and enterprise catalogs for one language."""
    name: str
    change_templates: list
    default_change_plan: str
    # Change request payload texts
    change_reason: str
    change_review_comments: str
    change_user_input: str
    change_work_notes: str
    change_comments: str
    # Lifecycle notes
    implement_start_note: str
    implement_done_note: str
    review_close_notes: str
    quota_close_notes: str
    # Incident lifecycle
    incident_close_notes: str
    incident_resolution_notes: str
    # Legacy fallback sporadic incident / problem texts
    incident_short_description: str
    incident_description: str
    incident_work_notes: str
    incident_comments: str
    problem_short_description: str
    problem_description: str
    problem_work_notes: str
    problem_comments: str
    # Running changes summary labels
    summary_no_description: str
    summary_default_assignee: str
    summary_state_label: str
    summary_from_label: str
    summary_to_label: str
    summary_assigned_label: str
    # Extended enterprise catalogs (with safe defaults for backward compatibility)
    companies: list = field(default_factory=list)
    locations: list = field(default_factory=list)
    departments: list = field(default_factory=list)
    groups: list = field(default_factory=list)
    users: list = field(default_factory=list)
    business_services: list = field(default_factory=list)
    cmdb_cis: list = field(default_factory=list)
    change_task_templates: list = field(default_factory=list)
    incident_templates: list = field(default_factory=list)
    problem_templates: list = field(default_factory=list)
    ritm_templates: list = field(default_factory=list)
    kb_articles: list = field(default_factory=list)
    outage_texts: dict = field(default_factory=dict)
    # Additional lifecycle notes
    approval_comment: str = "Approved automatically after CAB review."
    cab_recommendation: str = "Recommended for approval within approved maintenance window."
    incident_progress_note: str = "Assigned engineer started triage and log analysis."
    incident_hold_note: str = "Awaiting external verification before final resolution."
    problem_progress_note: str = "Root cause investigation progressing according to RCA plan."
    problem_close_notes: str = "Permanent fix verified in Production; problem closed."
    ritm_progress_note: str = "Fulfillment team actively provisioning requested item."
    ritm_close_notes: str = "All fulfillment tasks completed and verified with requester."
    summary_title: str = "ServiceNow Enterprise Simulation Report"


@dataclass
class SimulationContext:
    """In-memory lookup caches and metrics for a single simulation cycle."""
    companies: dict = field(default_factory=dict)       # key -> sys_id
    locations: dict = field(default_factory=dict)       # key -> sys_id
    departments: dict = field(default_factory=dict)     # key -> sys_id
    groups: dict = field(default_factory=dict)          # key -> sys_id
    users: dict = field(default_factory=dict)           # user_name -> sys_id
    users_by_group: dict = field(default_factory=dict)  # group_key -> [user_sys_id, ...]
    services: dict = field(default_factory=dict)        # service_name -> sys_id
    cis: dict = field(default_factory=dict)             # ci_name -> sys_id
    cat_items: list = field(default_factory=list)       # [sys_id, ...]
    kb_base_id: str = ""
    rel_type_id: str = ""
    active_problem_ids: list = field(default_factory=list)
    active_change_ids: list = field(default_factory=list)
    active_incident_ids: list = field(default_factory=list)
    metrics: dict = field(default_factory=lambda: {
        "companies_created": 0,
        "locations_created": 0,
        "departments_created": 0,
        "groups_created": 0,
        "users_created": 0,
        "memberships_created": 0,
        "services_created": 0,
        "cis_created": 0,
        "ci_rels_created": 0,
        "kb_articles_created": 0,
        "changes_created": 0,
        "changes_progressed": 0,
        "change_tasks_created": 0,
        "affected_cis_linked": 0,
        "approvals_approved": 0,
        "incidents_created": 0,
        "incidents_progressed": 0,
        "incident_tasks_created": 0,
        "problems_created": 0,
        "problems_progressed": 0,
        "problem_tasks_created": 0,
        "requests_created": 0,
        "ritms_created": 0,
        "ritms_progressed": 0,
        "sc_tasks_created": 0,
        "outages_created": 0,
    })

    def bump(self, key, amount=1):
        self.metrics[key] = self.metrics.get(key, 0) + amount


# Connection settings, populated by load_config()
SN_INSTANCE = None
SN_USERNAME = None
SN_PASSWORD = None
BASE_URL = None
HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}
AUTH = None
_CACHED_GRMEMBERS = []


def _load_env_files():
    """Load .env from standard local locations if credentials are not already in os.environ."""
    if all([
        os.environ.get("SN_INSTANCE") or os.environ.get("SN_INSTANCE_URL") or os.environ.get("SNOW_INSTANCE"),
        os.environ.get("SN_USERNAME") or os.environ.get("SNOW_USERNAME"),
        os.environ.get("SN_PASSWORD") or os.environ.get("SNOW_PASSWORD"),
    ]):
        return
    search_dirs = [
        os.path.join(os.path.dirname(__file__), "..", ".env"),
        os.path.join(os.path.dirname(__file__), ".env"),
        os.path.join(os.path.dirname(__file__), "..", "..", "Service-Now-Changes-Schedule", ".env"),
        os.path.join(os.getcwd(), ".env"),
        os.path.join(os.getcwd(), "..", "Service-Now-Changes-Schedule", ".env"),
    ]
    for sp in search_dirs:
        sp = os.path.abspath(sp)
        if os.path.exists(sp):
            try:
                with open(sp, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k, v = k.strip(), v.strip().strip("'\"")
                            if k and k not in os.environ:
                                os.environ[k] = v
                break
            except Exception:
                pass


def load_config():
    """Load ServiceNow credentials from the environment (or .env) and build API settings."""
    global SN_INSTANCE, SN_USERNAME, SN_PASSWORD, BASE_URL, AUTH
    _load_env_files()

    SN_INSTANCE = (
        os.environ.get("SN_INSTANCE")
        or os.environ.get("SN_INSTANCE_URL")
        or os.environ.get("SNOW_INSTANCE")
        or os.environ.get("SNOW_INSTANCE_URL")
    )
    SN_USERNAME = os.environ.get("SN_USERNAME") or os.environ.get("SNOW_USERNAME")
    SN_PASSWORD = os.environ.get("SN_PASSWORD") or os.environ.get("SNOW_PASSWORD")

    if not all([SN_INSTANCE, SN_USERNAME, SN_PASSWORD]):
        print("Error: Missing ServiceNow credentials (SN_INSTANCE, SN_USERNAME, SN_PASSWORD).")
        sys.exit(1)

    SN_INSTANCE = SN_INSTANCE.strip().replace("https://", "").replace("http://", "").rstrip("/")
    if SN_INSTANCE.endswith(".service-now.com"):
        SN_INSTANCE = SN_INSTANCE.replace(".service-now.com", "")
    # Support custom full domains while keeping standard devXXXXX shorthand
    host = SN_INSTANCE if "." in SN_INSTANCE else f"{SN_INSTANCE}.service-now.com"
    BASE_URL = f"https://{host}/api/now/table"
    AUTH = (SN_USERNAME.strip(), SN_PASSWORD.strip())


def _safe_json(response):
    try:
        return response.json()
    except Exception:
        return None


def _request_with_retry(method_fn, url, **kwargs):
    """Execute an HTTP call via requests.<method> with bounded retries on transient errors."""
    last_resp = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = method_fn(url, auth=AUTH, headers=HEADERS, **kwargs)
            last_resp = resp
            if resp.status_code not in (429, 500, 502, 503, 504):
                return resp
        except requests.RequestException as exc:
            if attempt == MAX_RETRIES:
                print(f"Network error calling {url}: {exc}")
                return None
        if attempt < MAX_RETRIES:
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
    return last_resp


def preflight_health_check():
    """
    Verify the ServiceNow instance is awake, credentials are valid, and JSON is returned.
    Fails fast with a clear diagnostic message if the PDI is hibernating or misconfigured.
    """
    url = f"{BASE_URL}/sys_user"
    resp = _request_with_retry(requests.get, url, params={"sysparm_limit": "1", "sysparm_fields": "sys_id"})
    if resp is None:
        return False, "No HTTP response (DNS/connection timeout). Verify SN_INSTANCE and instance status."

    data = _safe_json(resp)
    if resp.status_code == 200 and isinstance(data, dict) and isinstance(data.get("result"), list):
        return True, "ServiceNow instance is awake and responding normally."

    body_lower = (getattr(resp, "text", "") or "").lower()
    if resp.status_code == 401:
        return False, "HTTP 401 Unauthorized — check SN_USERNAME / SN_PASSWORD."
    if resp.status_code == 403:
        return False, "HTTP 403 Forbidden — user lacks Table API permissions."
    if resp.status_code == 404:
        return False, "HTTP 404 Not Found — verify SN_INSTANCE or check if PDI was reclaimed."
    if resp.status_code >= 500 or "hibernat" in body_lower or resp.status_code == 200:
        return False, (
            f"HTTP {resp.status_code} (non-JSON or server error) — instance appears to be hibernating. "
            "Sign in at https://developer.servicenow.com to wake it up."
        )
    return False, f"Unexpected HTTP {resp.status_code} from ServiceNow."


def get_records(table, query="", limit=None, fields=None):
    url = f"{BASE_URL}/{table}"
    params = {}
    if query:
        params["sysparm_query"] = query
    if limit:
        params["sysparm_limit"] = limit
    if fields:
        params["sysparm_fields"] = fields
    response = _request_with_retry(requests.get, url, params=params)
    if response is None:
        return []
    if response.status_code == 200:
        data = _safe_json(response)
        if isinstance(data, dict):
            return data.get("result", [])
    print(f"Failed to fetch {table}: {getattr(response, 'text', '')[:200]}")
    return []


def update_record(table, sys_id, payload, silent=False):
    url = f"{BASE_URL}/{table}/{sys_id}"
    response = _request_with_retry(requests.put, url, json=payload)
    if response is None:
        return None
    if response.status_code == 200:
        data = _safe_json(response)
        return data.get("result") if isinstance(data, dict) else {}

    if not silent:
        data = _safe_json(response)
        err_detail = (data or {}).get("error", {}).get("detail", getattr(response, "text", ""))
        err_detail = str(err_detail).replace("\n", " ").replace("\t", "")[:240]
        print(f"Failed to update {table} {sys_id}: {err_detail}")
    return None


def delete_record(table, sys_id):
    url = f"{BASE_URL}/{table}/{sys_id}"
    response = _request_with_retry(requests.delete, url)
    if response is not None and response.status_code == 204:
        return True
    print(f"Failed to delete {table} {sys_id}: {getattr(response, 'text', '')[:200]}")
    return False


def create_record(table, payload, silent=False):
    url = f"{BASE_URL}/{table}"
    response = _request_with_retry(requests.post, url, json=payload)
    if response is None:
        return None
    if response.status_code in (200, 201):
        data = _safe_json(response)
        result = (data or {}).get("result", {})
        ident = result.get("number") or result.get("name") or result.get("user_name") or result.get("sys_id", "unknown")
        if not silent:
            print(f"Created {table}: {ident}")
        return result
    if not silent:
        print(f"Failed to create {table}: {getattr(response, 'text', '')[:240]}")
    return None


def _ref_value(val):
    if isinstance(val, dict):
        return val.get("value", "")
    return str(val) if val else ""


def get_age_hours(sys_created_on_str):
    if not sys_created_on_str:
        return 0
    try:
        created = datetime.strptime(sys_created_on_str, FMT).replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        return (now - created).total_seconds() / 3600
    except Exception:
        return 0


def _fmt_dt(dt):
    return dt.strftime(FMT)


def approve_all_pending(sys_id, comment="", ctx=None):
    approvals = get_records("sysapproval_approver", f"sysapproval={sys_id}^state=requested")
    for app in approvals:
        payload = {"state": "approved"}
        if comment:
            payload["comments"] = comment
        if update_record("sysapproval_approver", app["sys_id"], payload, silent=True) is not None and ctx:
            ctx.bump("approvals_approved")


# ---------------------------------------------------------------------------
# 1. Foundation & Organization Bootstrap (Idempotent)
# ---------------------------------------------------------------------------

def _ensure_single_record(table, query, payload, ctx=None, metric_key=None, silent=True):
    """Return existing sys_id matching query, or create record and return its sys_id."""
    existing = get_records(table, query, limit=1)
    if existing:
        return existing[0].get("sys_id", "")
    created = create_record(table, payload, silent=silent)
    if created and created.get("sys_id"):
        if ctx and metric_key:
            ctx.bump(metric_key)
        return created["sys_id"]
    return ""


def bootstrap_foundation(lang, ctx):
    """Idempotently seed Companies, Locations, Departments, Groups, Users & Memberships."""
    print("\n--- Bootstrapping Enterprise Organization & People ---")
    hq_company_id = ""

    # Companies
    for comp in lang.companies:
        payload = {
            "name": comp["name"],
            "street": comp["street"],
            "city": comp["city"],
            "state": comp["state"],
            "zip": comp["zip"],
            "country": comp["country"],
            "phone": comp["phone"],
            "website": comp["website"],
            "vendor": comp["vendor"],
            "customer": comp["customer"],
            "manufacturer": comp["manufacturer"],
            "stock_symbol": comp["stock_symbol"],
            "notes": comp["notes"],
        }
        cid = _ensure_single_record("core_company", f"name={comp['name']}", payload, ctx, "companies_created")
        if cid:
            ctx.companies[comp["key"]] = cid
            if comp["key"] == "hq":
                hq_company_id = cid

    # Locations
    for loc in lang.locations:
        payload = {
            "name": loc["name"],
            "street": loc["street"],
            "city": loc["city"],
            "state": loc["state"],
            "zip": loc["zip"],
            "country": loc["country"],
            "phone": loc["phone"],
            "time_zone": loc["time_zone"],
            "latitude": loc["latitude"],
            "longitude": loc["longitude"],
        }
        if hq_company_id:
            payload["company"] = hq_company_id
        lid = _ensure_single_record("cmn_location", f"name={loc['name']}", payload, ctx, "locations_created")
        if lid:
            ctx.locations[loc["key"]] = lid

    # Departments
    for dept in lang.departments:
        payload = {
            "id": dept["id"],
            "name": dept["name"],
            "description": dept["description"],
        }
        if hq_company_id:
            payload["company"] = hq_company_id
        did = _ensure_single_record("cmn_department", f"name={dept['name']}", payload, ctx, "departments_created")
        if did:
            ctx.departments[dept["key"]] = did

    # Assignment Groups
    for grp in lang.groups:
        payload = {
            "name": grp["name"],
            "email": grp["email"],
            "description": grp["description"],
            "active": "true",
        }
        gid = _ensure_single_record("sys_user_group", f"name={grp['name']}", payload, ctx, "groups_created")
        if gid:
            ctx.groups[grp["key"]] = gid

    # Users + Group Memberships
    exec_manager_id = ""
    for usr in lang.users:
        loc_meta = next((l for l in lang.locations if l["key"] == usr["location_key"]), {})
        payload = {
            "user_name": usr["user_name"],
            "first_name": usr["first_name"],
            "last_name": usr["last_name"],
            "email": usr["email"],
            "title": usr["title"],
            "phone": usr["phone"],
            "mobile_phone": usr["mobile_phone"],
            "employee_number": usr["employee_number"],
            "building": usr["building"],
            "time_zone": loc_meta.get("time_zone", "Asia/Jerusalem"),
            "city": loc_meta.get("city", ""),
            "country": loc_meta.get("country", "Israel"),
            "street": loc_meta.get("street", ""),
            "zip": loc_meta.get("zip", ""),
            "active": "true",
            "vip": usr["vip"],
            "introduction": usr["introduction"],
            "notification": "2",
        }
        if hq_company_id:
            payload["company"] = hq_company_id
        if usr["department_key"] in ctx.departments:
            payload["department"] = ctx.departments[usr["department_key"]]
        if usr["location_key"] in ctx.locations:
            payload["location"] = ctx.locations[usr["location_key"]]
        if exec_manager_id and usr["vip"] != "true":
            payload["manager"] = exec_manager_id

        uid = _ensure_single_record("sys_user", f"user_name={usr['user_name']}", payload, ctx, "users_created")
        if uid:
            ctx.users[usr["user_name"]] = uid
            if usr["vip"] == "true" and not exec_manager_id:
                exec_manager_id = uid
            gkey = usr["group_key"]
            ctx.users_by_group.setdefault(gkey, []).append(uid)

            # Ensure user-to-group membership for OOTB assignment validation
            gid = ctx.groups.get(gkey)
            if gid:
                _ensure_single_record(
                    "sys_user_grmember",
                    f"group={gid}^user={uid}",
                    {"group": gid, "user": uid},
                    ctx,
                    "memberships_created",
                )

    # Set group managers once users exist
    for gkey, gid in ctx.groups.items():
        members = ctx.users_by_group.get(gkey)
        if members:
            update_record("sys_user_group", gid, {"manager": members[0]}, silent=True)


# ---------------------------------------------------------------------------
# 2. CMDB, Business Services, Relationships & Knowledge Base Bootstrap
# ---------------------------------------------------------------------------

def _pick_group_and_user_for_key(ctx, group_key=""):
    """Return a verified (group_sys_id, user_sys_id) pair for group_key, or fallback globally."""
    if ctx and group_key and group_key in ctx.groups:
        gid = ctx.groups[group_key]
        members = ctx.users_by_group.get(group_key, [])
        if members:
            return gid, random.choice(members)
        return gid, ""
    return get_random_group_and_user()


def _pick_random_user(ctx):
    if ctx and ctx.users:
        return random.choice(list(ctx.users.values()))
    _, uid = get_random_group_and_user()
    return uid


def _watch_list(ctx, exclude_id=""):
    if not ctx or not ctx.users:
        return ""
    pool = [u for u in ctx.users.values() if u != exclude_id]
    if not pool:
        return ""
    chosen = random.sample(pool, k=min(2, len(pool)))
    return ",".join(chosen)


def bootstrap_cmdb(lang, ctx):
    """Idempotently seed Business Services, Infrastructure CIs, and CMDB Relationships."""
    print("\n--- Bootstrapping CMDB Services, Infrastructure CIs & Topology ---")
    hq_company_id = ctx.companies.get("hq", "")
    cab_group_id = ctx.groups.get("cab", "")
    warranty_str = (datetime.now(timezone.utc) + timedelta(days=730)).strftime("%Y-%m-%d")

    # Business Services
    for svc in lang.business_services:
        gid, uid = _pick_group_and_user_for_key(ctx, svc.get("group_key", ""))
        payload = {
            "name": svc["name"],
            "short_description": svc["short_description"],
            "busines_criticality": svc["busines_criticality"],
            "operational_status": "1",
            "install_status": "1",
            "environment": svc["environment"],
            "version": svc["version"],
            "used_for": "Production",
            "service_classification": "Business Service",
        }
        if gid:
            payload["support_group"] = gid
            payload["assignment_group"] = gid
        if cab_group_id:
            payload["change_control"] = cab_group_id
        if uid:
            payload["owned_by"] = uid
            payload["managed_by"] = uid
        if hq_company_id:
            payload["company"] = hq_company_id
        if "tlv_hq" in ctx.locations:
            payload["location"] = ctx.locations["tlv_hq"]

        sid = _ensure_single_record("cmdb_ci_service", f"name={svc['name']}", payload, ctx, "services_created")
        if sid:
            ctx.services[svc["name"]] = sid

    # Infrastructure CIs (with graceful fallback to cmdb_ci if subclass table is unavailable)
    for ci in lang.cmdb_cis:
        gid, uid = _pick_group_and_user_for_key(ctx, ci.get("group_key", ""))
        payload = {
            "name": ci["name"],
            "fqdn": ci["fqdn"],
            "host_name": ci["host_name"],
            "ip_address": ci["ip_address"],
            "mac_address": ci["mac_address"],
            "dns_domain": ci["dns_domain"],
            "serial_number": ci["serial_number"],
            "asset_tag": ci["asset_tag"],
            "model_number": ci["model_number"],
            "os": ci["os"],
            "os_version": ci["os_version"],
            "cpu_count": ci["cpu_count"],
            "cpu_core_count": ci["cpu_core_count"],
            "cpu_speed": ci["cpu_speed"],
            "cpu_type": ci["cpu_type"],
            "ram": ci["ram"],
            "disk_space": ci["disk_space"],
            "environment": ci["environment"],
            "operational_status": "1",
            "install_status": "1",
            "discovery_source": "ServiceNow",
            "short_description": ci["short_description"],
            "comments": ci["comments"],
            "virtual": ci["virtual"],
            "version": ci["version"],
            "monitor": "true",
            "attested": "true",
            "warranty_expiration": warranty_str,
        }
        if gid:
            payload["support_group"] = gid
            payload["assignment_group"] = gid
        if cab_group_id:
            payload["change_control"] = cab_group_id
        if uid:
            payload["assigned_to"] = uid
            payload["owned_by"] = uid
            payload["managed_by"] = uid
        if hq_company_id:
            payload["company"] = hq_company_id
        if ci.get("location_key") in ctx.locations:
            payload["location"] = ctx.locations[ci["location_key"]]

        target_table = ci.get("table", "cmdb_ci_server")
        ci_id = _ensure_single_record(target_table, f"name={ci['name']}", payload, ctx, "cis_created")
        if not ci_id and target_table != "cmdb_ci":
            ci_id = _ensure_single_record("cmdb_ci", f"name={ci['name']}", payload, ctx, "cis_created")
        if ci_id:
            ctx.cis[ci["name"]] = ci_id

    # CMDB Relationships (Business Service -> Infrastructure CI)
    rel_types = get_records("cmdb_rel_type", "nameLIKE Depends on", limit=1)
    if not rel_types:
        rel_types = get_records("cmdb_rel_type", "", limit=1)
    if rel_types:
        ctx.rel_type_id = rel_types[0].get("sys_id", "")

    if ctx.rel_type_id:
        for ci in lang.cmdb_cis:
            ci_id = ctx.cis.get(ci["name"])
            svc_id = ctx.services.get(ci.get("service_name", ""))
            if ci_id and svc_id:
                _ensure_single_record(
                    "cmdb_rel_ci",
                    f"parent={svc_id}^child={ci_id}^type={ctx.rel_type_id}",
                    {"parent": svc_id, "child": ci_id, "type": ctx.rel_type_id},
                    ctx,
                    "ci_rels_created",
                )


def bootstrap_knowledge(lang, ctx):
    """Discover an active Knowledge Base and idempotently publish enterprise runbook articles."""
    if not lang.kb_articles:
        return
    print("\n--- Bootstrapping Knowledge Base Runbooks ---")
    kbs = get_records("kb_knowledge_base", "active=true", limit=1)
    if kbs:
        ctx.kb_base_id = kbs[0].get("sys_id", "")

    valid_to = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%d")
    for art in lang.kb_articles:
        author_id = _pick_random_user(ctx)
        payload = {
            "short_description": art["short_description"],
            "description": art["description"],
            "text": art["text"],
            "article_type": "text",
            "workflow_state": "published",
            "valid_to": valid_to,
            "meta": art["meta"],
            "meta_description": art["meta_description"],
            "direct": "false",
            "display_attachments": "true",
            "active": "true",
            "disable_commenting": "false",
            "disable_suggesting": "false",
        }
        if ctx.kb_base_id:
            payload["kb_knowledge_base"] = ctx.kb_base_id
        if author_id:
            payload["author"] = author_id
        if art.get("ci_name") in ctx.cis:
            payload["cmdb_ci"] = ctx.cis[art["ci_name"]]
        _ensure_single_record(
            "kb_knowledge",
            f"short_description={art['short_description']}",
            payload,
            ctx,
            "kb_articles_created",
        )


def discover_catalog_items(ctx):
    """Discover existing OOTB sc_cat_item records so RITMs reference real catalog items."""
    items = get_records("sc_cat_item", "active=true", limit=20)
    ctx.cat_items = [it["sys_id"] for it in items if it.get("sys_id")]


# ---------------------------------------------------------------------------
# 3. Change Management (Change Requests, Change Tasks, Affected CIs, Outages)
# ---------------------------------------------------------------------------

def _match_ci_and_service_for_change(tmpl, ctx):
    """Pick the best matching CMDB CI and Business Service for a Change Request template."""
    if not ctx:
        return "", ""
    title = tmpl.get("short_description", "")
    mapping = [
        ("Kubernetes", "k8s-prod-ctrl-01", "Enterprise CRM Platform"),
        ("PostgreSQL", "pg-prod-cluster-01", "Enterprise Data Platform"),
        ("Redis", "redis-prod-cache-01", "Enterprise Data Platform"),
        ("Core Switch", "core-sw-nexus-01", "Global Network Backbone"),
        ("BGP", "core-sw-nexus-01", "Global Network Backbone"),
        ("Check Point", "fw-checkpoint-dmz-01", "Global Network Backbone"),
        ("Firewall", "fw-checkpoint-dmz-01", "Global Network Backbone"),
        ("SSL", "lnx-prod-api-01", "Production API Gateway"),
        ("API Gateway", "lnx-prod-api-01", "Production API Gateway"),
        ("Active Directory", "ad-dc-prod-01", "Corporate Identity & SSO"),
        ("SSO", "ad-dc-prod-01", "Corporate Identity & SSO"),
        ("ESXi", "esxi-prod-host-01", "Enterprise Data Platform"),
        ("Veeam", "esxi-prod-host-01", "Enterprise Data Platform"),
        ("SAN", "esxi-prod-host-01", "Enterprise Data Platform"),
        ("Elasticsearch", "elk-siem-prod", "Employee Service Portal"),
        ("Release", "crm-app-prod", "Enterprise CRM Platform"),
        ("Linux", "lnx-prod-api-01", "Production API Gateway"),
    ]
    for keyword, ci_name, svc_name in mapping:
        if keyword.lower() in title.lower():
            return ctx.cis.get(ci_name, ""), ctx.services.get(svc_name, "")
    ci_id = random.choice(list(ctx.cis.values())) if ctx.cis else ""
    svc_id = random.choice(list(ctx.services.values())) if ctx.services else ""
    return ci_id, svc_id


def generate_change_payload(lang, state_target="implement", ag_id="", user_id="", ctx=None):
    """
    Generate a comprehensive Change Request payload populating every OOTB ServiceNow field:
    plans, risk/impact, CAB governance, schedule windows, CMDB CI, business service,
    ownership, watchers, SLA, and audit metadata.
    """
    tmpl = random.choice(lang.change_templates)
    now = datetime.now(timezone.utc)

    # Duration options: from 3 hours to 5 days (120 hours)
    duration_distribution = [
        random.randint(3, 6),     # Short changes: 3 to 6 hours long
        random.randint(8, 18),    # Moderate changes: 8 to 18 hours long
        random.randint(24, 48),   # 1 to 2 days
        random.randint(48, 72),   # 2 to 3 days
        random.randint(96, 120),  # Long changes: 4 to 5 days long (spanning the calendar)
    ]
    duration_hours = random.choice(duration_distribution)

    if state_target == "implement":
        if duration_hours <= 6:
            elapsed_hours = random.randint(1, max(1, duration_hours - 1))
        else:
            max_elapsed = min(duration_hours - 2, 48)
            elapsed_hours = random.randint(2, max(2, max_elapsed))
        start_dt = now - timedelta(hours=elapsed_hours)
        end_dt = start_dt + timedelta(hours=duration_hours)
    elif state_target == "pipeline":
        future_start_hours = random.choice([2, 6, 12, 24, 36, 48, 72, 96, 120])
        start_dt = now + timedelta(hours=future_start_hours)
        end_dt = start_dt + timedelta(hours=duration_hours)
    elif state_target == "closed":
        past_days = random.randint(4, 7)
        start_dt = now - timedelta(days=past_days, hours=random.randint(0, 12))
        end_dt = start_dt + timedelta(hours=duration_hours)
    else:
        start_dt = now
        end_dt = now + timedelta(hours=duration_hours)

    start_str = _fmt_dt(start_dt)
    end_str = _fmt_dt(end_dt)
    due_str = _fmt_dt(end_dt + timedelta(hours=12))
    req_by_str = _fmt_dt(start_dt - timedelta(days=2))
    rev_str = end_str
    cab_date_str = (start_dt - timedelta(days=1)).strftime("%Y-%m-%d")

    is_prod = "Production" in tmpl["short_description"]
    scope = tmpl.get("scope", "Medium")
    risk = "2" if scope == "Large" else ("3" if scope == "Medium" else "4")
    impact = "1" if is_prod and scope == "Large" else ("2" if scope == "Large" else "3")
    urgency = "2" if is_prod else "3"
    chg_type = tmpl.get("type", "normal")

    ci_id, svc_id = _match_ci_and_service_for_change(tmpl, ctx)
    requester_id = _pick_random_user(ctx) if ctx else ""
    cab_delegate = ""
    if ctx and ctx.users_by_group.get("cab"):
        cab_delegate = random.choice(ctx.users_by_group["cab"])

    payload = {
        "short_description": tmpl["short_description"],
        "description": tmpl["description"],
        "justification": tmpl["justification"],
        "implementation_plan": tmpl["implementation_plan"],
        "risk_impact_analysis": tmpl["risk_impact_analysis"],
        "backout_plan": tmpl["backout_plan"],
        "test_plan": tmpl["test_plan"],
        "change_plan": tmpl.get("change_plan", lang.default_change_plan),
        "type": chg_type,
        "priority": tmpl.get("priority", "3"),
        "category": tmpl.get("category", "Other"),
        "scope": scope,
        "risk": risk,
        "impact": impact,
        "urgency": urgency,
        "assignment_group": ag_id,
        "start_date": start_str,
        "end_date": end_str,
        "expected_start": start_str,
        "work_start": start_str,
        "work_end": end_str,
        "due_date": due_str,
        "sla_due": due_str,
        "requested_by_date": req_by_str,
        "review_date": rev_str,
        "cab_required": "true" if scope == "Large" else "false",
        "cab_date": cab_date_str,
        "cab_recommendation": lang.cab_recommendation,
        "contact_type": random.choice(["phone", "email", "self-service"]),
        "outside_maintenance_schedule": "false",
        "production_system": "true" if is_prod else "false",
        "unauthorized": "false",
        "upon_approval": "proceed",
        "upon_reject": "cancel",
        "work_notes": lang.change_work_notes,
        "comments": lang.change_comments,
        "escalation": "0",
        "conflict_status": "No Conflict",
        "conflict_last_run": _fmt_dt(now),
        "phase": "requested",
        "phase_state": "open",
        "approval": "approved",
        "approval_set": _fmt_dt(now),
        "reason": lang.change_reason,
        "review_comments": lang.change_review_comments,
        "review_status": "3",
        "route_reason": "Standard routing",
        "user_input": lang.change_user_input,
        "knowledge": "false",
        "made_sla": "true",
        "on_hold": "false",
        "on_hold_reason": "",
        "activity_due": _fmt_dt(now + timedelta(days=1)),
        "correlation_display": "ServiceNow-Creator-Automation",
        "correlation_id": f"AUTO-CHG-{now.strftime('%Y%m%d%H%M')}-{random.randint(100, 999)}",
    }
    if user_id:
        payload["assigned_to"] = user_id
    if requester_id:
        payload["requested_by"] = requester_id
        payload["opened_by"] = requester_id
    if cab_delegate:
        payload["cab_delegate"] = cab_delegate
    if ci_id:
        payload["cmdb_ci"] = ci_id
    if svc_id:
        payload["business_service"] = svc_id
    if ctx:
        if ctx.companies.get("hq"):
            payload["company"] = ctx.companies["hq"]
        if ctx.locations.get("pt_dc"):
            payload["location"] = ctx.locations["pt_dc"]
        wl = _watch_list(ctx, exclude_id=user_id)
        if wl:
            payload["watch_list"] = wl
            payload["work_notes_list"] = wl
    return payload


def create_change_children(lang, chg, payload, ag_id, user_id, target_task_state="1", ctx=None):
    """Create ordered Change Tasks (change_task), Affected CI link (task_ci), and Planned Outage."""
    chg_id = chg.get("sys_id")
    chg_num = chg.get("number", "CHG")
    if not chg_id:
        return

    ci_id = payload.get("cmdb_ci", "")
    svc_id = payload.get("business_service", "")

    # 1. Child Change Tasks
    for idx, ttmpl in enumerate(lang.change_task_templates):
        # Set task state relative to change target state
        if target_task_state == "3":  # Closed change -> all tasks Closed Complete
            t_state = "3"
        elif target_task_state == "2":  # Implement -> Planning closed, Implementation WIP, Testing open
            t_state = "3" if idx == 0 else ("2" if idx == 1 else "1")
        else:
            t_state = "1"

        ct_payload = {
            "change_request": chg_id,
            "change_task_type": ttmpl["change_task_type"],
            "order": ttmpl["order"],
            "short_description": f"[{chg_num}] {ttmpl['short_description']}",
            "description": ttmpl["description"],
            "assignment_group": ag_id,
            "state": t_state,
            "priority": payload.get("priority", "3"),
            "impact": payload.get("impact", "3"),
            "urgency": payload.get("urgency", "3"),
            "planned_start_date": payload.get("start_date", ""),
            "planned_end_date": payload.get("end_date", ""),
            "work_start": payload.get("work_start", ""),
            "work_end": payload.get("work_end", "") if t_state == "3" else "",
            "work_notes": ttmpl["work_notes"],
            "close_notes": ttmpl["close_notes"] if t_state == "3" else "",
        }
        if user_id:
            ct_payload["assigned_to"] = user_id
        if ci_id:
            ct_payload["cmdb_ci"] = ci_id
        if create_record("change_task", ct_payload, silent=True) and ctx:
            ctx.bump("change_tasks_created")

    # 2. Affected CI (task_ci)
    for linked_ci in (ci_id, svc_id):
        if linked_ci:
            if create_record("task_ci", {"task": chg_id, "ci_item": linked_ci}, silent=True) and ctx:
                ctx.bump("affected_cis_linked")

    # 3. Planned Maintenance Outage for actively implementing production changes
    if target_task_state == "2" and (ci_id or svc_id) and lang.outage_texts:
        svc_label = next((k for k, v in (ctx.services.items() if ctx else []) if v == svc_id), "Production Service")
        outage_payload = {
            "cmdb_ci": svc_id or ci_id,
            "type": "planned",
            "begin": payload.get("start_date", ""),
            "end": payload.get("end_date", ""),
            "task_number": chg_id,
            "short_description": lang.outage_texts["planned_short"].format(service=svc_label, number=chg_num),
            "details": lang.outage_texts["planned_details"].format(
                number=chg_num, desc=payload.get("short_description", "")
            ),
        }
        if create_record("cmdb_ci_outage", outage_payload, silent=True) and ctx:
            ctx.bump("outages_created")


def _sync_change_tasks(chg_id, new_state, close_note=""):
    tasks = get_records("change_task", f"change_request={chg_id}^active=true", limit=10)
    for t in tasks:
        upd = {"state": new_state}
        if new_state == "3" and close_note:
            upd["close_notes"] = close_note
            upd["active"] = "false"
        update_record("change_task", t["sys_id"], upd, silent=True)


def progress_change(lang, chg, ctx=None):
    chg_id = chg["sys_id"]
    chg_num = chg["number"]

    # State mapping:
    # -5 = New, -4 = Assess, -3 = Authorize, -2 = Scheduled, -1 = Implement, 0 = Review, 3 = Closed
    try:
        state = int(chg.get("state", "-5"))
    except Exception:
        state = -5

    print(f"Progressing change {chg_num} from state {state}...")
    age_hours = get_age_hours(chg.get("sys_created_on"))
    now_utc = datetime.now(timezone.utc)

    if state == -5:  # New -> Assess
        ag_id, user_id = get_random_group_and_user()
        payload = {"state": "-4", "assignment_group": ag_id}
        if user_id:
            payload["assigned_to"] = user_id
        update_record("change_request", chg_id, payload, silent=True)
        if ctx:
            ctx.bump("changes_progressed")

    elif state == -4:  # Assess -> Authorize
        update_record("change_request", chg_id, {"state": "-3"}, silent=True)
        if ctx:
            ctx.bump("changes_progressed")

    elif state == -3:  # Authorize -> Scheduled
        approve_all_pending(chg_id, comment=lang.approval_comment, ctx=ctx)
        update_record("change_request", chg_id, {"state": "-2"}, silent=True)
        if ctx:
            ctx.bump("changes_progressed")

    elif state == -2:  # Scheduled -> Implement
        start_date_str = chg.get("start_date")
        ready_to_start = True
        if start_date_str:
            try:
                start_dt = datetime.strptime(start_date_str, FMT).replace(tzinfo=timezone.utc)
                ready_to_start = now_utc >= start_dt
            except Exception:
                ready_to_start = True

        if ready_to_start:
            update_record("change_request", chg_id, {
                "state": "-1",
                "work_start": _fmt_dt(now_utc),
                "work_notes": lang.implement_start_note,
            }, silent=True)
            _sync_change_tasks(chg_id, "2")
            if ctx:
                ctx.bump("changes_progressed")
            print(f"Moved {chg_num} to Implement.")
        else:
            print(f"Keeping {chg_num} in Scheduled (starts at {start_date_str}).")

    elif state == -1:  # Implement -> Review
        end_date_str = chg.get("end_date")
        ready_to_review = False
        if end_date_str:
            try:
                end_dt = datetime.strptime(end_date_str, FMT).replace(tzinfo=timezone.utc)
                ready_to_review = now_utc >= end_dt
            except Exception:
                ready_to_review = abs(age_hours) > 24
        else:
            ready_to_review = abs(age_hours) > 24

        if ready_to_review:
            update_record("change_request", chg_id, {
                "state": "0",
                "work_end": _fmt_dt(now_utc),
                "work_notes": lang.implement_done_note,
            }, silent=True)
            _sync_change_tasks(chg_id, "3", close_note=lang.implement_done_note)
            if ctx:
                ctx.bump("changes_progressed")
            print(f"Moved {chg_num} to Review (age {abs(age_hours):.1f}h)")
        else:
            print(f"Keeping {chg_num} in Implement (scheduled until {end_date_str or 'N/A'}, age {abs(age_hours):.1f}h)")

    elif state == 0:  # Review -> Closed
        threshold = random.randint(12, 48)
        if abs(age_hours) > threshold:
            payload = {
                "state": "3",
                "active": "false",
                "close_code": "successful",
                "close_notes": lang.review_close_notes,
            }
            update_record("change_request", chg_id, payload, silent=True)
            _sync_change_tasks(chg_id, "3", close_note=lang.review_close_notes)
            if ctx:
                ctx.bump("changes_progressed")
            print(f"Closed {chg_num} (age {abs(age_hours):.1f}h)")
        else:
            print(f"Keeping {chg_num} in Review (age {abs(age_hours):.1f}h, threshold {threshold}h)")


def process_all_changes(lang, ctx=None):
    print("\n--- Processing Change Requests ---")
    changes = get_records("change_request", "active=true")
    if ctx:
        ctx.active_change_ids = [c["sys_id"] for c in changes if c.get("sys_id")]
    for chg in changes:
        progress_change(lang, chg, ctx=ctx)


def get_random_group_and_user():
    global _CACHED_GRMEMBERS
    if not _CACHED_GRMEMBERS:
        members = get_records("sys_user_grmember", "group.active=true^user.active=true", limit=100)
        valid = []
        for m in members:
            ag = _ref_value(m.get("group"))
            u = _ref_value(m.get("user"))
            if ag and u:
                valid.append((ag, u))
        _CACHED_GRMEMBERS = valid

    if _CACHED_GRMEMBERS:
        return random.choice(_CACHED_GRMEMBERS)

    groups = get_records("sys_user_group", "active=true", limit=20)
    if groups:
        return random.choice(groups)["sys_id"], ""
    return "", ""


def ensure_closed_changes(lang, min_closed=8, ctx=None):
    print("\n--- Ensuring Minimum Closed Changes ---")
    closed_changes = get_records("change_request", "active=false^state=3")
    current_count = len(closed_changes)
    print(f"Currently have {current_count} closed changes.")

    if current_count < min_closed:
        needed = min_closed - current_count
        print(f"Need to create {needed} more closed change(s).")
        for _ in range(needed):
            ag_id, user_id = get_random_group_and_user()
            payload = generate_change_payload(lang, state_target="closed", ag_id=ag_id, user_id=user_id, ctx=ctx)
            payload["state"] = "-5"
            chg = create_record("change_request", payload)
            if chg and chg.get("sys_id"):
                if ctx:
                    ctx.bump("changes_created")
                chg_id = chg["sys_id"]
                payload_assess = {"state": "-4", "assignment_group": ag_id}
                if user_id:
                    payload_assess["assigned_to"] = user_id
                update_record("change_request", chg_id, payload_assess, silent=True)
                update_record("change_request", chg_id, {"state": "-3"}, silent=True)
                approve_all_pending(chg_id, comment=lang.approval_comment, ctx=ctx)
                update_record("change_request", chg_id, {"state": "-2"}, silent=True)
                update_record("change_request", chg_id, {"state": "-1"}, silent=True)
                update_record("change_request", chg_id, {"state": "0"}, silent=True)
                update_record("change_request", chg_id, {
                    "state": "3",
                    "active": "false",
                    "close_code": "successful",
                    "close_notes": lang.quota_close_notes,
                }, silent=True)
                create_change_children(lang, chg, payload, ag_id, user_id, target_task_state="3", ctx=ctx)


def ensure_minimum_active_changes(lang, min_count=8, ctx=None):
    print("\n--- Ensuring Minimum Active Changes ---")
    implement_changes = get_records("change_request", "active=true^state=-1")
    current_count = len(implement_changes)
    print(f"Currently have {current_count} active changes in Implement.")

    if current_count < min_count:
        needed_active = min_count - current_count
        print(f"Need to create {needed_active} more change(s) directly in Implement state.")
        for _ in range(needed_active):
            ag_id, user_id = get_random_group_and_user()
            payload = generate_change_payload(lang, state_target="implement", ag_id=ag_id, user_id=user_id, ctx=ctx)
            payload["state"] = "-5"
            chg = create_record("change_request", payload)
            if chg and chg.get("sys_id"):
                if ctx:
                    ctx.bump("changes_created")
                    ctx.active_change_ids.append(chg["sys_id"])
                chg_id = chg["sys_id"]
                payload_assess = {"state": "-4", "assignment_group": ag_id}
                if user_id:
                    payload_assess["assigned_to"] = user_id
                update_record("change_request", chg_id, payload_assess, silent=True)
                update_record("change_request", chg_id, {"state": "-3"}, silent=True)
                approve_all_pending(chg_id, comment=lang.approval_comment, ctx=ctx)
                update_record("change_request", chg_id, {"state": "-2"}, silent=True)
                payload_imp = {
                    "state": "-1",
                    "work_notes": lang.implement_start_note,
                    "assignment_group": ag_id,
                }
                if user_id:
                    payload_imp["assigned_to"] = user_id
                update_record("change_request", chg_id, payload_imp, silent=True)
                create_change_children(lang, chg, payload, ag_id, user_id, target_task_state="2", ctx=ctx)

    # Ensure healthy pipeline of upcoming changes
    pipeline_changes = get_records("change_request", "active=true")
    if len(pipeline_changes) < min_count * 2:
        needed = (min_count * 2) - len(pipeline_changes)
        print(f"Need to create {needed} more change(s) for the pipeline.")
        for _ in range(needed):
            ag_id, user_id = get_random_group_and_user()
            payload = generate_change_payload(lang, state_target="pipeline", ag_id=ag_id, user_id=user_id, ctx=ctx)
            chg = create_record("change_request", payload)
            if chg and chg.get("sys_id"):
                if ctx:
                    ctx.bump("changes_created")
                    ctx.active_change_ids.append(chg["sys_id"])
                create_change_children(lang, chg, payload, ag_id, user_id, target_task_state="1", ctx=ctx)


# ---------------------------------------------------------------------------
# 4. Incident Management (Rich Multi-Field Incidents + Incident Tasks + Outages)
# ---------------------------------------------------------------------------

def generate_incident_payload(lang, tmpl=None, ctx=None):
    """Build an ultra-detailed Incident payload populating every core ServiceNow Incident field."""
    now = datetime.now(timezone.utc)
    if tmpl is None and lang.incident_templates:
        tmpl = random.choice(lang.incident_templates)

    if tmpl:
        ag_id, user_id = _pick_group_and_user_for_key(ctx, tmpl.get("group_key", ""))
        caller_id = _pick_random_user(ctx) if ctx else user_id
        ci_id = ctx.cis.get(tmpl.get("ci_name", ""), "") if ctx else ""
        svc_id = ctx.services.get(tmpl.get("service_name", ""), "") if ctx else ""
        payload = {
            "short_description": tmpl["short_description"],
            "description": tmpl["description"],
            "category": tmpl["category"],
            "subcategory": tmpl["subcategory"],
            "impact": tmpl["impact"],
            "urgency": tmpl["urgency"],
            "priority": tmpl["priority"],
            "severity": tmpl.get("severity", "2"),
            "contact_type": tmpl["contact_type"],
            "business_impact": tmpl["business_impact"],
            "probable_cause": tmpl["probable_cause"],
            "cause": tmpl["probable_cause"],
            "state": "1",
            "assignment_group": ag_id,
            "escalation": "0",
            "notify": "2",
            "knowledge": "false",
            "active": "true",
            "made_sla": "true",
            "upon_approval": "proceed",
            "upon_reject": "cancel",
            "approval": "not requested",
            "route_reason": "Automated Service Mapping Routing",
            "work_notes": tmpl["work_notes"],
            "comments": tmpl["comments"],
            "expected_start": _fmt_dt(now),
            "work_start": _fmt_dt(now),
            "activity_due": _fmt_dt(now + timedelta(hours=4)),
            "due_date": _fmt_dt(now + timedelta(days=2)),
            "sla_due": _fmt_dt(now + timedelta(days=1)),
            "time_worked": "1970-01-01 00:45:00",
            "calendar_duration": "1970-01-01 01:30:00",
            "business_duration": "1970-01-01 01:30:00",
            "correlation_display": "ServiceNow-Creator-Alerting",
            "correlation_id": f"AUTO-INC-{now.strftime('%Y%m%d%H%M')}-{random.randint(100, 999)}",
        }
    else:
        ag_id, user_id = get_random_group_and_user()
        caller_id = user_id
        ci_id, svc_id = "", ""
        payload = {
            "short_description": lang.incident_short_description,
            "description": lang.incident_description,
            "urgency": "2",
            "impact": "2",
            "priority": "3",
            "assignment_group": ag_id,
            "category": "software",
            "subcategory": "os",
            "contact_type": "phone",
            "state": "1",
            "escalation": "0",
            "work_notes": lang.incident_work_notes,
            "comments": lang.incident_comments,
            "notify": "1",
            "knowledge": "false",
            "due_date": _fmt_dt(now + timedelta(days=3)),
            "expected_start": _fmt_dt(now),
            "activity_due": _fmt_dt(now + timedelta(days=1)),
            "made_sla": "true",
        }

    if user_id:
        payload["assigned_to"] = user_id
    if caller_id:
        payload["caller_id"] = caller_id
        payload["opened_by"] = caller_id
    if ci_id:
        payload["cmdb_ci"] = ci_id
    if svc_id:
        payload["business_service"] = svc_id
    if ctx:
        if ctx.companies.get("hq"):
            payload["company"] = ctx.companies["hq"]
        if ctx.locations.get("tlv_hq"):
            payload["location"] = ctx.locations["tlv_hq"]
        if ctx.active_problem_ids:
            payload["problem_id"] = random.choice(ctx.active_problem_ids)
        if ctx.active_change_ids:
            payload["rfc"] = random.choice(ctx.active_change_ids)
        wl = _watch_list(ctx, exclude_id=user_id)
        if wl:
            payload["watch_list"] = wl
            payload["work_notes_list"] = wl
    return payload, tmpl


def _create_incident_children(lang, inc, inc_payload, tmpl, ctx):
    inc_id = inc.get("sys_id")
    inc_num = inc.get("number", "INC")
    if not inc_id or not tmpl:
        return
    # Create an Incident Task for detailed multi-team follow-up
    if tmpl.get("task_short_description"):
        task_payload = {
            "incident": inc_id,
            "short_description": f"[{inc_num}] {tmpl['task_short_description']}",
            "description": tmpl.get("task_description", ""),
            "assignment_group": inc_payload.get("assignment_group", ""),
            "priority": inc_payload.get("priority", "3"),
            "state": "1",
            "due_date": inc_payload.get("due_date", ""),
            "work_notes": tmpl.get("work_notes", ""),
        }
        if inc_payload.get("assigned_to"):
            task_payload["assigned_to"] = inc_payload["assigned_to"]
        if create_record("incident_task", task_payload, silent=True) and ctx:
            ctx.bump("incident_tasks_created")

    # For P1/P2 incidents, record a live Service Degradation outage
    if str(inc_payload.get("priority", "3")) in ("1", "2") and lang.outage_texts:
        ci_target = inc_payload.get("business_service") or inc_payload.get("cmdb_ci")
        if ci_target:
            svc_label = tmpl.get("service_name", "Enterprise Service")
            outage_payload = {
                "cmdb_ci": ci_target,
                "type": "degradation",
                "begin": _fmt_dt(datetime.now(timezone.utc)),
                "task_number": inc_id,
                "short_description": lang.outage_texts["degradation_short"].format(service=svc_label, number=inc_num),
                "details": lang.outage_texts["degradation_details"].format(
                    number=inc_num, desc=inc_payload.get("short_description", "")
                ),
            }
            if create_record("cmdb_ci_outage", outage_payload, silent=True) and ctx:
                ctx.bump("outages_created")


def reassign_incidents():
    return


def process_incidents(lang, ctx=None):
    """Progress active Incidents through New -> In Progress -> On Hold / Resolved -> Closed."""
    print("\n--- Processing Incidents ---")
    incidents = get_records("incident", "active=true^stateNOT IN7,8")
    now = datetime.now(timezone.utc)
    if ctx:
        ctx.active_incident_ids = [i["sys_id"] for i in incidents if i.get("sys_id")]

    for inc in incidents:
        inc_id = inc["sys_id"]
        inc_num = inc.get("number", inc_id)
        state = str(inc.get("state", "1"))
        age_hours = abs(get_age_hours(inc.get("sys_created_on")))
        close_prob = min(0.9, age_hours / 48.0)

        if state == "1":  # New -> In Progress
            update_record("incident", inc_id, {
                "state": "2",
                "work_notes": lang.incident_progress_note,
            }, silent=True)
            if ctx:
                ctx.bump("incidents_progressed")
            print(f"Moved incident {inc_num} to In Progress.")

        elif state == "2":  # In Progress -> Resolved / On Hold / Closed
            if random.random() < close_prob:
                print(f"Closing incident {inc_num} (age: {age_hours:.1f}h)...")
                resolved_by = _ref_value(inc.get("assigned_to")) or (_pick_random_user(ctx) if ctx else "")
                payload = {
                    "state": "7",
                    "active": "false",
                    "close_code": "Solved (Permanently)",
                    "resolution_code": "Software",
                    "close_notes": lang.incident_close_notes,
                    "resolution_notes": lang.incident_resolution_notes,
                    "resolved_at": _fmt_dt(now),
                    "work_end": _fmt_dt(now),
                }
                if resolved_by:
                    payload["resolved_by"] = resolved_by
                update_record("incident", inc_id, payload, silent=True)
                if ctx:
                    ctx.bump("incidents_progressed")
            elif random.random() < 0.2:
                update_record("incident", inc_id, {
                    "state": "3",
                    "hold_reason": "3",
                    "work_notes": lang.incident_hold_note,
                }, silent=True)
                if ctx:
                    ctx.bump("incidents_progressed")
                print(f"Placed incident {inc_num} On Hold.")
            else:
                print(f"Keeping incident {inc_num} In Progress (age: {age_hours:.1f}h).")

        elif state in ("3", "6"):  # On Hold / Resolved -> Closed
            if random.random() < max(0.4, close_prob):
                update_record("incident", inc_id, {
                    "state": "7",
                    "active": "false",
                    "close_code": "Solved (Permanently)",
                    "resolution_code": "Software",
                    "close_notes": lang.incident_close_notes,
                    "resolution_notes": lang.incident_resolution_notes,
                    "resolved_at": _fmt_dt(now),
                }, silent=True)
                if ctx:
                    ctx.bump("incidents_progressed")
                print(f"Closed incident {inc_num} from state {state}.")


def ensure_minimum_incidents(lang, min_active=8, ctx=None):
    print("\n--- Ensuring Minimum Active Incidents ---")
    active = get_records("incident", "active=true^stateNOT IN7,8")
    current = len(active)
    print(f"Currently have {current} active incident(s).")
    needed = max(0, min_active - current)
    for _ in range(needed):
        payload, tmpl = generate_incident_payload(lang, ctx=ctx)
        inc = create_record("incident", payload)
        if inc and inc.get("sys_id"):
            if ctx:
                ctx.bump("incidents_created")
                ctx.active_incident_ids.append(inc["sys_id"])
            _create_incident_children(lang, inc, payload, tmpl, ctx)


# ---------------------------------------------------------------------------
# 5. Problem Management (Problems + Known Errors + Problem Tasks)
# ---------------------------------------------------------------------------

def generate_problem_payload(lang, tmpl=None, ctx=None):
    now = datetime.now(timezone.utc)
    if tmpl is None and lang.problem_templates:
        tmpl = random.choice(lang.problem_templates)

    if tmpl:
        ag_id, user_id = _pick_group_and_user_for_key(ctx, tmpl.get("group_key", ""))
        ci_id = ctx.cis.get(tmpl.get("ci_name", ""), "") if ctx else ""
        svc_id = ctx.services.get(tmpl.get("service_name", ""), "") if ctx else ""
        payload = {
            "short_description": tmpl["short_description"],
            "description": tmpl["description"],
            "category": tmpl["category"],
            "subcategory": tmpl["subcategory"],
            "impact": tmpl["impact"],
            "urgency": tmpl["urgency"],
            "priority": tmpl["priority"],
            "state": "101",
            "known_error": tmpl["known_error"],
            "workaround": tmpl["workaround"],
            "cause_notes": tmpl["cause_notes"],
            "fix_notes": tmpl["fix_notes"],
            "assignment_group": ag_id,
            "contact_type": "alert",
            "work_notes": tmpl["work_notes"],
            "comments": tmpl["comments"],
            "knowledge": "true" if tmpl["known_error"] == "true" else "false",
            "made_sla": "true",
            "escalation": "0",
            "expected_start": _fmt_dt(now),
            "work_start": _fmt_dt(now),
            "due_date": _fmt_dt(now + timedelta(days=7)),
            "activity_due": _fmt_dt(now + timedelta(days=2)),
        }
    else:
        ag_id, user_id = get_random_group_and_user()
        ci_id, svc_id = "", ""
        payload = {
            "short_description": lang.problem_short_description,
            "description": lang.problem_description,
            "urgency": "2",
            "impact": "2",
            "priority": "3",
            "assignment_group": ag_id,
            "state": "101",
            "category": "software",
            "subcategory": "os",
            "work_notes": lang.problem_work_notes,
            "comments": lang.problem_comments,
            "known_error": "false",
            "contact_type": "phone",
            "due_date": _fmt_dt(now + timedelta(days=5)),
        }

    if user_id:
        payload["assigned_to"] = user_id
        payload["opened_by"] = user_id
    if ci_id:
        payload["cmdb_ci"] = ci_id
    if svc_id:
        payload["business_service"] = svc_id
    if ctx:
        if ctx.companies.get("hq"):
            payload["company"] = ctx.companies["hq"]
        if ctx.locations.get("tlv_hq"):
            payload["location"] = ctx.locations["tlv_hq"]
        if ctx.active_incident_ids:
            payload["first_reported_by_task"] = random.choice(ctx.active_incident_ids)
        if ctx.active_change_ids:
            payload["rfc"] = random.choice(ctx.active_change_ids)
        wl = _watch_list(ctx, exclude_id=user_id)
        if wl:
            payload["watch_list"] = wl
    return payload, tmpl


def _create_problem_tasks(prb, prb_payload, tmpl, ctx):
    prb_id = prb.get("sys_id")
    prb_num = prb.get("number", "PRB")
    if not prb_id or not tmpl:
        return
    now = datetime.now(timezone.utc)
    task_specs = [
        ("rca", tmpl.get("rca_task_title"), tmpl.get("rca_task_description"), 2),
        ("general", tmpl.get("fix_task_title"), tmpl.get("fix_task_description"), 5),
    ]
    for ptype, title, desc, due_days in task_specs:
        if not title:
            continue
        tp = {
            "problem": prb_id,
            "problem_task_type": ptype,
            "short_description": f"[{prb_num}] {title}",
            "description": desc or "",
            "assignment_group": prb_payload.get("assignment_group", ""),
            "priority": prb_payload.get("priority", "3"),
            "state": "151",
            "due_date": _fmt_dt(now + timedelta(days=due_days)),
            "cause_notes": tmpl.get("cause_notes", ""),
            "work_notes": tmpl.get("work_notes", ""),
        }
        if prb_payload.get("assigned_to"):
            tp["assigned_to"] = prb_payload["assigned_to"]
        if create_record("problem_task", tp, silent=True) and ctx:
            ctx.bump("problem_tasks_created")


def process_problems(lang, ctx=None):
    """Progress active Problems through New (101) -> Assess (102) -> RCA (103) -> Fix (104) -> Closed (107)."""
    print("\n--- Processing Problems ---")
    problems = get_records("problem", "active=true")
    if ctx:
        ctx.active_problem_ids = [p["sys_id"] for p in problems if p.get("sys_id")]

    next_state_map = {"101": "102", "102": "103", "103": "104", "104": "106", "106": "107", "1": "2", "2": "3"}
    for prb in problems:
        prb_id = prb["sys_id"]
        prb_num = prb.get("number", prb_id)
        cur = str(prb.get("state", "101"))
        age_hours = abs(get_age_hours(prb.get("sys_created_on")))
        nxt = next_state_map.get(cur)
        if not nxt:
            continue
        if nxt in ("106", "107") and age_hours < 36:
            continue
        upd = {"state": nxt, "work_notes": lang.problem_progress_note}
        if nxt == "107":
            upd["active"] = "false"
            upd["resolution_code"] = "fix_applied"
            upd["close_notes"] = lang.problem_close_notes
        if update_record("problem", prb_id, upd, silent=True) is not None and ctx:
            ctx.bump("problems_progressed")
            print(f"Progressed problem {prb_num}: {cur} -> {nxt}")


def ensure_minimum_problems(lang, min_active=4, ctx=None):
    print("\n--- Ensuring Minimum Active Problems ---")
    active = get_records("problem", "active=true")
    current = len(active)
    print(f"Currently have {current} active problem(s).")
    needed = max(0, min_active - current)
    for _ in range(needed):
        payload, tmpl = generate_problem_payload(lang, ctx=ctx)
        prb = create_record("problem", payload)
        if prb and prb.get("sys_id"):
            if ctx:
                ctx.bump("problems_created")
                ctx.active_problem_ids.append(prb["sys_id"])
            _create_problem_tasks(prb, payload, tmpl, ctx)


# ---------------------------------------------------------------------------
# 6. Service Catalog & Request Fulfillment (REQ -> RITM -> SCTASK)
# ---------------------------------------------------------------------------

def create_service_request_chain(lang, tmpl=None, ctx=None):
    """Create a fully linked Request (sc_request) -> RITM (sc_req_item) -> Catalog Tasks (sc_task)."""
    if tmpl is None:
        if not lang.ritm_templates:
            return None
        tmpl = random.choice(lang.ritm_templates)

    now = datetime.now(timezone.utc)
    due_dt = now + timedelta(days=tmpl.get("delivery_days", 2))
    ag_id, user_id = _pick_group_and_user_for_key(ctx, tmpl.get("group_key", ""))
    requester_id = _pick_random_user(ctx) if ctx else user_id
    ci_id = ctx.cis.get(tmpl.get("ci_name", ""), "") if ctx else ""
    svc_id = ctx.services.get(tmpl.get("service_name", ""), "") if ctx else ""
    loc_id = ctx.locations.get("tlv_hq", "") if ctx else ""
    comp_id = ctx.companies.get("hq", "") if ctx else ""
    wl = _watch_list(ctx, exclude_id=user_id) if ctx else ""

    # 1. Parent Request (sc_request)
    req_payload = {
        "short_description": tmpl["short_description"],
        "description": tmpl["description"],
        "special_instructions": tmpl["special_instructions"],
        "request_state": "in_progress",
        "stage": "requested",
        "approval": "approved",
        "assignment_group": ag_id,
        "priority": tmpl["priority"],
        "impact": tmpl["impact"],
        "urgency": tmpl["urgency"],
        "price": tmpl["price"],
        "due_date": _fmt_dt(due_dt),
        "contact_type": "self-service",
        "work_notes": tmpl["work_notes"],
        "comments": tmpl["comments"],
        "active": "true",
    }
    if requester_id:
        req_payload["requested_for"] = requester_id
        req_payload["opened_by"] = requester_id
    if user_id:
        req_payload["assigned_to"] = user_id
    if comp_id:
        req_payload["company"] = comp_id
    if loc_id:
        req_payload["location"] = loc_id
        req_payload["delivery_address"] = "Tel Aviv HQ - Azrieli Campus, Floor 28"
    if wl:
        req_payload["watch_list"] = wl

    req = create_record("sc_request", req_payload)
    if not req or not req.get("sys_id"):
        return None
    if ctx:
        ctx.bump("requests_created")
    req_id = req["sys_id"]

    # 2. Requested Item / RITM (sc_req_item)
    ritm_payload = {
        "request": req_id,
        "short_description": tmpl["short_description"],
        "description": tmpl["description"],
        "state": "1",
        "stage": "fulfillment",
        "approval": "approved",
        "quantity": tmpl["quantity"],
        "price": tmpl["price"],
        "recurring_price": tmpl["recurring_price"],
        "recurring_frequency": tmpl["recurring_frequency"],
        "assignment_group": ag_id,
        "priority": tmpl["priority"],
        "impact": tmpl["impact"],
        "urgency": tmpl["urgency"],
        "due_date": _fmt_dt(due_dt),
        "estimated_delivery": _fmt_dt(due_dt),
        "backordered": "false",
        "contact_type": "self-service",
        "work_notes": tmpl["work_notes"],
        "comments": tmpl["comments"],
        "active": "true",
        "made_sla": "true",
    }
    if ctx and ctx.cat_items:
        ritm_payload["cat_item"] = random.choice(ctx.cat_items)
    if requester_id:
        ritm_payload["requested_for"] = requester_id
        ritm_payload["opened_by"] = requester_id
    if user_id:
        ritm_payload["assigned_to"] = user_id
    if ci_id:
        ritm_payload["cmdb_ci"] = ci_id
        ritm_payload["configuration_item"] = ci_id
    if svc_id:
        ritm_payload["business_service"] = svc_id
    if comp_id:
        ritm_payload["company"] = comp_id
    if loc_id:
        ritm_payload["location"] = loc_id
    if wl:
        ritm_payload["watch_list"] = wl

    ritm = create_record("sc_req_item", ritm_payload)
    if not ritm or not ritm.get("sys_id"):
        return req
    if ctx:
        ctx.bump("ritms_created")
    ritm_id = ritm["sys_id"]
    ritm_num = ritm.get("number", "RITM")

    # 3. Child Catalog Tasks (sc_task)
    for idx, tspec in enumerate(tmpl.get("tasks", [])):
        task_payload = {
            "request": req_id,
            "request_item": ritm_id,
            "short_description": f"[{ritm_num}] {tspec['short_description']}",
            "description": tspec["description"],
            "assignment_group": ag_id,
            "state": "2" if idx == 0 else "1",
            "priority": tmpl["priority"],
            "impact": tmpl["impact"],
            "urgency": tmpl["urgency"],
            "due_date": _fmt_dt(due_dt),
            "work_start": _fmt_dt(now) if idx == 0 else "",
            "work_notes": tmpl["work_notes"],
            "comments": tmpl["comments"],
            "active": "true",
        }
        if user_id:
            task_payload["assigned_to"] = user_id
        if ci_id:
            task_payload["cmdb_ci"] = ci_id
        if create_record("sc_task", task_payload, silent=True) and ctx:
            ctx.bump("sc_tasks_created")

    return ritm


def process_ritms(lang, ctx=None):
    """Progress active RITMs (sc_req_item), their Catalog Tasks (sc_task), and parent Requests."""
    print("\n--- Processing Service Catalog Requests & RITMs ---")
    ritms = get_records("sc_req_item", "active=true")
    now = datetime.now(timezone.utc)

    for ritm in ritms:
        ritm_id = ritm["sys_id"]
        ritm_num = ritm.get("number", ritm_id)
        state = str(ritm.get("state", "1"))
        age_hours = abs(get_age_hours(ritm.get("sys_created_on")))

        if state == "1":  # Open -> Work in Progress
            update_record("sc_req_item", ritm_id, {
                "state": "2",
                "stage": "fulfillment",
                "work_notes": lang.ritm_progress_note,
            }, silent=True)
            if ctx:
                ctx.bump("ritms_progressed")
            print(f"Moved RITM {ritm_num} to Work in Progress.")

        elif state == "2" and age_hours >= 18:  # Work in Progress -> Closed Complete
            # Close child catalog tasks first
            tasks = get_records("sc_task", f"request_item={ritm_id}^active=true", limit=10)
            for t in tasks:
                update_record("sc_task", t["sys_id"], {
                    "state": "3",
                    "active": "false",
                    "work_end": _fmt_dt(now),
                    "close_notes": lang.ritm_close_notes,
                }, silent=True)

            update_record("sc_req_item", ritm_id, {
                "state": "3",
                "stage": "complete",
                "active": "false",
                "close_notes": lang.ritm_close_notes,
            }, silent=True)

            req_id = _ref_value(ritm.get("request"))
            if req_id:
                update_record("sc_request", req_id, {
                    "request_state": "closed_complete",
                    "stage": "closed_complete",
                    "active": "false",
                }, silent=True)

            if ctx:
                ctx.bump("ritms_progressed")
            print(f"Completed RITM {ritm_num} (age {age_hours:.1f}h).")


def ensure_minimum_ritms(lang, min_active=6, ctx=None):
    print("\n--- Ensuring Minimum Active RITMs ---")
    active = get_records("sc_req_item", "active=true")
    current = len(active)
    print(f"Currently have {current} active RITM(s).")
    needed = max(0, min_active - current)
    for _ in range(needed):
        create_service_request_chain(lang, ctx=ctx)


# ---------------------------------------------------------------------------
# 7. Sporadic Record Creation, Backfill & Executive Summary
# ---------------------------------------------------------------------------

def create_daily_records(lang, ctx=None):
    """Sporadically create fresh Incidents, Problems, and Service Catalog RITMs each run."""
    if random.random() < 0.65:
        print("\n--- Creating Sporadic Incident ---")
        payload, tmpl = generate_incident_payload(lang, ctx=ctx)
        inc = create_record("incident", payload)
        if inc and inc.get("sys_id"):
            if ctx:
                ctx.bump("incidents_created")
                ctx.active_incident_ids.append(inc["sys_id"])
            _create_incident_children(lang, inc, payload, tmpl, ctx)

    if random.random() < 0.30:
        print("\n--- Creating Sporadic Problem ---")
        payload, tmpl = generate_problem_payload(lang, ctx=ctx)
        prb = create_record("problem", payload)
        if prb and prb.get("sys_id"):
            if ctx:
                ctx.bump("problems_created")
                ctx.active_problem_ids.append(prb["sys_id"])
            _create_problem_tasks(prb, payload, tmpl, ctx)

    if random.random() < 0.50:
        print("\n--- Creating Sporadic Service Request / RITM ---")
        create_service_request_chain(lang, ctx=ctx)


def backfill_records_missing_dates():
    """Safely backfill only Change Requests missing start_date or end_date."""
    print("\n--- Checking for Records Missing Dates ---")
    now = datetime.now(timezone.utc)

    empty_changes = get_records("change_request", "start_dateISEMPTY^ORend_dateISEMPTY", limit=50)
    if empty_changes:
        print(f"Found {len(empty_changes)} changes missing dates. Backfilling...")
        for r in empty_changes:
            duration_days = random.choice([1, 2, 3, 4])
            start_dt = now - timedelta(hours=random.randint(2, 24))
            end_dt = start_dt + timedelta(days=duration_days)
            payload = {
                "start_date": _fmt_dt(start_dt),
                "end_date": _fmt_dt(end_dt),
                "expected_start": _fmt_dt(start_dt),
                "work_start": _fmt_dt(start_dt),
                "work_end": _fmt_dt(end_dt),
                "due_date": _fmt_dt(end_dt + timedelta(hours=12)),
            }
            update_record("change_request", r["sys_id"], payload, silent=True)
    else:
        print("No changes missing dates.")


def print_running_changes(lang, ctx=None):
    print("\n--- Running Changes ---")
    changes = get_records("change_request", "active=true^stateIN-1,0")

    lines = [f"## {lang.summary_title} ({lang.name})", ""]
    if ctx:
        m = ctx.metrics
        lines += [
            "| Module | Created | Progressed / Linked |",
            "| --- | ---: | ---: |",
            f"| Organization (Companies / Locations / Depts / Groups / Users) | "
            f"{m['companies_created']}/{m['locations_created']}/{m['departments_created']}/{m['groups_created']}/{m['users_created']} | "
            f"{m['memberships_created']} memberships |",
            f"| CMDB (Services / CIs / Outages) | "
            f"{m['services_created']}/{m['cis_created']}/{m['outages_created']} | "
            f"{m['ci_rels_created']} topology links |",
            f"| Change Management (Changes / Change Tasks) | "
            f"{m['changes_created']}/{m['change_tasks_created']} | "
            f"{m['changes_progressed']} progressed, {m['approvals_approved']} approved, {m['affected_cis_linked']} CIs |",
            f"| Incident Management (Incidents / Incident Tasks) | "
            f"{m['incidents_created']}/{m['incident_tasks_created']} | "
            f"{m['incidents_progressed']} progressed |",
            f"| Problem Management (Problems / Problem Tasks) | "
            f"{m['problems_created']}/{m['problem_tasks_created']} | "
            f"{m['problems_progressed']} progressed |",
            f"| Service Catalog (REQ / RITM / Catalog Tasks) | "
            f"{m['requests_created']}/{m['ritms_created']}/{m['sc_tasks_created']} | "
            f"{m['ritms_progressed']} progressed |",
            f"| Knowledge Base Articles | {m['kb_articles_created']} | published |",
            "",
        ]

    lines.append(f"### Running Changes ({len(changes)})")
    lines.append("")

    if changes:
        for chg in changes:
            num = chg.get("number", "Unknown")
            short_desc = chg.get("short_description", lang.summary_no_description)
            state = chg.get("state", "Unknown")
            state_str = "Implement" if str(state) == "-1" else "Review" if str(state) == "0" else str(state)
            start_date = chg.get("start_date", "N/A")
            end_date = chg.get("end_date", "N/A")

            assignee = chg.get("assigned_to")
            if isinstance(assignee, dict):
                assignee_name = assignee.get("display_value", "Unknown")
            else:
                assignee_name = str(assignee) if assignee else lang.summary_default_assignee

            line = (
                f"- **{num}**: {short_desc} | {lang.summary_state_label}: {state_str} | "
                f"{lang.summary_from_label}: {start_date} {lang.summary_to_label}: {end_date} | "
                f"{lang.summary_assigned_label}: {assignee_name}"
            )
            print(line.replace("**", ""))
            lines.append(line)
    else:
        msg = "No running changes found."
        print(msg)
        lines.append(msg)

    lines.append("")
    summary = "\n".join(lines)
    print("-----------------------\n")

    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(summary)


def is_israel_weekend(now_il):
    """True during the Israeli weekend pause (Friday 13:00 to Saturday 21:00 Israel time)."""
    return (now_il.weekday() == 4 and now_il.hour >= 13) or (
        now_il.weekday() == 5 and now_il.hour < 21
    )


def run(lang):
    """Run one complete, clockwork ServiceNow simulation cycle using the given language pack."""
    force_run = os.environ.get("FORCE_RUN", "").strip().lower() in ("1", "true", "yes", "on")
    event_name = os.environ.get("GITHUB_EVENT_NAME", "schedule").strip()

    tz = pytz.timezone("Asia/Jerusalem")
    now_il = datetime.now(tz)

    if not force_run and event_name != "workflow_dispatch" and is_israel_weekend(now_il):
        print(f"Current time in Israel is {now_il.strftime(FMT)}.")
        print("Weekend schedule active (Fri 13:00 - Sat 21:00 IST), skipping execution.")
        return

    load_config()
    mode = (os.environ.get("SIMULATION_MODE") or "full").strip().lower()
    print(f"Starting ServiceNow Enterprise Simulation ({lang.name}, mode={mode})...")

    ok, msg = preflight_health_check()
    if not ok:
        print(f"::error title=ServiceNow Pre-Flight Check Failed::{msg}")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(f"## ❌ Pre-Flight Check Failed\n\n{msg}\n")
        sys.exit(1)

    ctx = SimulationContext()

    # Phase 1: Idempotent Enterprise Foundation, CMDB Topology & Knowledge Base
    if mode in ("full", "bootstrap_only"):
        bootstrap_foundation(lang, ctx)
        bootstrap_cmdb(lang, ctx)
        bootstrap_knowledge(lang, ctx)
        discover_catalog_items(ctx)

    if mode == "bootstrap_only":
        print_running_changes(lang, ctx=ctx)
        return

    # Refresh group-member cache so newly seeded users are immediately eligible
    global _CACHED_GRMEMBERS
    _CACHED_GRMEMBERS = []

    # Phase 2: Backfill any changes missing schedule dates
    backfill_records_missing_dates()

    # Phase 3: Progress all active ITIL lifecycles
    process_all_changes(lang, ctx=ctx)
    process_incidents(lang, ctx=ctx)
    reassign_incidents()
    process_problems(lang, ctx=ctx)
    process_ritms(lang, ctx=ctx)

    # Phase 4: Sporadic fresh activity across Incidents, Problems, and RITMs
    create_daily_records(lang, ctx=ctx)

    # Phase 5: Enforce clockwork enterprise quotas across all modules
    ensure_minimum_active_changes(lang, 8, ctx=ctx)
    ensure_closed_changes(lang, 8, ctx=ctx)
    ensure_minimum_incidents(lang, 8, ctx=ctx)
    ensure_minimum_problems(lang, 4, ctx=ctx)
    ensure_minimum_ritms(lang, 6, ctx=ctx)

    # Phase 6: Publish Executive Run Summary & Active Changes Dashboard
    print_running_changes(lang, ctx=ctx)
