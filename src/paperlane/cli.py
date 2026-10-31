"""Command line: ingest the site, inspect products, price a quote, chat, serve the API, evaluate."""

import tempfile
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.table import Table

from paperlane.assistant.service import Assistant
from paperlane.bootstrap import CatalogNotReadyError, LiveCatalog, build_assistant
from paperlane.catalog import Catalog
from paperlane.config import InterpreterChoice, Settings
from paperlane.domain.money import format_thb
from paperlane.domain.product import StockStatus, sides_label
from paperlane.domain.units import parse_size
from paperlane.evaluation import load_cases, run_evaluation, write_report
from paperlane.ingest.http import FetchError, PoliteClient
from paperlane.ingest.local import ingest_saved_copy
from paperlane.ingest.pipeline import IngestReport, ingest_site
from paperlane.log import configure_logging
from paperlane.pricing import (
    PriceLimit,
    UnavailableItemError,
    build_quote,
    cheaper_tier_hint,
    check_budget,
)
from paperlane.store import CatalogStore

app = typer.Typer(
    help="PaperLane sales assistant: chat requests in, the right products and an exact quote out.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console(highlight=False)

DbOption = Annotated[
    Path | None, typer.Option("--db", help="SQLite file [default: data/paperlane.db]")
]
InterpreterOption = Annotated[
    InterpreterChoice | None,
    typer.Option(help="auto = Claude if ANTHROPIC_API_KEY is set, else rules [default: auto]"),
]
VerboseOption = Annotated[bool, typer.Option("--verbose", "-v", help="Log events as JSON lines.")]


@app.command()
def ingest(
    site_url: Annotated[str | None, typer.Option(help="Site root to crawl.")] = None,
    site_dir: Annotated[
        Path | None, typer.Option(help="Unzipped site folder (the one with index.html).")
    ] = None,
    db: DbOption = None,
    verbose: VerboseOption = False,
) -> None:
    """Crawl the site into a new catalog snapshot. This is also the refresh path."""
    configure_logging("INFO" if verbose else "WARNING")
    settings = _settings(db)
    store = CatalogStore(settings.db_path)
    try:
        if site_dir is not None:
            with console.status("Ingesting the saved copy…"):
                report = ingest_saved_copy(
                    site_dir,
                    store,
                    user_agent=settings.user_agent,
                    pricing_path_template=settings.pricing_path_template,
                )
        else:
            report = _crawl(site_url or settings.site_url, store, settings)
    except (FetchError, FileNotFoundError) as error:
        console.print(f"[red]Ingest failed:[/red] {error}\nThe previous catalog stays live.")
        raise typer.Exit(1) from error
    _print_ingest_report(report)


@app.command()
def products(
    category: Annotated[str | None, typer.Option(help="Category id, e.g. printing.")] = None,
    size: Annotated[str | None, typer.Option(help="Size, e.g. A4 or letter.")] = None,
    db: DbOption = None,
) -> None:
    """List the products in the live catalog snapshot."""
    catalog = _catalog(_settings(db))
    wanted_size = parse_size(size) if size else None
    table = Table(
        "Item",
        "Name",
        "Size",
        "gsm",
        "Finish",
        "Colour / print",
        "Pack",
        "Price",
        "Volume",
        "Stock",
        title=f"Catalog snapshot {catalog.snapshot.run_id}",
    )
    for product in catalog.products:
        if category and product.category != category:
            continue
        if wanted_size and (product.size is None or product.size.code != wanted_size.code):
            continue
        print_option = (
            f"{sides_label(product.sides)}, {product.colour_mode.label}"
            if product.sides and product.colour_mode
            else product.paper_colour or ""
        )
        price = format_thb(product.sale_price or product.list_price)
        if product.sale_price:
            price += " (sale)"
        volume = ", ".join(
            f"{tier.min_qty}+ {format_thb(tier.unit_price)}" for tier in product.tiers
        )
        table.add_row(
            product.sku,
            product.name,
            product.size.name if product.size else "",
            str(product.weight_gsm or ""),
            product.finish or "",
            print_option,
            product.pack_description,
            price,
            volume,
            _stock(product.stock),
        )
    console.print(table)


@app.command()
def quote(
    items: Annotated[list[str], typer.Argument(help="Order lines as SKU:PACKS.")],
    budget: Annotated[str | None, typer.Option(help="Order budget in THB.")] = None,
    budget_includes_vat: Annotated[
        bool | None, typer.Option("--budget-includes-vat/--budget-excludes-vat")
    ] = None,
    db: DbOption = None,
) -> None:
    """Price an order with the deterministic engine (no model involved)."""
    catalog = _catalog(_settings(db))
    order = []
    for item in items:
        sku, _, pack_text = item.partition(":")
        found = catalog.get(sku)
        if found is None or not pack_text.isdigit() or int(pack_text) < 1:
            raise typer.BadParameter(
                f"{item!r}: expected an item code and packs, e.g. PL-CP-A4-80:10"
            )
        order.append((found, int(pack_text)))
    try:
        priced = build_quote(order)
    except UnavailableItemError as error:
        console.print(f"[red]Cannot quote:[/red] {error}")
        raise typer.Exit(1) from error
    table = Table("Item", "Packs", "Unit price", "Basis", "Amount")
    for line in priced.lines:
        basis = line.unit_price.basis.value
        if line.unit_price.tier_min_qty:
            basis += f" ({line.unit_price.tier_min_qty}+)"
        table.add_row(
            line.sku,
            str(line.packs),
            format_thb(line.unit_price.amount),
            basis,
            format_thb(line.line_total),
        )
    table.add_row("Subtotal", "", "", "", format_thb(priced.subtotal))
    table.add_row("Delivery", "", "", "", format_thb(priced.delivery))
    table.add_row("VAT 7%", "", "", "", format_thb(priced.vat))
    table.add_row("[bold]Total[/bold]", "", "", "", f"[bold]{format_thb(priced.total)}[/bold]")
    console.print(table)
    if budget is not None:
        limit = PriceLimit(
            amount=_decimal(budget),
            includes_vat=bool(budget_includes_vat),
            vat_stated=budget_includes_vat is not None,
        )
        result = check_budget(priced, limit)
        verdict = "within budget" if result.within_budget else "over budget"
        console.print(
            f"Budget {format_thb(limit.amount)} vs {format_thb(result.compared_amount)}: {verdict}"
        )
    for product, packs in order:
        if hint := cheaper_tier_hint(product, packs):
            console.print(
                f"Tip: {hint.packs} packs of {hint.sku} cost {format_thb(hint.line_total)}"
                f" (vs {format_thb(hint.current_line_total)} for {packs})."
            )


@app.command()
def chat(
    interpreter: InterpreterOption = None, db: DbOption = None, verbose: VerboseOption = False
) -> None:
    """Talk to the assistant in the terminal. '/new' starts over, 'exit' quits."""
    configure_logging("INFO" if verbose else "WARNING")
    assistant = _assistant(_settings(db), interpreter)
    console.print(
        f"PaperLane assistant ({assistant.interpreter_name}). '/new' starts over, 'exit' quits."
    )
    session_id = None
    while True:
        try:
            message = console.input("[bold green]you>[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if message.lower() in {"exit", "quit"}:
            break
        if message == "/new":
            session_id = None
            continue
        if message:
            reply = assistant.respond(message, session_id)
            session_id = reply.session_id
            console.print(reply.reply, markup=False)
            console.print(f"[dim]({reply.interpreter})[/dim]")


@app.command()
def ask(
    message: str,
    interpreter: InterpreterOption = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the full structured reply.")
    ] = False,
    db: DbOption = None,
) -> None:
    """Send one message and print the reply."""
    configure_logging("WARNING")
    reply = _assistant(_settings(db), interpreter).respond(message)
    if as_json:
        console.print_json(reply.model_dump_json())
    else:
        console.print(reply.reply, markup=False)
        console.print(f"[dim]({reply.interpreter})[/dim]")


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8080,
    interpreter: InterpreterOption = None,
    db: DbOption = None,
) -> None:
    """Serve the web chat and the HTTP API (POST /chat, POST /quote, GET /products)."""
    import uvicorn

    from paperlane.api import create_app

    configure_logging("INFO")
    settings = _settings(db, interpreter)
    console.print(f"PaperLane assistant on http://{host}:{port} (API docs at /docs)")
    uvicorn.run(create_app(settings), host=host, port=port, log_config=None)


