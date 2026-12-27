#!/usr/bin/env python3
"""Download all public card images from mazoku.cc.

Discovered layout (see README.md in this folder):

* The catalog is 18,121 cards. ``/cards`` shows 20 per page
  (``?page=N``, 907 pages total) and appears to be fully public --
  no login wall was found.
* ``https://mazoku.cc/sitemap.xml`` lists every card URL
  (``/card/<uuid>``) -- that is the enumeration source used by default.
* The image URL is derived directly from the card ID, no detail-page
  fetch needed:
  ``https://cdn7.mazoku.cc/cards/<uuid>.avif?width=750``
  The list page uses ``width=300``; the detail page uses ``width=750``.
  ``--width`` controls it (0 = no width parameter, i.e. the original).

Standard library only; `curl_cffi` is used automatically when installed
(Chrome TLS fingerprint, for datacenter IPs Cloudflare 403s).

Examples:
    python3 download_cards.py --dry-run
    python3 download_cards.py --limit 10            # quick smoke test
    python3 download_cards.py                       # full catalog, width=750
    python3 download_cards.py --width 0             # originals, no resize
    python3 download_cards.py --source list          # paginate /cards instead
"""

from __future__ import annotations

import argparse
import concurrent.futures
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

DEFAULT_SITE = "https://mazoku.cc"
DEFAULT_CDN = "https://cdn7.mazoku.cc"
DEFAULT_SITEMAP = "https://mazoku.cc/sitemap.xml"
USER_AGENT = "Peaknovel-mazoku-downloader/1.0 (+personal archive; stdlib urllib)"

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
LOC_RE = re.compile(r"<loc>\s*(https?://[^<\s]+)\s*</loc>")
DETAIL_ID_RE = re.compile(r"/card/([0-9a-f-]{36})(?:[?#].*)?$", re.IGNORECASE)
LIST_ID_RE = re.compile(r"/card/([0-9a-f-]{36})", re.IGNORECASE)
LIST_TOTAL_RE = re.compile(r"(\d+)\s*cards?\s+shown\s+of\s+([\d,]+)", re.IGNORECASE)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--output-dir",
        type=Path,
        default=Path("mazoku-cards"),
        help="Where images and manifest.jsonl go (default: ./mazoku-cards)",
    )
    p.add_argument(
        "--source",
        choices=["both", "list", "sitemap", "ids-file"],
        default="both",
        help=(
            "Where card IDs come from. both (default) = sitemap head start + full "
            "paginated listing (the sitemap alone stops at 10,000 cards); "
            "list = paginate /cards only; sitemap = sitemap only (INCOMPLETE)"
        ),
    )
    p.add_argument("--ids-file", help="One UUID card ID per line (ids-file source)")
    p.add_argument(
        "--ids-cache",
        help="Reuse/save the enumerated card IDs here, so re-runs and shards skip re-paging the listing",
    )
    p.add_argument(
        "--sitemap-url",
        default=DEFAULT_SITEMAP,
        help="Sitemap URL (default: %(default)s)",
    )
    p.add_argument("--max-pages", type=int, default=0, help="Listing: stop after N pages (0 = until the catalog is covered)")
    p.add_argument("--list-workers", type=int, default=5, help="Parallel listing-page fetches (default: 5)")
    p.add_argument("--list-sweeps", type=int, default=2, help="Re-page the listing if the card count comes up short (default: 2)")
    p.add_argument(
        "--width",
        type=int,
        default=750,
        help="Image ?width= value (list uses 300, detail pages use 750; 0 = no parameter)",
    )
    p.add_argument("--limit", type=int, default=0, help="Download at most N cards (0 = all)")
    p.add_argument(
        "--shard",
        type=int,
        default=None,
        help="Keep only every TOTAL-th card starting at this index (0-based; used with --shards)",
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
        help="auto: use curl_cffi (Chrome TLS fingerprint) if installed, else urllib",
    )
    p.add_argument("--overwrite", action="store_true", help="Re-download files that already exist")
    p.add_argument("--dry-run", action="store_true", help="List what would be downloaded; fetch no images")
    p.add_argument("--site-base", default=DEFAULT_SITE, help="Site base URL (testing override)")
    p.add_argument("--cdn-base", default=DEFAULT_CDN, help="CDN base URL (testing override)")
    args = p.parse_args(argv)
    if args.source == "ids-file" and not args.ids_file:
        p.error("--source ids-file requires --ids-file")
    if args.width < 0:
        p.error("--width must be >= 0")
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


