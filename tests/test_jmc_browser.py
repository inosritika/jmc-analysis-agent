from __future__ import annotations

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from jmc_dfs_agent.jmc_browser import (
    _build_dashboard_job_match_text,
    _build_run_targets,
    _dashboard_job_targets,
    _build_jmc_subpage_url,
    _build_page_data_payload,
    _build_log_path_hint,
    _decode_eval_output,
    _has_application_monitor_details,
    _job_run_present_in_page_text,
    _is_blank_page_snapshot,
    _monitor_details_score,
    _normalize_for_match,
    _snapshot_is_incidents_page,
    _snapshot_is_login_ready,
    _snapshot_needs_recovery,
    _parse_tab_list_json,
    _parse_tab_list_text,
    _snapshot_has_monitor_ids,
    extract_monitor_details_from_page_text,
    infer_jmc_status_from_page_text,
)
from jmc_dfs_agent.models import RunStatus


class JmcBrowserTests(unittest.TestCase):
    def test_infer_status_from_status_label(self) -> None:
        status, status_text, status_line = infer_jmc_status_from_page_text(
            """
            JMC Job Details
            Job ID: 12345
            Status: Succeeded
            Last updated: 2026-04-18
            """
        )
        self.assertEqual(status, RunStatus.SUCCESS)
        self.assertEqual(status_text, "Succeeded")
        self.assertIn("Status:", status_line or "")

    def test_infer_status_from_state_line(self) -> None:
        status, status_text, _ = infer_jmc_status_from_page_text(
            """
            Run Information
            State - FAILED
            """
        )
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual(status_text, "FAILED")

    def test_terminal_status_preferred_over_running_status_line(self) -> None:
        status, status_text, status_line = infer_jmc_status_from_page_text(
            """
            Job Run ID: 15038
            Status: Failed
            Step Name: DataFlow App And Run
            Status Running
            """
        )
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual((status_text or "").lower(), "failed")
        self.assertIn("Failed", status_line or "")

    def test_returns_unknown_for_non_status_text(self) -> None:
        status, status_text, status_line = infer_jmc_status_from_page_text(
            """
            Logs page
            Error summary section
            Click to view stderr
            """
        )
        self.assertIsNone(status)
        self.assertIsNone(status_text)
        self.assertIsNone(status_line)

    def test_infer_status_from_job_context_lines(self) -> None:
        status, status_text, status_line = infer_jmc_status_from_page_text(
            """
            Jobs
            job_001    OwnerA   Succeeded
            job_002    OwnerB   Running
            """,
            job_id="job_001",
        )
        self.assertEqual(status, RunStatus.SUCCESS)
        self.assertEqual(status_text.lower(), "succeeded")
        self.assertIn("job_001", status_line or "")

    def test_infer_status_from_selector_in_table_page(self) -> None:
        status, status_text, status_line = infer_jmc_status_from_page_text(
            """
            Job Name
            Latest Status
            foo.setup.123
            Failed
            bar.setup.456
            Completed
            """,
            job_id="placeholder",
            job_match_text="foo.setup.123",
        )
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual(status_text.lower(), "failed")
        self.assertIn("Failed", status_line or "")

    def test_selector_missing_does_not_guess_from_other_rows(self) -> None:
        status, status_text, status_line = infer_jmc_status_from_page_text(
            """
            Job Name
            Latest Status
            CopilotAssistantCleanupJob
            Completed
            """,
            job_id="3001",
            job_match_text="SYSTEM.CopilotSetup.3001",
        )
        self.assertIsNone(status)
        self.assertIsNone(status_text)
        self.assertIsNone(status_line)

    def test_completed_with_errors_is_failed(self) -> None:
        status, status_text, _ = infer_jmc_status_from_page_text(
            """
            Job Name
            baz.setup.789
            CompletedWithErrors
            """,
            job_match_text="baz.setup.789",
        )
        self.assertEqual(status, RunStatus.FAILED)
        self.assertIn("completedwitherrors", (status_text or "").lower())

    def test_extract_monitor_details(self) -> None:
        details = extract_monitor_details_from_page_text(
            """
            Job ID: 3001
            Job Run ID: 15038
            Status: Failed
            Message:
            Application ID : ocid1.dataflowapplication.oc1.ap-mumbai-1.abc123
            Run Id : ocid1.dataflowrun.oc1.ap-mumbai-1.xyz789
            Run Request Id : 5A7/BD0538ED24E499D468AE9213D71A1/4F11D8E4DB1260E19257E269424F4DD7
            archiveUri : oci://sci50_APPS@fawdev/26.51/Copilot/
            """
        )
        self.assertEqual(details["job_run_id"], "15038")
        self.assertEqual(details["application_id"], "ocid1.dataflowapplication.oc1.ap-mumbai-1.abc123")
        self.assertEqual(details["dataflow_run_id"], "ocid1.dataflowrun.oc1.ap-mumbai-1.xyz789")
        self.assertEqual(details["run_request_id"], "5A7/BD0538ED24E499D468AE9213D71A1/4F11D8E4DB1260E19257E269424F4DD7")
        self.assertEqual(details["archive_uri"], "oci://sci50_APPS@fawdev/26.51/Copilot/")

    def test_extract_monitor_details_with_wrapped_ids(self) -> None:
        details = extract_monitor_details_from_page_text(
            """
            Job ID: 3001
            Message:
            Application ID : ocid1.dataflowapplication.oc1.ap-mumbai-
            1.anrg6ljrggvcvqaa6qpaly36ri3qhtuamy6dbr3epgcdlhirsh7rbc5jvzba
            Run Id : ocid1.dataflowrun.oc1.ap-mumbai-
            1.anrg6ljrggvcvqaaage3baa22yevi34olxcyak43snbfgc6nnt4c5ez3k7yba
            Run Request Id :
            10FA1F92765D42E1B4AD58FD81A3BC3D/9741AA237EA11B784DCCE569424F4D68/342FBEDB95DDCB9BF22C7D7890DB
            3EE0
            """
        )
        self.assertEqual(
            details["application_id"],
            "ocid1.dataflowapplication.oc1.ap-mumbai-1.anrg6ljrggvcvqaa6qpaly36ri3qhtuamy6dbr3epgcdlhirsh7rbc5jvzba",
        )
        self.assertEqual(
            details["dataflow_run_id"],
            "ocid1.dataflowrun.oc1.ap-mumbai-1.anrg6ljrggvcvqaaage3baa22yevi34olxcyak43snbfgc6nnt4c5ez3k7yba",
        )
        self.assertEqual(
            details["run_request_id"],
            "10FA1F92765D42E1B4AD58FD81A3BC3D/9741AA237EA11B784DCCE569424F4D68/342FBEDB95DDCB9BF22C7D7890DB3EE0",
        )

    def test_monitor_details_score_prefers_application_and_run_request(self) -> None:
        weak = {
            "job_run_id": "1",
            "application_id": None,
            "dataflow_run_id": None,
            "run_request_id": None,
            "archive_uri": "oci://bucket@ns/a",
        }
        strong = {
            "job_run_id": "1",
            "application_id": "ocid1.dataflowapplication.oc1.ap-mumbai-1.x",
            "dataflow_run_id": "ocid1.dataflowrun.oc1.ap-mumbai-1.y",
            "run_request_id": "AAA/BBB/CCC",
            "archive_uri": None,
        }
        self.assertTrue(_monitor_details_score(strong) > _monitor_details_score(weak))
        self.assertFalse(_has_application_monitor_details(weak))
        self.assertTrue(_has_application_monitor_details(strong))

    def test_build_log_path_hint(self) -> None:
        hint = _build_log_path_hint(
            application_id="ocid1.dataflowapplication.oc1.x",
            dataflow_run_id="ocid1.dataflowrun.oc1.y",
            run_request_id="AAA/BBB/CCC",
            archive_uri=None,
        )
        self.assertEqual(hint, "ocid1.dataflowapplication.oc1.x/ocid1.dataflowrun.oc1.y/AAA/BBB/CCC")

    def test_build_page_data_payload(self) -> None:
        payload = _build_page_data_payload(
            job_id="3001",
            run_id="17059",
            customer_type="SYSTEM",
            job_type="CopilotSetup",
            job_match_text="SYSTEM.CopilotSetup.3001",
            jmc_url="https://example.internal/jmc",
            monitor_url="https://example.internal/jmc/monitor",
            page_snapshot={
                "url": "https://example.internal/jmc/job-runs",
                "title": "ORACLE JMC",
                "text": "Job ID 3001 Status Failed",
                "html": "<html>...</html>",
            },
            page_text="Job ID 3001 Status Failed",
            monitor_snapshot={
                "url": "https://example.internal/jmc/monitor",
                "title": "ORACLE JMC",
                "text": "Run Request ID : ABC/DEF",
                "html": "<html>monitor</html>",
            },
            monitor_text="Run Request ID : ABC/DEF",
            status=RunStatus.FAILED,
            status_text="Failed",
            status_line="Status: Failed",
            monitor_details={
                "job_run_id": "15038",
                "application_id": "ocid1.dataflowapplication.oc1.ap-mumbai-1.abc123",
                "dataflow_run_id": "ocid1.dataflowrun.oc1.ap-mumbai-1.xyz789",
                "run_request_id": "ABC/DEF",
                "archive_uri": "oci://bucket@ns/path/",
            },
            log_path_hint="ocid1.dataflowapplication.oc1.ap-mumbai-1.abc123/ocid1.dataflowrun.oc1.ap-mumbai-1.xyz789/ABC/DEF",
        )
        self.assertEqual(payload["status_inference"]["status"], "failed")
        self.assertEqual(payload["job_page"]["url"], "https://example.internal/jmc/job-runs")
        self.assertIn("monitor_page", payload)
        self.assertEqual(payload["job_context"]["run_id"], "17059")
        self.assertEqual(payload["job_context"]["customer_type"], "SYSTEM")
        self.assertEqual(payload["job_context"]["job_type"], "CopilotSetup")

    def test_build_jmc_subpage_url(self) -> None:
        url = _build_jmc_subpage_url(
            "https://example.internal/jmc/",
            "jmc/incidents",
            {"job": "3001", "jobrun": "17059"},
        )
        self.assertIn("ojr=jmc%2Fincidents", url)
        self.assertIn("job=3001", url)
        self.assertIn("jobrun=17059", url)

    def test_dashboard_job_targets(self) -> None:
        targets = _dashboard_job_targets(
            job_id="3001",
            job_match_text="SYSTEM.CopilotSetup.3001",
            customer_type="SYSTEM",
            job_type="CopilotSetup",
        )
        self.assertIn("SYSTEM.CopilotSetup.3001", targets)
        self.assertIn("CopilotSetup.3001", targets)
        self.assertIn("3001", targets)

    def test_build_dashboard_job_match_text(self) -> None:
        self.assertEqual(
            _build_dashboard_job_match_text(job_id="3001", customer_type="SYSTEM", job_type="CopilotSetup"),
            "SYSTEM.CopilotSetup.3001",
        )

    def test_build_run_targets(self) -> None:
        targets = _build_run_targets(
            run_id="2604200617059",
            customer_type="SYSTEM",
            job_type="CopilotFactorySetUp",
        )
        self.assertIn("2604200617059", targets)
        self.assertIn("CopilotFactorySetUp.SYSTEM.2604200617059", targets)

    def test_job_run_present_in_page_text(self) -> None:
        self.assertTrue(
            _job_run_present_in_page_text(
                """
                Job ID
                3001
                Run ID
                CopilotFactorySetUp.SYSTEM.2604200617059
                """,
                job_id="3001",
                run_id="17059",
            )
        )
        self.assertFalse(
            _job_run_present_in_page_text(
                """
                Job ID
                3001
                Run ID
                CopilotFactorySetUp.SYSTEM.2604200617059
                """,
                job_id="3001",
                run_id="99999",
            )
        )

    def test_job_run_present_with_ui_text_variants(self) -> None:
        self.assertTrue(
            _job_run_present_in_page_text(
                """
                Job ID
                3001
                Run ID
                CopilotFactorySetUp SYSTEM 2604200617059
                """,
                job_id="3001",
                run_id="2604200617059",
            )
        )

    def test_job_run_present_without_explicit_job_id(self) -> None:
        self.assertTrue(
            _job_run_present_in_page_text(
                """
                Run ID
                CopilotFactorySetUp.SYSTEM.2604200617059
                Status
                Completed (100%)
                """,
                job_id="3001",
                run_id="2604200617059",
            )
        )

    def test_snapshot_is_incidents_page(self) -> None:
        self.assertTrue(
            _snapshot_is_incidents_page(
                {
                    "url": "https://example.internal/jmc/?ojr=jmc%2Fincidents&job=3001",
                    "title": "Oracle FAW JMC",
                    "text": "Payload Message Step # DataFlow App And Run",
                    "html": "<html></html>",
                }
            )
        )
        self.assertFalse(
            _snapshot_is_incidents_page(
                {
                    "url": "https://example.internal/jmc/?ojr=jmc%2Fdashboard",
                    "title": "Oracle FAW JMC",
                    "text": "Job Runs Dashboard",
                    "html": "<html></html>",
                }
            )
        )

    def test_snapshot_is_login_ready(self) -> None:
        self.assertTrue(
            _snapshot_is_login_ready(
                {
                    "url": "https://sci50mt.private1.fawdev02bom.oraclevcn.com/jmc/?ojr=jmc%2Fdashboard",
                    "title": "Oracle FAW JMC",
                    "text": "Dashboard Job Runs Monitor",
                    "html": "<html></html>",
                },
                jmc_url="https://sci50mt.private1.fawdev02bom.oraclevcn.com/jmc/",
            )
        )
        self.assertFalse(
            _snapshot_is_login_ready(
                {
                    "url": "about:blank",
                    "title": "",
                    "text": "",
                    "html": "<html></html>",
                },
                jmc_url="https://sci50mt.private1.fawdev02bom.oraclevcn.com/jmc/",
            )
        )

    def test_snapshot_has_monitor_ids(self) -> None:
        self.assertTrue(
            _snapshot_has_monitor_ids(
                "Application ID : ocid1.dataflowapplication.oc1.ap-mumbai-1.x Run Request Id : AAA/BBB/CCC"
            )
        )
        self.assertFalse(_snapshot_has_monitor_ids("DFS Application deleted successfully"))

    def test_normalize_for_match(self) -> None:
        self.assertEqual(
            _normalize_for_match("CopilotFactorySetUp.SYSTEM.2604200617059"),
            "copilotfactorysetupsystem2604200617059",
        )

    def test_decode_eval_output_nested_json(self) -> None:
        decoded = _decode_eval_output(
            "\"{\\\"url\\\":\\\"about:blank\\\",\\\"title\\\":\\\"\\\",\\\"text\\\":\\\"\\\"}\""
        )
        self.assertIsInstance(decoded, dict)
        self.assertEqual(decoded.get("url"), "about:blank")

    def test_blank_page_detection(self) -> None:
        self.assertTrue(
            _is_blank_page_snapshot(
                {
                    "url": "about:blank",
                    "title": "",
                    "text": "",
                    "html": "<html><body></body></html>",
                }
            )
        )
        self.assertTrue(
            _is_blank_page_snapshot(
                {
                    "url": "about:blank",
                    "title": "",
                    "text": "Some helper text from automation layer",
                    "html": "<html><body></body></html>",
                }
            )
        )

    def test_snapshot_needs_recovery(self) -> None:
        self.assertTrue(
            _snapshot_needs_recovery(
                {"url": "about:blank", "title": "", "text": "", "html": ""},
                None,
            )
        )
        self.assertTrue(
            _snapshot_needs_recovery(
                {"url": "https://x/jmc", "title": "JMC", "text": "tiny", "html": "<html></html>"},
                None,
            )
        )
        self.assertFalse(
            _snapshot_needs_recovery(
                {"url": "https://x/jmc", "title": "JMC", "text": "Status: Failed for job 3001", "html": "<html></html>"},
                RunStatus.FAILED,
            )
        )

    def test_parse_tab_list_text(self) -> None:
        tabs = _parse_tab_list_text(
            """
            * 0 about:blank
              1 https://example.internal/jmc Monitor
              2 https://example.internal/jmc/job-runs Job Runs
            """
        )
        self.assertEqual([tab.index for tab in tabs], [0, 1, 2])
        self.assertEqual(tabs[1].url, "https://example.internal/jmc")

    def test_parse_tab_list_json(self) -> None:
        tabs = _parse_tab_list_json(
            """
            {"tabs":[
                {"index":0,"url":"about:blank","title":"Blank"},
                {"index":3,"url":"https://example.internal/jmc/monitor","title":"Monitor"}
            ]}
            """
        )
        self.assertEqual(len(tabs), 2)
        self.assertEqual(tabs[1].index, 3)
        self.assertEqual(tabs[1].title, "Monitor")
        self.assertFalse(
            _is_blank_page_snapshot(
                {
                    "url": "https://example.com",
                    "title": "JMC",
                    "text": "Status: Failed",
                    "html": "<html><body>Status: Failed</body></html>",
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
