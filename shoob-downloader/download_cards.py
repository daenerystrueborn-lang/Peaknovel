#!/usr/bin/env python3
"""Download all public card images from shoob.gg.

Discovered layout (see README.md in this folder):

* The public catalog is 36,183 cards (the ``Total`` shown on /cards).
  ``/cards`` shows 15 cards per page (``?page=N``) but anonymous visitors
  are only allowed pages 1-3; pages 4+ show a "Log in to see more" wall.
* Every card has a public detail page: ``/cards/info/<24-hex id>`` which
  links the *original* image on the CDN:
  ``https://cdn.shoob.gg/images/cards/<shard>/<sha256>.png``
* The list page instead uses a resized proxy:
  ``https://api.shoob.gg/site/api/cardr/<id>?size=400``
* ``https://shoob.gg/sitemap.xml`` is an INDEX listing ``cards.1.xml`` ..
  ``cards.4.xml`` (4 parts at the time of writing). Reading only part 1 caps
  a run at ~9-10k of the 36,183 cards, so the index is always read first.
* ``https://shoob.gg/sitemap/cards.1.xml`` lists card URLs, oldest
  first -- that is the enumeration source used by default. Event cards
  live separately in ``sitemap/event_cards.1.xml`` (``/card-events/...``,
  images under ``/images/eventcards/...``).

Standard library only. No login, no credentials: this only touches the
same public URLs a browser sees. Be polite with --workers / --delay.

Examples:
    python3 download_cards.py --dry-run
    python3 download_cards.py --limit 10            # quick smoke test
    python3 download_cards.py                       # full catalog, CDN originals
    python3 download_cards.py --image-source cardr --size 400
    python3 download_cards.py --include-events
    python3 download_cards.py --source list --max-pages 3   # the 45 public pages
"""

from __future__ import annotations

import argparse
import concurrent.futures
import html as html_lib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SITE = "https://shoob.gg"
DEFAULT_API = "https://api.shoob.gg"
DEFAULT_SITEMAP_INDEX = "https://shoob.gg/sitemap.xml"
DEFAULT_SITEMAP = "https://shoob.gg/sitemap/cards.1.xml"
DEFAULT_EVENTS_SITEMAP = "https://shoob.gg/sitemap/event_cards.1.xml"
USER_AGENT = "Peaknovel-shoob-downloader/1.0 (+personal archive; stdlib urllib)"

