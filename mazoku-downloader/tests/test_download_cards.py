"""Offline tests: a local HTTP fixture mimics mazoku.cc's public surfaces.

Run from this folder:  python3 -m unittest -v tests.test_download_cards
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

# Minimal AVIF header: box size, "ftyp", brand "avif".
AVIF = b"\x00\x00\x00\x18ftypavif\x00\x00\x00\x00avifFAKE-BYTES"
HTML_ERROR = b"<html><body>403 Forbidden</body></html>"
IDS = [
    "301d06f7-0f73-4d41-891f-ffc6c05db1f0",
    "20c9b574-930d-48a2-887f-351f9274fe94",
    "f72832b5-e04c-4de2-902b-1b347ae28cb5",
]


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
        if path == "/sitemap.xml":
            host = self.headers.get("Host", "127.0.0.1")
            urls = "".join(f"<url><loc>http://{host}/card/{i}</loc></url>" for i in IDS)
            urls += f"<url><loc>http://{host}/card/{IDS[0]}</loc></url>"  # duplicate
            return self._send(f"<urlset>{urls}</urlset>".encode(), ctype="text/xml")
        if path == "/cards":
            page = int(dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv).get("page", "1"))
            if page == 1:
                links = "".join(f'<a href="/card/{i}">Open</a>' for i in IDS)
                return self._send(f"<html>20 cards shown of 18121{links}</html>".encode())
            return self._send(b"<html>0 cards shown</html>")
        if path.startswith("/cards/"):
            card_id = path.split("/")[-1].split(".")[0]  # strip ".avif"
            if card_id == IDS[2]:  # one broken image -> must be reported failed
                return self._send(HTML_ERROR, status=403)
            if "width" not in query:
                return self._send(HTML_ERROR, status=400)
            return self._send(AVIF, ctype="image/avif")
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
            "--timeout", "5", "--retries", "1", "--http-backend", "urllib",
            "--site-base", self.base, "--cdn-base", self.base,
            "--sitemap-url", f"{self.base}/sitemap.xml",
            *extra,
        ])

    @contextmanager
    def run_main(self, args):
        real_parse = dc.parse_args
        dc.parse_args = lambda argv=None: args
        try:
            yield
        finally:
            dc.parse_args = real_parse

    def test_sitemap_parse_dedupes(self):
        seen: set[str] = set()
        found = dc.parse_sitemap(
            f"<urlset><url><loc>{self.base}/card/{IDS[0]}</loc></url>"
            f"<url><loc>{self.base}/card/{IDS[0]}</loc></url></urlset>",
            seen,
        )
        self.assertEqual(found, [(f"{self.base}/card/{IDS[0]}", IDS[0])])

    def test_image_url_derived_from_id(self):
        self.assertEqual(
            dc.image_url("https://cdn7.mazoku.cc", IDS[0], 750),
            f"https://cdn7.mazoku.cc/cards/{IDS[0]}.avif?width=750",
        )
        self.assertEqual(
            dc.image_url("https://cdn7.mazoku.cc", IDS[0], 0),
            f"https://cdn7.mazoku.cc/cards/{IDS[0]}.avif",
        )

    def test_sniff_avif_and_rejects_html(self):
        self.assertEqual(dc.sniff_extension(AVIF), ".avif")
        self.assertIsNone(dc.sniff_extension(HTML_ERROR))

    def test_select_shard_partitions_without_overlap(self):
        targets = [(f"u{i}", f"id{i}") for i in range(10)]
        shards = [dc.select_shard(targets, s, 4) for s in range(4)]
        self.assertEqual([len(s) for s in shards], [3, 3, 2, 2])
        self.assertEqual(sorted(t for s in shards for t in s), targets)

    def test_download_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp)):
                self.assertEqual(dc.main([]), 1)  # one fixture card is a 403
                self.assertEqual(dc.main([]), 1)  # resume: 2 skipped, 1 still failed
            files = sorted(p.name for p in (Path(tmp) / "cards").glob("*"))
            self.assertEqual(files, sorted(f"{i}.avif" for i in IDS[:2]))
            manifest = [
                json.loads(line)
                for line in (Path(tmp) / "manifest.jsonl").read_text().splitlines()
            ]
            self.assertEqual(len(manifest), 6)  # 2 downloaded + 2 skipped + 2 failed
            self.assertEqual(
                {r["status"] for r in manifest}, {"downloaded", "skipped_existing", "failed"}
            )

    def test_list_mode_stops_on_empty_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--source", "list")):
                self.assertEqual(dc.main([]), 1)
            self.assertEqual(len(list((Path(tmp) / "cards").glob("*"))), 2)

    def test_dry_run_fetches_no_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--dry-run")):
                self.assertEqual(dc.main([]), 0)
            self.assertFalse((Path(tmp) / "cards").exists())


if __name__ == "__main__":
    unittest.main()
