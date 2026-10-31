"""The hand-computed evaluation set doubles as an end-to-end regression suite."""

from pathlib import Path

from paperlane.assistant.rules import RuleInterpreter
from paperlane.assistant.service import Assistant
from paperlane.catalog import Catalog
from paperlane.evaluation import load_cases, run_evaluation

CASES = Path(__file__).resolve().parents[1] / "eval" / "cases.yaml"


def test_every_core_case_passes_with_the_offline_interpreter(catalog: Catalog) -> None:
    report = run_evaluation(
        Assistant(lambda: catalog, RuleInterpreter()), load_cases(CASES), "cases"
    )
    failures = {r.case.id: r.failures for r in report.results if not r.passed}
    assert failures == {}
