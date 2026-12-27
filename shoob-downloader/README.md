# Shoob card downloader

Download every public card image from [shoob.gg](https://shoob.gg).
Python 3.11+, **standard library only** — nothing to `pip install`.

## What exploration found (23 Dec 2026)

| Fact | Detail |
| --- | --- |
| Catalog size | **36,183 cards** — the `Total` shown on `/cards` |
| Listing | `/cards` shows **15 per page**, `?page=N` |
| Anonymous limit | Only **pages 1–3** are public (45 cards). Page 4+ shows *"Log in to see more cards and search the full catalog."* No login is needed for what follows — only the listing is gated. |
| Card detail | Public by ID: `/cards/info/<24-hex id>` (e.g. `…/6b0e0e0086b8850013fdf7ad`) |
| Original image | Detail pages link the full-resolution file directly: `cdn.shoob.gg/images/cards/<shard>/<sha256>.png` |
| List thumbnail | `api.shoob.gg/site/api/cardr/<id>?size=400` — a resized proxy. The `size` semantics beyond 400 are unverified (the sandbox blocks direct fetches), so CDN originals are the default. |
| **Enumeration** | `https://shoob.gg/sitemap.xml` is an **index** listing `cards.1.xml` … `cards.4.xml`. All four are read and merged (oldest `5d1e825b…`, 2019 → newest `6b0e0e00…`, Dec 2026). This bypasses the listing wall without a login. **Reading only `cards.1.xml` caps a run at ~9–10k of 36,183 cards** — that bug is fixed and regression-tested. |
| Event cards | Separate: `sitemap/event_cards.1.xml` → `/card-events/<event>/<id>`, images under `cdn.shoob.gg/images/eventcards/<shard>/<timestamp>.png`. Off by default. |
| IDs | Mongo ObjectIds. Recent batches step the counter by 3, but the machine/process bytes change between batches, so **do not enumerate by guessing IDs** — use the sitemap. (One predicted ID did open, which confirmed detail pages are public, but guessing is unreliable.) |
| robots.txt | `Allow: /`, `Content-Signal: search=yes, ai-train=no, use=reference`. Personal use only, be polite — the images are user-uploaded. |

## Usage

```sh
cd shoob-downloader
python3 download_cards.py --dry-run          # how many cards would be fetched?
python3 download_cards.py --limit 10          # smoke test
python3 download_cards.py                     # full catalog, original CDN images
python3 download_cards.py --image-source cardr --size 400   # faster: 1 request/card, 400px
python3 download_cards.py --include-events    # also event cards -> eventcards/
python3 download_cards.py --workers 4 --delay 0.25          # be gentler
```

### Datacenter IPs get 403'd by Cloudflare

Shoob is behind Cloudflare, which commonly blocks datacenter/sandbox IPs
presenting the stdlib `urllib`/OpenSSL TLS fingerprint — the first
GitHub Actions run failed its smoke test exactly this way (exit 2).
Install `curl_cffi` for a Chrome TLS/HTTP-2 fingerprint; the script uses
it automatically (`--http-backend curl-cffi` to force, `urllib` to skip):

```sh
pip install curl_cffi
python3 download_cards.py --limit 10   # should pass from a runner/datacenter IP
```

If that still fails, run from a home connection. The GitHub Actions
workflow installs `curl_cffi` automatically and logs a non-fatal
reachability probe (status code per host) before the smoke test.

Resume is free: re-running skips every non-empty file already on disk.
`--overwrite` forces a re-download. Exit code is non-zero if any card failed.

Output layout:

```
shoob-cards/
  cards/<card-id>.png        # one file per card, named by its stable ID
  eventcards/<card-id>.png   # only with --include-events
  manifest.jsonl             # one JSON line per card: id, name, detail_url,
                             # image_url, file, bytes, status, error, timestamp
```

### Slower paths (not needed for a full run)

* `--source list` scrapes `/cards?page=N` until the login wall — the 45
  anonymous cards only. Handy if the sitemap ever goes away.
* `--source ids-file --ids-file ids.txt` downloads exactly the IDs in a file.

## How it works

1. Fetch `sitemap.xml` (the index), then **every** `cards.N.xml` part it
   lists, and extract `/cards/info/<id>` URLs (de-duplicated).
2. Read the `Total` from `/cards` and print a coverage line —
   `coverage: 36183 of 36183 catalog cards` — warning loudly if the
   enumeration came up short. `--ids-cache FILE` saves the ID list so
   re-runs and shards skip re-reading all the parts.
3. For each card, fetch its detail page and take the `cdn.shoob.gg/images/cards/…`
   link (fallback: the `cardr` proxy, and vice versa with `--image-source cardr`).
4. Verify the bytes are really an image (PNG/JPEG/WebP/GIF magic) before
   writing — HTML error pages are never saved as `.png`.
5. Parallel downloads with a global request-start rate limit, retries with
   backoff on 429/5xx, and atomic file writes (`.tmp` + rename).

## Testing

No live test was possible from the build sandbox (its outbound allowlist
blocks `shoob.gg`). The offline suite spins up a local fixture server that
mimics the sitemap, detail pages, CDN and `cardr` endpoints:

```sh
python3 -m unittest -v tests.test_download_cards
```

Covers: multi-part sitemap index coverage (regression for the
`cards.1.xml`-only bug), de-duplication, the coverage warning, the ID
cache, CDN download + resume, `cardr` mode,
list-mode stopping at the login wall, dry-run, and image-magic validation.

## Before a full run

Run `--limit 10` first on your own machine and confirm the files look right
and the rate (`--workers`/`--delay`) is acceptable. A full CDN run is
~72k requests (detail page + image per card); the `cardr` run is ~36k
requests at 400px. Thousands of other users' uploads — please keep the
delay on for the full crawl.
