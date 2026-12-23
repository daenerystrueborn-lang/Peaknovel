# Agent prompt: download all Shoob card images

Copy everything below the line and paste it to an AI coding agent. It is
written to be run end-to-end without further questions unless it hits a
true blocker (credentials, a paid service, or a Cloudflare refusal that
no client-side technique passes).

---

You are an autonomous coding agent working in the GitHub repository
`daenerystrueborn-lang/Peaknovel`. Your job: **download every public card
image from https://shoob.gg (36,183 cards) into this repository's
`shoob-downloader/` tooling, run the download to completion if the
environment allows it, and produce a zip containing ONLY the image
files.** Do not stop at a skeleton or a plan. Diagnose, implement, test,
run, and report with evidence.

## 1. Goal and definition of done

DONE means all of the following are true, and you can prove each one:

1. A downloader exists in `shoob-downloader/download_cards.py` (it
   already exists — improve it, do not rewrite it from scratch unless
   it is broken).
2. `python3 shoob-downloader/download_cards.py --dry-run` reports
   **36,183** cards (the count shown as "Total 36183" on /cards).
3. A small run works end-to-end from the environment you are in:
   `--limit 10` downloads 10 real, valid image files.
4. The full download either (a) completes in your environment and the
   images are present on disk, or (b) is running/completed via the
   GitHub Actions workflow `Download Shoob cards`, with per-shard zip
   artifacts uploaded. If the environment cannot reach shoob.gg, prove
   that with evidence (status codes / error text) and deliver the
   fixed tooling plus the exact commands the user runs on a home
   connection — do not claim success you did not verify.
5. An **images-only zip** is produced (or the exact command to produce
   it, if the download itself could not run here):
   `zip -r shoob-cards-images.zip shoob-cards/cards/`
   The zip must contain image files only — no `manifest.jsonl`, no
   HTML, no logs. Manifest stays beside the images on disk.
6. Offline tests pass: `python3 -m unittest -v tests.test_download_cards`
   from inside `shoob-downloader/`.

## 2. Verified facts about shoob.gg (do not re-discover these blindly)

- Catalog: **36,183 cards**. Listing: `https://shoob.gg/cards`, 15 cards
  per page, `?page=N`. Anonymous visitors get **only pages 1–3**;
  page 4+ shows "Log in to see more cards and search the full catalog."
  Do NOT try to bypass the login wall with credentials or sessions.
- Every card has a public detail page:
  `https://shoob.gg/cards/info/<24-hex ObjectId>`, e.g.
  `https://shoob.gg/cards/info/6b0e0e0086b8850013fdf7ad`
  (Lotus Whomalt). Detail pages are anonymous and link the
  **full-resolution original image**:
  `https://cdn.shoob.gg/images/cards/<shard>/<sha256>.png`
  (shard seen: `1` and `3`).
- The list page uses a resized proxy instead:
  `https://api.shoob.gg/site/api/cardr/<id>?size=400`
  (the `size` semantics beyond 400 are unverified — use 400 unless you
  verify another value returns a larger, valid image).
- **Enumeration source (the key finding):**
  `https://shoob.gg/sitemap/cards.1.xml` lists every card URL, oldest
  (`5d1e825ba5f79d12c938c108`, 2019) to newest (`6b0e0e0086b8850013fdf7ad`,
  Dec 2026). This covers the whole catalog anonymously. Use it by
  default. Event cards are separate:
  `https://shoob.gg/sitemap/event_cards.1.xml` →
  `/card-events/<event>/<id>`, images under
  `cdn.shoob.gg/images/eventcards/<shard>/<timestamp>.png`. They are
  off by default (`--include-events`).
- IDs are Mongo ObjectIds. Recent batches step the counter by 3, but
  the machine/process bytes change between batches, so **never
  enumerate by guessing IDs**. One predicted ID did open a real card,
  which only proved detail pages are public.
- `robots.txt`: `Allow: /`, `Content-Signal: search=yes, ai-train=no,
  use=reference`. Personal use only. The images are user-uploaded;
  there is a copyright-inquiry footer on the site. Keep the crawl
  polite (see §5) and never distribute beyond the user.

## 3. What already exists in the repo (use it, don't duplicate it)

