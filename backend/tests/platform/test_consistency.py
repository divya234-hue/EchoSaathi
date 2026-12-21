"""Lists that live in two places must agree.

- The label values the metrics history passes to Prometheus, and the allowlists
  (`SAVE_STAGES`, `METRICS_WORKERS`) that the API reads back.
- The alert rules in deploy/prometheus and the metrics the server exports.
- The dimension values the dashboard asks for (web/src/pages/metrics/read.ts) and
  the values the server records.

Plain text and AST reading only: no YAML parser, no browser, no network.
"""

import ast
import re
import unittest
from pathlib import Path

from prometheus_client import REGISTRY

from app.core import metrics, telemetry
from app.services import metrics as history

ROOT = Path(__file__).resolve().parents[3]
HISTORY = Path(history.__file__)
RULES = ROOT / "deploy" / "prometheus" / "echosaathi-metrics.rules.yml"
SCRAPE = ROOT / "deploy" / "prometheus" / "scrape-config.example.yml"
READ_TS = ROOT / "web" / "src" / "pages" / "metrics" / "read.ts"
PERSISTENCE_METRICS = {
    "metrics_save_failures_total",
    "metrics_unsaved_minutes",
    "metrics_last_save_timestamp_seconds",
    "metrics_dropped_minutes_total",
    "metrics_worker_restarts_total",
}


def literal_arguments(function: str, position: int) -> set[str]:
    """String literals passed as argument `position` to any call of `*.function(...)`."""
    found = set()
    for node in ast.walk(ast.parse(HISTORY.read_text("utf-8"))):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == function
            and len(node.args) > position
            and isinstance(node.args[position], ast.Constant)
        ):
            found.add(node.args[position].value)
    return found


class LabelAllowlistTest(unittest.TestCase):
    def test_every_save_stage_used_is_listed_and_every_listed_one_is_used(self):
        used = literal_arguments("_guarded", 1) | literal_arguments("labels", 0)
        self.assertEqual(used, set(metrics.SAVE_STAGES))

    def test_every_worker_started_is_listed_and_every_listed_one_is_started(self):
        self.assertEqual(literal_arguments("_supervise", 0), set(metrics.METRICS_WORKERS))


def rules() -> str:
    return RULES.read_text("utf-8")


def alerts() -> list[str]:
    """The text of each rule, from its `- alert:` line to the next."""
    return re.split(r"\n(?=[ \t]*- alert:)", rules())[1:]


class AlertRulesTest(unittest.TestCase):
    def test_every_metric_named_is_exported(self):
        named = set(re.findall(r"\bmetrics_[a-z_]+", rules()))
        exported = set(REGISTRY._names_to_collectors)
        self.assertEqual(named - exported, set())
        self.assertEqual(named, PERSISTENCE_METRICS)  # and each one is watched

    def test_label_values_are_ones_the_server_uses(self):
        self.assertLessEqual(
            set(re.findall(r'stage="([a-z]+)"', rules())), set(metrics.SAVE_STAGES)
        )
        self.assertLessEqual(
            set(re.findall(r'worker="([a-z]+)"', rules())), set(metrics.METRICS_WORKERS)
        )
        self.assertEqual(set(re.findall(r'job="([a-z]+)"', rules())), {"echosaathi"})
        self.assertIn("job_name: echosaathi", SCRAPE.read_text("utf-8"))

    def test_each_alert_has_a_unique_name_a_severity_and_a_summary(self):
        names = [re.search(r"- alert:\s*(\w+)", text).group(1) for text in alerts()]
        self.assertGreaterEqual(len(names), 8)
        self.assertEqual(len(names), len(set(names)))
        for text in alerts():
            self.assertRegex(text, r"\n\s+severity: (warning|critical)\n")
            self.assertRegex(text, r"\n\s+expr:")
            self.assertRegex(text, r"\n\s+summary:")

    def test_every_alert_has_a_firing_case_in_the_promtool_tests(self):
        tests = (RULES.parent / "echosaathi-metrics.rules.test.yml").read_text("utf-8")
        firing = set(re.findall(r"alertname: (\w+)\n\s+exp_alerts:", tests))
        names = {re.search(r"- alert:\s*(\w+)", text).group(1) for text in alerts()}
        self.assertEqual(names - firing, set())

    def test_thresholds_match_the_server(self):
        critical = re.search(
            r"metrics_unsaved_minutes\{[^}]*\} > (\d+)\n\s+labels:\n\s+severity: critical", rules()
        )
        self.assertIsNotNone(critical)
        self.assertLess(int(critical.group(1)), telemetry.MAX_PENDING_MINUTES)
        self.assertIn(f"{telemetry.MAX_PENDING_MINUTES} minutes", rules())

    def test_no_credentials_in_the_examples(self):
        for path in (RULES, SCRAPE):
            text = path.read_text("utf-8")
            self.assertNotRegex(text, r"(?m)^\s*(credentials|bearer_token|password):")
            self.assertNotRegex(text, r"@[a-z0-9-]+\.[a-z]")  # no e-mail addresses
        self.assertIn("credentials_file:", SCRAPE.read_text("utf-8"))


def typescript_list(name: str) -> list[str]:
    match = re.search(rf"export const {name} = \[([^\]]*)\]", READ_TS.read_text("utf-8"))
    assert match, f"{name} not found in read.ts"
    return re.findall(r'"([^"]+)"', match.group(1))


class DashboardValuesTest(unittest.TestCase):
    def test_the_dashboard_asks_for_values_the_server_records(self):
        series = telemetry.SERIES
        provider = series["provider_requests"]
        self.assertEqual(set(typescript_list("PROVIDERS")), set(provider.a))
        self.assertEqual(set(typescript_list("PROVIDER_OUTCOMES")), set(provider.b))
        self.assertLessEqual(set(typescript_list("FAILED_OUTCOMES")), set(provider.b))
        self.assertLessEqual(set(typescript_list("SERVED_OUTCOMES")), set(provider.b))
        self.assertEqual(set(typescript_list("LLM_PURPOSES")), set(series["llm_latency"].a))
        self.assertLessEqual(set(typescript_list("LLM_FAILED")), set(series["llm_latency"].b))
        self.assertEqual(set(typescript_list("WS_OUTCOMES")), set(series["ws_closes"].a))

    def test_served_and_failed_do_not_overlap(self):
        self.assertFalse(
            set(typescript_list("FAILED_OUTCOMES")) & set(typescript_list("SERVED_OUTCOMES"))
        )


if __name__ == "__main__":
    unittest.main()