# Set by main() from --http-backend; fetch() reads it.
_BACKEND = "auto"
_thread_local = threading.local()


def _curl_cffi_session():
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
    except Exception as exc:  # noqa: BLE001 - curl_cffi raises its own tree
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


def card_id_from_url(url: str) -> str | None:
    m = DETAIL_ID_RE.search(urllib.parse.urlsplit(url).path)
    return m.group(1).lower() if m else None


def parse_sitemap(xml_text: str, seen: set[str]) -> list[tuple[str, str]]:
    """Return [(detail_url, card_id)] from sitemap XML, de-duplicated."""
    out = []
    for loc in LOC_RE.findall(xml_text):
        card_id = card_id_from_url(loc)
        if card_id and card_id not in seen:
            seen.add(card_id)
            out.append((loc, card_id))
    return out


def parse_list_page(html_text: str) -> list[str]:
    """Card IDs on one /cards page, in page order (may repeat within a page)."""
    return [card_id.lower() for card_id in LIST_ID_RE.findall(html_text)]


def parse_catalog_total(html_text: str) -> int | None:
    """Read the catalog size from "20 cards shown of 18324." on a /cards page."""
    m = LIST_TOTAL_RE.search(html_text)
    if not m:
        return None
    try:
        return int(m.group(2).replace(",", ""))
    except ValueError:
        return None


def image_url(cdn_base: str, card_id: str, width: int) -> str:
    url = f"{cdn_base.rstrip('/')}/cards/{card_id}.avif"
    return f"{url}?width={width}" if width > 0 else url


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
    # AVIF is an ISO-BMFF container: size, "ftyp", brand "avif"/"avis".
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return ".avif"
    return None


def select_shard(targets: list, shard: int | None, total: int) -> list:
    """Keep every TOTAL-th target starting at `shard` (shard=None -> all)."""
    if shard is None:
        return targets
    return [t for i, t in enumerate(targets) if i % total == shard]


def ids_from_file(path, site_base: str) -> list[tuple[str, str]]:
    """Read one UUID per line into (detail_url, card_id) pairs, de-duplicated."""
    targets, seen = [], set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and UUID_RE.fullmatch(line) and line.lower() not in seen:
            seen.add(line.lower())
            targets.append((f"{site_base.rstrip('/')}/card/{line.lower()}", line.lower()))
    return targets


def collect_targets(args) -> list[tuple[str, str]]:
    """Gather (detail_url, card_id) pairs according to --source.

    mazoku.cc's sitemap.xml stops at 10,000 cards, so the sitemap alone is
    NOT the full catalog. The paginated /cards listing is complete, so
    --source both (default) uses the sitemap as a head start and then pages
    through the listing until the count the site reports is reached.
    """
    if args.source == "ids-file":
        return ids_from_file(args.ids_file, args.site_base)

    seen: set[str] = set()
    targets: list[tuple[str, str]] = []

    if args.source in ("sitemap", "both"):
        xml = fetch_text(
            args.sitemap_url, timeout=args.timeout, retries=args.retries, limiter=RateLimiter(0)
        )
        found = parse_sitemap(xml, seen)
        targets.extend(found)
        print(
            f"  sitemap: +{len(found)} cards"
            + (
                "  (NOTE: the sitemap is capped at 10,000 - the listing below adds the rest)"
                if args.source == "both" and len(found) >= 9000
                else ""
            ),
            file=sys.stderr,
        )

    if args.source in ("list", "both"):
        targets.extend(collect_from_list(args, seen))

    return targets


def _list_page_url(args, page: int) -> str:
    base = f"{args.site_base.rstrip('/')}/cards"
    return base if page == 1 else f"{base}?page={page}"


