# Mazoku card downloader

Download every public card image from [mazoku.cc](https://mazoku.cc).
Python 3.11+, **standard library only** — `curl_cffi` is used
automatically if installed, otherwise stdlib `urllib`.

## What exploration found (23 Dec 2026)

| Fact | Detail |
| --- | --- |
| Catalog size | **18,121 cards** — "20 cards shown of 18121" on `/cards` |
| Listing | `/cards` shows **20 per page**, `?page=N` (907 pages). Page 907 = last page (1 card). No login wall found. |
| Card detail | Public by UUID: `/card/<uuid>` (e.g. `…/301d06f7-0f73-4d41-891f-ffc6c05db1f0`) |
| Image URL | **Derived directly from the card ID** — no detail-page fetch needed: `cdn7.mazoku.cc/cards/<uuid>.avif?width=750` |
| Sizes | List page uses `width=300`; detail pages use `width=750`. `--width` controls it (`0` = no parameter, i.e. the original) |
| **Enumeration** | `https://mazoku.cc/sitemap.xml` lists **every** card URL — one request covers the whole catalog |
| robots.txt | `Allow: /`, `Disallow: /api /admin /account …` (we never touch those). `Content-Signal: search=yes, ai-train=no, use=reference`. Personal use only — be polite. |

Unlike shoob.gg, Mazoku's enumeration is trivial: the sitemap gives all
IDs and the image URL is just `<uuid>.avif`, so a full run is only
**18,121 image requests** (no detail pages at all).

## Usage

```sh
cd mazoku-downloader
python3 download_cards.py --dry-run          # expect 18,121 cards
python3 download_cards.py --limit 10          # smoke test
python3 download_cards.py                     # full catalog, width=750
python3 download_cards.py --width 0           # originals, no resize
python3 download_cards.py --source list        # paginate /cards instead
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
   (de-duplicated). Fallback: paginate `/cards?page=N` until a page
   yields no new IDs.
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

Covers: sitemap de-duplication, image-URL derivation, AVIF magic
validation, sharding, download + resume, list-mode stopping on an
empty page, and dry-run.
