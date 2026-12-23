"""
Comprehensive tests for the Hebrew and English ServiceNow Enterprise Digital Twin editions.

Compatible with both `python -m unittest discover -s servicenow_creator/tests -v`
and `pytest servicenow_creator/tests`.
All ServiceNow REST calls are replaced by an in-memory fake, so these tests
never touch a real instance.
"""
import json
import os
import re
import sys
import tempfile
import unittest
from dataclasses import fields
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

_CREATOR_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _CREATOR_DIR not in sys.path:
    sys.path.insert(0, _CREATOR_DIR)

import servicenow_core as core  # noqa: E402
from create_records import HEBREW_PACK, HEBREW_CHANGE_TEMPLATES  # noqa: E402
from create_records_en import ENGLISH_PACK, ENGLISH_CHANGE_TEMPLATES  # noqa: E402
import catalog_he  # noqa: E402
import catalog_en  # noqa: E402

HEBREW_RE = re.compile(r"[\u0590-\u05FF]")
REQUIRED_TEMPLATE_KEYS = {
    "short_description", "description", "justification", "implementation_plan",
    "risk_impact_analysis", "backout_plan", "test_plan", "change_plan",
    "category", "scope", "priority", "min_duration_hours", "max_duration_hours",
}
FMT = "%Y-%m-%d %H:%M:%S"


def _pack_strings(pack):
    return {f.name: getattr(pack, f.name) for f in fields(pack) if isinstance(getattr(pack, f.name), str)}


def _all_strings(obj, path=""):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _all_strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(obj, (list, tuple)):
        for i, item in enumerate(obj):
            yield from _all_strings(item, f"{path}[{i}]")


def _window(payload):
    start = datetime.strptime(payload["start_date"], FMT).replace(tzinfo=timezone.utc)
    end = datetime.strptime(payload["end_date"], FMT).replace(tzinfo=timezone.utc)
    return start, end


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("Not JSON")
        return self._payload


class FakeServiceNow:
    """Rich in-memory stand-in for the ServiceNow Table API covering all ITSM/CMDB/Catalog tables."""

    def __init__(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=100)).strftime(FMT)
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(FMT)
        self.active_changes = [
            {"sys_id": "c1", "number": "CHG0001", "state": "-2", "start_date": past, "sys_created_on": old},
            {"sys_id": "c2", "number": "CHG0002", "state": "-1", "end_date": past, "sys_created_on": old},
            {"sys_id": "c3", "number": "CHG0003", "state": "0", "sys_created_on": old},
        ]
        self.active_incidents = [
            {"sys_id": "i1", "number": "INC0001", "state": "2", "sys_created_on": old},
            {"sys_id": "i2", "number": "INC0002", "state": "1", "sys_created_on": past},
        ]
        self.active_problems = [
            {"sys_id": "p1", "number": "PRB0001", "state": "101", "sys_created_on": old},
        ]
        self.active_ritms = [
            {"sys_id": "r1", "number": "RITM0001", "state": "2", "request": {"value": "req0"}, "sys_created_on": old},
        ]
        self.posts = []
        self.puts = []
        self.counter = 0

    def get(self, url, auth=None, headers=None, params=None, **_kwargs):
        table = url.rsplit("/", 1)[-1]
        query = (params or {}).get("sysparm_query", "")
        result = []
        if table == "sys_user" and (params or {}).get("sysparm_limit") == "1" and not query:
            result = [{"sys_id": "u_admin"}]
        elif table == "sys_user_grmember" and "group.active=true" in query:
            result = [{"group": {"value": "g1"}, "user": {"value": "u1"}}]
        elif table == "cmdb_rel_type":
            result = [{"sys_id": "rel_depends_on", "name": "Depends on::Used by"}]
        elif table == "kb_knowledge_base":
            result = [{"sys_id": "kb_it_01", "title": "IT"}]
        elif table == "sc_cat_item":
            result = [{"sys_id": "cat_item_01", "name": "Standard Laptop"}]
        elif table == "change_request" and query == "active=true":
            result = self.active_changes
        elif table == "change_request" and query == "active=true^stateIN-1,0":
            result = [dict(c, short_description=c.get("short_description", "x"), assigned_to="") for c in self.active_changes]
        elif table == "incident":
            result = self.active_incidents
        elif table == "problem":
            result = self.active_problems
        elif table == "sc_req_item":
            result = self.active_ritms
        return FakeResponse(200, {"result": result})

    def post(self, url, auth=None, headers=None, json=None, **_kwargs):
        self.counter += 1
        table = url.rsplit("/", 1)[-1]
        self.posts.append((table, json))
        return FakeResponse(201, {"result": {"sys_id": f"new_{table}_{self.counter}", "number": f"NUM{self.counter:04d}"}})

    def put(self, url, auth=None, headers=None, json=None, **_kwargs):
        table = url.rsplit("/", 2)[-2]
        self.puts.append((table, json))
        return FakeResponse(200, {"result": {}})

    def all_text(self):
        bodies = [body for _t, body in self.posts + self.puts]
        return json.dumps(bodies, ensure_ascii=False)


