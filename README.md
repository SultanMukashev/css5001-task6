# Task 6: Web scraping krisha.kz

Goal: collect apartment-sale listings in Almaty from **krisha.kz** with Python, save them as a tidy CSV that's ready for EDA, and document how the data was collected and why each tool was chosen.

```
task6/
  krisha_scraper.py          the scraper (run it to rebuild the CSV)
  krisha_almaty_flats.csv    the result
  scrape.log                 log of the last run
```

```bash
python krisha_scraper.py                  # full scrape, about 40k rows, roughly 30 min
python krisha_scraper.py --max-pages 1    # quick test: 1 page per group (about 600 rows)
```

Dependencies: `requests` (installed with `uv pip install requests`), plus the standard library (`csv`, `re`, `datetime`, `argparse`). `pandas` is used only to check the result.

---

## 1. Choice of resource (why krisha.kz)

- It is the largest real-estate classifieds site in Kazakhstan, with about 40,000 active apartment-sale listings in Almaty alone. That is enough data for statistics.
- The data has a natural analytical question: **what drives an apartment's price** (district, area, building type, floor, new build vs. resale, who the seller is).
- Each listing has coordinates, so the data also supports geo-analysis (price maps).

## 2. Reconnaissance: how the site serves its data

### Step 1: try the HTML page directly

```
GET https://krisha.kz/prodazha/kvartiry/almaty/  ->  HTTP 468, 257 KB
```

The response is not the listing page. It is a **SafeLine WAF** stub (anti-bot protection with a slider captcha). Classic `requests + BeautifulSoup` scraping of the HTML pages does not work, and listing pages `/a/show/<id>` are blocked the same way.

Possible ways around it:

| Option | Why not |
|---|---|
| Selenium / Playwright (a real browser) | Passes the JS checks, but the slider captcha still has to be solved by a person. It is also 10–50× slower and heavier (it loads all the images and ads). |
| Bypassing the captcha | Ethically and legally dubious. Not considered. |
| **Find the internal API the page itself uses** | ✅ Chosen. See below. |

### Step 2: inspect network requests in the browser (DevTools → Network → Fetch/XHR)

I opened the map version of the search in an ordinary browser (`/map/prodazha/kvartiry/almaty/`) and watched which XHR requests the page sends:

| Endpoint | What it returns |
|---|---|
| `/a/ajax-map-list/map/prodazha/kvartiry/<region>/?page=N` | **JSON with 20 listings per page**: `adverts{id: {...}}`, plus the rendered card HTML (`html`) and a paginator |
| `/a/ajax-map/map/prodazha/kvartiry/<region>/` | map clusters plus `nbTotal` (total number of listings matching the filter) |
| `/ms/views/krisha/live/<ids>/` | view counters (**not used**, see §5) |

### Step 3: check that the endpoint works outside the browser

```python
requests.get(url, headers={"X-Requested-With": "XMLHttpRequest"})  # -> 200, JSON
requests.get(url)                                                   # -> 404
```

- The XHR endpoint **is not covered by the WAF**, so the browser is not needed at all.
- Without the `X-Requested-With: XMLHttpRequest` header the server answers 404 (it only serves AJAX calls), so the scraper sends that header.
- Pagination works deep (page 1000 returns data). Past the end it returns an empty `adverts`, which is the stop condition.

### Step 4: what the JSON for one listing contains

```json
{"id": 1017791051, "price": 46500000, "hasPrice": true,
 "title": "2-комнатная квартира · 45 м² · 4/16 этаж",
 "addressTitle": "Каныша Сатпаева 90/56блок16", "userType": "specialist",
 "square": 45, "rooms": 2, "complexId": 8868304, "hasPackages": false,
 "photos": [...], "map": {"lat": 43.2302, "lon": 76.8783, "zoom": 16}}
```

These are already-structured numbers. Nothing has to be pulled out of text such as `"46 500 000 ₸"`. **This is the main argument for the API over the HTML**: the data arrives in the right types, and the risk of breakage when the page layout changes is lower.

Three fields exist only in the card HTML (`html`): the **publication date** (`30 ноября`), **labels** (`Срочно, торг`, i.e. "Urgent, negotiable") and the **"from" marker** (`от 105 009 000 ₸`, a price "from", typical for new-build complexes). These are pulled from a small server-rendered fragment with regular expressions.

### Step 5: get the district and building type without visiting listing pages

The listing JSON has no district or wall material, but these are among the main price factors. The site's search filters work through the same endpoint, and I checked them via `nbTotal`:

- **District** goes in the URL slug: `/almaty-bostandykskij/`, `/almaty-medeuskij/` and so on. The 8 districts add up to 39,887 of the 40,624 listings (about 98%).
- **Building type** is the parameter `das[flat.building]`: `1` brick, `2` panel, `3` monolith, `0` other. For Medeu district: 661 + 380 + 2772 + 40 = 3853 of 3938.

So the scraper walks **8 districts × 4 building types = 32 groups**, and each listing automatically gets the `district` and `building_type` columns from the group it was found in. This costs no extra requests.

