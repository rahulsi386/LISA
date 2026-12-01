"""Generate the Cowork architecture review from a validated classification."""

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import source_artifacts
from designer_checks import check_candidate
from designer_icons import resolve_icons
from designer_model import DesignerError, ICON_MANIFEST, RESOURCES, _build_design_model, _schema_validate
from lisa_path_resolver import LisaConfigError, resolve_lisa_config


SCRIPTS = Path(__file__).resolve().parent
STATUS = "awaiting visual review"
EVIDENCE = {"editableSources": "passed", "staticReview": "passed", "visualInspection": "not run",
            "browserInspection": "not run", "png": "not run"}


def dump(value):
    return (json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unlinked(path):
    if path != path.resolve() or path.is_symlink():
        raise DesignerError(f"Linked or non-canonical project path: {path}")
    return path


def classification(paths):
    root = unlinked(paths.classification)
    manifest_path = unlinked(root / "classification-manifest.json")
    manifest = json.loads(manifest_path.read_bytes())
    _schema_validate(manifest, "classification-manifest", "Classification manifest")
    if not re.fullmatch(r"output/analysis/requirement-analysis_\d{8}_\d{6}(?:_\d{3})?\.json",
                        manifest["input"]["relativePath"]):
        raise DesignerError("Classification manifest must reference a project analysis ledger")
    run = re.fullmatch(r"CC-(\d{8}_\d{6}(?:_\d{3})?)-([A-F0-9]{8})", manifest["runId"])
    if not run or run[2] != manifest["input"]["sha256"][:8].upper():
        raise DesignerError("Classification manifest run ID does not match its analysis identity")
    stem = f"complexity-classification_{run[1]}"
    expected = {f"output/classification/{stem}.{ext}" for ext in ("json", "md")}
    if {r["relativePath"] for r in manifest["artifacts"]} != expected:
        raise DesignerError("Classification artifact paths must match the validated run")
    for record in manifest["artifacts"]:
        data = unlinked(paths.base / record["relativePath"]).read_bytes()
        if len(data) != record["bytes"] or sha(data) != record["sha256"]:
            raise DesignerError(f"Classification artifact does not match manifest: {record['relativePath']}")
        if record["relativePath"].endswith(".json"):
            result = json.loads(data)
            identity = sha(data)
    _schema_validate(result, "classification-output", "Classification output")
    return root / (stem + ".json"), result, identity, manifest


def _validate_reuse(folder, cache_key, model, base_names):
    report = json.loads(unlinked(folder / "designer-result.json").read_bytes())
    if (report["cacheKey"] != cache_key or set(report["artifacts"]) != base_names
            or report["status"] != STATUS or report["profile"] != "B" or report["evidence"] != EVIDENCE):
        raise DesignerError("Existing design candidate does not match this run")
    for name, digest in report["artifacts"].items():
        if sha(unlinked(folder / name).read_bytes()) != digest:
            raise DesignerError(f"Existing design artifact changed: {name}")
    if json.loads((folder / "design-model.json").read_bytes()) != model:
        raise DesignerError("Existing design no longer matches the classification")
    source_artifacts.validate(folder / "design-model.json", folder)
    check_candidate(folder, model)
    return report


def generate(config):
    paths = resolve_lisa_config(config)
    if not paths.base.is_relative_to(config.resolve().parent):
        raise DesignerError("Cowork basePath must be inside the attached config folder")
    path, result, input_hash, manifest = classification(paths)
    model = _build_design_model(path, result)
    if model["sourceClassificationSha256"] != input_hash:
        raise DesignerError("Classification changed during model preparation")
    # OneDrive mount points can change across tasks; never bind a portable model to a mount path.
    model["sourceClassification"] = path.relative_to(paths.base).as_posix()
    slug = model["scenarioSlug"]
    roots = unlinked(paths.design)
    roots.mkdir(parents=True, exist_ok=True)
    cache = unlinked(roots / "icon-cache")
    resolved = resolve_icons((c["iconKey"] for c in model["components"]),
                             json.loads(ICON_MANIFEST.read_bytes()), cache)
    used = {c["iconKey"] for c in model["components"]}
    artwork = [{k: v for k, v in i.items() if k != "file"} for i in resolved["icons"] if i["key"] in used]
    runtime = {p.name: sha(p.read_bytes()) for directory in (SCRIPTS, RESOURCES)
               for p in directory.iterdir() if p.is_file()}
    runtime["networkx"] = importlib.metadata.version("networkx")
    runtime["node"] = subprocess.check_output(["node", "--version"], text=True).strip()
    key = sha(dump([manifest, model, artwork, runtime, "B"]))
    names = {f"{p}_{slug}.{ext}" for p in ("BA", "SA", "SD") for ext in ("svg", "mmd")}
    names.update({f"Design_{slug}.drawio", "design-model.json", "source-report.json", "preview.html",
                  "diagram-manifest.json", "validation-report.json", "candidate-report.json", "icon-report.json"})
    parent = unlinked(roots / "candidates")
    parent.mkdir(exist_ok=True)
    target = unlinked(parent / key)

    def receipt(report, reused):
        return {"profile": "B", "status": report["status"], "reused": reused, "artwork": artwork,
                "evidence": report["evidence"], "report": str(target / "designer-result.json"),
                "review": str(target / "preview.html"), "artifacts": [str(target / n) for n in sorted(names)]}

    if target.exists():
        return receipt(_validate_reuse(target, key, model, names), True)
    with tempfile.TemporaryDirectory(dir=parent, prefix="staging-") as work:
        staging = Path(work)
        input_manifest = cache / f"resolved-{uuid.uuid4().hex}.json"
        with input_manifest.open("xb") as handle:
            handle.write(dump(resolved))
        try:
            models = staging / "sources"
            models.mkdir()
            (models / "design-model.json").write_bytes(dump(model))
            source_artifacts.generate(models / "design-model.json", models)
            profiles = ["Balanced", "Spacious", "Wide"]
            if len(model["components"]) > 18:
                profiles[:2] = ["Spacious", "Balanced"]
            attempts = []
            passing = []
            for profile in profiles:
                folder = staging / profile
                shutil.copytree(models, folder)
                proc = subprocess.run(["node", str(SCRIPTS / "design-renderer.cjs"),
                                       str(folder / "design-model.json"), str(folder), str(input_manifest), profile],
                                      env={**os.environ, "LISA_PYTHON": sys.executable},
                                      capture_output=True, encoding="utf-8", errors="replace")
                if proc.returncode:
                    attempts.append({"profile": profile, "error": (proc.stderr or proc.stdout).strip()})
                    continue
                try:
                    checks = check_candidate(folder, model)
                    quality = json.loads((folder / "diagram-manifest.json").read_bytes())["layoutQuality"]
                    score = quality["score"]
                    if (quality["validation"] != "passed" or type(score) not in (int, float)
                            or not math.isfinite(score)):
                        raise ValueError("Invalid presentation quality or candidate score")
                except ValueError as exc:
                    attempts.append({"profile": profile, "error": str(exc)})
                    continue
                attempts.append({"profile": profile, "score": score})
                passing.append((score, folder, checks))
            if not passing:
                raise DesignerError(f"No layout passed the Level B machine checks: {attempts}")
            _, winner, checks = max(passing, key=lambda a: a[0])
            (winner / "validation-report.json").write_bytes(dump(checks))
            diagram_manifest = json.loads((winner / "diagram-manifest.json").read_bytes())
            for field, prefix in (("businessArchitecture", "BA"), ("solutionArchitecture", "SA"),
                                  ("sequenceDiagram", "SD")):
                diagram_manifest[field] = f"{prefix}_{slug}.svg"
            composition = json.loads((winner / f"composition-candidates-{winner.name}.json").read_bytes())
            diagram_manifest["layoutQuality"]["candidateReport"] = "candidate-report.json"
            (winner / "diagram-manifest.json").write_bytes(dump(diagram_manifest))
            (winner / "candidate-report.json").write_bytes(dump({"selected": winner.name, "attempts": attempts,
                                                                 "composition": composition}))
            (winner / "icon-report.json").write_bytes(dump(artwork))
            clean = staging / "result"
            clean.mkdir()
            for name in names:
                shutil.copyfile(winner / name, clean / name)
            check_candidate(clean, model)
            source_artifacts.validate(clean / "design-model.json", clean)
            report = {"cacheKey": key, "status": STATUS, "profile": "B",
                      "classificationRun": manifest["runId"], "classificationSha256": input_hash,
                      "artifacts": {n: sha((clean / n).read_bytes()) for n in sorted(names)},
                      "evidence": EVIDENCE}
            (clean / "designer-result.json").write_bytes(dump(report))
            if json.loads((paths.classification / "classification-manifest.json").read_bytes()) != manifest:
                raise DesignerError("The classifier manifest changed before design output was saved")
            clean.rename(target)
        finally:
            input_manifest.unlink(missing_ok=True)
    return receipt(report, False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    try:
        print(json.dumps(generate(parser.parse_args().config), indent=2))
    except (DesignerError, LisaConfigError, OSError, ValueError, KeyError, TypeError,
            importlib.metadata.PackageNotFoundError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}), file=sys.stderr)
        sys.exit(2)
