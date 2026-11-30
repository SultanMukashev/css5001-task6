"""Scrape apartment-sale listings in Almaty from krisha.kz into a tidy CSV.

Uses krisha's internal JSON endpoints (found via browser DevTools) instead of
parsing HTML pages: the HTML pages sit behind a SafeLine WAF slider captcha,
the XHR endpoints do not, and they return structured JSON.
View counters (/ms/views/...) are NOT collected: robots.txt disallows /ms/*.

Usage:
    python krisha_scraper.py                 # full scrape (~40k rows, ~30-40 min)
    python krisha_scraper.py --max-pages 2   # quick test: 2 pages per group
"""
import argparse
import csv
import datetime as dt
import re
import sys
import time

import requests

BASE = "https://krisha.kz"
LIST_URL = BASE + "/a/ajax-map-list/map/prodazha/kvartiry/{district}/"
# Without this header the endpoint answers 404 — it only serves AJAX calls.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
    "X-Requested-With": "XMLHttpRequest",
}
DELAY = 0.4  # seconds between requests, to be polite to the server

DISTRICTS = {
    "almaty-alatauskij": "Алатауский",
    "almaty-almalinskij": "Алмалинский",
    "almaty-aujezovskij": "Ауэзовский",
    "almaty-bostandykskij": "Бостандыкский",
    "almaty-zhetysuskij": "Жетысуский",
    "almaty-medeuskij": "Медеуский",
    "almaty-nauryzbajskiy": "Наурызбайский",
    "almaty-turksibskij": "Турксибский",
}
# Values of the site's filter das[flat.building]
BUILDING_TYPES = {1: "кирпичный", 2: "панельный", 3: "монолитный", 0: "иное"}

MONTHS = {m: i for i, m in enumerate(
    ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
     "августа", "сентября", "октября", "ноября", "декабря"], start=1)}

FIELDS = [
    "id", "url", "district", "building_type", "rooms", "area_m2", "floor",
    "floors_total", "price_kzt", "price_per_m2", "is_price_from", "address",
    "lat", "lon", "seller_type", "complex_id", "photos_count", "is_promoted",
    "labels", "published_date", "title", "scraped_at",
]


def parse_title(title):
    """'2-комнатная квартира · 45.5 м² · 4/16 этаж' -> (45.5, 4, 16)."""
    area = re.search(r"([\d.]+)\s*м²", title)
    floor = re.search(r"(\d+)(?:/(\d+))?\s*этаж", title)
    return (
        float(area.group(1)) if area else None,
        int(floor.group(1)) if floor else None,
        int(floor.group(2)) if floor and floor.group(2) else None,
    )


def parse_date(text, today):
    """'30 ноября' (no year on the site) -> ISO date; a future date means last year."""
    text = text.strip().lower()
    if text == "сегодня":
        return today.isoformat()
    if text == "вчера":
        return (today - dt.timedelta(days=1)).isoformat()
    m = re.match(r"(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?", text)
    if not m or m.group(2) not in MONTHS:
        return None
    year = int(m.group(3)) if m.group(3) else today.year
    d = dt.date(year, MONTHS[m.group(2)], int(m.group(1)))
    if not m.group(3) and d > today:
        d = d.replace(year=year - 1)
    return d.isoformat()


def clean(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).replace("&nbsp;", " ").strip()


def parse_cards(html):
    """Fields that exist only in the rendered sidebar cards: date, labels, 'от' price.

    shortcut: regex over a small server-rendered fragment; switch to BeautifulSoup
    if krisha changes the card markup.
    """
    cards = {}
    for chunk in re.split(r'(?=<div[^>]*class="a-map-sidebar-item[ "])', html)[1:]:
        m = re.search(r'data-id="(\d+)"', chunk)
        if not m:
            continue
        def field(cls):
            f = re.search(r"a-map-sidebar-item__" + cls + r'[^"]*"[^>]*>(.*?)</div>', chunk, re.S)
            return clean(f.group(1)) if f else ""
        cards[m.group(1)] = {"date": field("date"), "label": field("label"),
                             "price_text": field("descr")}
    return cards


def get_json(session, url, params=None):
    for attempt in range(3):
        try:
            r = session.get(url, params=params, timeout=30)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            print(f"  retry {attempt + 1}: {e}", file=sys.stderr)
            time.sleep(3 * (attempt + 1))
    return None


def to_row(adv, card, district, building, today, scraped_at):
    area, floor, floors_total = parse_title(adv.get("title", ""))
    area = area or adv.get("square")
    price = adv.get("price") if adv.get("hasPrice") else None
    return {
        "id": adv["id"],
        "url": f"{BASE}/a/show/{adv['id']}",
        "district": district,
        "building_type": building,
        "rooms": adv.get("rooms"),
        "area_m2": area,
        "floor": floor,
        "floors_total": floors_total,
        "price_kzt": price,
        "price_per_m2": round(price / area) if price and area else None,
        "is_price_from": card.get("price_text", "").startswith("от"),
        "address": adv.get("addressTitle"),
        "lat": (adv.get("map") or {}).get("lat"),
        "lon": (adv.get("map") or {}).get("lon"),
        "seller_type": adv.get("userType"),
        "complex_id": adv.get("complexId") or None,
        "photos_count": len(adv.get("photos") or []),
        "is_promoted": adv.get("hasPackages"),
        "labels": card.get("label") or None,
        "published_date": parse_date(card["date"], today) if card.get("date") else None,
        "title": adv.get("title"),
        "scraped_at": scraped_at,
    }


def scrape(max_pages=None):
    session = requests.Session()
    session.headers.update(HEADERS)
    today = dt.date.today()
    scraped_at = dt.datetime.now().isoformat(timespec="seconds")
    rows, seen = [], set()
    for slug, district in DISTRICTS.items():
        for code, building in BUILDING_TYPES.items():
            page = 1
            while max_pages is None or page <= max_pages:
                data = get_json(session, LIST_URL.format(district=slug),
                                {"das[flat.building]": code, "page": page})
                if not data or not data.get("adverts"):
                    break
                cards = parse_cards(data.get("html", ""))
                for adv_id, adv in data["adverts"].items():
                    if adv_id in seen:  # promoted ads repeat across pages
                        continue
                    seen.add(adv_id)
                    rows.append(to_row(adv, cards.get(adv_id, {}), district, building,
                                       today, scraped_at))
                print(f"{district:14} {building:11} page {page:4}  total rows {len(rows)}")
                page += 1
                time.sleep(DELAY)
    return rows


def self_check():
    assert parse_title("2-комнатная квартира · 45.5 м² · 4/16 этаж") == (45.5, 4, 16)
    assert parse_title("1-комнатная квартира · 30 м² · 2 этаж") == (30.0, 2, None)
    t = dt.date(2026, 11, 30)
    assert parse_date("30 ноября", t) == "2026-11-30"
    assert parse_date("5 декабря", t) == "2025-12-05"
    assert parse_date("вчера", t) == "2026-11-29"


if __name__ == "__main__":
    self_check()
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-pages", type=int, default=None, help="pages per district/building group")
    ap.add_argument("--out", default="krisha_almaty_flats.csv")
    args = ap.parse_args()
    result = scrape(args.max_pages)
    with open(args.out, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: opens in Excel
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(result)
    print(f"saved {len(result)} rows -> {args.out}")