## 3. Tools and why they were chosen

| Tool | Role | Why this one |
|---|---|---|
| **Browser DevTools (Network)** | finding the API | The fastest way to see what data the page receives. It turned a page-scraping task into an API-consumption task. |
| **requests** (`Session`) | HTTP | The de facto standard. `Session` reuses the TCP connection and keeps headers in one place. JS rendering is not needed because the endpoint returns JSON, so Selenium/Playwright are unnecessary. |
| **json** (`r.json()`) | parsing | The data is already structured. |
| **re** | 3 fields from the card HTML, plus area and floor from `title` | The fragment is small and simple, so BeautifulSoup would be an extra dependency for 3 fields. The limitation is noted in a `shortcut:` comment in the code. |
| **csv.DictWriter** | saving | Standard library, with a fixed column order. Encoding is `utf-8-sig` so Cyrillic opens correctly in Excel. |
| **pandas** | checking the result / EDA | Reading the CSV and checking missing values and types. |
| *Not used:* Scrapy | | A framework for crawling many sites with queues and pipelines. Here it is one endpoint and a simple loop, so Scrapy would be overkill. |
| *Not used:* Selenium/Playwright | | Not needed, because the API sits outside the WAF (see §2). |

## 4. Collection algorithm

```
for district in 8 districts:
  for building type in {brick, panel, monolith, other}:
    page = 1
    loop:
      GET /a/ajax-map-list/map/prodazha/kvartiry/<district>/?das[flat.building]=<t>&page=<page>
      empty adverts -> next group
      for each listing: JSON fields + card fields (date, labels, "from")
                         + derived fields (floor, price per m²)
      skip id if already seen (promoted listings repeat)
      pause 0.4 s
save CSV
```

Reliability:
- **Retries**: 3 attempts with growing pauses (3 s, 6 s, 9 s) on network errors or invalid JSON.
- **Deduplication** by `id`: promoted (TOP) listings are shown on several pages.
- **Self-check**: `self_check()` runs `assert`s on the title and date parsers before every start.

## 5. Ethics and restrictions

- `robots.txt` was checked. It does **not** disallow `/a/ajax-map-list/` (only `/ajax/` at the site root and other paths). It **does** disallow `/ms/*`, so view counters (`/ms/views/...`) are **not collected**, even though technically they were available. During reconnaissance this endpoint was called a few times by hand, before `robots.txt` was checked.
- **No personal data is stored**: the JSON contains the seller's name (`ownerName`), but this column is deliberately dropped. Phone numbers are not requested.
- Pause of 0.4 s between requests and a single thread, so the server is not overloaded.
- The data is used only for a study assignment.

## 6. Data dictionary (`krisha_almaty_flats.csv`)

| Column | Type | Description |
|---|---|---|
| `id` | int | listing ID |
| `url` | str | link to the listing |
| `district` | str | Almaty district (from the search group) |
| `building_type` | str | brick / panel / monolith / other (from the filter) |
| `rooms` | int | number of rooms |
| `area_m2` | float | total area, m² (from `title`, falling back to `square`) |
| `floor` | int | floor (NaN if the seller did not give it) |
| `floors_total` | int | number of floors in the building (NaN if not given) |
| `price_kzt` | int | price, ₸ |
| `price_per_m2` | int | `price_kzt / area_m2`, ₸ |
| `is_price_from` | bool | price is "from" (new build, the lowest price in a complex) |
| `address` | str | address or microdistrict |
| `lat`, `lon` | float | coordinates |
| `seller_type` | str | `owner`, `specialist` (realtor), `company`, `complex` (developer) |
| `complex_id` | int | residential complex ID (NaN if not part of a complex) |
| `photos_count` | int | number of photos |
| `is_promoted` | bool | paid promotion packages |
| `labels` | str | seller labels ("Срочно, торг" = "Urgent, negotiable", and so on) |
| `published_date` | date | date the listing was published or bumped (the site shows no year; if a date falls in the future, the year is the previous one) |
| `title` | str | original listing title |
| `scraped_at` | datetime | time of collection |

## 7. Known limitations

- About 2% of listings have no district or building type set and fall outside the groups, so they are not collected.
- Year built, condition, ceiling height and description exist only on the listing page `/a/show/<id>`, which is behind the WAF. They are not collected.
- `published_date` is the date the listing was last bumped (raised), not necessarily its first publication.
- `is_price_from = True` marks a developer's minimum price. For a fair comparison of prices it is better to filter these out or analyse them separately.
- The site's internal API is undocumented and may change without notice.

## 8. EDA ideas

- Median `price_per_m2` by `district` × `building_type`
- Price against `area_m2` and `rooms`; outliers
- First/last floor vs. middle floors (`floor == 1`, `floor == floors_total`)
- New builds (`seller_type == complex`, `complex_id`) vs. resale
- Price map from `lat`/`lon`
- Effect of the "Срочно, торг" ("Urgent, negotiable") label on price
