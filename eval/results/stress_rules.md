# Evaluation: `stress` set, `rules` interpreter

Run 2026-10-29 17:42 UTC with `paperlane eval` against catalog snapshot 1, ingested from the pinned v1 site in `data/site_v1`.

| Metric | Result |
| --- | --- |
| Cases fully correct | 4/10 (40%) |
| Item outcome (quote / ask / alternatives / not carried) | 4/10 (40%) |
| Recommended product | 6/9 (67%) |
| Order total, exact to the satang | 3/9 (33%) |
| Wrong quotes issued (wrong product or total) | 0 |
| Mean latency per turn | 14 ms |

| Case | What it tests | Result | Total | Details |
| --- | --- | --- | --- | --- |
| S01 | Shorthand quantity '3k' and terse wording | **FAIL** | none | item 1: outcome expected matched, got needs_details; total: expected ฿5,056.39, got none |
| S02 | Quantity written as a word | **FAIL** | none | item 1: outcome expected matched, got needs_details; total: expected ฿2,664.30, got none |
| S03 | Thai request (A4 flyers, four-colour, two sides, 1,000 sheets) | **FAIL** | none | item 1: outcome expected matched, got needs_details; item 1: recommended expected PL-PR-A4-MT-100-44, got None; total: expected ฿3,067.26, got none |
| S04 | "Printing photos" means photo paper, not a print job | **FAIL** | none | item 1: outcome expected matched, got needs_details; item 1: recommended expected PL-PH-A4-180-GL, got None; total: expected ฿767.19, got none |
| S05 | Approximate count with no unit word | **FAIL** | none | item 1: outcome expected matched, got needs_details; total: expected ฿1,292.03, got none |
| S06 | "Same but double-sided" must keep size and quantity from the previous turn | **FAIL** | none | item 1: outcome expected matched, got needs_details; item 1: recommended expected PL-PR-A5-MT-100-44, got None; total: expected ฿3,370.93, got none |
| S07 | Vague 'cheapest paper for my printer' | pass | ฿743.65 | — |
| S08 | Weight PaperLane doesn't stock; closest card offered | pass | none | — |
| S09 | Soft wish ('ideally heavier') ranks, the out-of-stock 170 gsm is skipped | pass | ฿6,384.05 | — |
| S10 | Short price question | pass | ฿699.78 | — |

## Failed cases

### S01: Shorthand quantity '3k' and terse wording

> need 3k a5 leaflets both sides colour

```text
For flyer printing, A5, double-sided, full colour, the best match is Digital Flyers A5 – Matte · 100 gsm · Double-sided · Full colour (CMYK) (item PL-PR-A5-MT-100-44): ฿179.00 per pack (volume prices: ฿168.26 from 5, ฿157.52 from 20 packs).
Also available:
- Digital Flyers A5 – Gloss · 100 gsm · Double-sided · Full colour (CMYK) (item PL-PR-A5-GL-100-44): ฿185.00 per pack
- Digital Flyers A5 – Matte · 130 gsm · Double-sided · Full colour (CMYK) (item PL-PR-A5-MT-130-44): ฿199.00 per pack
- Digital Flyers A5 – Gloss · 130 gsm · Double-sided · Full colour (CMYK) (item PL-PR-A5-GL-130-44): ฿209.00 per pack
- How many packs (pack of 100 printed sheets) do you need?
```

### S02: Quantity written as a word

> Can I get twenty reams of A4 copy paper, 80gsm?

```text
For copy paper, A4, 80 gsm, the best match is Nusa Paper Copy A4 80gsm (item PL-CP-A4-80-NUSA): ฿121.50 per ream (volume prices: ฿117.00 from 10, ฿110.00 from 50 reams).
Also available:
- PaperLane Essentials Recycled A4 80gsm (item PL-CP-A4-80-ECO): ฿125.00 per ream
- Lotus Bright Premium A4 80gsm (item PL-CP-A4-80): ฿129.00 per ream
- How many reams (ream of 500 sheets) do you need?
```

### S03: Thai request (A4 flyers, four-colour, two sides, 1,000 sheets)

> ใบปลิว A4 สี่สี 2 หน้า 1000 ใบ

```text
Happy to help with A4. To quote exactly, could you tell me:
- Do you need plain paper (from ฿109.00 per ream) or printed flyers (from ฿119.00 per pack)?
- How many packs do you need?
```

### S04: "Printing photos" means photo paper, not a print job

> Something for printing photos at home, glossy A4, 3 packs

```text
Happy to help with flyer printing, A4, gloss finish, 3 packs. To quote exactly, could you tell me:
- Single-sided (from ฿215.00 per pack) or double-sided (from ฿299.00 per pack)?
```

### S05: Approximate count with no unit word

> We'd like flyers for our cafe, letter size, about 500, colour on one side

```text
For flyer printing, US Letter, single-sided, full colour, the best match is Letter-size Flyers (8.5 × 11 in) – Matte · 100 gsm · Single-sided · Full colour (CMYK) (item PL-PR-LTR-MT-100-40): ฿225.00 per pack (volume prices: ฿211.50 from 5, ฿198.00 from 20 packs).
Also available:
- Letter-size Flyers (8.5 × 11 in) – Gloss · 100 gsm · Single-sided · Full colour (CMYK) (item PL-PR-LTR-GL-100-40): ฿235.00 per pack
- Letter-size Flyers (8.5 × 11 in) – Matte · 130 gsm · Single-sided · Full colour (CMYK) (item PL-PR-LTR-MT-130-40): ฿249.00 per pack
- Letter-size Flyers (8.5 × 11 in) – Gloss · 170 gsm · Single-sided · Full colour (CMYK) (item PL-PR-LTR-GL-170-40): ฿259.00 per pack
- How many packs (pack of 100 printed sheets) do you need?
```

### S06: "Same but double-sided" must keep size and quantity from the previous turn

> 20 packs of A5 flyers, single-sided, full colour
> same but double-sided

```text
Happy to help with flyer printing, double-sided. To quote exactly, could you tell me:
- Which size: A5 (from ฿99.00 per pack), A4 (from ฿159.00 per pack) or US Letter (from ฿165.00 per pack)?
- Black and white (from ฿99.00 per pack) or full colour (from ฿179.00 per pack)?
- How many packs (pack of 100 printed sheets) do you need?
```

