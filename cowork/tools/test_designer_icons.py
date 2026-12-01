import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from designer_package import DESIGNER

sys.path.insert(0, str(DESIGNER / "scripts"))
from designer_icons import ArtworkUnavailable, _public_url, check_image, digest, resolve_icons


class IconResolutionTests(unittest.TestCase):
    def setUp(self):
        self.svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="8" height="8"/></svg>'
        other = self.svg.replace(b'width="8"', b'width="9"')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for name, data in (("alpha", self.svg), ("beta", other)):
                archive.writestr(name + ".svg", data)
        self.pack = buf.getvalue()
        self.url = "https://download.microsoft.com/example.zip"
        self.direct = "https://learn.microsoft.com/unused.svg"
        self.registry = {"aliases": {}, "icons": [
            {"key": "generic-component", "displayName": "Generic"},
            *[{"key": name, "displayName": name, "sha256": digest(data), "mediaType": "image/svg+xml",
               "member": name + ".svg", "sourceUrl": self.url, "packSha256": digest(self.pack)}
              for name, data in (("alpha", self.svg), ("beta", other))],
            {"key": "unused", "displayName": "Unused", "sourceUrl": self.direct,
             "sha256": digest(self.svg), "mediaType": "image/svg+xml"}]}
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = Path(self.temp.name).resolve()

    def test_selective_download_and_verified_offline_reuse(self):
        calls = []

        def fetch(url, limit):
            calls.append(url)
            return self.pack

        def selected(fetch):
            return {i["key"]: i for i in resolve_icons(["alpha", "alpha", "beta"], self.registry,
                                                       self.cache, fetch)["icons"]}
        first = selected(fetch)
        self.assertEqual(calls, [self.url])
        self.assertNotIn("unused", first)
        self.assertTrue(first["alpha"]["official"] and first["beta"]["official"])
        self.assertEqual(first, selected(lambda *args: self.fail("unexpected network on cache hit")))

    def test_corrupt_unavailable_and_recovered_are_distinguishable(self):
        def run(fetch):
            return resolve_icons(["alpha"], self.registry, self.cache, fetch)["icons"][0]
        verified = run(lambda *_: self.pack)
        (self.cache / verified["file"]).write_bytes(b"corrupt")
        unavailable = run(lambda *_: b"replaced pack")
        self.assertEqual((None, False, "archive digest mismatch"),
                         (unavailable["file"], unavailable["official"], unavailable["reason"]))
        self.assertEqual(verified, run(lambda *_: self.pack))
        (self.cache / verified["file"]).unlink()
        self.registry["icons"][1]["member"] = "missing.svg"
        self.assertIn("archive member", run(lambda *_: self.pack)["reason"])

    def test_blocked_hosts_and_active_svg_are_not_assets(self):
        for url in ("http://learn.microsoft.com/a", "https://download.microsoft.com.invalid/a",
                    "https://someone@download.microsoft.com/a", "https://example.com/"):
            with self.subTest(url=url), self.assertRaises(ArtworkUnavailable):
                _public_url(url)
        for body in ('<script/>', '<use href="https://example.com/a"/>',
                     '<path style="fill:url(https://example.com/a)"/>'):
            data = f'<svg xmlns="http://www.w3.org/2000/svg">{body}</svg>'.encode()
            with self.subTest(body=body), self.assertRaises(ArtworkUnavailable):
                check_image(data, {"sha256": digest(data), "mediaType": "image/svg+xml"})

    def test_registry_covers_reference_products_without_artwork(self):
        tools = Path(__file__).resolve().parent
        registry = json.loads((DESIGNER / "resources/icon-lock.json").read_bytes())
        upstream = json.loads((tools.parent / "source/solution-designer/resources/icon-manifest.json").read_bytes())
        self.assertEqual(upstream["aliases"], registry["aliases"])
        self.assertEqual({i["key"] for i in upstream["icons"]}, {i["key"] for i in registry["icons"]})
        for i in registry["icons"]:
            self.assertNotIn("file", i)
            if i["key"] != "generic-component":
                self.assertRegex(i["sha256"], r"^[a-f0-9]{64}$")
                _public_url(i["sourceUrl"])
                if "member" in i:
                    self.assertRegex(i["packSha256"], r"^[a-f0-9]{64}$")
