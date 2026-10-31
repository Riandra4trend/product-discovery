# PaperLane Product Discovery

A sales assistant for PaperLane: a customer writes *"We need letter-size flyers, one side,
colour, under 250 a pack, 20 packs"* and gets the right products, why they fit, and an exact
quote with delivery and VAT, all taken from PaperLane's own website.

**The design rule: the model reads intent, code decides facts and prices.** A language model
turns the chat into a strict, validated request. Deterministic code normalises units, searches
the crawled catalog, applies the pricing rules PR1–PR8 with exact decimals and writes the reply.
No price, product or total ever comes from the model.

## Run it

Requires [uv](https://docs.astral.sh/uv/). From this folder:

```bash
uv sync                                                   # 1. install (Python 3.12)
python -m http.server 8000 --directory data/site_v1       # 2. the customer's site (own terminal)
uv run python -m paperlane ingest                         # 3. crawl it (~2 min, robots.txt pace)
uv run python -m paperlane serve                          # 4. chat UI + API: http://127.0.0.1:8080
uv run python -m paperlane eval                           # 5. evaluation report → eval/results/
```

- **LLM mode:** `cp .env.example .env` and set `ANTHROPIC_API_KEY`. Without a key the
  assistant runs on the offline rule interpreter; the active interpreter shows in the UI header
  and in every reply's metadata.
- **More commands:** `chat` (terminal conversation), `ask "…" [--json]`, `quote SKU:PACKS …`,
  `products [--category] [--size]`, `eval --cases eval/stress.yaml --interpreter llm`.
- **Refresh with an updated site:** `uv run python -m paperlane ingest --site-url <url>` for a
  hosted copy, or `--site-dir <unzipped>/paperlane` for a zip without starting a server. The
  report lists added/removed/changed items and data issues; a running server switches to the
  new snapshot on its next request.
- `python -m paperlane` and the `paperlane` script are the same CLI. The module form avoids
  Windows Smart App Control, which blocks the unsigned `paperlane.exe` launcher.

Checks: `uv run pytest` (77 tests, ~25 s, no network) · `uv run ruff check src tests` ·
`uv run mypy` (strict).

## How it works

```mermaid
flowchart LR
    subgraph Ingestion
        site[PaperLane site] -->|robots.txt, 1 req/s| crawl[Crawler]
        crawl --> extract[Extractor]
        crawl -->|data-sku → api/pricing/SKU.json| volume[Volume pricing]
        extract --> normalise[Normalise + validate]
        volume --> normalise
        normalise -->|one transaction| db[(SQLite snapshots)]
    end
    subgraph Assistant
        message[Chat message] --> interpret[Interpreter: Claude or rules]
        interpret -->|Interpretation: intent only| resolve[Resolver: criteria, search, clarify]
        db --> resolve
        resolve --> price[Pricing PR1-PR8]
        price --> render[Reply renderer]
    end
```

| Module | Responsibility |
| --- | --- |
| `ingest/http.py` | Polite client: robots.txt (`Crawl-delay` honoured), ≤ 2 req/s, retries |
| `ingest/crawler.py` | Breadth-first discovery of every page under the site root, pagination included |
| `ingest/extract.py` | HTML → raw offers. Reads spec tables, definition lists, prose and variant tables as label/value pairs; quarantines customer notes |
| `ingest/normalise.py` | Raw values → typed `Product`; validates the pricing JSON contract; every doubt becomes an issue |
| `ingest/pipeline.py` | Crawl → extract → load script data → normalise → publish snapshot → diff |
| `domain/units.py` | One set of parsers for sizes, weights (lb→gsm table), sides, colour mode, finish, colour, stock, packs and prices, used for **both** the catalog and customer requests |
| `store.py` | SQLite: immutable snapshot per crawl run; newest complete run is live |
| `search.py` | Hard constraints filter, soft wishes rank, relaxation finds the closest items and explains each difference |
| `pricing.py` | PR1–PR8 with `Decimal`; quote, budget check, "next tier is cheaper" hint |
| `assistant/llm.py` | Claude with structured output (`messages.parse`, strict JSON schema) |
| `assistant/rules.py` | Deterministic interpreter: offline baseline and fallback |
| `assistant/criteria.py`, `resolve.py` | Validation and normalisation of the request; one outcome per item; clarification policy |
| `assistant/render.py`, `service.py`, `sessions.py` | Plain-text reply, conversation memory, fallback |
| `api.py`, `web/index.html`, `cli.py` | FastAPI, no-build chat UI, Typer CLI |
| `evaluation.py` | Runs `eval/*.yaml` and writes the reports |

### Data: what the site hides and how it is captured

- **Volume prices are not in the HTML.** `assets/tiers.js` fills each `[data-sku]` element from
  `{data-root}api/pricing/{SKU}.json` and skips elements marked `data-sale="1"`. The crawler
  replicates that contract (a 404 means "no volume pricing", exactly as on the site) rather than
  running a headless browser: exact JSON numbers at a fraction of the cost. Any other script
  placeholder left showing "Loading…" is reported, so a new script-driven field cannot slip by.
- **Four layouts.** Spec table, definition list (`SKU`/`Manufacturer`/`Shade`/`Surface`), prose
  ("supplied as a ream of 500 sheets… weighs 90 g/m²") and variant tables (one flyer page, up
  to 8 SKUs). All four reduce to label/value pairs mapped through one synonym table.
- **Units.** "24 lb", "24 lb (90 gsm)", "90 g/m²" and "80 gsm" all become `weight_gsm`, with the
  customer's table (20/24/28/32 lb = 75/90/105/120 gsm); the published label is kept for
  provenance. Sizes resolve by name or by dimensions (`8½ × 11 in` → US Letter).
- **Snapshots.** Each crawl writes `crawl_runs`, `products`, `price_tiers` and `ingest_issues`
  rows under one run id and is published in a single transaction. A failed crawl is marked
  failed and the previous snapshot keeps serving.

### The product schema

| Field | Why |
| --- | --- |
| `sku`, `family`, `name`, `category`, `brand` | One row per orderable SKU; variants share a `family` (the product page) |
| `kind` = `paper` / `printing` | Sides and colour mode exist only for print services; validated |
| `size` (code, name, width_mm, height_mm) | Search by code, relax by physical distance (B5 → nearest A5) |
| `weight_gsm` + `weight_label` | One comparable unit; the published wording kept as published |
| `paper_colour` + `colour_detail` | The sheet's colour, separate from print colour; "Assorted brights (red, …)" keeps its detail |
| `colour_mode`, `sides` | Print options (4/0 → single-sided, full colour) |
| `finish` | Canonical (`gloss`, `matte`, `uncoated`, `smooth`, `laid`, …) |
| `pack_size` + `pack_unit` | Sheets per pack and ream/pack; sheet counts convert to packs, rounding up |
| `list_price`, `sale_price`, `tiers` | Exact decimals in THB excluding VAT; a third decimal is rejected, not rounded away |
| `stock` + `restock_date` | `in_stock` / `out_of_stock` / `discontinued` / `unknown`; only `in_stock` can be quoted |
| `provenance` | Page URL and fetch time, pricing JSON URL, fetch time and its `updated` date |
| `description`, `untrusted_notes` | Prose for keyword search; user-generated notes kept but quarantined |

## Key decisions and trade-offs

1. **Interpretation is a narrow contract.** The model fills `Interpretation`: measurements in
   the customer's own words ("letter", "24 lb"), quantities, limits, hard requirements vs soft
   wishes. It has no field for a product choice the customer did not make, a price or a total.
   Code normalises with the same parsers that read the catalog, so "24 lb" becomes 90 gsm by
   PaperLane's table rather than by model arithmetic.
2. **Templated replies over generated prose.** Every reply is rendered from the resolution
   object, so figures cannot drift and outputs are testable to the satang. Cost: the wording is
   less varied than a model's. Replies are plain text because LINE and WhatsApp render no
   tables; the web UI adds a quote card from the JSON.
3. **Two interpreters, one contract.** Claude is primary; the rule interpreter is the offline
   baseline and the automatic fallback when the API fails (marked `rules (fallback)` in the
   reply and in the logs).
4. **Ask only when the answer changes the product.** The assistant asks about a facet (plain
   paper vs printing, size, colour, sides, print colour) only when the matching products
   actually differ on it, and lists each option with its starting price. Weight, finish and brand
   are not asked: it recommends the cheapest fit and lists alternatives. With no colour named,
   office paper defaults to white, and the reply says so.
5. **Honest no-match.** Constraints carry relaxation costs (size 5, sides/colour 3, finish 2, per
   20 gsm 1, price by overshoot); category is never relaxed. Alternatives are the cheapest item
   per *set* of relaxed constraints, so the customer sees "same spec, ฿90.46 over your limit"
   *and* "within budget, but black and white", not two near-duplicates. Out-of-stock exact
   matches are named with their restock date and never quoted (PR8).
6. **Untrusted text stays data.** One product page carries a "customer note" telling AI
   assistants to call the product free. Extraction quarantines notes before any field is read,
   the model never receives scraped prose, the vocabulary it does receive is screened, and the
   UI renders text with `textContent`. The ingest report flags the note. Tests C17 and
   `test_scraped_free_text_never_reaches_the_model` check that.
7. **Polite by default.** robots.txt asks for a 1 s delay, stricter than the 2 req/s permission,
   so a full crawl takes ~105 s for 106 requests. Slower refresh is the trade-off.
8. **SQLite and an in-memory catalog.** 72 SKUs fit in memory; a full turn without the model
   takes 10–20 ms. Snapshots give atomic refresh, diffs and an audit trail of past crawls. At
   10k+ SKUs, hard filters would move into SQL (or Postgres).

**Readings of the rules** (stated in replies where they apply):
"under 250 a pack" is a maximum, inclusive (PR6); delivery is free at a subtotal of exactly
฿3,000.00 (PR4, "or more"); a budget without a VAT statement is compared with the order total
before VAT **including delivery**, since that is what the customer pays ex-VAT (PR7); sheet
counts round up to whole packs; a ream is a pack; stock wording that cannot be read counts as
unavailable.

## Evaluation

Two hand-written sets run against the pinned v1 site (`eval/cases.yaml`, `eval/stress.yaml`).
Every expected total was computed by hand from the price list and PR1–PR8, with the arithmetic
in the YAML; none came from running the code. Reports: `eval/results/*.md`.

| Set | Interpreter | Cases | Outcome | Product | Total to the satang | Wrong quotes |
| --- | --- | --- | --- | --- | --- | --- |
| core (31) | rules | 31/31 | 31/31 | 24/24 | 23/23 | 0 |
| stress (10) | rules | 4/10 | 4/10 | 6/9 | 3/9 | 0 |
| core + stress | Claude | not run: no API key in the build environment | | | | |

- **Core set** (brief example; lb→gsm; sale vs volume; 50-ream and 20-pack tiers; ฿3,000.00
  delivery boundary; VAT ฿117.425 → ฿117.43, where binary floats give ฿117.42; multi-item;
  budgets with and without VAT; out of stock; no match; not carried; clarifications; follow-ups;
  "the second one"; planted instructions; a price-haggling injection). The rule interpreter was
  developed alongside these phrasings, so this score is optimistic.
- **Stress set** was written after the rule interpreter was frozen. Six failures, all *safe*:
  the assistant asks a question instead of quoting. Causes: number words ("twenty reams"),
  shorthand ("3k"), Thai, "printing photos" read as a print job, a count without a unit
  ("about 500"), and "same but double-sided" losing context. These are the gaps the LLM
  interpreter exists to close.
- **One fix after the first stress run.** "3k a5 leaflets" was read as 3 sheets and produced a
  confidently wrong ฿352.03 quote. A count glued to a letter ("3k", "4th") is no longer taken
  as a quantity, so the case now asks. The other failures were left as measured. "Wrong quotes"
  is reported separately because a wrong price costs far more than a question.
- **LLM path verification:** the Claude adapter runs through the real Anthropic SDK in a smoke
  test with a stubbed HTTP transport (strict `json_schema` output, request shape, response
  parsing, total ฿4,237.20), and the test suite checks with a fake client that no scraped prose
  reaches the prompt. To measure it live: `uv run python -m paperlane eval --interpreter llm` and
  `… --cases eval/stress.yaml --interpreter llm`.

## API

`uv run python -m paperlane serve`, then OpenAPI docs at `/docs`.

| Endpoint | Purpose |
| --- | --- |
| `POST /chat` `{message, session_id?}` | Assistant turn: reply text, interpretation, per-item outcome, offers with reasons and differences, quote |
| `POST /quote` `{items:[{sku, packs}], budget_thb?, budget_includes_vat?}` | Deterministic pricing, no model; 409 if an item is not in stock, 404 if unknown |
| `GET /products?category=&size=&weight_gsm=&finish=&colour=&sides=single\|double&colour_mode=` | Structured search |
| `GET /products/{sku}` | Full record with provenance (quarantined notes withheld) |
| `GET /health` | Live snapshot (run id, source, time, product count) and interpreter |

## Production notes

**Logs and metrics.** Every turn logs one JSON line with session, interpreter, item outcomes,
quote total, latency and catalog run id; every crawl logs counts of products, rejections and
warnings. Signals to watch: share of turns ending in quote / question / no-match / not-carried
(a rise in no-match points to catalog gaps or interpretation drift), the fallback rate (model
health), model latency and cost per turn, rejected records and warnings per crawl, and the size
of each refresh diff (a mass price change is either a promotion or a parsing bug).

**Behind LINE or WhatsApp.** A webhook handler validates the channel signature, maps the
channel user id to `session_id` (sessions move from memory to Redis), de-duplicates webhook
retries, calls `Assistant.respond` and sends `reply` as is: it is already plain text within
LINE's 5,000-character limit. The quote card becomes a LINE Flex Message or a WhatsApp
interactive message. "Shall I confirm this order?" hands off to a salesperson; the assistant
never places orders.

## Known limitations

- The rule interpreter is English-only and misses number words, shorthand and loose follow-ups
  (see the stress set). The Claude interpreter is built and plumbing-tested but not measured
  live here.
- Replies are English and templated.
- Extraction relies on field synonyms and a few prose patterns. A very different layout fails
  loudly (rejected records, warnings), never silently.
- Stock is in/out only; quantities on hand are not published.
- Soft wishes match keywords ("recycled", "photo"), not meaning ("for wedding invites").
- Sessions live in process memory; the crawl is sequential at robots.txt pace.

## With another week

1. Run both sets with Claude, add 100+ real chat transcripts from PaperLane's sales staff, and
   tune the prompt against the failures; track cost and latency per turn.
2. Thai-language replies (most Bangkok customers will write in Thai).
3. Embedding-based ranking for soft wishes, behind the same hard filters.
4. LINE Official Account integration with a salesperson approval step, Redis sessions.
5. Conditional requests (ETag / If-Modified-Since) for faster refreshes, plus a scheduled crawl
   that alerts on large diffs and new data issues.
6. Property-based tests for pricing and an ingest test pack of deliberately odd layouts.

## How AI tools were used

This repository was built with an AI coding agent (Claude, run through the omp CLI) working
from the assignment brief: it explored the site, proposed and implemented the architecture,
and wrote the code, tests and documentation. The work was checked against real behaviour rather
than taken on trust: a polite crawl of the served site over HTTP, API and browser smoke tests of
the chat UI, an SDK round-trip for the LLM adapter, 77 automated tests, strict type checking,
and evaluation totals computed by hand from the price list instead of from the code.