def collect_from_list(args, seen: set[str]) -> list[tuple[str, str]]:
    """Page through /cards until every card the site reports has been seen."""
    added: list[str] = []
    for sweep in range(1, max(1, args.list_sweeps) + 1):
        first_html = fetch_text(
            _list_page_url(args, 1),
            timeout=args.timeout,
            retries=args.retries,
            limiter=RateLimiter(0),
        )
        total = parse_catalog_total(first_html)
        per_page = max(1, len(set(parse_list_page(first_html))) or 20)
        if args.max_pages:
            last = args.max_pages
        elif total:
            last = -(-total // per_page)  # ceil
            if total % per_page == 0:
                last += 1  # catalogue may have grown mid-run; probe one more page
        else:
            last = 1
        if last < 1:
            last = 1

        # Fetch pages 1..last in parallel, but consume them in page order so
        # the output ordering stays deterministic.
        html_by_page: dict[int, list[str]] = {1: parse_list_page(first_html)}
        limiter = RateLimiter(args.delay)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.list_workers)) as pool:
            futures = {
                pool.submit(
                    fetch_text,
                    _list_page_url(args, page),
                    timeout=args.timeout,
                    retries=args.retries,
                    limiter=limiter,
                ): page
                for page in range(2, last + 1)
            }
            for done, future in enumerate(concurrent.futures.as_completed(futures), 2):
                page = futures[future]
                try:
                    html_by_page[page] = parse_list_page(future.result())
                except HttpError as exc:
                    print(f"  list page {page}: FAILED ({exc})", file=sys.stderr)
                    html_by_page[page] = []
                if done % 100 == 0:
                    print(f"  listing pages fetched: {done}/{last}", file=sys.stderr)

        before = len(seen)
        for page in range(1, last + 1):
            for card_id in html_by_page.get(page, []):
                if card_id not in seen:
                    seen.add(card_id)
                    added.append(card_id)
        new_here = len(seen) - before
        found = len(seen)
        print(
            f"  listing ({last} pages, sweep {sweep}): +{new_here} new cards"
            + (f" of {total} the site reports" if total else ""),
            file=sys.stderr,
        )
        if not total or found >= total:
            break
        print(
            f"  WARNING: only {found} of {total} cards found - sweeping again.",
            file=sys.stderr,
        )

    return [(f"{args.site_base.rstrip('/')}/card/{card_id}", card_id) for card_id in added]


def download_one(detail_url: str, card_id: str, args, limiter: RateLimiter) -> dict:
    dest_dir = args.output_dir / "cards"
    dest_dir.mkdir(parents=True, exist_ok=True)

    def record(**extra):
        return {"id": card_id, "detail_url": detail_url, **extra}

    # Resume: an existing non-empty file (any image extension) is done.
    if not args.overwrite:
        for existing in dest_dir.glob(f"{card_id}.*"):
            if existing.is_file() and existing.stat().st_size > 0:
                return record(status="skipped_existing", file=str(existing))

    url = image_url(args.cdn_base, card_id, args.width)
    try:
        data = fetch(url, timeout=args.timeout, retries=args.retries, limiter=limiter)
        ext = sniff_extension(data)
        if not ext:
            raise HttpError(url, None, f"not an image ({len(data)} bytes, magic={data[:12]!r})")
        dest = dest_dir / f"{card_id}{ext}"
        tmp = dest.with_suffix(dest.suffix + ".tmp")  # atomic write via replace
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        return record(
            status="downloaded", image_url=url, file=str(dest), bytes=len(data),
            downloaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    except Exception as exc:  # noqa: BLE001 - record and move on
        return record(status="failed", image_url=url, error=str(exc))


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
                f"ERROR: could not reach mazoku.cc ({exc}).\n"
                "Cloudflare often blocks datacenter/sandbox IPs. Try "
                "`pip install curl_cffi`, or run from a home connection.",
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
        if args.source == "sitemap":
            print(
                "WARNING: the sitemap stops at 10,000 cards - use --source both "
                "or --source list to get the whole catalog.",
                file=sys.stderr,
            )
        for detail_url, card_id in targets[:10]:
            print(f"  {card_id}  {detail_url}  ->  {image_url(args.cdn_base, card_id, args.width)}")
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
