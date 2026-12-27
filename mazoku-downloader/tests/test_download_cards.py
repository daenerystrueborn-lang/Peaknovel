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
# Real site: sitemap.xml stops at 10,000 cards while the listing goes on.
# Fixture: sitemap lists only the first two cards, listing has all three.
SITEMAP_IDS = IDS[:2]
PAGE_SIZE = 2  # so the listing needs two pages: [2 cards] + [1 card]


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
            urls = "".join(f"<url><loc>http://{host}/card/{i}</loc></url>" for i in SITEMAP_IDS)
            urls += f"<url><loc>http://{host}/card/{IDS[0]}</loc></url>"  # duplicate
            return self._send(f"<urlset>{urls}</urlset>".encode(), ctype="text/xml")
        if path == "/cards":
            params = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            page = int(params.get("page", "1"))
            chunk = IDS[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
            links = "".join(f'<a href="/card/{i}">Open</a>' for i in chunk)
            return self._send(
                f'<html><p>{len(chunk)} cards shown of {len(IDS)}.</p>{links}</html>'.encode()
            )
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

    def test_catalog_total_is_parsed_from_listing(self):
        self.assertEqual(dc.parse_catalog_total("<p>20 cards shown of 18,324.</p>"), 18324)
        self.assertEqual(dc.parse_catalog_total("<p>1 card shown of 1.</p>"), 1)
        self.assertIsNone(dc.parse_catalog_total("<p>no numbers here</p>"))

    def test_sitemap_alone_misses_cards(self):
        """Regression: mazoku's sitemap caps at 10,000 cards - it is not the catalog."""
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--source", "sitemap")):
                self.assertEqual(dc.main([]), 0)  # the two sitemap cards both download
            self.assertEqual(len(list((Path(tmp) / "cards").glob("*"))), 2)

    def test_source_both_covers_the_whole_catalog(self):
        """Default source must union sitemap + paginated listing (3 fixture cards)."""
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp)):
                self.assertEqual(dc.main([]), 1)  # third card is a 403
            files = sorted(p.stem for p in (Path(tmp) / "cards").glob("*"))
            self.assertEqual(files, sorted(IDS[:2]))
            statuses = [
                json.loads(line)["status"]
                for line in (Path(tmp) / "manifest.jsonl").read_text().splitlines()
            ]
            self.assertEqual(statuses.count("failed"), 1)  # IDS[2] was attempted
            self.assertEqual(statuses.count("downloaded"), 2)

    def test_list_source_pages_to_the_reported_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--source", "list")):
                self.assertEqual(dc.main([]), 1)
            files = sorted(p.stem for p in (Path(tmp) / "cards").glob("*"))
            self.assertEqual(files, sorted(IDS[:2]))

    def test_ids_cache_is_written_and_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = str(Path(tmp) / "ids.txt")
            with self.run_main(self.make_args(tmp, "--ids-cache", cache, "--limit", "1")):
                self.assertEqual(dc.main([]), 0)  # only 1 file downloaded
            self.assertEqual(len(Path(cache).read_text().split()), 3)  # all IDs cached
            # A later run reuses the cache instead of re-paging the listing.
            with self.run_main(
                self.make_args(tmp, "--ids-cache", cache, "--source", "sitemap")
            ):
                self.assertEqual(dc.main([]), 1)  # IDS[2] attempted (and fails)
            self.assertEqual(len(list((Path(tmp) / "cards").glob("*"))), 2)

    def test_dry_run_fetches_no_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.run_main(self.make_args(tmp, "--dry-run")):
                self.assertEqual(dc.main([]), 0)
            self.assertFalse((Path(tmp) / "cards").exists())


if __name__ == "__main__":
    unittest.main()