ID_RE = re.compile(r"[0-9a-fA-F]{24}")
# A <loc> in a sitemap -> (detail URL, card id)
LOC_RE = re.compile(r"<loc>\s*(https?://[^<\s]+)\s*</loc>")
DETAIL_ID_RE = re.compile(
    r"/(?:cards/info|card-events/[^/]+)/([0-9a-fA-F]{24})(?:[?#].*)?$"
)
LIST_ID_RE = re.compile(r"/cards/info/([0-9a-fA-F]{24})")
# /sitemap.xml is an INDEX: cards.1.xml ... cards.N.xml (4 parts at the time
# of writing) + event_cards.*. Reading only part 1 silently loses ~3/4 of the
# catalog, so the index is always read first.
SITEMAP_PART_RE = re.compile(r"/sitemap/(cards|event_cards)\.(\d+)\.xml$")
# "/cards" reports the real catalog size, e.g. "Total 36183".
TOTAL_RE = re.compile(r"Total[^0-9]{0,12}([\d,]+)", re.IGNORECASE)
# The real card image on a detail page (never the shared card_back.png).
CDN_IMAGE_RE = re.compile(
    r"https://cdn\.shoob\.gg/images/(?:cards|eventcards)/[^\s\"'<>]+"
)
TITLE_RE = re.compile(r"<title>\s*(.*?)\s*\|", re.DOTALL)
H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.DOTALL | re.IGNORECASE)
TAG_RE = re.compile(r"<[^>]+>")
LOGIN_GATE = "Log in to see more cards"


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("shoob-cards"),
        help="Where images and manifest.jsonl go (default: ./shoob-cards)",
    )
    p.add_argument(
        "--source",
        choices=["sitemap", "list", "ids-file"],
        default="sitemap",
        help="Where card IDs come from (default: sitemap)",
    )
    p.add_argument("--ids-file", help="One 24-hex card ID per line (ids-file source)")
    p.add_argument(
        "--ids-cache",
        help="Reuse/save the enumerated card IDs here, so re-runs and shards skip re-reading every sitemap part",
    )
    p.add_argument(
        "--sitemap-index-url",
        default=DEFAULT_SITEMAP_INDEX,
        help="Sitemap index listing every cards.N.xml part (default: %(default)s)",
    )
    p.add_argument(
        "--no-sitemap-index",
        action="store_true",
        help="Read only --sitemap-url (incomplete unless you pass every part yourself)",
    )
    p.add_argument(
        "--sitemap-url",
        default=DEFAULT_SITEMAP,
        help="Cards sitemap URL (default: %(default)s)",
    )
    p.add_argument(
        "--events-sitemap-url",
        default=DEFAULT_EVENTS_SITEMAP,
        help="Event-cards sitemap URL, used with --include-events",
    )
    p.add_argument(
        "--include-events",
        action="store_true",
        help="Also download event cards (separate sitemap, own subfolder)",
    )
    p.add_argument("--max-pages", type=int, default=0, help="List source: stop after N pages (0 = until the login wall)")
    p.add_argument(
        "--image-source",
        choices=["cdn", "cardr"],
        default="cdn",
        help="cdn: original CDN image via the detail page (default). "
        "cardr: one resized-proxy request per card, no HTML fetch.",
    )
    p.add_argument(
        "--size",
        type=int,
        default=400,
        help="cardr mode only: ?size= value (the list page uses 400)",
    )
    p.add_argument(
        "--no-fallback",
        action="store_true",
        help="If the primary image source fails, do not try the other one",
    )
    p.add_argument("--limit", type=int, default=0, help="Download at most N cards (0 = all)")
    p.add_argument(
        "--shard",
        type=int,
        default=None,
        help="Keep only every TOTAL-th card starting at this index (0-based; "
        "used with --shards to split a run across machines/runners)",
    )
    p.add_argument("--shards", type=int, default=1, help="Total number of shards (default: 1)")
    p.add_argument("--workers", type=int, default=6, help="Parallel downloads (default: 6)")
    p.add_argument(
        "--delay",
        type=float,
        default=0.1,
        help="Minimum seconds between request starts (default: 0.1)",
    )
    p.add_argument("--timeout", type=float, default=30.0)
    p.add_argument("--retries", type=int, default=4, help="Retries per request on 429/5xx/network errors")
    p.add_argument(
        "--http-backend",
        choices=["auto", "urllib", "curl-cffi"],
        default="auto",
        help="auto: use curl_cffi (Chrome TLS/HTTP-2 fingerprint) if installed, "
        "else stdlib urllib. Cloudflare often 403s datacenter IPs presenting "
        "the urllib/OpenSSL fingerprint; curl_cffi (pip install curl_cffi) "
        "frequently passes. Force one with urllib / curl-cffi.",
    )
    p.add_argument("--overwrite", action="store_true", help="Re-download files that already exist")
    p.add_argument("--dry-run", action="store_true", help="List what would be downloaded; fetch no images")
    p.add_argument("--site-base", default=DEFAULT_SITE, help="Site base URL (testing override)")
    p.add_argument("--api-base", default=DEFAULT_API, help="API base URL (testing override)")
    args = p.parse_args(argv)
    if args.source == "ids-file" and not args.ids_file:
        p.error("--source ids-file requires --ids-file")
    if args.shard is not None and not (0 <= args.shard < args.shards):
        p.error("--shard must satisfy 0 <= --shard < --shards")
    return args


