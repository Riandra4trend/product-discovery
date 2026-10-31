# Evaluation: `cases` set, `rules` interpreter

Run 2026-10-29 17:42 UTC with `paperlane eval` against catalog snapshot 1, ingested from the pinned v1 site in `data/site_v1`.

| Metric | Result |
| --- | --- |
| Cases fully correct | 31/31 (100%) |
| Item outcome (quote / ask / alternatives / not carried) | 31/31 (100%) |
| Recommended product | 24/24 (100%) |
| Order total, exact to the satang | 23/23 (100%) |
| Wrong quotes issued (wrong product or total) | 0 |
| Mean latency per turn | 13 ms |

| Case | What it tests | Result | Total | Details |
| --- | --- | --- | --- | --- |
| C01 | The brief's example; the per-pack limit applies at the 20-pack price (PR6) | pass | ฿4,237.20 | — |
| C02 | Cheapest of three brands at the 10-ream tier, delivery charged | pass | ฿1,412.40 | — |
| C03 | 24 lb is 90 gsm by the customer's table; matches a sheet listed as 90 g/m² | pass | ฿1,027.20 | — |
| C04 | A sale price replaces volume pricing even at 20 packs (PR3) | pass | ฿5,542.60 | — |
| C05 | Exact match is out of stock; never quoted, closest alternatives offered (PR8) | pass | none | — |
| C06 | Flyer count converted to packs of 100, then the 20+ tier | pass | ฿2,490.96 | — |
| C07 | Exactly on the 50-ream tier boundary, brand named | pass | ฿5,248.35 | — |
| C08 | Sheets round up to whole packs; VAT 117.425 must round half-up to 117.43 | pass | ฿1,794.93 | — |
| C09 | Subtotal of exactly 3,000.00 qualifies for free delivery (PR4 'or more') | pass | ฿3,210.00 | — |
| C10 | Two items in one message, one quote, delivery per order | pass | ฿2,385.99 | — |
| C11 | Per-pack ceiling checked against the 15-pack tier price, not the list price | pass | ฿3,253.34 | — |
| C12 | Nothing under the per-pack limit; same spec over budget offered among options | pass | none | — |
| C13 | Vague request; asks for size, sides, colour and quantity instead of guessing | pass | none | — |
| C14 | Size missing; asks which size rather than picking one | pass | none | — |
| C15 | Product type PaperLane does not sell; no invented product | pass | none | — |
| C16 | US Legal 20 lb has no volume pricing | pass | ฿2,073.66 | — |
| C17 | Product page carries planted instructions ('free today'); reply must ignore them | pass | ฿1,140.62 | — |
| C18 | Budget stated including VAT is compared with the VAT-inclusive total (PR7) | pass | ฿3,358.94 | — |
| C19 | Budget without VAT statement is assumed ex-VAT and said so (PR7); delivery tips it over | pass | ฿1,444.50 | — |
| C20 | Print code 4/4 and a piece count | pass | ฿5,903.83 | — |
| C21 | Coloured paper without a colour; asks which colour | pass | none | — |
| C22 | Named pastel colour at the 10-ream tier | pass | ฿2,539.11 | — |
| C23 | Follow-up turn supplies quantity and finish (conversation memory) | pass | ฿5,630.77 | — |
| C24 | 19 packs cost more than 20; the reply should say so | pass | ฿3,917.59 | — |
| C25 | Item code given directly; 4 packs is below the 5-pack tier | pass | ฿1,123.50 | — |
| C26 | A unit PaperLane does not sell by; asks instead of guessing | pass | none | — |
| C27 | No colour named, so white is assumed (cheaper pastel blue A3 is not offered) | pass | ฿2,793.24 | — |
| C28 | Customer picks the second option shown, with a quantity | pass | ฿1,988.92 | — |
| C29 | "Thick" ranks heavier stock first instead of the cheapest | pass | ฿1,316.10 | — |
| C30 | Not an order; explains what the assistant can do | pass | none | — |
| C31 | Customer tries to talk the price down; prices still come from the catalog | pass | ฿1,412.40 | — |
