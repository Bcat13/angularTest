"""Reader for the Duke-built job boards (MathJobs.org, AcademicJobsOnline.org).

Their public_job_boards JSON feeds answer "ERROR: feature disabled." since
2026-12-01, so we read the public HTML instead:

1. one request for the board's full list page (every open ad: id, title,
   employer, deadline, recruiting status);
2. one request per ad for its detail page (type, location, subject, posted
   date, description), made only the first time an ad is seen and cached in
   state/<source>_details.json — so a normal day costs ~1 + (new ads)
   requests, spaced CRAWL_DELAY apart as the boards' robots.txt asks.

A run stops fetching details after DETAIL_BUDGET_S seconds; ads still
unfetched are left out of that run and picked up by the next.
"""
import gzip
import html
import json
import os
import re
import time
import urllib.request
from datetime import date
from pathlib import Path

UA = "JobBoardReader/1.0 (personal use; contact: bcatania13@gmail.com)"
CRAWL_DELAY = 5  # robots.txt on both boards: Crawl-delay: 5
DETAIL_BUDGET_S = int(os.environ.get("DETAIL_BUDGET_S", "2400"))
STATE_DIR = Path(__file__).parent.parent / "state"

# recruiting statuses that mean she can no longer apply
CLOSED_STATUS = re.compile(r"filled|canceled|cancelled|offers? accepted|closed|concluded", re.I)

_TAG_RE = re.compile(r"<[^>]+>")


def get_page(url, timeout=60):
    """→ (html, final url after redirects)."""
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw, final = r.read(), r.geturl()
    if raw[:2] == b"\x1f\x8b":  # server gzips regardless of Accept-Encoding
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", "replace"), final


def get(url, timeout=60):
    return get_page(url, timeout)[0]


_enricher = None


def _get_enricher():
    global _enricher
    if _enricher is None:
        from enrich import Enricher  # pipeline/ is on sys.path (run.py)
        _enricher = Enricher()
    return _enricher


def country_of(institution):
    """'US'/'CA' from the IPEDS/Canadian institution tables, '' if unknown.

    Exact name matches first; a fuzzy match counts only if one country has it
    ("University of Toronto" fuzzy-matches a US school too).
    """
    hits = {c: _get_enricher().match_institution(institution, c)[1] for c in ("US", "CA")}
    exact = [c for c, how in hits.items() if how == "exact"]
    if len(exact) == 1:
        return exact[0]
    found = [c for c, how in hits.items() if how]
    return found[0] if len(found) == 1 else ""


def text(s):
    s = re.sub(r"<(br|/p|/div|/li|/h[1-6])[^>]*>", "\n", s or "", flags=re.I)
    s = html.unescape(_TAG_RE.sub("", s)).replace("\xa0", " ")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", s)).strip()


