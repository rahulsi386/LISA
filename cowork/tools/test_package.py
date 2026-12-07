import hashlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
import zipfile
from pathlib import Path

from jsonschema import ValidationError
from PIL import Image

from build import HELPERS, OUTPUT, PROJECT, build, declared_skills, release_files, validate_companions
from designer_package import DESIGNER, UPSTREAM_SKILLS, generated_files


class LisaPackageTests(unittest.TestCase):
    def assert_release_matches(self, rebuilt, released, project):
        names = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file())
        self.assertEqual(rebuilt.namelist(), names, "Unexpected entries in rebuilt ZIP")
        self.assertEqual(released.namelist(), names, "Rebuild dist/lisa.zip: release entries differ")
        for name in names:
            data = released.read(name)
            self.assertEqual(released.getinfo(name).compress_type, zipfile.ZIP_DEFLATED, name)
            self.assertEqual(rebuilt.getinfo(name).compress_type, zipfile.ZIP_DEFLATED, name)
            self.assertTrue(data == (project / name).read_bytes(), f"Release payload differs: {name}")
            self.assertTrue(data == rebuilt.read(name), f"Rebuilt payload differs: {name}")

    def test_release_freshness_compares_payloads_not_deflate_encoding(self):
        name, data = "example.txt", b"packaged skill\n" * 2048

        def pack(entries, level):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=level) as z:
                for path, content in entries:
                    z.writestr(path, content)
            return zipfile.ZipFile(buf)

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / name).write_bytes(data)
            entries = [(name, data)]
            with pack(entries, 1) as rebuilt, pack(entries, 9) as released:
                self.assertNotEqual(rebuilt.getinfo(name).compress_size, released.getinfo(name).compress_size)
                self.assert_release_matches(rebuilt, released, project)
                for changed, error in (([(name, data + b"!")], "Release payload differs"),
                                       ([], "release entries differ"),
                                       (entries + [("extra.txt", b"extra")], "release entries differ")):
                    with pack(changed, 9) as stale, self.assertRaisesRegex(AssertionError, error):
                        self.assert_release_matches(rebuilt, stale, project)

    def test_repeat_build_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = build(root / "first.zip")
            second = build(root / "second.zip")
            self.assertTrue(first.read_bytes() == second.read_bytes(), "Local ZIP builds are not reproducible")

    def test_stray_or_missing_release_files_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "lisa"
            shutil.copytree(PROJECT, root)
            extra = root / "notes.txt"
            extra.touch()
            with self.assertRaisesRegex(ValueError, "Unexpected release path: notes.txt"):
                release_files(root)
            extra.unlink()
            (root / "outline.png").unlink()
            with self.assertRaisesRegex(ValueError, "Missing release files.*outline.png"):
                release_files(root)

    def test_diagnostic_is_only_in_private_build(self):
        with self.assertRaisesRegex(ValueError, "dist/"):
            build(OUTPUT, runtime_check=True)
        with tempfile.TemporaryDirectory() as directory:
            with zipfile.ZipFile(build(Path(directory) / "dev.zip", runtime_check=True)) as dev:
                folder = "./skills/lisa-runtime-check"
                self.assertIn({"folder": folder}, json.loads(dev.read("manifest.json"))["agentSkills"])
                self.assertIn(folder[2:] + "/SKILL.md", dev.namelist())

    def test_manifest_and_entry_points_must_agree(self):
        manifest = json.loads((PROJECT / "manifest.json").read_bytes())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for entry in manifest["agentSkills"]:
                name = entry["folder"].split("/")[-1]
                (root / name).mkdir()
                (root / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
            path = root / "lisa-unreleased" / "SKILL.md"
            path.parent.mkdir()
            path.touch()
            with self.assertRaisesRegex(ValueError, "undeclared entry points.*lisa-unreleased"):
                declared_skills(manifest, root)
            path.unlink()
            skill = root / "lisa-complexity-classifier" / "SKILL.md"
            skill.write_text("---\nname: wrong-name\n---\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "frontmatter name"):
                declared_skills(manifest, root)
            skill.unlink()
            with self.assertRaisesRegex(ValueError, "Missing entry points.*lisa-complexity-classifier"):
                declared_skills(manifest, root)

    def test_schema_identity_and_unsafe_declarations_fail(self):
        manifest = json.loads((PROJECT / "manifest.json").read_bytes())
        for overrides, error in (
            ({"unexpectedField": True}, ValidationError),
            ({"manifestVersion": "1.28"}, (ValidationError, ValueError)),
            ({"id": "a86010dd-484d-4cdf-bb81-4b097d78da27"}, ValueError),
            ({"agentSkills": [{"folder": "./skills/../other"}]}, ValueError),
            ({"agentSkills": [manifest["agentSkills"][0]] * 2}, ValueError),
        ):
            with self.subTest(overrides=overrides), self.assertRaises(error):
                declared_skills(manifest | overrides, PROJECT / "skills")

    def test_companion_boundaries(self):
        validate_companions("test", {f"scripts/{i}.py": b"" for i in range(20)})
        full = b"x" * 5_000_000
        validate_companions("test", {"a.txt": full, "b.txt": full})
        for files in ({f"{i}.txt": b"" for i in range(21)}, {"big.txt": full + b"x"},
                      {"a.txt": full, "b.txt": full, "c.txt": b"x"}, {"../escape.txt": b""},
                      {"scripts/.hidden.txt": b""}, {"scripts/AUX.py": b""}):
            with self.assertRaises(ValueError):
                validate_companions("test", files)
        with self.assertRaisesRegex(ValueError, "unsupported companion file extension: resources/Example.ttf"):
            validate_companions("designer", {"resources/Example.ttf": b"font"})

    def test_generated_designer_companions_match_release(self):
        for name, data in generated_files().items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256(data).digest(), hashlib.sha256((DESIGNER / name).read_bytes()).digest(),
                                 "Refresh the derived companions using cowork/tools/designer_package.py")

    def test_package_and_analysis_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with zipfile.ZipFile(build(root / "lisa.zip")) as archive, zipfile.ZipFile(OUTPUT) as released:
                self.assert_release_matches(archive, released, PROJECT)
                for helper in HELPERS:
                    self.assertEqual(archive.read(f"skills/lisa-requirement-analyzer/scripts/{helper}"),
                                     archive.read(f"skills/lisa-complexity-classifier/scripts/{helper}"), helper)
                manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual({p.split("/")[1] for p in archive.namelist() if p.startswith("skills/")},
                                 {"lisa-requirement-analyzer", "lisa-complexity-classifier", "lisa-solution-designer"})
                designer_paths = [p for p in archive.namelist() if p.startswith("skills/lisa-solution-designer/")]
                self.assertFalse(any(p.endswith((".png", ".svg", ".zip")) for p in designer_paths))
                connector, = manifest["agentConnectors"]
                self.assertEqual(connector["id"], "ms-learn-mcp")
                self.assertEqual(connector["toolSource"]["remoteMcpServer"], {
                    "mcpServerUrl": "https://learn.microsoft.com/api/mcp", "authorization": {"type": "None"},
                })
                for key, size in (("color", 192), ("outline", 32)):
                    with Image.open(io.BytesIO(archive.read(manifest["icons"][key]))) as icon:
                        self.assertEqual((size, size), icon.size)
                for entry in manifest["agentSkills"]:
                    folder = entry["folder"].removeprefix("./")
                    instructions = archive.read(folder + "/SKILL.md").decode()
                    self.assertIn(f"name: {folder.split('/')[-1]}", instructions.splitlines())
                self.assertFalse(any("/tests/" in p or p.endswith(".ps1") for p in archive.namelist()))
                archive.extractall(root / "app")

            project = root / "OneDrive project"
            requirements = project / "requirements"
            requirements.mkdir(parents=True)
            (requirements / "brief.txt").write_text(
                "Users need conversational answers grounded in policy.\nRun a scheduled compliance check.\n",
                encoding="utf-8")
            config = project / "lisa-config.json"
            config.write_text('{"basePath":"."}', encoding="utf-8")
            skills = root / "app" / "skills"

            def cli(skill, *args, stdin=None, expected=0):
                script = skills / f"lisa-{skill}" / "scripts" / (skill.replace("-", "_") + ".py")
                # Neither site-packages nor runner HTTP access is needed for this handoff.
                command = [sys.executable, "-E", "-P", "-B", "-S", "-c", """
import runpy, sys
def offline(event, args):
    if event == 'urllib.Request':
        raise SystemExit('Unexpected direct download')
sys.addaudithook(offline)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""]
                result = subprocess.run([*command, str(script), *map(str, args)], cwd=project,
                                        input=stdin, capture_output=True, timeout=120)
                self.assertEqual(expected, result.returncode, result.stderr or result.stdout)
                return json.loads(result.stderr if expected else result.stdout)

            when = "2026-11-23T09:00:00+05:30"
            prepared = cli("requirement-analyzer", "prepare", "--config", config, "--local-time", when)
            run = json.loads(Path(prepared["run"]).read_bytes())
            inventory = json.loads(Path(prepared["manifest"]).read_bytes())
            # Only the test's model-authored input comes from the canonical fixture helper.
            fixture = UPSTREAM_SKILLS / "requirement-analyzer" / "tests" / "test_requirement_analyzer.py"
            ledger = runpy.run_path(str(fixture))["RequirementAnalyzerTests"].make_draft_ledger(run, inventory)
            scheduled = next(f for f in ledger["findings"] if f["kind"] == "Observed fact")
            scheduled.update(kind="Explicit requirement", status="Confirmed", confidence="Confirmed",
                             statement="Run a scheduled compliance check.",
                             evidence=[{"source_id": inventory["sources"][0]["source_id"],
                                        "locator": "line 2", "evidence_type": "explicit"}])
            autonomous = next(b for b in ledger["agentic_behaviors"] if b["behavior"] == "Autonomous")
            ledger["findings"] = [f for f in ledger["findings"] if f["finding_id"] not in autonomous["finding_ids"]]
            autonomous.update(finding_ids=[scheduled["finding_id"]], requirement_status="Confirmed",
                              evidenced_behavior=scheduled["statement"],
                              trigger_decision_handoff="Schedule", gaps="None evidenced")
            draft = Path(run["run_directory"]) / "completed.json"
            draft.write_text(json.dumps(ledger), encoding="utf-8")
            cli("requirement-analyzer", "publish", "--run", prepared["run"], "--ledger", draft)
            reservation = cli("complexity-classifier", "init-references", "--config", config, "--local-time", when)
            run_dir = Path(reservation["run_directory"])
            refs = json.loads(Path(reservation["reference_manifest"]).read_bytes())["references"]
            markdown = "# Synthetic Learn page\r\n\r\nNon-ASCII: \u00e9. " + "x" * 2100
            first = refs[0]["id"]
            save = ("complexity-classifier", "save-reference", "--run", run_dir, "--id")
            for invalid in (b" \r\n", b"\xff", b'{"isError":true,"content":[{"type":"text","text":"Not found"}]}'):
                self.assertIn(first, cli(*save, first, "--stdin", stdin=invalid, expected=2)["error"])
                self.assertEqual([], list((run_dir / "references").iterdir()))
            receipt = cli(*save, first, "--stdin", stdin=markdown.encode())
            self.assertEqual({"status": "saved", "id": first, "bytes": len(markdown.encode()),
                              "sha256": hashlib.sha256(markdown.encode()).hexdigest()}, receipt)
            self.assertEqual("saved", cli(*save, first, "--stdin", stdin=markdown.encode())["status"])
            self.assertIn("refusing to overwrite", cli(*save, first, "--stdin", stdin=b"# Other", expected=2)["error"])
            self.assertEqual(markdown.encode(), (run_dir / "references" / (first + ".md")).read_bytes())
            exported = root / "synthetic-export.md"
            exported.write_bytes(markdown.encode())
            for ref in refs[1:]:
                cli(*save, ref["id"], "--source-file", exported)
            ingested = cli("complexity-classifier", "ingest-references", "--run", run_dir)
            self.assertEqual(len(refs), ingested["retrieved"])
            classified = cli("complexity-classifier", "prepare", "--config", config, "--run", run_dir)
            self.assertEqual(run_dir, Path(classified["run"]).parent)
            active = json.loads(Path(classified["references"]).read_bytes())
            self.assertNotIn("foundry-agent-service", {r["id"] for r in active})
            self.assertTrue(all(r["excerpt"] == markdown[:2000] for r in active))
            model = json.loads(Path(classified["model_draft"]).read_bytes())
            unavailable = {row["server"] for row in model["research_register"]["mcp_usage"]
                           if row["status"] == "unavailable"}
            self.assertEqual({"azure-mcp", "ms-icm-mcp", "ms-eng-hub-mcp"}, unavailable)
            # Supply synthetic model-authored content, not live connector evidence.
            fixture = UPSTREAM_SKILLS / "complexity-classifier" / "tests" / "test_complexity_classifier.py"
            completed = runpy.run_path(str(fixture))["ComplexityClassifierTests"].model(model["run_id"])
            published_ledger = json.loads(next((project / "output" / "analysis").glob(
                "requirement-analysis_*.md")).with_suffix(".json").read_bytes())
            ids = {f["statement"]: f["finding_id"] for f in published_ledger["findings"]}
            completed = json.loads(json.dumps(completed)
                                   .replace("REQ-AAAA000001", ids["Users interact with the assistant through conversation."])
                                   .replace("REQ-BBBB000002", ids[scheduled["statement"]])
                                   .replace("GAP-CCCC000003", ids["No permitted agent-development platform is evidenced."]))
            register = completed["research_register"]
            register["mcp_usage"] = model["research_register"]["mcp_usage"]
            register["sources"] = [s for s in register["sources"] if s["source_type"] == "ms-learn-mcp"]
            completed["research_plan"] = [
                topic | {"status": "resolved", "source_ids": ["RS-001"],
                         "resolution": "Synthetic Learn evidence covers the documented capability for this fixture."}
                for topic in model["research_plan"]
            ]
            model_path = Path(classified["model_draft"]).with_name("completed-model.json")
            model_path.write_text(json.dumps(completed), encoding="utf-8")
            result = cli("complexity-classifier", "publish", "--run", classified["run"], "--model", model_path)
            output = project.resolve() / "output" / "classification"
            self.assertEqual(output, Path(result["markdown"]).parent)
            self.assertTrue(Path(result["markdown"]).is_file())
            self.assertEqual(output, Path(result["json"]).parent)
            final = json.loads(Path(result["json"]).read_bytes())
            for ref in final["reference_sources"]:
                self.assertEqual(("connector-retrieved", "ms-learn-mcp", hashlib.sha256(markdown.encode()).hexdigest()),
                                 (ref["status"], ref["source"], ref["content_sha256"]))
                self.assertNotIn("etag", ref)
                self.assertNotIn("last_modified", ref)
            self.assertEqual(unavailable, {r["server"] for r in final["research_register"]["mcp_usage"]
                                           if r["status"] == "unavailable"})
            self.assertEqual("validated", json.loads((output / "classification-manifest.json").read_bytes())["status"])
            self.check_designer_handoff(skills, config, Path(result["json"]))

    def check_designer_handoff(self, skills, config, classification):
        runner = skills / "lisa-solution-designer/scripts/solution_designer.py"
        # Node launches the router as a child: use a clean interpreter for both processes.
        builder = venv.EnvBuilder(with_pip=False)
        env_dir = config.parent.parent / "stdlib-only"
        builder.create(env_dir)
        python = builder.ensure_directories(env_dir).env_exec_cmd
        script = """
import runpy, sys
from pathlib import Path
def deny(event, args):
    if event in {'urllib.Request', 'socket.connect', 'socket.getaddrinfo'}:
        raise AssertionError('Designer attempted network access: ' + event)
sys.addaudithook(deny)
sys.argv = sys.argv[1:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        def design(expected=0):
            proc = subprocess.run([python, "-B", "-c", script, str(runner), "--config", str(config)],
                                  cwd=config.parent, env={**os.environ, "PYTHONPATH": "", "PYTHONNOUSERSITE": "1"},
                                  capture_output=True, timeout=300)
            self.assertEqual(proc.returncode, expected, proc.stderr or proc.stdout)
            return json.loads(proc.stderr if expected else proc.stdout)
        result = design()
        self.assertEqual("B", result["profile"])
        self.assertNotIn("artwork", result)
        self.assertFalse((config.parent / "output" / "design" / "icon-cache").exists())
        self.assertEqual("not run", result["evidence"]["browserInspection"])
        self.assertTrue(Path(result["review"]).is_file())
        folder = Path(result["review"]).parent
        self.assertFalse((folder / "icon-report.json").exists())
        self.assertTrue(all("iconKey" not in c for c in json.loads(
            (folder / "design-model.json").read_bytes())["components"]))
        diagram = json.loads((folder / "diagram-manifest.json").read_bytes())
        for name in (diagram["businessArchitecture"], diagram["solutionArchitecture"],
                     diagram["sequenceDiagram"], diagram["layoutQuality"]["candidateReport"]):
            self.assertEqual(Path(name).name, name)
            self.assertTrue((folder / name).is_file())
        self.assertTrue(design()["reused"])
        classification.write_bytes(classification.read_bytes() + b"\n")
        self.assertIn("does not match manifest", design(2)["error"])


if __name__ == "__main__":
    unittest.main()
