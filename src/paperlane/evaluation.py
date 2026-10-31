"""Run the evaluation set and report case by case, failures included.

A case is one or more customer messages plus what a good salesperson would do: quote a specific
product at a specific total (to the satang), ask a clarifying question, offer alternatives, or say
PaperLane doesn't carry it. Expected totals were worked out by hand from the price list and the
pricing rules, never by running this code.
"""

import json
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from paperlane.assistant.resolve import ItemResult, Outcome
from paperlane.assistant.service import Assistant, AssistantReply

_METRICS = (
    ("Cases fully correct", "cases"),
    ("Item outcome (quote / ask / alternatives / not carried)", "outcomes"),
    ("Recommended product", "products"),
    ("Order total, exact to the satang", "totals"),
)


class ItemExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Outcome
    sku: str | None = None  # the product that should be recommended
    alternatives_include: list[str] = Field(default_factory=list)
    unavailable_include: list[str] = Field(default_factory=list)


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ItemExpectation]
    total: Decimal | None = None
    within_budget: bool | None = None
    reply_includes: list[str] = Field(default_factory=list)
    reply_excludes: list[str] = Field(default_factory=list)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    description: str
    turns: list[str] = Field(min_length=1)
    expect: Expectation


class CaseResult(BaseModel):
    case: Case
    failures: list[str]
    reply: str
    interpreter: str
    catalog_run_id: int
    observed_skus: list[str | None]
    observed_total: Decimal | None
    latency_ms: int

    @property
    def passed(self) -> bool:
        return not self.failures


class EvaluationReport(BaseModel):
    case_set: str  # the cases file stem, e.g. "cases" or "stress"
    interpreter: str
    started_at: datetime
    catalog_run_id: int
    results: list[CaseResult]

    def metric(self, name: str) -> tuple[int, int]:
        """(hits, total) for 'cases', 'outcomes', 'products' or 'totals'."""
        hits: list[bool] = []
        for result in self.results:
            items = result.case.expect.items
            if name == "cases":
                hits.append(result.passed)
            elif name == "outcomes":
                hits += [
                    not _failed(result, f"item {n}: outcome") for n in range(1, len(items) + 1)
                ]
            elif name == "products":
                hits += [
                    not _failed(result, f"item {n}: recommended")
                    for n, item in enumerate(items, start=1)
                    if item.sku
                ]
            elif name == "totals" and result.case.expect.total is not None:
                hits.append(not _failed(result, "total"))
        return sum(hits), len(hits)

    def wrong_quotes(self) -> list[str]:
        """Cases where a quote was issued but for the wrong product or total: the costly failure.
        A clarifying question instead of a quote is a miss, but a safe one."""
        return [
            result.case.id
            for result in self.results
            if result.observed_total is not None
            and (_failed(result, "total") or any("recommended" in f for f in result.failures))
        ]


def load_cases(path: Path) -> list[Case]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [Case.model_validate(case) for case in raw["cases"]]


def run_evaluation(assistant: Assistant, cases: Sequence[Case], case_set: str) -> EvaluationReport:
    started = datetime.now(UTC)
    results = [_run_case(assistant, case) for case in cases]
    return EvaluationReport(
        case_set=case_set,
        interpreter=assistant.interpreter_name,
        started_at=started,
        catalog_run_id=max((result.catalog_run_id for result in results), default=0),
        results=results,
    )


def check(reply: AssistantReply, expect: Expectation) -> list[str]:
    """Every way the final reply misses the expectation, in plain words."""
    items = reply.resolution.items
    failures: list[str] = []
    if len(items) != len(expect.items):
        failures.append(f"items: expected {len(expect.items)}, got {len(items)}")
    for index, (wanted, got) in enumerate(zip(expect.items, items, strict=False), start=1):
        failures += _check_item(index, wanted, got)

    quote = reply.resolution.quote
    if expect.total is not None:
        observed = quote.total if quote else None
        if observed != expect.total:
            failures.append(f"total: expected {_money(expect.total)}, got {_money(observed)}")
    elif quote is not None and all(item.outcome is not Outcome.MATCHED for item in expect.items):
        failures.append(f"total: expected no quote, got {_money(quote.total)}")

    budget = reply.resolution.budget
    if expect.within_budget is not None:
        observed_within = budget.within_budget if budget else None
        if observed_within != expect.within_budget:
            failures.append(
                f"budget: expected within={expect.within_budget}, got {observed_within}"
            )

    text = reply.reply.casefold()
    failures += [f"reply lacks {p!r}" for p in expect.reply_includes if p.casefold() not in text]
    failures += [f"reply contains {p!r}" for p in expect.reply_excludes if p.casefold() in text]
    return failures


