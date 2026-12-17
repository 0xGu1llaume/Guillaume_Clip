"""Scrape every Bellhaven community from the public website.

The directory is paginated, and at least one community is linked only from the
homepage, so links are collected from every page we know about, not just the directory.
"""
import html
import re
from urllib.parse import urljoin

import requests

import config

LINK_RE = re.compile(r'href="(/communities/[a-z0-9-]+)"')
NEXT_RE = re.compile(r'<a href="([^"]+)">\s*Next', re.I)


def _get(session: requests.Session, path: str) -> str:
    resp = session.get(urljoin(config.BASE_URL + "/", path.lstrip("/")), timeout=30)
    resp.raise_for_status()
    return resp.text


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def parse_detail(slug: str, page: str) -> dict:
    title = re.search(r"<h1>(.*?)</h1>", page, re.S)
    fields = dict(re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", page, re.S))
    address = fields.get("Address", "")
    lines = [_text(x) for x in re.split(r"<br\s*/?>", address)]
    street = lines[0] if lines else ""
    m = re.match(r"(.+?),\s*([A-Z]{2})\s+(\d{5}(?:-\d{4})?)$", lines[-1]) if len(lines) > 1 else None
    offerings = [_text(b) for b in re.findall(r'<span class="badge">(.*?)</span>', fields.get("Care Offerings", ""))]
    loc = {
        "slug": slug,
        "url": config.BASE_URL + slug,
        "name": _text(title.group(1)) if title else "",
        "street": street,
        "city": m.group(1).strip() if m else "",
        "state": m.group(2) if m else "",
        "zip": m.group(3) if m else "",
        "care_offerings": offerings,
        "administrator": _text(fields.get("Administrator", "")),
        "phone": _text(fields.get("Phone", "")),
    }
    loc["parse_ok"] = all(loc[k] for k in ("name", "street", "city", "state", "zip"))
    return loc


def scrape() -> dict:
    session = requests.Session()
    session.headers["User-Agent"] = "bellhaven-crm-sync/1.0"
    warnings: list[str] = []
    found: dict[str, str] = {}  # slug -> where we first saw it

    home = _get(session, "/")
    stated = re.search(r"serve\s+(\d+)\s+communities", home)
    stated_total = int(stated.group(1)) if stated else None

    # Walk the directory by following "Next" links (page numbers past the end are clamped by the site).
    path, seen_pages, directory_stated = "/communities", set(), None
    while path and path not in seen_pages:
        seen_pages.add(path)
        page = _get(session, path)
        m = re.search(r"(\d+)\s+communities listed", page)
        directory_stated = directory_stated or (int(m.group(1)) if m else None)
        for slug in LINK_RE.findall(page):
            found.setdefault(slug, "directory")
        nxt = NEXT_RE.search(page)
        path = html.unescape(nxt.group(1)) if nxt else None

    directory_count = len(found)
    for page_name in ("/", "/about"):
        page = home if page_name == "/" else _get(session, page_name)
        for slug in LINK_RE.findall(page):
            if slug not in found:
                found[slug] = f"linked from {page_name} only"

    locations = []
    for slug, source in found.items():
        loc = parse_detail(slug, _get(session, slug))
        loc["found_via"] = source
        if not loc["parse_ok"]:
            warnings.append(f"Could not fully parse {slug}")
        locations.append(loc)

    if directory_stated is not None and directory_count != directory_stated:
        warnings.append(f"Directory says {directory_stated} communities but {directory_count} were found in it")
    if stated_total is not None and len(locations) != stated_total:
        warnings.append(f"Homepage says {stated_total} communities but {len(locations)} were found in total")
    extra = [l["slug"] for l in locations if l["found_via"] != "directory"]
    if extra:
        warnings.append(f"Not in the directory, found elsewhere on the site: {', '.join(extra)}")

    return {
        "locations": locations,
        "stated_total": stated_total,
        "directory_count": directory_count,
        "warnings": warnings,
        # Only treat "not on the website" as a signal if we are sure we saw the whole site.
        "complete": bool(locations) and all(l["parse_ok"] for l in locations)
        and (stated_total is None or len(locations) >= stated_total),
    }


if __name__ == "__main__":
    import json

    result = scrape()
    print(json.dumps(result, indent=1))