- `shoob-downloader/download_cards.py` — stdlib-only downloader.
  Features already present: sitemap enumeration, `--source
  sitemap|list|ids-file`, CDN-original mode (default) with `cardr`
  fallback, `--image-source cardr --size 400`, `--include-events`,
  `--shard/--shards`, `--limit`, `--workers`, `--delay`, `--timeout`,
  `--retries`, `--overwrite`, `--dry-run`, resume by existing
  non-empty file, atomic writes (`.tmp` + rename), image-magic-byte
  validation (PNG/JPEG/WebP/GIF — HTML error pages are never saved as
  `.png`), `manifest.jsonl` (id, name, detail_url, image_url, file,
  bytes, status, error, timestamp), exit code 1 on any failure,
  exit code 2 when the sitemap is unreachable.
  HTTP backends: `--http-backend auto|urllib|curl-cffi`. `auto` uses
  `curl_cffi` (Chrome TLS/HTTP-2 fingerprint) when installed, else
  stdlib `urllib`.
- `shoob-downloader/tests/test_download_cards.py` — offline fixture
  server mimicking sitemap/detail/CDN/cardr. 8 tests, all passing.
  Extend these tests for any new backend; keep them offline.
- `.github/workflows/download-shoob-cards.yml` — manual-only
  (`workflow_dispatch`) download, 4 shards, smoke test (5 cards),
  zips each shard and uploads it as an artifact (7-day retention).
- `.github/workflows/probe-shoob.yml` and `probe-browser.yml` /
  `probe-browser3.yml` + `probe_shoob.py`, `probe_browser2.py`,
  `probe_browser3.py` — diagnostics built during exploration.
  `probe_browser3.py` is the newest: headful Chromium under Xvfb,
  playwright-stealth, 120s Turnstile budget, human-like mouse move,
  re-click only when the checkbox reappears, then tests whether the
  clearance cookie lets `curl_cffi` fetch the sitemap/images.

## 4. The Cloudflare problem — read this before touching the network

Shoob is behind Cloudflare, and **datacenter/sandbox IPs are blocked**.
Evidence gathered so far (do not repeat these experiments blindly;
check the current state first):

1. From this agent sandbox, every non-allowlisted host (including
   `shoob.gg`, `cdn.shoob.gg`, `api.shoob.gg`) gets its TLS connection
   dropped during the ClientHello. `curl_cffi` Chrome impersonation
   did not help there — that is an egress allowlist, not a fingerprint
   issue. GitHub-hosted runners do NOT have this restriction.
2. On GitHub-hosted runners, `urllib` and plain `curl` get a clean
   **403** from `https://shoob.gg/sitemap/cards.1.xml` (script exits 2).
3. `curl_cffi` Chrome fingerprint on runners: still **403** (see the
   "Smoke test" log in run history). The block is IP/ASN-level, not
   TLS-fingerprint-level.
