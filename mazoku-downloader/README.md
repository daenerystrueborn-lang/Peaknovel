# Mazoku card downloader

Download every public card image from [mazoku.cc](https://mazoku.cc).
Python 3.11+, **standard library only** — `curl_cffi` is used
automatically if installed, otherwise stdlib `urllib`.

## What exploration found (23 Dec 2026)

| Fact | Detail |
| --- | --- |
| Catalog size | **18,324 cards** (was 18,121 on 23 Dec; it grows every 2 weeks) — read live from "20 cards shown of 18324." on `/cards` |
| Listing | `/cards` shows **20 per page**, `?page=N` → **917 pages** for 18,324 cards. Fully public, no login wall. **This listing is the complete catalog.** |
| Card detail | Public by UUID: `/card/<uuid>` (e.g. `…/301d06f7-0f73-4d41-891f-ffc6c05db1f0`) |
| Image URL | **Derived directly from the card ID** — no detail-page fetch needed: `cdn7.mazoku.cc/cards/<uuid>.avif?width=750` |
| Sizes | List page uses `width=300`; detail pages use `width=750`. `--width` controls it (`0` = no parameter, i.e. the original) |
| **Sitemap** | `https://mazoku.cc/sitemap.xml` lists card URLs but **STOPS AT 10,000 cards** — it is *not* the full catalog. Used only as a fast head start. |
| robots.txt | `Allow: /`, `Disallow: /api /admin /account …` (we never touch those). `Content-Signal: search=yes, ai-train=no, use=reference`. Personal use only — be polite. |

### Why the sitemap alone is not enough

An early version enumerated only the sitemap and produced exactly
**10,000 cards** — the sitemap is truncated there. The paginated
`/cards` listing is complete, so the default `--source both` takes the
sitemap as a head start and then pages through the listing until it has
as many cards as the site reports ("20 cards shown of 18324"), with a
second sweep if the count comes up short. The script prints both
numbers, so a short run is visible immediately:

```
  sitemap: +10000 cards  (NOTE: the sitemap is capped at 10,000 - the listing below adds the rest)
  listing (917 pages, sweep 1): +8324 new cards of 18324 the site reports
Found 18324 card(s).
```

Each card is one image request (`<uuid>.avif`), no detail pages at all.

## Usage

```sh
cd mazoku-downloader
python3 download_cards.py --dry-run          # expect 18,121 cards
python3 download_cards.py --limit 10          # smoke test
python3 download_cards.py                     # full catalog, width=750
python3 download_cards.py --width 0           # originals, no resize
python3 download_cards.py --source list        # listing only (also complete)
python3 download_cards.py --ids-cache ids.txt  # save IDs; re-runs/shards reuse them
python3 download_cards.py --workers 4 --delay 0.3   # be gentler
```

Resume is free: re-running skips every non-empty file already on disk.
`--overwrite` forces a re-download. Exit code is non-zero if any card
failed. If you hit 429s (too many requests), stop with Ctrl+C and
re-run with fewer workers / a bigger delay — the script resumes.

Output layout:

```
mazoku-cards/
  cards/<card-uuid>.avif    # one file per card, named by its stable UUID
  manifest.jsonl            # one JSON line per card: id, detail_url,
                            # image_url, file, bytes, status, error, timestamp
```

Make an images-only zip (Windows PowerShell / Mac / Linux):

```powershell
# Windows, from inside mazoku-cards\cards
Compress-Archive -Path * -DestinationPath ..\..\mazoku-cards-images.zip
```

```sh
# Mac / Linux
cd mazoku-cards/cards && zip -r ../../mazoku-cards-images.zip *
```

### Datacenter IPs

Mazoku is behind Cloudflare too, so GitHub-hosted runners / sandboxes
may get 403s just like shoob.gg. `pip install curl_cffi` switches to a
Chrome TLS fingerprint automatically. The Actions workflow
(`Download Mazoku cards`) installs it and runs a 5-card smoke test
before the full crawl; if the smoke test fails there, run the script
on your own computer instead.

## How it works

1. Fetch `https://mazoku.cc/sitemap.xml`, extract `/card/<uuid>` URLs
   (the first ~10,000 cards), then page through `/cards?page=N` in
   parallel until every card the site reports has been collected.
   `--ids-cache FILE` stores the result so re-runs and shards skip this.
2. Build the image URL directly from the UUID:
   `https://cdn7.mazoku.cc/cards/<uuid>.avif?width=<width>`.
3. Verify the bytes are really an image (AVIF/PNG/JPEG/WebP/GIF magic)
   before writing — HTML error pages are never saved as `.avif`.
4. Parallel downloads with a global request-start rate limit, retries
   with backoff on 429/5xx, and atomic file writes (`.tmp` + rename).

## Testing

Offline suite with a local fixture server mimicking the sitemap, list
pages, and CDN endpoints:

```sh
python3 -m unittest -v tests.test_download_cards
```

Covers: sitemap de-duplication and the 10,000-card sitemap cap
(regression test), catalog-total parsing, `--source both` covering the
whole catalog, image-URL derivation, AVIF magic validation, sharding,
download + resume, the ID cache, and dry-run.
