#!/usr/bin/env python3
"""Probe v3: give Cloudflare's Turnstile a proper chance.

Probe v2's screenshot showed "Verifying..." -- the click engaged the
check, but the 25s deadline expired before it finished. This version:
waits up to 120s, moves the mouse like a human, and only re-clicks if
the checkbox reappears after 8s. On success it re-tests the
browser-request and curl_cffi+clearance paths from probe v2.

Runs under xvfb-run on the runner. Prints one RESULT line per check.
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
BUDGET_S = 120


def report(label, status, detail=""):
    print(f"RESULT {label}: status={status} {detail}", flush=True)


def page_state(page) -> str:
    """'challenge' (checkbox), 'verifying' (spinner), 'passed', or 'unknown'."""
    try:
        title = page.title()
        body = page.inner_text("body")[:300]
    except Exception:  # noqa: BLE001
        return "unknown"
    lowered = (title + " " + body).lower()
    if "verify you are human" in lowered:
        return "challenge"
    if "verifying" in lowered or "security verification" in lowered:
        return "verifying"
    return "passed"


def apply_stealth(page):
    try:
        from playwright_stealth import stealth_sync

        stealth_sync(page)
        print("stealth: stealth_sync() applied", flush=True)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        from playwright_stealth import Stealth

        Stealth().use_sync(page)
        print("stealth: Stealth().use_sync() applied", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"stealth: unavailable ({type(exc).__name__}: {exc})", flush=True)


def click_checkbox_like_human(page, frame) -> bool:
    for selector in ["input[type='checkbox']", "div[role='checkbox']", ".cf-turnstile", "label"]:
        try:
            locator = frame.locator(selector).first
            if locator.count() and locator.is_visible():
                box = locator.bounding_box()
                if box:
                    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                    page.mouse.move(x, y, steps=12)
                    time.sleep(0.4)
                    page.mouse.down()
                    time.sleep(0.15)
                    page.mouse.up()
                    print(f"turnstile: clicked {selector!r} at ({x:.0f}, {y:.0f})", flush=True)
                    return True
        except Exception as exc:  # noqa: BLE001
            print(f"turnstile: {selector!r} failed: {exc}", flush=True)
    return False


def solve_challenge(page) -> bool:
    deadline = time.time() + BUDGET_S
    last_click = 0.0
    while time.time() < deadline:
        state = page_state(page)
        if state == "passed":
            return True
        if state == "challenge" and time.time() - last_click >= 8:
            for frame in page.frames:
                if "challenges.cloudflare.com" in frame.url and click_checkbox_like_human(page, frame):
                    last_click = time.time()
                    break
        time.sleep(2)
    return page_state(page) == "passed"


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
                "browser3 initial /cards",
                response.status if response else "no-response",
                f"state={page_state(page)} title={page.title()!r}",
            )
            page.screenshot(path="/tmp/probe3_initial.png")
            if page_state(page) != "passed":
                report("browser3 challenge solve", "attempt", f"budget={BUDGET_S}s")
                report("browser3 challenge passed", str(solve_challenge(page)))
            report(
                "browser3 /cards final",
                "ok" if page_state(page) == "passed" else "still-challenge",
                f"title={page.title()!r} body={page.inner_text('body')[:200]!r}",
            )
            page.screenshot(path="/tmp/probe3_cards.png")
        except Exception as exc:  # noqa: BLE001
            report("browser3 /cards", "EXC", f"{type(exc).__name__}: {exc}")
        if page_state(page) == "passed":
            for url in [SITEMAP, CDN_IMAGE, CARD_R_IMAGE]:
                try:
                    resp = context.request.get(url, timeout=30000)
                    report(
                        f"browser3-request {url}",
                        resp.status,
                        f"bytes={len(resp.body())} ctype={resp.headers.get('content-type')}",
                    )
                except Exception as exc:  # noqa: BLE001
                    report(f"browser3-request {url}", "EXC", f"{type(exc).__name__}: {exc}")
            try:
                from curl_cffi import requests as cffi_requests

                session = cffi_requests.Session(impersonate="chrome")
                for cookie in context.cookies():
                    session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"])
                print(
                    "RESULT browser3 cookies sent: "
                    + ", ".join(f"{c['name']}@{c['domain']}" for c in context.cookies()),
                    flush=True,
                )
                for url in [SITEMAP, CDN_IMAGE]:
                    try:
                        resp = session.get(url, timeout=20)
                        report(f"curl_cffi+clearance {url}", resp.status_code, f"bytes={len(resp.content)}")
                    except Exception as exc:  # noqa: BLE001
                        report(f"curl_cffi+clearance {url}", "EXC", f"{type(exc).__name__}: {exc}")
            except ImportError:
                report("curl_cffi+clearance", "EXC", "curl_cffi not installed")
        browser.close()
    print("PROBE3 DONE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
