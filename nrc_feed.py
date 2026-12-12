#!/usr/bin/env python3
"""Voegt zes NRC-feeds samen tot één ontdubbelde RSS-feed.

Haalt de feeds van Binnenland, Buitenland, Economie, Den Haag, de
voorpagina (alleen categorie "Vandaag") en Beste van NRC op, ontdubbelt op guid, en schrijft het resultaat naar docs/feed.xml.
Elk artikel staat in archive.json, met de publicatiedatum van de eerste
keer dat we het zagen, zodat publicatiedatums stabiel blijven.
"""

import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

# (rubriek, url, alleen items met deze <category> of None voor alles)
FEEDS = [
    ("Binnenland",    "https://www.nrc.nl/index/binnenland/rss/", None),
    ("Buitenland",    "https://www.nrc.nl/index/buitenland/rss/", None),
    ("Economie",      "https://www.nrc.nl/index/economie/rss/", None),
    ("Den Haag",      "https://www.nrc.nl/index/den-haag/rss/", None),
    # De hoofdartikelen bovenaan nrc.nl dragen in de voorpaginafeed de categorie "Vandaag".
    ("Voorpagina",    "https://www.nrc.nl/rss/", "Vandaag"),
    ("Beste van NRC", "https://www.nrc.nl/index/home/beste-van-nrc/rss/", None),
]

USER_AGENT = "nrc-rss/1.0 (github.com/sietse88/nrc-rss)"
OUTPUT = Path("docs/feed.xml")
REQUEST_PAUSE = 0.5

# Archief: de feed bevat alle artikelen van de afgelopen FEED_DAYS dagen, niet
# alleen wat de NRC-feeds nu tonen. Zo haalt de RSS-reader na een pauze van een
# paar weken alsnog alles op wat er in de tussentijd verscheen. Het archief
# bewaart per artikel alles wat nodig is om het item op te bouwen.
ARCHIVE_FILE = Path("archive.json")
FEED_DAYS = 30

SITE_BASE_URL = "https://sietse88.github.io/nrc-rss"
FEED_ICON_URL = f"{SITE_BASE_URL}/icon.png"


