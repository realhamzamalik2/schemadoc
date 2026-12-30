# SchemaDoc

[![CI](https://github.com/realhamzamalik2/schemadoc/actions/workflows/ci.yml/badge.svg)](https://github.com/realhamzamalik2/schemadoc/actions/workflows/ci.yml)

Paste a website address and see which schema each type of page has, without opening every page.
Then check if that schema is complete, and if it matches what visitors see.

![Schema map of the demo shop](docs/schema-map.png)

## Quick start

```
pip install -e ".[render]"
schemadoc demo                       # built-in shop with planted mistakes
schemadoc web                        # local web interface at http://127.0.0.1:8330
schemadoc site https://example.com --max-pages 100 --out report.html
schemadoc check https://example.com/product --render
```

JavaScript checks use the Chrome or Edge already on your computer. No API key is needed.

## What it does

1. **Maps the site.** Reads the sitemap and groups addresses by pattern. Enter a folder, such as
   `example.com/kr/ko/`, to check only that part.
2. **Opens a random sample** from each group, and more pages when they differ.
3. **Checks the grouping by content.** If `/view.php?no=*` holds both products and articles, the
   group is split. Page type is decided without looking at schema, so missing schema is noticed.
4. **Checks properties** for Product, Offer, AggregateOffer, AggregateRating, Review, Organization,
   WebSite, BreadcrumbList, Article, LocalBusiness and FAQPage (JSON-LD, Microdata and RDFa).
5. **Finds conflicts**: two blocks for one product with different prices, stock or ratings.
6. **Checks the truth**: schema against the visible price, currency, stock and rating. Reads
   Korean forms such as `39,000원`, `￦39,000`, `12만 9,000원` and `품절`.
   If no visible price can be read, the report says so.
7. **Compares before and after JavaScript** (optional).
8. **Compares the Organization** name, logo, url and `sameAs` across pages.
9. **Suggests one fixed Product block**, then checks the page again with it. If the page does not
   show which value is right, it asks you.

![Fact table for one page](docs/fact-matrix.png)

## Why it matters for GEO

Schema is not a shortcut to AI citations. A 2026 Ahrefs study of 1,885 pages found no clear gain
after adding JSON-LD. What this tool checks is consistency: search engines, shopping systems and AI
readers take facts from different parts of a page, and those parts should not disagree.

## How it works

```mermaid
flowchart LR
  A[Sitemap] --> B[Group by address] --> C[Open a random sample]
  C --> D[Split by page content] --> E[Read schema]
  C --> F[Read visible text]
  E --> G[Properties, conflicts, truth] 
  F --> G --> H[Fix and re-check] --> I[Report]
```

"At least 87%" in a report is a one-sided 95% lower bound (Clopper-Pearson) for the whole group.

## Results

| Test | Result |
|---|---|
| Demo shop: 240 products, 12 kinds of planted mistake, 160 expected findings | 160 found, 0 false alarms |
| Demo shop map | 56 of 316 pages opened |
| IKEA Korea, 30 of 25,223 pages (version 0.1.3) | visible price read on 13 of 13 product pages, all equal to the schema price |

The demo was written by the author of the checks, so its score shows that the rules work as
designed. It is not an accuracy figure for real websites.

## Limitations

- Results describe a sample. A rare problem can be missed.
- Sampling continues when pages differ, which makes the confidence figures approximate.
- Finding the main visible price is a heuristic. Add-on prices can confuse it.
- The page's visible price is treated as correct. The tool does not check the checkout.
- One fix covers Product only. Variants (ProductGroup) are checked but not rewritten.
- A valid result does not promise a rich result in Google.

## Politeness

Follows robots.txt (RFC 9309 matching), names itself as `SchemaDocBot`, waits one second between
requests and stops at the page limit. It waits longer when a site answers "too many requests", and
stops after five such answers.

## Safety

The web interface listens on this computer only, and refuses requests sent by other websites. A
public website cannot redirect the tool to a private network address. Page content is always shown
as text, and spreadsheet formulas are disabled in CSV files. There is no database. `tests/test_safety.py`
covers hostile addresses, broken schema, very large numbers and strange sitemaps.

## Inspired by

[schemanator](https://github.com/headwalluk/schemanator) (site-wide consistency),
[schema-parity](https://github.com/mghdotco/schema-parity) (schema against visible content) and
[regmark](https://github.com/kairwang01/regmark) (price and stock across shop surfaces). No code
from these projects is used. SchemaDoc adds grouping by page content, sampling with confidence
levels, a JavaScript comparison, re-checked fixes and Korean shop pages in one flow.

## Development

```
pip install -e ".[dev,render]"
ruff check . && pytest
```

MIT License. Made by Hamza Malik.