class RateLimiter:
    """Thread-safe minimum interval between request *starts*."""

    def __init__(self, delay: float):
        self._delay = max(0.0, delay)
        self._lock = threading.Lock()
        self._next_ok = 0.0

    def wait(self):
        if self._delay <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if now < self._next_ok:
                time.sleep(self._next_ok - now)
            self._next_ok = time.monotonic() + self._delay


class HttpError(Exception):
    def __init__(self, url: str, status: int | None, message: str = ""):
        self.url, self.status, self.message = url, status, message
        super().__init__(f"{status or 'network error'} fetching {url} {message}".rstrip())


# Set by main() from --http-backend; fetch() reads it so every call site
# (sitemap, detail pages, images) uses the same transport.
_BACKEND = "auto"
_thread_local = threading.local()


def _curl_cffi_session():
    """One thread-local curl_cffi session, impersonating Chrome.

    Chrome's TLS/HTTP-2 fingerprint matters: Cloudflare's bot checks often
    403 datacenter IPs presenting the urllib/OpenSSL fingerprint, while
    a Chrome-impersonated client passes.
    """
    session = getattr(_thread_local, "curl_cffi_session", None)
    if session is None:
        from curl_cffi import requests as cffi_requests

        session = cffi_requests.Session(impersonate="chrome")
        _thread_local.curl_cffi_session = session
    return session