@app.command(name="eval")
def evaluate(
    cases: Annotated[Path, typer.Option(help="Evaluation cases.")] = Path("eval/cases.yaml"),
    site_dir: Annotated[Path, typer.Option(help="Pinned site copy to evaluate against.")] = Path(
        "data/site_v1/paperlane"
    ),
    out: Annotated[Path, typer.Option(help="Where to write the report.")] = Path("eval/results"),
    interpreter: InterpreterOption = None,
) -> None:
    """Score the assistant on the evaluation set, against the pinned v1 site."""
    configure_logging("WARNING")
    settings = Settings()
    with tempfile.TemporaryDirectory() as workspace:
        store = CatalogStore(Path(workspace) / "eval.db")
        ingest_saved_copy(
            site_dir,
            store,
            user_agent=settings.user_agent,
            pricing_path_template=settings.pricing_path_template,
        )
        assistant = build_assistant(settings, LiveCatalog(store), interpreter)
        with console.status(f"Running {cases} with the {assistant.interpreter_name} interpreter…"):
            report = run_evaluation(assistant, load_cases(cases), case_set=cases.stem)
    markdown, _ = write_report(report, out)
    table = Table("Metric", "Result", title=f"{report.case_set} ({report.interpreter})")
    for label, name in (
        ("Cases", "cases"),
        ("Outcomes", "outcomes"),
        ("Products", "products"),
        ("Totals", "totals"),
    ):
        hits, total = report.metric(name)
        table.add_row(label, f"{hits}/{total}")
    table.add_row("Wrong quotes", str(len(report.wrong_quotes())))
    console.print(table)
    for result in report.results:
        if not result.passed:
            console.print(f"[red]FAIL[/red] {result.case.id}: {'; '.join(result.failures)}")
    console.print(f"Report: {markdown}")


