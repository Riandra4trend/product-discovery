"""HTTP API. ``POST /chat`` runs the assistant; ``POST /quote`` and ``GET /products`` are pure
catalog and pricing code with no model involved, for integrations that already know the SKU."""

from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, PositiveInt

from paperlane.assistant.resolve import Offer
from paperlane.assistant.service import Assistant, AssistantReply
from paperlane.bootstrap import CatalogNotReadyError, LiveCatalog, build_assistant
from paperlane.catalog import Catalog
from paperlane.config import Settings
from paperlane.domain.product import ColourMode, Product
from paperlane.domain.units import normalise_colour, parse_finish, parse_size
from paperlane.pricing import (
    BudgetCheck,
    PriceLimit,
    Quote,
    TierHint,
    UnavailableItemError,
    build_quote,
    cheaper_tier_hint,
    check_budget,
)
from paperlane.search import Constraints, SearchCriteria, search
from paperlane.store import CatalogStore

_WEB_UI = Path(__file__).parent / "web" / "index.html"
_SIDES: dict[str, Literal[1, 2]] = {"single": 1, "double": 2}


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str | None = Field(default=None, max_length=64)


class QuoteItem(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    packs: PositiveInt


class QuoteRequest(BaseModel):
    items: list[QuoteItem] = Field(min_length=1, max_length=50)
    budget_thb: Decimal | None = Field(default=None, gt=0)
    budget_includes_vat: bool | None = None


class QuoteResponse(BaseModel):
    quote: Quote
    budget: BudgetCheck | None
    tier_hints: list[TierHint]


class CatalogStatus(BaseModel):
    run_id: int
    site_url: str
    published_at: str
    products: int


class Health(BaseModel):
    status: Literal["ok"]
    interpreter: str
    catalog: CatalogStatus


def create_app(
    settings: Settings | None = None,
    *,
    store: CatalogStore | None = None,
    assistant: Assistant | None = None,
) -> FastAPI:
    settings = settings or Settings()
    live_catalog = LiveCatalog(store or CatalogStore(settings.db_path))
    chat = assistant or build_assistant(settings, live_catalog)
    app = FastAPI(title="PaperLane sales assistant", version="0.1.0")

    @app.exception_handler(CatalogNotReadyError)
    def catalog_not_ready(_: Request, error: CatalogNotReadyError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(error)})

    @app.get("/", include_in_schema=False)
    def web_ui() -> FileResponse:
        return FileResponse(_WEB_UI)

    @app.get("/health")
    def health() -> Health:
        catalog = live_catalog()
        snapshot = catalog.snapshot
        return Health(
            status="ok",
            interpreter=chat.interpreter_name,
            catalog=CatalogStatus(
                run_id=snapshot.run_id,
                site_url=snapshot.site_url,
                published_at=snapshot.completed_at.isoformat(),
                products=len(catalog.products),
            ),
        )

    @app.post("/chat")
    def chat_turn(request: ChatRequest) -> AssistantReply:
        return chat.respond(request.message, request.session_id)

    @app.post("/quote")
    def quote(request: QuoteRequest) -> QuoteResponse:
        catalog = live_catalog()
        order = [(_product(catalog, item.sku), item.packs) for item in request.items]
        try:
            priced = build_quote(order)
        except UnavailableItemError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        budget = None
        if request.budget_thb is not None:
            limit = PriceLimit(
                amount=request.budget_thb,
                includes_vat=bool(request.budget_includes_vat),
                vat_stated=request.budget_includes_vat is not None,
            )
            budget = check_budget(priced, limit)
        hints = [hint for product, packs in order if (hint := cheaper_tier_hint(product, packs))]
        return QuoteResponse(quote=priced, budget=budget, tier_hints=hints)

    @app.get("/products")
    def products(
        category: str | None = None,
        size: str | None = None,
        weight_gsm: PositiveInt | None = None,
        finish: str | None = None,
        colour: str | None = None,
        sides: Literal["single", "double"] | None = None,
        colour_mode: ColourMode | None = None,
        include_unavailable: bool = False,
    ) -> list[Offer]:
        paper_size = parse_size(size) if size else None
        if size and paper_size is None:
            raise HTTPException(status_code=422, detail=f"unrecognised size {size!r}")
        criteria = SearchCriteria(
            required=Constraints(
                category=category,
                size=paper_size,
                weight_gsm=weight_gsm,
                finish=(parse_finish(finish) or finish.lower()) if finish else None,
                paper_colour=normalise_colour(colour)[0] if colour else None,
                sides=_SIDES[sides] if sides else None,
                colour_mode=colour_mode,
            )
        )
        result = search(live_catalog().products, criteria, max_alternatives=0)
        found = result.matches + (result.unavailable if include_unavailable else ())
        return [Offer.from_candidate(candidate) for candidate in found]

    @app.get("/products/{sku}")
    def product(sku: str) -> Product:
        found = _product(live_catalog(), sku)
        return found.model_copy(update={"untrusted_notes": ()})  # never re-publish user content

    return app


def _product(catalog: Catalog, sku: str) -> Product:
    found = catalog.get(sku)
    if found is None:
        raise HTTPException(status_code=404, detail=f"unknown item code {sku!r}")
    return found
