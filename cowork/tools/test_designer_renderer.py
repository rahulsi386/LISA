import base64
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
from designer_package import DESIGNER, SOURCE


TOOLS = Path(__file__).resolve().parent
SVG = "{http://www.w3.org/2000/svg}"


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
        channel = next(c for c in model["components"] if c["id"] == "teams")
        channel.update(name="Employee channel", productService="Microsoft Teams")
        cls.slug = model["scenarioSlug"]
        model_path = cls.template / "design-model.json"
        model_path.write_text(json.dumps(model), encoding="utf-8")
        subprocess.run([sys.executable, scripts / "source_artifacts.py", "generate",
                        "--model", model_path, "--output", cls.template], check=True,
                       stdout=subprocess.DEVNULL, timeout=30)

    def setUp(self):
        self.run = self.root / self._testMethodName
        shutil.copytree(self.template, self.run)

    def render(self):
        return subprocess.run(["node", self.renderer, self.run / "design-model.json", self.run,
                               "Balanced"], cwd=self.run, timeout=180, capture_output=True,
                              encoding="utf-8", env={**os.environ, "NODE_PATH": "", "LISA_PYTHON": sys.executable})

    def test_isolated_svg_candidate_and_portable_review(self):
        result = self.render()
        self.assertEqual(0, result.returncode, result.stderr)
        manifest = json.loads(Path(json.loads(result.stdout)["Manifest"]).read_bytes())
        self.assertNotIn("icons", manifest)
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
            self.assertIsNone(root.find(f".//{SVG}image"))
            self.assertIsNone(root.find(".//*[@data-kind='generic-icon']"))
            self.assertNotIn("Generic component", "".join(root.itertext()))
            if key != "businessArchitecture":
                card = root.find(".//*[@data-component-id='teams']")
                for label in ("Employee channel", "Microsoft Teams"):
                    self.assertIn(label, " ".join(card.itertext()))
        page = self.run / "preview.html"
        self.assertNotIn("artwork-disclosure", page.read_text(encoding="utf-8"))
        tags = Page(page).tags
        self.assertFalse(any(t == "script" for t, _ in tags))
        svg_names = [f"{p}_{self.slug}.svg" for p in ("BA", "SA", "SD")]
        images = [a for t, a in tags if t == "img"]
        for attrs, name in zip(images, svg_names, strict=True):
            mime, payload = attrs["src"].split(",", 1)
            self.assertEqual(mime, "data:image/svg+xml;base64")
            svg = (self.run / name).read_bytes()
            self.assertEqual(base64.b64decode(payload, validate=True), svg)
            self.assertEqual([attrs["width"], attrs["height"]], ET.fromstring(svg).get("viewBox").split()[2:])
        links = [a["href"] for t, a in tags if t == "a" and not a["href"].startswith("#")]
        self.assertEqual(set(links), set(svg_names + [f"{p}_{self.slug}.mmd" for p in ("BA", "SA", "SD")] +
                                             [f"Design_{self.slug}.drawio"]))
        self.assertTrue(all((self.run / link).is_file() for link in links))
        self.assertFalse(list(self.run.glob("*.png")))

    def test_integrity_gates_before_rendering(self):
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