4. Headless Chromium (probe #1) loaded Cloudflare's **"Performing
   security verification / Verify you are human"** Turnstile page and
   never auto-resolved it.
5. Headful Chromium under Xvfb + stealth + checkbox click (probe v2)
   engaged the check — the screenshot showed **"Verifying…"** — but
   the 25s deadline expired before it finished.
6. Probe v3 (120s budget, human-like mouse) was run; check its
   "Run browser probe v3" log via
   `gh run list --workflow probe-browser3.yml` then
   `gh run view <id> --log` (note: the Actions log service may be
   unreachable from some sandboxes — if so, ask the user to paste the
   `RESULT …` lines from the run page, or inspect the uploaded
   `probe3-screenshots` artifact). The outcome of v3 determines the
   next step below. Do not assume it passed.

## 5. Strategy, in order. Try each, measure, then move on.

**Step 0 — check state first.** Read the last runs
(`gh run list --workflow download-shoob-cards.yml` and
`--workflow probe-browser3.yml`). If a full download already succeeded
in a previous session, verify the artifacts instead of re-downloading.

**Step 1 — browser-solve + cookie reuse (preferred if v3 passed).**
If probe v3 shows `browser3 challenge passed: True` and
`curl_cffi+clearance` returned 200s, implement a `browser` mode in the
downloader: launch headful Chromium under Xvfb with stealth, solve
Turnstile once (reuse `probe_browser3.py`'s `solve_challenge`), extract
`context.cookies()`, then download with `curl_cffi` sessions carrying
those cookies and the Chrome user-agent. Re-solve when requests start
403ing again (clearance cookies expire — re-check periodically, e.g.
every 5,000 images, or on the first 403 after a successful batch).
Keep the existing urllib/curl_cffi paths for home connections.

**Step 2 — browser-requests only (if v3 passed but cookie reuse fails).**
Fetch the sitemap once via the browser, then fetch images with
`context.request.get(...)` in the same browser context. This is slower
but works without a clearance-reuse trick. Shard across the 4
GitHub jobs to keep wall time sane (target < 360 min per shard).

**Step 3 — if no browser technique passes:** the only reliable route is
a **residential/home connection**. Make local use as easy as possible:
`pip install curl_cffi` (optional; plain stdlib works on home IPs),
`python3 shoob-downloader/download_cards.py --limit 10` smoke test,
then the full run. Update the README with the exact commands and the
zip command. Tell the user plainly that datacenter IPs (including
GitHub Actions runners) are Turnstile-blocked, so the download must be
run from their own machine, and that the script is resumable so it
can be stopped/restarted safely.

**Step 4 — only with user-supplied configuration.** If the user
provides a residential proxy or a CAPTCHA-solving service, wire it in
via **environment variables only** (e.g. `SHOOB_PROXY`,
`CAPTCHA_API_KEY`). Never hardcode keys, never ask for passwords,
never scrape credentials. If you need one of these to proceed, stop
and ask — do not guess or use free public proxies for bulk traffic
(they rate-limit, go down, and get the site's IP block worse).

## 6. Implementation rules

- Python 3.11+, stdlib by default. Optional dependencies allowed only
  when guarded: `curl_cffi` and `playwright`/`playwright-stealth`.
  If they are missing, fall back gracefully (auto backend) or fail
  with a clear install message — never a bare traceback.
- Politeness: default `--workers 6`, `--delay 0.1` (minimum 0.1s
  between request *starts*). Retries only on 429/5xx/network errors,
  exponential backoff 1s → 2s → 4s → cap 16s. A 403 is not retried
  blindly — it means re-solve / change backend, not "try again".
- Validate every download by magic bytes before writing. Never save
  an HTML challenge page as `.png`.
- Output layout (unchanged):
  `shoob-cards/cards/<24-hex-id>.<ext>`,
  `shoob-cards/eventcards/<id>.<ext>` (only with `--include-events`),
  `shoob-cards/manifest.jsonl`. Filenames are IDs, not card names —
  IDs are stable and unique; names can contain path-hostile characters.
- Resume must keep working: existing non-empty files are skipped;
  `--overwrite` forces re-download. Atomic writes via `.tmp` + rename.
- Keep `--dry-run`, `--limit`, `--shard/--shards`, `--no-fallback`,
  `--include-events`, `--size`, `--workers`, `--delay`, `--timeout`,
  `--retries` working. Add `--http-backend browser` only if Step 1/2
  is implemented.
- Tests: add offline fixture tests for any new backend (the fixture
  server in `tests/test_download_cards.py` is the pattern). All
  existing tests must keep passing.
- Workflows: manual dispatch only (`workflow_dispatch`). A smoke test
  (5 cards) must precede any full run and fail fast. Zip/upload steps
  must not fail the job when the download step was skipped
  (`if: always()` + existence check + `if-no-files-found: ignore`).
  Keep the non-fatal reachability diagnostics step.

## 7. Final deliverables to the user

1. The working tooling committed and pushed (PR + merge to `main` if
   that is the repo's workflow).
2. Evidence: dry-run count, smoke-test output, final
   `Done: {'downloaded': …, 'skipped_existing': …, 'failed': …}`
   summary or the Actions run URL + artifact names.
3. The **images-only zip**:
   `zip -r shoob-cards-images.zip shoob-cards/cards/`
   (or the 4 shard zips from Actions, with download links and a
   note that artifacts expire after 7 days — re-run or re-zip if
   needed). If the zip could not be produced because the environment
   is blocked, say so explicitly and give the exact one-liner the
   user runs after their local download.
4. A short report: what blocked what, which strategy worked (or
   failed), and the exact commands to reproduce.

## 8. Do not

- Do not bypass the login wall, use someone else's account, or ask for
  passwords/tokens. Public sitemap + public detail pages only.
- Do not enumerate IDs by guessing ObjectIds.
- Do not hammer the site: no unbounded parallelism, no retry storms
  on 403s.
- Do not use free public CORS proxies for bulk downloads.
- Do not commit downloaded images (36,183 files / gigabytes) to git —
  use Actions artifacts or local zips only.
- Do not claim the download finished when it did not. Report counts,
  errors, and exit codes honestly.

---

End of prompt. The repo already contains a working, tested downloader
and probe tooling; your job is to get the images, or prove precisely
why the environment cannot and make the home-connection path foolproof.