def fetch_feed(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml, text/xml",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return ET.parse(r).getroot()


def parse_items(root, section, only_category=None):
    items = []
    channel = root.find("channel")
    if channel is None:
        return items
    for el in channel.findall("item"):
        guid = (el.findtext("guid") or "").strip()
        if not guid:
            continue
        if only_category and (el.findtext("category") or "").strip() != only_category:
            continue

        enc_el = el.find("enclosure")
        enclosure = None
        if enc_el is not None:
            enclosure = {
                "url": enc_el.get("url", ""),
                "length": enc_el.get("length", "0"),
                "type": enc_el.get("type", ""),
            }

        items.append({
            "guid": guid,
            "title": (el.findtext("title") or "").strip(),
            "link": (el.findtext("link") or "").strip(),
            "pubDate": (el.findtext("pubDate") or "").strip(),
            "description": (el.findtext("description") or "").strip(),
            "enclosure": enclosure,
            "categories": {section},
        })
    return items


def load_archive():
    if not ARCHIVE_FILE.exists():
        return {}
    try:
        return json.loads(ARCHIVE_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def save_archive(archive):
    ARCHIVE_FILE.write_text(
        json.dumps(archive, indent=1, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )


def is_recent(rfc_date, cutoff):
    try:
        dt = parsedate_to_datetime(rfc_date)
    except (TypeError, ValueError):
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt >= cutoff


def parse_pub_date(s):
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (TypeError, ValueError):
        return None


def esc_attr(s):
    return escape(s, {'"': "&quot;"})


def build_rss(items, now):
    rss_items = []
    for it in items:
        parts = [
            "  <item>",
            f"    <title>{escape(it['title'])}</title>",
            f"    <link>{escape(it['link'])}</link>",
            f"    <guid isPermaLink=\"false\">{escape(it['guid'])}</guid>",
            f"    <pubDate>{it['pubDate']}</pubDate>",
            f"    <description>{escape(it['description'])}</description>",
        ]
        if it.get("enclosure"):
            enc = it["enclosure"]
            parts.append(
                f"    <enclosure url=\"{esc_attr(enc['url'])}\""
                f" length=\"{esc_attr(enc['length'])}\""
                f" type=\"{esc_attr(enc['type'])}\"/>"
            )
        for cat in it.get("categories", []):
            parts.append(f"    <category>{escape(cat)}</category>")
        parts.append("  </item>")
        rss_items.append("\n".join(parts))

    body = "\n".join(rss_items)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n'
        "<channel>\n"
        "  <title>NRC</title>\n"
        "  <link>https://www.nrc.nl/</link>\n"
        "  <description>NRC — voorpagina, Beste van NRC, Binnenland, Buitenland,"
        " Economie en Den Haag in \xe9\xe9n feed, zonder dubbele artikelen.</description>\n"
        "  <language>nl-NL</language>\n"
        "  <image>\n"
        f"    <url>{escape(FEED_ICON_URL)}</url>\n"
        "    <title>NRC</title>\n"
        "    <link>https://www.nrc.nl/</link>\n"
        "  </image>\n"
        f"  <lastBuildDate>{format_datetime(now)}</lastBuildDate>\n"
        f"{body}\n"
        "</channel>\n"
        "</rss>\n"
    )


def main():
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    archive = load_archive()
    now = datetime.now(timezone.utc)
    now_str = format_datetime(now)

    merged = {}
    total = 0
    for section, url, only_category in FEEDS:
        try:
            root = fetch_feed(url)
        except (urllib.error.URLError, ET.ParseError) as e:
            print(f"Feed {section} overgeslagen: {e}", file=sys.stderr)
            continue
        items = parse_items(root, section, only_category)
        total += len(items)
        for it in items:
            guid = it["guid"]
            if guid in merged:
                merged[guid]["categories"] |= it["categories"]
            else:
                merged[guid] = it
        print(f"  {section}: {len(items)} artikelen")
        time.sleep(REQUEST_PAUSE)

    if not merged:
        print("Geen artikelen gevonden.", file=sys.stderr)
        return 1

    # Publicatiedatum blijft die van de eerste keer dat we het artikel zagen:
    # uit het archief, anders de datum die NRC nu meegeeft.
    for guid, it in merged.items():
        oud = archive.get(guid)
        if oud:
            it["pubDate"] = oud["pubDate"]
            eerst_gezien = oud["seen"]
        else:
            eerst_gezien = now_str

        archive[guid] = {
            "title": it["title"],
            "link": it["link"],
            "description": it["description"],
            "enclosure": it["enclosure"],
            "categories": sorted(it["categories"]),
            "pubDate": it["pubDate"],
            "seen": eerst_gezien,
            "last": now_str,
        }

    # Artikelen gaan 30 dagen na de eerste keer zien uit het archief. Wat deze
    # run niet bij de bron stond, blijft dus gewoon in de feed staan. Wat nog
    # wel bij de bron staat (zoals oudere stukken in Beste van NRC), blijft in
    # het archief, zodat de publicatiedatum bewaard blijft. Dat deed seen.json
    # vroeger.
    feed_cutoff = now - timedelta(days=FEED_DAYS)
    archive = {g: v for g, v in archive.items()
               if is_recent(v["seen"], feed_cutoff) or g in merged}
    save_archive(archive)

    items_list = [
        {
            "guid": guid,
            "title": v["title"],
            "link": v["link"],
            "description": v["description"],
            "enclosure": v["enclosure"],
            "categories": v["categories"],
            "pubDate": v["pubDate"],
        }
        for guid, v in sorted(
            archive.items(),
            key=lambda kv: parse_pub_date(kv[1]["pubDate"])
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
    ]

    OUTPUT.write_text(build_rss(items_list, now), encoding="utf-8")
    dupes = total - len(merged)
    print(f"Geschreven: {OUTPUT} ({len(items_list)} artikelen: {len(merged)} nu bij de "
          f"bron ({dupes} dubbele verwijderd), de rest uit het archief van {FEED_DAYS} dagen)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