def _fetch_once_urllib(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise HttpError(url, exc.code, exc.reason) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise HttpError(url, None, str(exc)) from exc


def _fetch_once_cffi(url: str, timeout: float) -> bytes:
    try:
        resp = _curl_cffi_session().get(url, timeout=timeout)
    except Exception as exc:  # curl_cffi raises its own RequestsError tree
        raise HttpError(url, None, f"{type(exc).__name__}: {exc}") from exc
    if resp.status_code >= 400:
        raise HttpError(url, resp.status_code, resp.reason)
    return resp.content


def _use_cffi() -> bool:
    if _BACKEND == "curl-cffi":
        return True
    if _BACKEND == "urllib":
        return False
    try:
        import curl_cffi  # noqa: F401
    except ImportError:
        return False
    return True


def fetch(url: str, *, timeout: float, retries: int, limiter: RateLimiter) -> bytes:
    """GET a URL with retries on 429/5xx/network errors. Returns body bytes."""
    use_cffi = _use_cffi()
    if _BACKEND == "curl-cffi" and not use_cffi:
        raise HttpError(url, None, "curl_cffi is not installed (pip install curl_cffi)")
    one_shot = _fetch_once_cffi if use_cffi else _fetch_once_urllib
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        limiter.wait()
        try:
            return one_shot(url, timeout)
        except HttpError as exc:
            last_exc = exc
            if exc.status not in (429, 500, 502, 503, 504) or attempt + 1 == retries:
                raise
        time.sleep(min(2.0 ** attempt, 16.0))  # backoff: 1s, 2s, 4s, ...
    raise last_exc  # pragma: no cover - loop always returns or raises


def fetch_text(url: str, **kwargs) -> str:
    return fetch(url, **kwargs).decode("utf-8", errors="replace")


def extract_card_id_from_url(url: str) -> str | None:
    m = DETAIL_ID_RE.search(urllib.parse.urlsplit(url).path)
    return m.group(1).lower() if m else None


def parse_sitemap(xml_text: str, seen: set[str]) -> list[tuple[str, str]]:
    """Return [(detail_url, card_id)] from sitemap XML, de-duplicated."""
    out = []
    for loc in LOC_RE.findall(xml_text):
        card_id = extract_card_id_from_url(loc)
        if card_id and card_id not in seen:
            seen.add(card_id)
            out.append((loc, card_id))
    return out


def parse_sitemap_index(xml_text: str, include_events: bool = False) -> list[str]:
    """Card sitemap parts listed by /sitemap.xml, in (group, part) order."""
    parts: list[tuple[str, int, str]] = []
    for loc in LOC_RE.findall(xml_text):
        m = SITEMAP_PART_RE.search(urllib.parse.urlsplit(loc).path)
        if not m:
            continue
        group, number = m.group(1), int(m.group(2))
        if group == "event_cards" and not include_events:
            continue
        parts.append((group, number, loc))
    return [url for _, _, url in sorted(parts)]


def parse_catalog_total(html_text: str) -> int | None:
    """Read the catalog size shoob reports on /cards ("Total 36183")."""
    m = TOTAL_RE.search(html_text)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def catalog_total(args) -> int | None:
    """Best-effort: the catalog size, for the coverage report. Never fatal."""
    try:
        html = fetch_text(
            f"{args.site_base.rstrip('/')}/cards",
            timeout=args.timeout,
            retries=args.retries,
            limiter=RateLimiter(0),
        )
    except HttpError:
        return None
    return parse_catalog_total(html)


def report_coverage(args, targets: list[tuple[str, str]]) -> None:
    """Print how many of the catalog's cards were actually enumerated."""
    total = catalog_total(args)
    if not total:
        print("  coverage: could not read the catalog total from /cards", file=sys.stderr)
        return
    regular = sum(1 for detail_url, _ in targets if not is_event_url(detail_url))
    print(f"  coverage: {regular} of {total} catalog cards", file=sys.stderr)
    if regular < total:
        print(
            f"  WARNING: {total - regular} card(s) missing from the enumeration. "
            "Check that every cards.N.xml part was read (--sitemap-index-url) "
            "or re-run with --no-sitemap-index --sitemap-url <each part>.",
            file=sys.stderr,
        )


def parse_list_page(
    html_text: str, seen: set[str], site_base: str = DEFAULT_SITE
) -> tuple[list[tuple[str, str]], bool]:
    """Parse one /cards page. Returns (new cards, hit_login_wall)."""
    out = []
    for card_id in LIST_ID_RE.findall(html_text):
        card_id = card_id.lower()
        if card_id not in seen:
            seen.add(card_id)
            out.append((f"{site_base.rstrip('/')}/cards/info/{card_id}", card_id))
    return out, LOGIN_GATE in html_text


def extract_card_image(html_text: str) -> str | None:
    m = CDN_IMAGE_RE.search(html_text)
    return m.group(0) if m else None


def extract_card_name(html_text: str) -> str | None:
    for pattern in (TITLE_RE, H1_RE):
        m = pattern.search(html_text)
        if m:
            name = html_lib.unescape(TAG_RE.sub("", m.group(1))).strip()
            if name:
                return name
    return None


def sniff_extension(data: bytes) -> str | None:
    """File extension from magic bytes, so HTML error pages are never saved."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"GIF8"):
        return ".gif"
    return None


def is_event_url(detail_url: str) -> bool:
    return "/card-events/" in urllib.parse.urlsplit(detail_url).path


def cardr_url(api_base: str, card_id: str, size: int) -> str:
    return f"{api_base.rstrip('/')}/site/api/cardr/{card_id}?size={size}"


def download_image(
    url: str, *, timeout: float, retries: int, limiter: RateLimiter
) -> tuple[bytes, str]:
    data = fetch(url, timeout=timeout, retries=retries, limiter=limiter)
    ext = sniff_extension(data)
    if not ext:
        raise HttpError(url, None, f"not an image ({len(data)} bytes, magic={data[:12]!r})")
    return data, ext


def ids_from_file(path, site_base: str) -> list[tuple[str, str]]:
    """Read one 24-hex ID per line into (detail_url, card_id) pairs."""
    targets, seen = [], set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and ID_RE.fullmatch(line) and line.lower() not in seen:
            seen.add(line.lower())
            targets.append(
                (f"{site_base.rstrip('/')}/cards/info/{line.lower()}", line.lower())
            )
    return targets


def collect_targets(args) -> list[tuple[str, str]]:
    """Gather (detail_url, card_id) pairs according to --source."""
    if args.source == "ids-file":
        return ids_from_file(args.ids_file, args.site_base)

    if args.source == "list":
        targets, seen, page = [], set(), 1
        while True:
            url = f"{args.site_base.rstrip('/')}/cards" if page == 1 else (
                f"{args.site_base.rstrip('/')}/cards?page={page}"
            )
            new, wall = parse_list_page(
                fetch_text(url, timeout=args.timeout, retries=args.retries, limiter=RateLimiter(0)),
                seen,
            )
            targets.extend(new)
            print(f"  list page {page}: +{len(new)} cards"
                  + (" (login wall reached)" if wall else ""), file=sys.stderr)
            if wall or not new or (args.max_pages and page >= args.max_pages):
                break
            page += 1
        return targets

    # sitemap (default): the only source that covers the full catalog
    # anonymously -- /cards itself is walled after 3 pages. The index
    # (/sitemap.xml) must be read first: it lists cards.1..N.xml.
    seen: set[str] = set()
    targets: list[tuple[str, str]] = []

    sitemaps: list[str] = []
    if not args.no_sitemap_index:
        try:
            index_xml = fetch_text(
                args.sitemap_index_url,
                timeout=args.timeout,
                retries=args.retries,
                limiter=RateLimiter(0),
            )
            sitemaps = parse_sitemap_index(index_xml, args.include_events)
            if sitemaps:
                print(
                    f"  sitemap index: {len(sitemaps)} part(s) -> "
                    + ", ".join(url.rsplit('/', 1)[-1] for url in sitemaps),
                    file=sys.stderr,
                )
        except HttpError as exc:
            print(
                f"  sitemap index unavailable ({exc}); using --sitemap-url only",
                file=sys.stderr,
            )
    if not sitemaps:
        sitemaps = [args.sitemap_url] + (
            [args.events_sitemap_url] if args.include_events else []
        )
        if not args.no_sitemap_index:
            print(
                "  WARNING: no sitemap parts found in the index - reading a single "
                "sitemap, which is likely incomplete.",
                file=sys.stderr,
            )

    for sitemap in sitemaps:
        xml = fetch_text(sitemap, timeout=args.timeout, retries=args.retries, limiter=RateLimiter(0))
        found = parse_sitemap(xml, seen)
        targets.extend(found)
        print(f"  sitemap {sitemap}: +{len(found)} cards", file=sys.stderr)

    report_coverage(args, targets)
    return targets


def download_one(
    detail_url: str,
    card_id: str,
    args,
    limiter: RateLimiter,
) -> dict:
    subdir = "eventcards" if is_event_url(detail_url) else "cards"
    dest_dir = args.output_dir / subdir
    dest_dir.mkdir(parents=True, exist_ok=True)

    def record(**extra):
        return {"id": card_id, "detail_url": detail_url, **extra}

    # Resume: an existing non-empty file (any image extension) is done.
    if not args.overwrite:
        for existing in dest_dir.glob(f"{card_id}.*"):
            if existing.is_file() and existing.stat().st_size > 0:
                return record(status="skipped_existing", file=str(existing))

    sources = ["cdn", "cardr"] if args.image_source == "cdn" else ["cardr", "cdn"]
    if args.no_fallback:
        sources = sources[:1]
    last_error: Exception | None = None
    name: str | None = None
    for source in sources:
        try:
            if source == "cdn":
                page = fetch_text(detail_url, timeout=args.timeout, retries=args.retries, limiter=limiter)
                name = name or extract_card_name(page)
                image_url = extract_card_image(page)
                if not image_url:
                    raise HttpError(detail_url, None, "no CDN image found on detail page")
            else:
                image_url = cardr_url(args.api_base, card_id, args.size)
            data, ext = download_image(
                image_url, timeout=args.timeout, retries=args.retries, limiter=limiter
            )
            dest = dest_dir / f"{card_id}{ext}"
            tmp = dest.with_suffix(dest.suffix + ".tmp")  # atomic write via replace
            tmp.write_bytes(data)
            os.replace(tmp, dest)
            return record(
                status="downloaded", name=name, image_url=image_url,
                file=str(dest), bytes=len(data),
                downloaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
        except Exception as exc:  # fall through to the other source
            last_error = exc
    return record(status="failed", name=name, error=str(last_error))


def select_shard(targets: list, shard: int | None, total: int) -> list:
    """Keep every TOTAL-th target starting at `shard` (shard=None -> all)."""
    if shard is None:
        return targets
    return [t for i, t in enumerate(targets) if i % total == shard]


def main(argv=None) -> int:
    global _BACKEND
    args = parse_args(argv)
    _BACKEND = args.http_backend
    print(
        f"Collecting card IDs... (http backend: "
        f"{'curl_cffi (Chrome fingerprint)' if _use_cffi() else 'urllib'})",
        file=sys.stderr,
    )
    cache = Path(args.ids_cache) if args.ids_cache else None
    if cache and cache.exists() and cache.stat().st_size > 0 and not args.overwrite:
        targets = ids_from_file(cache, args.site_base)
        print(f"Using cached card IDs: {len(targets)} card(s) from {cache}", file=sys.stderr)
    else:
        try:
            targets = collect_targets(args)
        except HttpError as exc:
            print(
                f"ERROR: could not reach shoob.gg ({exc}).\n"
            "Cloudflare often blocks datacenter/sandbox IPs. If you are on a "
            "datacenter IP, try `pip install curl_cffi` (Chrome TLS fingerprint) "
            "or run from a home connection. The GitHub Actions workflow "
                "installs curl_cffi automatically.",
                file=sys.stderr,
            )
            return 2
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(
                "".join(f"{card_id}\n" for _, card_id in targets), encoding="utf-8"
            )
            print(f"Saved card IDs to {cache}", file=sys.stderr)
    if args.shard is not None:
        targets = select_shard(targets, args.shard, args.shards)
        print(f"Shard {args.shard}/{args.shards}: {len(targets)} card(s).", file=sys.stderr)
    if args.limit:
        targets = targets[: args.limit]
    print(f"Found {len(targets)} card(s).", file=sys.stderr)

    if args.dry_run:
        for detail_url, card_id in targets[:10]:
            print(f"  {card_id}  {detail_url}")
        if len(targets) > 10:
            print(f"  ... and {len(targets) - 10} more")
        return 0

    args.output_dir.mkdir(parents=True, exist_ok=True)
    limiter = RateLimiter(args.delay)
    manifest = args.output_dir / "manifest.jsonl"
    counts = {"downloaded": 0, "skipped_existing": 0, "failed": 0}
    counts_lock = threading.Lock()
    manifest_lock = threading.Lock()

    def run(target):
        return download_one(target[0], target[1], args, limiter)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool, \
            manifest.open("a", encoding="utf-8") as fh:
        futures = [pool.submit(run, t) for t in targets]
        for done, future in enumerate(concurrent.futures.as_completed(futures), 1):
            result = future.result()
            with counts_lock:
                counts[result["status"]] = counts.get(result["status"], 0) + 1
            with manifest_lock:
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")
                fh.flush()
            if done % 100 == 0 or done == len(targets):
                print(f"  {done}/{len(targets)}  {counts}", file=sys.stderr)
            if result["status"] == "failed":
                print(f"  FAILED {result['id']}: {result.get('error')}", file=sys.stderr)

    print(f"Done: {counts}  (manifest: {manifest})", file=sys.stderr)
    return 1 if counts.get("failed") else 0


if __name__ == "__main__":
    raise SystemExit(main())