class TestLanguageCatalogs(unittest.TestCase):
    def test_english_catalogs_and_pack_contain_no_hebrew(self):
        for name, obj in (
            ("ENGLISH_CHANGE_TEMPLATES", ENGLISH_CHANGE_TEMPLATES),
            ("ENGLISH_PACK_STRINGS", _pack_strings(ENGLISH_PACK)),
            ("catalog_en.COMPANIES", catalog_en.COMPANIES),
            ("catalog_en.LOCATIONS", catalog_en.LOCATIONS),
            ("catalog_en.DEPARTMENTS", catalog_en.DEPARTMENTS),
            ("catalog_en.GROUPS", catalog_en.GROUPS),
            ("catalog_en.USERS", catalog_en.USERS),
            ("catalog_en.BUSINESS_SERVICES", catalog_en.BUSINESS_SERVICES),
            ("catalog_en.CMDB_CIS", catalog_en.CMDB_CIS),
            ("catalog_en.CHANGE_TASK_TEMPLATES", catalog_en.CHANGE_TASK_TEMPLATES),
            ("catalog_en.INCIDENT_TEMPLATES", catalog_en.INCIDENT_TEMPLATES),
            ("catalog_en.PROBLEM_TEMPLATES", catalog_en.PROBLEM_TEMPLATES),
            ("catalog_en.RITM_TEMPLATES", catalog_en.RITM_TEMPLATES),
            ("catalog_en.KB_ARTICLES", catalog_en.KB_ARTICLES),
            ("catalog_en.OUTAGE_TEXTS", catalog_en.OUTAGE_TEXTS),
        ):
            with self.subTest(catalog=name):
                offenders = [(p, v) for p, v in _all_strings(obj) if HEBREW_RE.search(v)]
                self.assertEqual(offenders, [])

    def test_hebrew_templates_and_catalogs_contain_hebrew(self):
        for key in (
            "short_description", "description", "justification",
            "implementation_plan", "risk_impact_analysis",
            "backout_plan", "test_plan", "change_plan",
        ):
            with self.subTest(change_key=key):
                missing = [i for i, tmpl in enumerate(HEBREW_CHANGE_TEMPLATES) if not HEBREW_RE.search(tmpl[key])]
                self.assertEqual(missing, [])

        for label, items, keys in (
            ("INCIDENT_TEMPLATES", catalog_he.INCIDENT_TEMPLATES, ("short_description", "description", "resolution_notes")),
            ("PROBLEM_TEMPLATES", catalog_he.PROBLEM_TEMPLATES, ("short_description", "description", "workaround", "fix_notes")),
            ("RITM_TEMPLATES", catalog_he.RITM_TEMPLATES, ("short_description", "description", "close_notes")),
            ("KB_ARTICLES", catalog_he.KB_ARTICLES, ("short_description", "description", "text")),
        ):
            for key in keys:
                with self.subTest(catalog=label, key=key):
                    missing = [i for i, item in enumerate(items) if not HEBREW_RE.search(item[key])]
                    self.assertEqual(missing, [])

    def test_hebrew_pack_texts_contain_hebrew(self):
        missing = [k for k, v in _pack_strings(HEBREW_PACK).items() if k != "name" and not HEBREW_RE.search(v)]
        self.assertEqual(missing, [])

    def test_catalog_parity_between_hebrew_and_english(self):
        pairs = (
            ("change_templates", HEBREW_CHANGE_TEMPLATES, ENGLISH_CHANGE_TEMPLATES),
            ("companies", catalog_he.COMPANIES, catalog_en.COMPANIES),
            ("locations", catalog_he.LOCATIONS, catalog_en.LOCATIONS),
            ("departments", catalog_he.DEPARTMENTS, catalog_en.DEPARTMENTS),
            ("groups", catalog_he.GROUPS, catalog_en.GROUPS),
            ("users", catalog_he.USERS, catalog_en.USERS),
            ("business_services", catalog_he.BUSINESS_SERVICES, catalog_en.BUSINESS_SERVICES),
            ("cmdb_cis", catalog_he.CMDB_CIS, catalog_en.CMDB_CIS),
            ("change_tasks", catalog_he.CHANGE_TASK_TEMPLATES, catalog_en.CHANGE_TASK_TEMPLATES),
            ("incidents", catalog_he.INCIDENT_TEMPLATES, catalog_en.INCIDENT_TEMPLATES),
            ("problems", catalog_he.PROBLEM_TEMPLATES, catalog_en.PROBLEM_TEMPLATES),
            ("ritms", catalog_he.RITM_TEMPLATES, catalog_en.RITM_TEMPLATES),
            ("kb_articles", catalog_he.KB_ARTICLES, catalog_en.KB_ARTICLES),
        )
        for label, he_list, en_list in pairs:
            with self.subTest(catalog=label):
                self.assertEqual(len(he_list), len(en_list))
                self.assertGreater(len(en_list), 0)

    def test_change_templates_have_required_keys_and_matching_metadata(self):
        for label, templates in (("hebrew", HEBREW_CHANGE_TEMPLATES), ("english", ENGLISH_CHANGE_TEMPLATES)):
            with self.subTest(catalog=label):
                for tmpl in templates:
                    self.assertTrue(REQUIRED_TEMPLATE_KEYS <= set(tmpl), tmpl["short_description"])
        for he, en in zip(HEBREW_CHANGE_TEMPLATES, ENGLISH_CHANGE_TEMPLATES):
            for key in ("category", "scope", "priority", "min_duration_hours", "max_duration_hours"):
                self.assertEqual(he[key], en[key], (key, en["short_description"]))


