#!/usr/bin/env python3
"""Diagnostic probe: how does Cloudflare treat this machine's IP?

Run on a GitHub-hosted runner (where the downloader gets 403s) to learn
*whether* a real browser can get through, so the downloader can be adapted
accordingly. Prints one RESULT line per check; uploads nothing.

Usage (workflow installs playwright + chromium first):
    python3 shoob-downloader/probe_shoob.py
"""

import sys
import urllib.error
import urllib.request

SITEMAP = "https://shoob.gg/sitemap/cards.1.xml"
CARDS_PAGE = "https://shoob.gg/cards"
CDN_IMAGE = "https://cdn.shoob.gg/images/content/card_back.png"
CARD_R_IMAGE = "https://api.shoob.gg/site/api/cardr/6b0e0e0086b8850013fdf7ad?size=400"
URLS = [SITEMAP, CARDS_PAGE, CDN_IMAGE, CARD_R_IMAGE]


def report(label, status, detail=""):
    print(f"RESULT {label}: status={status} {detail}", flush=True)


def probe_urllib():
    for url in URLS:
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/126"}
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                report(f"urllib {url}", resp.status, f"bytes={len(resp.read())}")
        except urllib.error.HTTPError as exc:
            report(f"urllib {url}", exc.code, f"reason={exc.reason}")
        except Exception as exc:  # noqa: BLE001 - probe must not crash
            report(f"urllib {url}", "EXC", f"{type(exc).__name__}: {exc}")


def probe_curl_cffi():
    try:
        from curl_cffi import requests as cffi_requests
    except ImportError:
        report("curl_cffi", "EXC", "not installed")
        return
    for url in URLS:
        try:
            resp = cffi_requests.get(url, impersonate="chrome", timeout=20)
            extra = f"bytes={len(resp.content)}"
            if url == SITEMAP and resp.status_code >= 400:
                # What *kind* of 403 is this? 1020 = IP/ASN block,
                # cf-mitigated: challenge = JS challenge a browser may solve.
                extra += (
                    f" cf-mitigated={resp.headers.get('cf-mitigated')} "
                    f"cf-ray={resp.headers.get('cf-ray')} "
                    f"body[:200]={resp.text[:200]!r}"
                )
            report(f"curl_cffi {url}", resp.status_code, extra)
        except Exception as exc:  # noqa: BLE001
            report(f"curl_cffi {url}", "EXC", f"{type(exc).__name__}: {exc}")


def probe_browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        report("playwright", "EXC", "not installed")
        return
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            report("playwright launch", "EXC", f"{type(exc).__name__}: {exc}")
            return
        try:
            context = browser.new_context(
                user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            )
            page = context.new_page()
            try:
                response = page.goto(CARDS_PAGE, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)  # give any JS challenge time to resolve
                title = page.title()
                body = page.inner_text("body")[:300].replace("\n", " | ")
                report(
                    "browser /cards",
                    response.status if response else "no-response",
                    f"title={title!r} url={page.url} body={body!r}",
                )
                page.screenshot(path="/tmp/probe_cards.png")
            except Exception as exc:  # noqa: BLE001
                report("browser /cards", "EXC", f"{type(exc).__name__}: {exc}")
                page.screenshot(path="/tmp/probe_cards.png")
            # Browser-context requests share any clearance cookie set above.
            for url in [SITEMAP, CDN_IMAGE, CARD_R_IMAGE]:
                try:
                    resp = context.request.get(url, timeout=30000)
                    report(
                        f"browser-request {url}",
                        resp.status,
                        f"bytes={len(resp.body())} ctype={resp.headers.get('content-type')}",
                    )
                except Exception as exc:  # noqa: BLE001
                    report(f"browser-request {url}", "EXC", f"{type(exc).__name__}: {exc}")
            print(
                "RESULT browser cookies: "
                + ", ".join(
                    f"{c['name']}@{c['domain']}" for c in context.cookies()
                ),
                flush=True,
            )
        finally:
            browser.close()


def main() -> int:
    print("=== urllib ===", flush=True)
    probe_urllib()
    print("=== curl_cffi (Chrome fingerprint) ===", flush=True)
    probe_curl_cffi()
    print("=== Playwright Chromium ===", flush=True)
    probe_browser()
    print("PROBE DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