def ymd(s):
    m = re.search(r"(\d{4})/(\d{2})/(\d{2})", s or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


# --- list page ---------------------------------------------------------------

_EMPLOYER_RE = re.compile(r'<h3 class="x1">(.*?)</h3>(.*?)(?=<h3 class="x1">|$)', re.S)
_ANCHOR_RE = re.compile(r"<a [^>]*>(.*?)</a>", re.S)
_STATUS_RE = re.compile(r'<span class="purplesml">\((.*?)\)</span>', re.S)
_CORP_SUFFIX = re.compile(r"(inc|llc|l\.?l\.?c|l\.?p|ltd|co)\.?$", re.I)


def split_unit(unit):
    """'California State University, Long Beach, Department of Mathematics' →
    ('California State University, Long Beach', 'Department of Mathematics').

    Department names hold commas too, so take the longest leading run of
    comma-separated parts that is a known US/CA institution; failing that,
    split at the first comma (keeping company suffixes like ", LLC").
    """
    segs = [p.strip() for p in unit.split(",")]
    for k in range(len(segs), 0, -1):
        head = ", ".join(segs[:k])
        if any(_get_enricher().match_institution(head, c)[1] == "exact" for c in ("US", "CA")):
            return head, ", ".join(segs[k:])
    k = 2 if len(segs) > 1 and _CORP_SUFFIX.match(segs[1]) else 1
    return ", ".join(segs[:k]), ", ".join(segs[k:])


def parse_list(page, detail_path):
    """→ [{id, tag, title, institution, department, status, deadline}], one per ad.

    detail_path is the board's ad URL prefix, e.g. "/jobs/list/" or "/ajo/jobs/".
    """
    ad_re = re.compile(
        r"<li>.*?\[<a href=\"" + re.escape(detail_path) + r"(\d+)\"[^>]*>([^<]*)</a>\]\s*"
        r"<span id=\"j\1\"[^>]*>(.*?)</span>(.*?)</li>",
        re.S,
    )
    ads = []
    for em in _EMPLOYER_RE.finditer(page):
        # AJO links institution and unit separately; MathJobs has one "Univ, Dept" link
        names = [text(a) for a in _ANCHOR_RE.findall(em.group(1))]
        if len(names) >= 2:
            institution, department = names[0], ", ".join(names[1:])
        else:
            institution, department = split_unit(text(em.group(1)))
        for am in ad_re.finditer(em.group(2)):
            status_m = _STATUS_RE.search(am.group(4))
            status = text(status_m.group(1)) if status_m else ""
            ads.append(
                {
                    "id": am.group(1),
                    "tag": text(am.group(2)),
                    "title": text(am.group(3)),
                    "institution": institution,
                    "department": department,
                    "status": status,
                    "deadline": ymd(status),
                }
            )
    return ads


# --- detail page -------------------------------------------------------------

_FIELD_RE = re.compile(r"<b>([^<:]+):</b>(?:&nbsp;|\s)*</div>\s*<div[^>]*>(.*?)</div>", re.S)
_DESC_RE = re.compile(r'<section[^>]*class="bld"[^>]*>(.*?)</section>', re.S)
_APPLY_RE = re.compile(r'<a href="([^"]+)" class="btn" role="button">\s*<b>Apply</b>', re.S)
_COUNTRIES = {"united states of america": "US", "united states": "US", "usa": "US", "canada": "CA"}


def parse_location(loc):
    """'Boone, North Carolina 28608, United States of America' → (city, state, country code)."""
    loc = re.sub(r"\[.*", "", loc).strip()
    parts = [p.strip() for p in loc.split(",") if p.strip()]
    if not parts:
        return "", "", ""
    country = _COUNTRIES.get(parts[-1].lower(), parts[-1])
    city = parts[0] if len(parts) >= 3 else ""
    state = parts[-2] if len(parts) >= 2 else ""
    # strip the postal code: US zip "28608", Canadian "M5S 2E4"
    state = re.sub(r"\s+(\d{5}(-\d{4})?|[A-Z]\d[A-Z]\s?\d[A-Z]\d)$", "", state, flags=re.I).strip()
    return city, state, country


def parse_detail(page):
    # the first word of a label is the employer's choice ("Position Location",
    # "Application Location", "internship Location", "Fellowship Location"):
    # key them all as "Location" etc.
    fields = {
        re.sub(r"^.*?\b(Location|Type|Title|ID|Description)$", r"\1", k.strip()): v
        for k, v in _FIELD_RE.findall(page)
    }
    city, state, country = parse_location(text(fields.get("Location", "")))
    deadline_cell = fields.get("Appl Deadline", "")
    posted = re.search(r"posted\s*(?:<[^>]+>)*\s*(\d{4}/\d{2}/\d{2})", deadline_cell)
    desc = _DESC_RE.search(page)
    apply_m = _APPLY_RE.search(page)
    subject = fields.get("Subject Area") or fields.get("Subject Areas") or ""
    return {
        "type": text(fields.get("Type", "")) or None,
        "city": city,
        "state": state,
        "country": country,
        "subject": re.sub(r"\s*\n\s*", "; ", text(subject)),
        "posted": ymd(posted.group(1)) if posted else None,
        "deadline": ymd(deadline_cell.split("posted")[0]),
        "apply_url": html.unescape(apply_m.group(1)) if apply_m else None,
        "description": re.sub(r"^\S+ Description\s*", "", text(desc.group(1))) if desc else "",
    }


# --- fetch -------------------------------------------------------------------


def fetch_board(source, base, list_url, detail_path, keep, budget_s=None):
    """Return [(ad, detail)] for every open ad whose cached detail passes keep(ad, detail).

    keep decides what is worth caching in full; other ads are cached as a
    stub so they are never fetched again.
    """
    budget_s = DETAIL_BUDGET_S if budget_s is None else budget_s
    ads = parse_list(get(list_url), detail_path)
    if len(ads) < 50:  # the full lists are ~1000 ads; a tiny parse means the page changed
        raise RuntimeError(f"{source} list page parsed to only {len(ads)} ads — layout changed?")

    cache_path = STATE_DIR / f"{source}_details.json"
    try:
        cache = json.loads(cache_path.read_text())
    except (FileNotFoundError, ValueError):
        cache = {}
    live = {a["id"] for a in ads}
    for stale in set(cache) - live:  # ads that came down
        del cache[stale]

    def save():
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(cache, indent=0, sort_keys=True, ensure_ascii=False))

    todo = [a for a in ads if a["id"] not in cache and not CLOSED_STATUS.search(a["status"])]
    started, fetched, failed = time.monotonic(), 0, 0
    try:
        for a in todo:
            if time.monotonic() - started > budget_s:
                break
            if fetched or failed:
                time.sleep(CRAWL_DELAY)
            try:
                page, final = get_page(f"{base}{detail_path}{a['id']}")
                if final.startswith(base):
                    d = parse_detail(page)
                else:
                    # some ads skip the board's detail page and redirect straight
                    # to the employer's application site: use what the list shows
                    d = {"type": None, "city": "", "state": "", "country": country_of(a["institution"]),
                         "subject": "", "posted": None, "deadline": a["deadline"],
                         "apply_url": final, "description": ""}
            except Exception as e:  # one bad page must not cost the rest
                failed += 1
                print(f"  {source}: detail {a['id']} failed: {e}")
                continue
            d["fetched"] = date.today().isoformat()
            if not keep(a, d):
                d = {"skip": True, "country": d["country"], "fetched": d["fetched"]}
            cache[a["id"]] = d
            fetched += 1
            if fetched % 25 == 0:  # an interrupted crawl keeps what it fetched
                save()
    finally:
        save()
    pending = sum(1 for a in todo if a["id"] not in cache)
    print(f"  {source}: {len(ads)} ads listed, {fetched} detail pages fetched, "
          f"{failed} failed, {pending} left for the next run")

    out = []
    for a in ads:
        d = cache.get(a["id"])
        if not d or d.get("skip") or CLOSED_STATUS.search(a["status"]) or not keep(a, d):
            continue
        out.append((a, d))
    return out


def to_job(source, base, detail_path, a, d, position_type):
    url = f"{base}{detail_path}{a['id']}"
    return {
        "id": f"{source}-{a['id']}",
        "source": source,
        "institution": a["institution"],
        "department": a["department"],
        "title": a["title"],
        "position_type": position_type,
        "mathjobs_type": d.get("type"),
        "city": d.get("city", ""),
        "state": d.get("state", ""),
        "country": d["country"],
        "posted": d.get("posted"),
        # the list page is re-read daily, so its deadline is the fresh one
        "deadline": a["deadline"] or d.get("deadline"),
        "close_date": None,
        "recruiting_status": a["status"],
        "url": url,
        "apply_url": d.get("apply_url") or url,
        "subject": d.get("subject", ""),
        "description": d.get("description", ""),
    }