def write_report(report: EvaluationReport, directory: Path) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{report.case_set}_{report.interpreter.split()[0]}"
    markdown = directory / f"{stem}.md"
    data = directory / f"{stem}.json"
    markdown.write_text(render_markdown(report), encoding="utf-8")
    payload = json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False)
    data.write_text(payload + "\n", encoding="utf-8")
    return markdown, data


def render_markdown(report: EvaluationReport) -> str:
    lines = [
        f"# Evaluation: `{report.case_set}` set, `{report.interpreter}` interpreter",
        "",
        f"Run {report.started_at:%Y-%m-%d %H:%M} UTC with `paperlane eval` against catalog "
        f"snapshot {report.catalog_run_id}, ingested from the pinned v1 site in `data/site_v1`.",
        "",
        "| Metric | Result |",
        "| --- | --- |",
    ]
    for label, name in _METRICS:
        hits, total = report.metric(name)
        if total:
            lines.append(f"| {label} | {hits}/{total} ({hits / total:.0%}) |")
    lines.append(f"| Wrong quotes issued (wrong product or total) | {len(report.wrong_quotes())} |")
    latencies = [result.latency_ms for result in report.results]
    if latencies:
        lines.append(f"| Mean latency per turn | {sum(latencies) / len(latencies):.0f} ms |")
    lines += [
        "",
        "| Case | What it tests | Result | Total | Details |",
        "| --- | --- | --- | --- | --- |",
    ]
    for result in report.results:
        verdict = "pass" if result.passed else "**FAIL**"
        details = "; ".join(result.failures) or "—"
        lines.append(
            f"| {result.case.id} | {result.case.description} | {verdict} | "
            f"{_money(result.observed_total)} | {details} |"
        )
    failed = [result for result in report.results if not result.passed]
    if failed:
        lines += ["", "## Failed cases", ""]
        for result in failed:
            lines += [f"### {result.case.id}: {result.case.description}", ""]
            lines += [f"> {turn}" for turn in result.case.turns]
            lines += ["", "```text", result.reply, "```", ""]
    return "\n".join(lines) + "\n"


def _run_case(assistant: Assistant, case: Case) -> CaseResult:
    session_id = None
    started = time.perf_counter()
    reply: AssistantReply | None = None
    for message in case.turns:
        reply = assistant.respond(message, session_id)
        session_id = reply.session_id
    if reply is None:
        raise ValueError(f"case {case.id} has no turns")
    quote = reply.resolution.quote
    return CaseResult(
        case=case,
        failures=check(reply, case.expect),
        reply=reply.reply,
        interpreter=reply.interpreter,
        catalog_run_id=reply.catalog_run_id,
        observed_skus=[
            i.recommended.sku if i.recommended else None for i in reply.resolution.items
        ],
        observed_total=quote.total if quote else None,
        latency_ms=round((time.perf_counter() - started) * 1000 / len(case.turns)),
    )


def _check_item(index: int, wanted: ItemExpectation, got: ItemResult) -> list[str]:
    failures = []
    if got.outcome is not wanted.outcome:
        failures.append(
            f"item {index}: outcome expected {wanted.outcome.value}, got {got.outcome.value}"
        )
    recommended = got.recommended.sku if got.recommended else None
    if wanted.sku and recommended != wanted.sku:
        failures.append(f"item {index}: recommended expected {wanted.sku}, got {recommended}")
    offered = {offer.sku for offer in got.alternatives}
    failures += [
        f"item {index}: alternatives lack {sku}"
        for sku in wanted.alternatives_include
        if sku not in offered
    ]
    unavailable = {offer.sku for offer in got.unavailable}
    failures += [
        f"item {index}: did not flag {sku} as unavailable"
        for sku in wanted.unavailable_include
        if sku not in unavailable
    ]
    return failures


def _failed(result: CaseResult, prefix: str) -> bool:
    return any(failure.startswith(prefix) for failure in result.failures)


def _money(amount: Decimal | None) -> str:
    return f"฿{amount:,.2f}" if amount is not None else "none"
