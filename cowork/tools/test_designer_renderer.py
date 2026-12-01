import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import uuid
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

from dev.designer_renderer.bundle import build_renderer
from designer_package import DESIGNER


TOOLS = Path(__file__).resolve().parent
SOURCE = TOOLS.parent / "source" / "solution-designer"
SVG = "{http://www.w3.org/2000/svg}"
REASON = "Unavailable <artwork> & no substitute"


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.tags = []
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class RendererTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = TOOLS / "dev" / "designer_renderer" / f".renderer-test-{uuid.uuid4().hex}"
        cls.root.mkdir()
        cls.addClassCleanup(shutil.rmtree, cls.root)
        scripts = cls.root / "scripts"
        resources = cls.root / "resources"
        scripts.mkdir()
        resources.mkdir()
        cls.renderer = scripts / "design-renderer.cjs"
        cls.renderer.write_bytes(build_renderer(SOURCE))
        for name in ("source_artifacts.py", "layout_engine.py", "mini_graph.py"):
            shutil.copyfile(DESIGNER / "scripts" / name, scripts / name)
        cls.template = cls.root / "validated sources"
        cls.template.mkdir()
        model = json.loads((SOURCE / "resources" / "design-model.example.json").read_bytes())
        model["title"] += " & Ω"
        next(c for c in model["components"] if c["id"] == "teams")["iconKey"] = "M365: Teams"
        cls.slug = model["scenarioSlug"]
        model_path = cls.template / "design-model.json"
        model_path.write_text(json.dumps(model), encoding="utf-8")
        subprocess.run([sys.executable, scripts / "source_artifacts.py", "generate",
                        "--model", model_path, "--output", cls.template], check=True,
                       stdout=subprocess.DEVNULL, timeout=30)
        cls.art = (SOURCE / "resources" / "icons" / "microsoft-teams.svg").read_bytes()

    def setUp(self):
        self.run = self.root / self._testMethodName
        shutil.copytree(self.template, self.run)
        cache = self.run / "art cache"
        cache.mkdir()
        (cache / "teams-art.svg").write_bytes(self.art)
        self.manifest = cache / "resolved.json"
        self.icons = {"aliases": {"M365 Teams": "microsoft-teams"}, "icons": [
            {"key": "microsoft-teams", "displayName": "Microsoft Teams", "official": True,
             "file": "teams-art.svg", "mediaType": "image/svg+xml", "sha256": hashlib.sha256(self.art).hexdigest()},
            {"key": "copilot-studio", "displayName": "Copilot Studio", "official": False,
             "file": None, "reason": REASON},
            {"key": "generic-component", "displayName": "Generic component", "official": False,
             "file": None, "reason": "No verified product match"},
        ]}

    def render(self):
        self.manifest.write_text(json.dumps(self.icons), encoding="utf-8")
        return subprocess.run(["node", self.renderer, self.run / "design-model.json", self.run,
                               self.manifest, "Balanced"], cwd=self.run, timeout=180, capture_output=True,
                              encoding="utf-8", env={**os.environ, "NODE_PATH": "", "LISA_PYTHON": sys.executable})

    def test_isolated_svg_candidate_and_portable_review(self):
        result = self.render()
        self.assertEqual(0, result.returncode, result.stderr)
        manifest = json.loads(Path(json.loads(result.stdout)["Manifest"]).read_bytes())
        rows = {r["componentId"]: r for r in manifest["icons"]}
        self.assertEqual(("microsoft-teams", True), (rows["teams"]["key"], rows["teams"]["verified"]))
        self.assertEqual(("Copilot Studio", False, None, REASON), tuple(
            rows["agent"][k] for k in ("displayName", "verified", "icon", "reason")))
        self.assertEqual("passed", manifest["editableSources"]["validation"])
        quality = manifest["layoutQuality"]
        self.assertEqual(["passed"] * 3, [s["validation"] for s in (quality, quality["business"], quality["sequence"])])
        candidates = json.loads((self.run / quality["candidateReport"]).read_bytes())
        self.assertIn(candidates["selected"], candidates["familyOrder"])
        for key in ("businessArchitecture", "solutionArchitecture", "sequenceDiagram"):
            root = ET.parse(self.run / manifest[key]).getroot()
            self.assertEqual(Path(manifest[key]).name, manifest[key])
            self.assertNotIn("@font-face", root.find(f".//{SVG}style").text)
            for label in root.iter(SVG + "text"):
                self.assertIn("sans-serif", label.get("font-family", ""))
                self.assertGreater(float(label.attrib["textLength"]), 0)
                self.assertEqual(label.get("lengthAdjust"), "spacingAndGlyphs")
            self.assertTrue(root.findall(".//*[@data-kind='text-box']"))
            if key == "businessArchitecture":
                self.assertIn(REASON, root.find(f"{SVG}desc").text)
            else:
                official = root.find(f".//{SVG}image[@data-icon-key='microsoft-teams']")
                self.assertEqual(self.art, base64.b64decode(official.attrib["href"].split(",")[1], validate=True))
                generic = root.find(".//*[@data-kind='generic-icon'][@data-icon-key='copilot-studio']")
                self.assertEqual(REASON, generic.get("data-reason"))
                self.assertIsNotNone(generic.find(f"{SVG}path"))
                self.assertIn("Generic component", "".join(root.itertext()))
        page = self.run / "preview.html"
        self.assertIn("Unavailable &lt;artwork&gt; &amp; no substitute", page.read_text(encoding="utf-8"))
        tags = Page(page).tags
        self.assertFalse(any(t == "script" for t, _ in tags))
        images = [a["src"] for t, a in tags if t == "img"]
        self.assertEqual(images, [f"{p}_{self.slug}.svg" for p in ("BA", "SA", "SD")])
        for tag, attrs in tags:
            if tag == "img":
                view_box = ET.parse(self.run / attrs["src"]).getroot().get("viewBox").split()
                self.assertEqual([attrs["width"], attrs["height"]], view_box[2:])
        links = [a["href"] for t, a in tags if t == "a" and not a["href"].startswith("#")]
        self.assertEqual(set(links), set(images + [f"{p}_{self.slug}.mmd" for p in ("BA", "SA", "SD")] +
                                             [f"Design_{self.slug}.drawio"]))
        self.assertTrue(all((self.run / link).is_file() for link in links))
        self.assertFalse(list(self.run.glob("*.png")))

    def test_integrity_gates_before_rendering(self):
        trusted = self.icons["icons"][0]
        trusted["sha256"] = "0" * 64
        self.assertIn("Artwork SHA-256 mismatch", self.render().stderr)
        trusted["sha256"] = hashlib.sha256(self.art).hexdigest()
        (self.run / "outside.svg").write_bytes(self.art)
        trusted["file"] = "../outside.svg"
        self.assertIn("inside the resolved manifest directory", self.render().stderr)
        trusted["file"] = "teams-art.svg"
        (self.run / f"BA_{self.slug}.mmd").write_text("stale", encoding="utf-8")
        self.assertIn("Editable sources failed validation", self.render().stderr)
        self.assertFalse((self.run / "diagram-manifest.json").exists())
        self.assertFalse((self.run / "preview.html").exists())

    def test_layout_without_font_files(self):
        prog = """
          const t = new (require(process.argv[1]).Typography)();
          console.log(JSON.stringify(
            [['j',400],['j',700],['Ω',400],['é',400],['e\\u0301',400],['AV',400]]
            .map(([text,w]) => t.measure(text,2048,w))));
        """
        result = subprocess.run(["node", "-e", prog, self.renderer], cwd=self.run,
                                capture_output=True, encoding="utf-8", timeout=30, check=True)
        regular, bold, greek, composed, decomposed, kerned = json.loads(result.stdout)
        self.assertLess(regular["y"], 0)
        self.assertGreater(regular["y"] + regular["height"], 0)
        self.assertGreater(bold["width"], regular["width"])
        self.assertGreater(greek["width"], regular["width"])
        self.assertEqual(composed, decomposed)
        self.assertGreater(kerned["width"], greek["width"])


if __name__ == "__main__":
    unittest.main()
