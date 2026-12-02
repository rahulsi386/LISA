"""Refresh generated Designer companions after deliberately porting upstream changes."""

import ast
import json
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
UPSTREAM_SKILLS = TOOLS.parent.parent / "github-copilot" / "skills"
SOURCE = UPSTREAM_SKILLS / "solution-designer"
CLASSIFIER = TOOLS.parent / "lisa/skills/lisa-complexity-classifier"
DESIGNER = CLASSIFIER.with_name("lisa-solution-designer")


def portable_model():
    """Keep the upstream model semantics and exclude its workstation orchestration."""
    source = (SOURCE / "scripts/solution_designer.py").read_text(encoding="utf-8")
    nodes = ast.parse(source).body
    names = {node.name: i for i, node in enumerate(nodes) if isinstance(node, ast.FunctionDef)}
    pure_model = nodes[names["_validate_model_semantics"]:names["_validate_license_provenance"]]
    helpers = {"MODE_BY_TREATMENT", "MODE_PRIORITY", "DesignerError", "_conservative_mode",
               "_preserve_fields", "_json_load", "_sha256_file"}
    chosen = [node for node in nodes if getattr(node, "name", None) in helpers or (
        isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in helpers)]
    header = """from __future__ import annotations
import copy, hashlib, json, re
from pathlib import Path
from typing import Any
from design_validation import validate_schema
RESOURCES = Path(__file__).resolve().parents[1] / 'resources'
MODEL_SCHEMA = 'design-model'
REFERENCE_MANIFEST = RESOURCES / 'reference-manifest.json'
def _schema_validate(value, schema, label):
    validate_schema(_json_load(RESOURCES / 'schemas.json')[schema], value, label, DesignerError)
"""
    lines = source.splitlines()
    # Omit the CLI-only artwork field at construction, before validating or writing the model.
    skip = {i for n in pure_model for d in ast.walk(n) if isinstance(d, ast.Dict)
            for k, v in zip(d.keys, d.values) if isinstance(k, ast.Constant) and k.value == "iconKey"
            for i in range(k.lineno, v.end_lineno + 1)}
    return (header + "\n\n" + "\n\n".join("\n".join(lines[i-1] for i in range(n.lineno, n.end_lineno + 1)
                                                    if i not in skip) for n in [*chosen, *pure_model]
                                          if getattr(n, "name", "") not in {"_product_identity", "_icon_for"})
            + "\n").encode()


def generated_files():
    from dev.designer_renderer.bundle import build_renderer

    schemas = {
        "design-model": SOURCE / "resources/design-model.schema.json",
        **{k: CLASSIFIER / f"resources/{k}.schema.json" for k in ("classification-manifest", "classification-output")},
    }
    files = {
        **{f"scripts/{f}": CLASSIFIER / "scripts" / f for f in
           ("design_validation.py", "design-validator.cjs", "lisa_path_resolver.py")},
        "scripts/source_artifacts.py": SOURCE / "scripts/source_artifacts.py",
        "resources/reference-manifest.json": SOURCE / "resources/reference-manifest.json",
        "notices/Inter-LICENSE.txt": SOURCE / "renderer/fonts/LICENSE.txt",
    }
    def content(path):
        return path.read_text(encoding="utf-8").encode()

    schemas = {k: json.loads(p.read_bytes()) for k, p in schemas.items()}
    component = schemas["design-model"]["properties"]["components"]["items"]
    component["required"].remove("iconKey")
    del component["properties"]["iconKey"]
    return {**{name: content(path) for name, path in files.items()},
            "scripts/designer_model.py": portable_model(),
            "scripts/design-renderer.cjs": build_renderer(SOURCE),
            "resources/schemas.json": json.dumps(schemas, separators=(",", ":"), sort_keys=True).encode()}


if __name__ == "__main__":
    for name, data in generated_files().items():
        target = DESIGNER / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