class TestPayloadAndScheduleLogic(unittest.TestCase):
    def test_implement_payload_is_running_now_with_full_fields(self):
        ctx = core.SimulationContext(
            companies={"hq": "comp_1"},
            locations={"pt_dc": "loc_1"},
            users={"u1": "usr_1", "u2": "usr_2"},
            users_by_group={"cab": ["usr_2"]},
            cis={"k8s-prod-ctrl-01": "ci_1"},
            services={"Enterprise CRM Platform": "svc_1"},
        )
        for pack in (HEBREW_PACK, ENGLISH_PACK):
            now = datetime.now(timezone.utc)
            payload = core.generate_change_payload(pack, state_target="implement", ag_id="g1", user_id="usr_1", ctx=ctx)
            start, end = _window(payload)
            self.assertLessEqual(start, now)
            self.assertLess(now, end)
            self.assertEqual(payload["company"], "comp_1")
            self.assertEqual(payload["location"], "loc_1")
            self.assertEqual(payload["cab_delegate"], "usr_2")
            self.assertIn("watch_list", payload)
            self.assertIn("correlation_id", payload)
            self.assertIn("risk", payload)

    def test_pipeline_and_closed_windows(self):
        now = datetime.now(timezone.utc)
        p_start, p_end = _window(core.generate_change_payload(ENGLISH_PACK, state_target="pipeline"))
        self.assertGreater(p_start, now)
        self.assertGreater(p_end, p_start)

        c_start, _c_end = _window(core.generate_change_payload(ENGLISH_PACK, state_target="closed"))
        self.assertGreaterEqual(c_start, now - timedelta(days=8))
        self.assertLessEqual(c_start, now - timedelta(days=4) + timedelta(minutes=1))

    def test_preflight_detects_hibernating_html_page(self):
        core.BASE_URL = "https://dev123.service-now.com/api/now/table"
        core.AUTH = ("admin", "pass")
        html_resp = FakeResponse(200, "<html><body>Your instance is hibernating</body></html>")
        with patch.object(core.requests, "get", return_value=html_resp):
            ok, msg = core.preflight_health_check()
            self.assertFalse(ok)
            self.assertIn("hibernating", msg.lower())

    def test_is_israel_weekend(self):
        cases = [
            ("2026-11-12", 23, False),
            ("2026-11-13", 12, False),
            ("2026-11-13", 13, True),
            ("2026-11-14", 10, True),
            ("2026-11-14", 20, True),
            ("2026-11-14", 21, False),
            ("2026-11-15", 9, False),
        ]
        for day, hour, expected in cases:
            with self.subTest(day=day, hour=hour):
                dt = datetime.strptime(f"{day} {hour:02d}:00:00", FMT)
                self.assertIs(core.is_israel_weekend(dt), expected)

    def test_run_skips_everything_on_weekend(self):
        def boom(*_a, **_k):
            raise AssertionError("must not be called on the weekend")

        with patch.dict(os.environ, {"FORCE_RUN": "false", "GITHUB_EVENT_NAME": "schedule"}, clear=False), \
             patch.object(core, "is_israel_weekend", return_value=True), \
             patch.object(core, "load_config", side_effect=boom), \
             patch.object(core.requests, "get", side_effect=boom):
            core.run(ENGLISH_PACK)

    def test_load_config_normalizes_instance_variants(self):
        for raw in ("dev123", "dev123.service-now.com", "https://dev123.service-now.com/"):
            with self.subTest(raw=raw), patch.dict(os.environ, {
                "SN_INSTANCE": raw, "SN_USERNAME": "user", "SN_PASSWORD": "pass",
            }, clear=False):
                core.load_config()
                self.assertEqual(core.BASE_URL, "https://dev123.service-now.com/api/now/table")
                self.assertEqual(core.AUTH, ("user", "pass"))


