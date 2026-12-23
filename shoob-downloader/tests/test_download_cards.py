"""Offline tests: a local HTTP fixture mimics shoob.gg's public surfaces.

Run from this folder:  python3 -m unittest discover -s tests -v
"""

import json
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import download_cards as dc  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nFAKE-PNG-BYTES"
IDS = ["5d1e825ba5f79d12c938c108", "5d1e825ba5f79d12c938c109", "5d1e825ba5f79d12c938c10b"]
NAMES = {IDS[0]: "First Card", IDS[1]: "Second Card", IDS[2]: "Third Card"}
HTML_ERROR = b"<html><body>404 not found</body></html>"


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _send(self, body, status=200, ctype="text/html"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/sitemap/cards.1.xml":
            host = self.headers.get("Host", "127.0.0.1")
            urls = "".join(
                f"<url><loc>http://{host}/cards/info/{i}</loc></url>" for i in IDS
            )
            urls += f"<url><loc>http://{host}/cards/info/{IDS[0]}</loc></url>"  # duplicate
            return self._send(f"<urlset>{urls}</urlset>".encode(), ctype="text/xml")
        if path.startswith("/cards/info/"):
            card_id = path.rsplit("/", 1)[-1]
            if card_id == IDS[2]:  # no image on the page -> must fall back to cardr
                return self._send(f"<html><title>{NAMES[card_id]} | Shoob</title></html>".encode())
            return self._send(
                f"<html><head><title>{NAMES[card_id]} | Shoob</title></head>"
                f'<img src="https://cdn.shoob.gg/images/cards/1/{card_id}.png"></html>'.encode()
            )
        if path.startswith("/cdn/"):
            return self._send(PNG, ctype="image/png")
        if path.startswith("/site/api/cardr/"):
            if not query.startswith("size=400"):
                return self._send(HTML_ERROR, status=400)
            return self._send(PNG, ctype="image/png")
        if path == "/cards":
            page = int(dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv).get("page", "1"))
            if page == 1:
                links = "".join(f'<a href="/cards/info/{i}">{i}</a>' for i in IDS)
                return self._send(f"<html>Total 36183{links}</html>".encode())
            return self._send(b"<html>Log in to see more cards and search the full catalog.</html>")
        return self._send(HTML_ERROR, status=404)


class DownloaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def make_args(self, tmp, *extra):
        return dc.parse_args([
            "--output-dir", str(tmp), "--workers", "2", "--delay", "0",
            "--timeout", "5", "--retries", "1",
            "--http-backend", "urllib",
            "--site-base", self.base, "--api-base", self.base,
            "--sitemap-url", f"{self.base}/sitemap/cards.1.xml",
            *extra,
        ])

    @contextmanager
    def run_main(self, args):
        """Call dc.main() with parse_args stubbed to return `args`.

        Detail pages embed real cdn.shoob.gg URLs; rewrite them onto the
        local fixture so the test never touches the network.
        """
        real_parse, real_extract = dc.parse_args, dc.extract_card_image
        dc.parse_args = lambda argv=None: args
        dc.extract_card_image = lambda h: real_extract(h).replace(
            "https://cdn.shoob.gg", self.base + "/cdn"
        )
        try:
            yield
        finally:
            dc.parse_args, dc.extract_card_image = real_parse, real_extract

    def test_sitemap_parse_dedupes(self):
        seen: set[str] = set()
        found = dc.parse_sitemap(
            f"<urlset><url><loc>{self.base}/cards/info/{IDS[0]}</loc></url>"
            f"<url><loc>{self.base}/cards/info/{IDS[0]}</loc></url></urlset>",
            seen,
        )
        self.assertEqual(found, [(f"{self.base}/cards/info/{IDS[0]}", IDS[0])])

    def test_select_shard_partitions_without_overlap(self):
        targets = [(f"u{i}", f"id{i}") for i in range(10)]
        shards = [dc.select_shard(targets, s, 4) for s in range(4)]
        self.assertEqual([len(s) for s in shards], [3, 3, 2, 2])
        self.assertEqual(sorted(t for s in shards for t in s), targets)
        self.assertEqual(dc.select_shard(targets, None, 1), targets)

    @unittest.skipIf(
        __import__("importlib.util", fromlist=["find_spec"]).find_spec("curl_cffi") is None,
        "curl_cffi not installed",
    )
    def test_fetch_with_curl_cffi_backend(self):
        old = dc._BACKEND
        dc._BACKEND = "curl-cffi"
        try:
            data = dc.fetch(
                f"{self.base}/cdn/anything.png",
                timeout=5, retries=1, limiter=dc.RateLimiter(0),
            )
        finally:
            dc._BACKEND = old
        self.assertEqual(data, PNG)

    def test_sniff_rejects_html(self):
        self.assertIsNone(dc.sniff_extension(HTML_ERROR))
        self.assertEqual(dc.sniff_extension(PNG), ".png")

    def test_cdn_mode_downloads_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp)):
                self.assertEqual(dc.main([]), 0)
                self.assertEqual(dc.main([]), 0)  # resume run: all skipped
            files = sorted(p.name for p in (Path(tmp) / "cards").glob("*"))
            self.assertEqual(files, sorted(f"{i}.png" for i in IDS))
            manifest = [
                json.loads(line)
                for line in (Path(tmp) / "manifest.jsonl").read_text().splitlines()
            ]
            self.assertEqual(len(manifest), 6)  # 3 downloaded + 3 skipped_existing
            self.assertEqual({r["status"] for r in manifest}, {"downloaded", "skipped_existing"})
            self.assertTrue(all(r.get("name") for r in manifest if r["status"] == "downloaded"))

    def test_cardr_mode_uses_size_400(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--image-source", "cardr")):
                self.assertEqual(dc.main([]), 0)
            files = sorted(p.name for p in (Path(tmp) / "cards").glob("*"))
            self.assertEqual(files, sorted(f"{i}.png" for i in IDS))

    def test_list_mode_stops_at_login_wall(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--source", "list")):
                self.assertEqual(dc.main([]), 0)
            files = sorted(p.name for p in (Path(tmp) / "cards").glob("*"))
            self.assertEqual(files, sorted(f"{i}.png" for i in IDS))

    def test_dry_run_fetches_no_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--dry-run")):
                self.assertEqual(dc.main([]), 0)
            self.assertFalse((Path(tmp) / "cards").exists())


if __name__ == "__main__":
    unittest.main()
