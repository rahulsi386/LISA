"""Mutation tests for the independent Level B gate, using an actual offline candidate."""

import base64
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from designer_package import DESIGNER, SOURCE
sys.path.insert(0, str(DESIGNER / "scripts"))
from designer_checks import check_candidate
from dev.designer_renderer.bundle import build_renderer


HERE = Path(__file__).resolve().parent
SVG = "{http://www.w3.org/2000/svg}"


class CandidateChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=HERE)))
        scripts, resources, cls.candidate = (work / name for name in ("scripts", "resources", "candidate"))
        for folder in (scripts, resources, cls.candidate):
            folder.mkdir()
        for name in ("layout_engine.py", "mini_graph.py", "source_artifacts.py"):
            shutil.copyfile(DESIGNER / "scripts" / name, scripts / name)
        companion = scripts / "design-renderer.cjs"
        companion.write_bytes(build_renderer(SOURCE))
        cls.model = json.loads((SOURCE / "resources" / "design-model.example.json").read_bytes())
        definition = cls.candidate / "design-model.json"
        definition.write_text(json.dumps(cls.model), encoding="utf-8")
        for cmd in ([sys.executable, "-B", scripts / "source_artifacts.py", "generate", "--model", definition,
                     "--output", cls.candidate], ["node", companion, definition, cls.candidate, "Balanced"]):
            run = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=150,
                                 env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "LISA_PYTHON": sys.executable})
            if run.returncode:
                raise AssertionError((run.stderr or run.stdout)[-5000:])

    def mutate(self, name, change, error):
        path = self.candidate / name
        original = path.read_bytes()
        try:
            if name.endswith(".svg"):
                document = ET.fromstring(original)
                change(document)
                path.write_bytes(ET.tostring(document, encoding="utf-8"))
            elif name.endswith(".json"):
                document = json.loads(original)
                change(document)
                path.write_text(json.dumps(document), encoding="utf-8")
            else:
                path.write_text(change(original.decode("utf-8")), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, error):
                check_candidate(self.candidate, self.model)
        finally:
            path.write_bytes(original)

    def svg(self, prefix, change, error):
        self.mutate(f"{prefix}_{self.model['scenarioSlug']}.svg", change, error)

    def test_local_vector_preview_does_not_require_png_or_claim_visual_inspection(self):
        result = check_candidate(self.candidate, self.model)
        self.assertEqual("passed", result["validation"])
        self.assertEqual("not observed", result["browserInspection"])
        self.assertEqual("not observed", result["visualReview"])
        self.assertEqual("not performed", result["rasterValidation"])
        self.assertFalse(any(self.candidate.glob("*.png")))
        self.assertEqual(7, len(result["preview"]["localFiles"]))

    def test_painted_route_and_its_arrowhead_must_match_the_structural_evidence(self):
        def line(root):
            return root.find(".//*[@data-kind='connector']").find(SVG + "path")
        self.svg("SA", lambda root: line(root).set("d", "M 50 50 L 50 90"), "metadata differs")
        self.svg("SA", lambda root: line(root).set("stroke-opacity", "0"), "painted path")

    def test_card_identity_and_visible_business_content_are_not_just_metadata(self):
        def change_product(root):
            root.find(".//*[@data-kind='node']//*[@data-role='card-title']/" + SVG + "text").text = "Other service"
        self.svg("SA", change_product, "Wrong visible card-title")

        model = copy.deepcopy(self.model)
        model["businessArchitecture"]["cards"][0]["lines"].append("New evidenced responsibility")
        with self.assertRaisesRegex(ValueError, "missing visible"):
            check_candidate(self.candidate, model)

    def test_images_and_generic_placeholders_are_not_valid_diagram_content(self):
        for prefix in ("BA", "SA", "SD"):
            self.svg(prefix, lambda r: ET.SubElement(r, SVG + "image", {"href": "data:image/png;base64,QQ=="}),
                     "Unsupported diagram element: image")
            self.svg(prefix, lambda r: ET.SubElement(r, SVG + "g", {"data-kind": "generic-icon"}),
                     "Icon placeholders")

    def test_candidate_cannot_self_attest_to_forged_quality(self):
        def spoof_quality(manifest):
            gate = next(g for g in manifest["layoutQuality"]["gates"] if g["name"] == "content-density")
            gate["actual"]["occupancy"] = 0.99
        self.mutate("diagram-manifest.json", spoof_quality, "content-density differs")

    def test_sequence_order_and_visible_text_positions_are_checked(self):
        self.svg("SD", lambda r: r.find(".//*[@data-kind='message']").set("data-order", "99"), "sequence evidence")
        self.svg("SD", lambda r: r.find(".//*[@data-kind='message-label']").find(".//" + SVG + "text").set("x", "0"),
                 "painted text anchor differs")

    def test_preview_rejects_broken_or_external_links_and_active_content(self):
        for snippet, error in (('<a href="../outside.drawio">Other</a>', "unexpected file links"),
                               ('<a href="#missing">Jump</a>', "Broken preview"),
                               ('<img src="https://example.invalid/a">', "figure or alt"),
                               ('<style>@import "https://example.invalid/a";</style>', "external CSS"),
                               ('<script>0</script>', "Non-static")):
            with self.subTest(snippet=snippet):
                self.mutate("preview.html", lambda h: h.replace("</body>", snippet + "</body>"), error)

    def test_each_of_three_figures_needs_its_own_svg_and_editable_source(self):
        slug = self.model["scenarioSlug"]
        def image_src(prefix):
            encoded = base64.b64encode((self.candidate / f"{prefix}_{slug}.svg").read_bytes()).decode("ascii")
            return f'src="data:image/svg+xml;base64,{encoded}"'
        original = image_src("BA")
        for replacement, error in ((image_src("SA"), "Embedded diagram does not match BA_"),
                                   (f'src="BA_{slug}.svg"', "Preview must embed BA_"),
                                   ('src="data:image/svg+xml;base64,!"', "Invalid base64 for embedded BA_")):
            with self.subTest(error=error):
                self.mutate("preview.html", lambda h: h.replace(original, replacement), error)
        self.mutate("preview.html", lambda h: h.replace(f'href="SD_{slug}.mmd"', f'href="BA_{slug}.mmd"'),
                    "editable source link")
        self.mutate(f"BA_{slug}.mmd", lambda s: s + "\n%% stale downloaded source\n", "Editable source digest")


if __name__ == "__main__":
    unittest.main()