class TestEndToEndFullEnterpriseRun(unittest.TestCase):
    def _run_with_fake(self, pack, mode="full"):
        fake = FakeServiceNow()
        with tempfile.TemporaryDirectory() as tmpdir:
            summary_path = os.path.join(tmpdir, "summary.md")
            env = {
                "SN_INSTANCE": "dev123",
                "SN_USERNAME": "user",
                "SN_PASSWORD": "pass",
                "SIMULATION_MODE": mode,
                "FORCE_RUN": "false",
                "GITHUB_EVENT_NAME": "schedule",
                "GITHUB_STEP_SUMMARY": summary_path,
            }
            with patch.dict(os.environ, env, clear=False), \
                 patch.object(core.requests, "get", side_effect=fake.get), \
                 patch.object(core.requests, "post", side_effect=fake.post), \
                 patch.object(core.requests, "put", side_effect=fake.put), \
                 patch.object(core, "_CACHED_GRMEMBERS", []), \
                 patch.object(core, "is_israel_weekend", return_value=False), \
                 patch.object(core.random, "random", return_value=0.0), \
                 patch.object(core.random, "randint", side_effect=lambda a, b: a):
                core.run(pack)
            with open(summary_path, encoding="utf-8") as f:
                summary = f.read()
        return fake, summary

    def test_english_full_run_creates_every_servicenow_module_with_zero_hebrew(self):
        fake, summary = self._run_with_fake(ENGLISH_PACK)
        tables_created = {t for t, _b in fake.posts}
        expected_tables = {
            "core_company", "cmn_location", "cmn_department", "sys_user_group",
            "sys_user", "sys_user_grmember", "cmdb_ci_service", "cmdb_rel_ci",
            "kb_knowledge", "change_request", "change_task", "task_ci",
            "incident", "incident_task", "problem", "problem_task",
            "sc_request", "sc_req_item", "sc_task", "cmdb_ci_outage",
        }
        self.assertTrue(expected_tables <= tables_created, f"Missing tables: {expected_tables - tables_created}")
        self.assertIsNone(HEBREW_RE.search(fake.all_text()))
        self.assertIn("Assigned to: Infrastructure Team", summary)
        self.assertIn("Service Catalog (REQ / RITM / Catalog Tasks)", summary)
        self.assertIsNone(HEBREW_RE.search(summary))

    def test_hebrew_full_run_writes_hebrew_across_all_modules(self):
        fake, summary = self._run_with_fake(HEBREW_PACK)
        for tbl in ("change_request", "incident", "problem", "sc_req_item", "kb_knowledge"):
            rows = [b for t, b in fake.posts if t == tbl]
            self.assertTrue(rows, f"Expected records created in {tbl}")
            self.assertTrue(all(HEBREW_RE.search(r["short_description"]) for r in rows), f"Missing Hebrew in {tbl}")
        self.assertIn("מוקצה ל: צוות תשתיות", summary)
        self.assertIn("דוח סימולציית ServiceNow ארגונית", summary)

    def test_ritm_chain_links_request_ritm_and_catalog_tasks(self):
        fake, _summary = self._run_with_fake(ENGLISH_PACK)
        reqs = [b for t, b in fake.posts if t == "sc_request"]
        ritms = [b for t, b in fake.posts if t == "sc_req_item"]
        sc_tasks = [b for t, b in fake.posts if t == "sc_task"]
        self.assertGreaterEqual(len(reqs), 5)
        self.assertEqual(len(ritms), len(reqs))
        self.assertEqual(len(sc_tasks), len(ritms) * 2)
        for ritm in ritms:
            self.assertTrue(ritm.get("request"))
            self.assertEqual(ritm.get("cat_item"), "cat_item_01")
            self.assertTrue(ritm.get("cmdb_ci"))
            self.assertTrue(ritm.get("business_service"))
        for task in sc_tasks:
            self.assertTrue(task.get("request"))
            self.assertTrue(task.get("request_item"))

    def test_run_enforces_change_quotas(self):
        fake, _summary = self._run_with_fake(ENGLISH_PACK)
        created_changes = [b for t, b in fake.posts if t == "change_request"]
        # 8 in Implement + 8 Closed + pipeline top-up to 16 active (fake reports 3)
        self.assertEqual(len(created_changes), 8 + 8 + (16 - 3))


if __name__ == "__main__":
    unittest.main()