def _crawl(site_url: str, store: CatalogStore, settings: Settings) -> IngestReport:
    with (
        httpx.Client(timeout=settings.request_timeout_seconds, follow_redirects=True) as http,
        console.status("Crawling…") as status,
    ):
        requests = 0

        def show_progress(url: str) -> None:
            nonlocal requests
            requests += 1
            status.update(f"Crawling politely (request {requests}): {url}")

        client = PoliteClient(
            http,
            user_agent=settings.user_agent,
            max_requests_per_second=settings.max_requests_per_second,
            on_request=show_progress,
        )
        return ingest_site(
            site_url, store, client, pricing_path_template=settings.pricing_path_template
        )


def _print_ingest_report(report: IngestReport) -> None:
    console.print(
        f"[green]Snapshot {report.run_id} is live[/green] · {report.site_url}\n"
        f"{report.pages_fetched} pages, {report.requests_made} requests, "
        f"{report.duration_seconds:.0f} s · {len(report.products)} products · "
        f"{len(report.rejected)} rejected · {len(report.warnings)} warnings"
    )
    by_category = Counter(product.category_name for product in report.products)
    unavailable = Counter(p.category_name for p in report.products if not p.is_available)
    table = Table("Category", "Products", "Not available", "With volume pricing", "On sale")
    for name, count in sorted(by_category.items()):
        in_category = [p for p in report.products if p.category_name == name]
        table.add_row(
            name,
            str(count),
            str(unavailable[name]),
            str(sum(bool(p.tiers) for p in in_category)),
            str(sum(p.sale_price is not None for p in in_category)),
        )
    console.print(table)
    diff = report.diff
    if diff is None:
        console.print("First snapshot: no previous catalog to compare with.")
    elif diff.is_empty:
        console.print("No changes since the previous snapshot.")
    else:
        for label, entries in (
            ("Added", diff.added),
            ("Removed", diff.removed),
            ("Changed", diff.changed),
        ):
            if entries:
                console.print(f"[bold]{label}[/bold] ({len(entries)}):", markup=True)
                for entry in entries:
                    console.print(f"  {entry}", markup=False)
    if report.issues:
        issues = Table("Severity", "Item", "Issue", "Page", title="Data issues")
        for issue in report.issues:
            colour = "red" if issue.severity.value == "error" else "yellow"
            issues.add_row(
                f"[{colour}]{issue.severity.value}[/{colour}]",
                issue.sku or "",
                issue.message,
                issue.url or "",
            )
        console.print(issues)


def _settings(db: Path | None, interpreter: InterpreterChoice | None = None) -> Settings:
    settings = Settings()
    updates: dict[str, object] = {}
    if db is not None:
        updates["db_path"] = db
    if interpreter is not None:
        updates["interpreter"] = interpreter
    return settings.model_copy(update=updates)


def _catalog(settings: Settings) -> Catalog:
    try:
        return LiveCatalog(CatalogStore(settings.db_path))()
    except CatalogNotReadyError as error:
        console.print(f"[red]{error}[/red]")
        raise typer.Exit(1) from error


def _assistant(settings: Settings, interpreter: InterpreterChoice | None) -> Assistant:
    _catalog(settings)  # fail fast with a clear message when nothing has been ingested
    try:
        return build_assistant(settings, LiveCatalog(CatalogStore(settings.db_path)), interpreter)
    except ValueError as error:
        console.print(f"[red]{error}[/red]")
        raise typer.Exit(1) from error


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation as error:
        raise typer.BadParameter(f"not an amount: {text!r}") from error
    if not value.is_finite() or value <= 0:
        raise typer.BadParameter(f"not a positive amount: {text!r}")
    return value


def _stock(stock: StockStatus) -> str:
    return {
        StockStatus.IN_STOCK: "[green]in stock[/green]",
        StockStatus.OUT_OF_STOCK: "[yellow]out of stock[/yellow]",
        StockStatus.DISCONTINUED: "[red]discontinued[/red]",
        StockStatus.UNKNOWN: "[red]unknown[/red]",
    }[stock]
