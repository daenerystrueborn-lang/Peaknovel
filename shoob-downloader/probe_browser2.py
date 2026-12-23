#!/usr/bin/env python3
"""Probe v2: can a headful, stealthy browser pass Cloudflare's Turnstile?

Runs under xvfb-run on the runner. If the challenge passes, the script
also checks whether the resulting clearance cookie lets plain HTTP
(curl_cffi) fetch the sitemap and images afterwards -- that decides
whether the downloader can use a browser once + fast HTTP, or must go
through the browser for every request.

Prints one RESULT line per check.
"""

import time

CARDS_PAGE = "https://shoob.gg/cards"
SITEMAP = "https://shoob.gg/sitemap/cards.1.xml"
CDN_IMAGE = "https://cdn.shoob.gg/images/content/card_back.png"
CARD_R_IMAGE = "https://api.shoob.gg/site/api/cardr/6b0e0e0086b8850013fdf7ad?size=400"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def report(label, status, detail=""):
    print(f"RESULT {label}: status={status} {detail}", flush=True)


def apply_stealth(page):
    """Best-effort playwright-stealth; API changed across versions."""
    try:
        from playwright_stealth import stealth_sync

        stealth_sync(page)
        print("stealth: stealth_sync() applied", flush=True)
        return
    except Exception:  # noqa: BLE001 - try the next API shape
        pass
    try:
        from playwright_stealth import Stealth

        Stealth().use_sync(page)
        print("stealth: Stealth().use_sync() applied", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"stealth: unavailable ({type(exc).__name__}: {exc})", flush=True)


def is_challenge(page) -> bool:
    try:
        title = page.title()
        body = page.inner_text("body")[:200]
    except Exception:  # noqa: BLE001
        return False
    return "security verification" in title.lower() or "Verify you are human" in body


def try_click_turnstile(page, timeout_s=25):
    """Click the Turnstile checkbox inside its cross-origin iframe."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not is_challenge(page):
            return True
        for frame in page.frames:
            if "challenges.cloudflare.com" not in frame.url:
                continue
            for selector in [
                "input[type='checkbox']",
                ".cf-turnstile",
                "div[role='checkbox']",
                "label",
            ]:
                try:
                    locator = frame.locator(selector).first
                    if locator.count() and locator.is_visible():
                        print(f"turnstile: clicking {selector!r} in {frame.url}", flush=True)
                        locator.click(timeout=5000)
                        time.sleep(3)
                        break
                except Exception as exc:  # noqa: BLE001
                    print(f"turnstile: {selector!r} failed: {exc}", flush=True)
        time.sleep(2)
    return not is_challenge(page)


def main() -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--window-size=1280,800",
            ],
        )
        context = browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 800})
        page = context.new_page()
        apply_stealth(page)
        try:
            response = page.goto(CARDS_PAGE, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            report(
                "browser2 initial /cards",
                response.status if response else "no-response",
                f"challenge={is_challenge(page)} title={page.title()!r}",
            )
            if is_challenge(page):
                report("browser2 turnstile click", "attempt", "clicking checkbox...")
                report("browser2 challenge passed", str(try_click_turnstile(page)))
                page.wait_for_timeout(2000)
            report(
                "browser2 /cards after",
                "ok" if not is_challenge(page) else "still-challenge",
                f"title={page.title()!r} body={page.inner_text('body')[:200]!r}",
            )
            page.screenshot(path="/tmp/probe2_cards.png")
        except Exception as exc:  # noqa: BLE001
            report("browser2 /cards", "EXC", f"{type(exc).__name__}: {exc}")
            try:
                page.screenshot(path="/tmp/probe2_cards.png")
            except Exception:  # noqa: BLE001
                pass
        if not is_challenge(page):
            for url in [SITEMAP, CDN_IMAGE, CARD_R_IMAGE]:
                try:
                    resp = context.request.get(url, timeout=30000)
                    report(
                        f"browser2-request {url}",
                        resp.status,
                        f"bytes={len(resp.body())} ctype={resp.headers.get('content-type')}",
                    )
                except Exception as exc:  # noqa: BLE001
                    report(f"browser2-request {url}", "EXC", f"{type(exc).__name__}: {exc}")
            # Does the clearance cookie alone let plain HTTP through?
            try:
                from curl_cffi import requests as cffi_requests

                session = cffi_requests.Session(impersonate="chrome")
                for cookie in context.cookies():
                    session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"])
                print(
                    "RESULT browser2 cookies sent: "
                    + ", ".join(f"{c['name']}@{c['domain']}" for c in context.cookies()),
                    flush=True,
                )
                for url in [SITEMAP, CDN_IMAGE]:
                    try:
                        resp = session.get(url, timeout=20)
                        report(
                            f"curl_cffi+clearance {url}",
                            resp.status_code,
                            f"bytes={len(resp.content)}",
                        )
                    except Exception as exc:  # noqa: BLE001
                        report(f"curl_cffi+clearance {url}", "EXC", f"{type(exc).__name__}: {exc}")
            except ImportError:
                report("curl_cffi+clearance", "EXC", "curl_cffi not installed")
        browser.close()
    print("PROBE2 DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
