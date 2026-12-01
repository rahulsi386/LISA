from __future__ import annotations
import copy, hashlib, json, re
from pathlib import Path
from typing import Any
from design_validation import validate_schema
RESOURCES = Path(__file__).resolve().parents[1] / 'resources'
MODEL_SCHEMA = 'design-model'
REFERENCE_MANIFEST = RESOURCES / 'reference-manifest.json'
ICON_MANIFEST = RESOURCES / 'icon-lock.json'
def _schema_validate(value, schema, label):
    validate_schema(_json_load(RESOURCES / 'schemas.json')[schema], value, label, DesignerError)


MODE_BY_TREATMENT = {
    "block": "blocked", "defer": "deferred", "manual-handoff": "manual",
    "simulate": "simulated", "static-sample-data": "simulated",
    "build": "real", "configure": "real", "existing": "real",
}

MODE_PRIORITY = ("blocked", "deferred", "manual", "simulated", "real")

def _conservative_mode(modes: list[str]) -> str:
    if any(mode not in MODE_PRIORITY for mode in modes):
        raise DesignerError("Unknown classified implementation mode")
    return next((mode for mode in MODE_PRIORITY if mode in modes), "real")

def _preserve_fields(source: dict, target: dict, fields: dict[str, str]) -> None:
    for original, normalized in fields.items():
        if original in source:
            target[normalized] = copy.deepcopy(source[original])

class DesignerError(RuntimeError):
    """A user-actionable designer failure."""

def _json_load(path: Path) -> dict[str, Any]:
    def reject_constant(value: str) -> None:
        raise ValueError(f"Non-finite JSON constant: {value}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"), parse_constant=reject_constant)
    except (OSError, ValueError) as exc:
        raise DesignerError(f"Cannot read JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise DesignerError(f"Expected a JSON object in {path}")
    return value

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def _validate_model_semantics(model: dict[str, Any]) -> None:
    _schema_validate(model, MODEL_SCHEMA, "Design model")
    component_ids = [item["id"] for item in model["components"]]
    if len(component_ids) != len(set(component_ids)):
        raise DesignerError("Design model component IDs must be unique")
    known_ids = set(component_ids)
    component_by_id = {item["id"]: item for item in model["components"]}
    for collection in ("relationships", "sequence"):
        identifiers = [item["id"] for item in model[collection] if "id" in item]
        if len(identifiers) != len(set(identifiers)):
            raise DesignerError(f"Design model {collection} IDs must be unique")
    orders = [item["order"] for item in model["sequence"] if "order" in item]
    if orders and (len(orders) != len(model["sequence"]) or orders != sorted(set(orders))):
        raise DesignerError("Sequence order must be explicit, unique and increasing")
    real_statuses = {"build", "configure", "existing"}
    for component in model["components"]:
        if component["implementationStatus"] in {"build", "configure"} and component["buildOwner"] == "unassigned":
            raise DesignerError(f"Buildable component lacks an assigned builder path: {component['id']}")
    for relationship in model["relationships"]:
        if relationship["from"] not in known_ids or relationship["to"] not in known_ids:
            raise DesignerError(
                "Architecture relationship references an unknown component: "
                f"{relationship['from']} -> {relationship['to']}"
            )
        if relationship["from"] == relationship["to"]:
            raise DesignerError("Architecture relationships cannot be self-referential")
        endpoint_statuses = {
            component_by_id[relationship["from"]]["implementationStatus"],
            component_by_id[relationship["to"]]["implementationStatus"],
        }
        if relationship["implementationMode"] == "real" and not endpoint_statuses.issubset(real_statuses):
            raise DesignerError(
                "A real architecture relationship cannot connect simulated, manual, deferred, or blocked components"
            )
    participants: set[str] = set()
    relationships_by_id = {item["id"]: item for item in model["relationships"] if "id" in item}
    for message in model["sequence"]:
        if message["from"] not in known_ids or message["to"] not in known_ids:
            raise DesignerError(
                "Sequence message references an unknown component: "
                f"{message['from']} -> {message['to']}"
            )
        participants.update((message["from"], message["to"]))
        same_endpoint = message["from"] == message["to"]
        if same_endpoint != (message["type"] == "self"):
            raise DesignerError("Self-call semantics require type self and identical endpoints")
        if same_endpoint and component_by_id[message["from"]]["kind"] in {"actor", "channel", "human"}:
            raise DesignerError("Self-call semantics require an executable component")
        matches = [
            item for item in model["relationships"]
            if (item["from"], item["to"]) == (message["from"], message["to"])
            or message["type"] == "response"
            and (item["to"], item["from"]) == (message["from"], message["to"])
        ]
        relationship_id = message.get("relationshipId")
        if relationship_id:
            reference = relationships_by_id.get(relationship_id)
            if reference not in matches:
                raise DesignerError(f"Sequence relationshipId {relationship_id} disagrees with its directed endpoints")
            matches = [reference]
        if not same_endpoint and not matches:
            raise DesignerError(
                "Every sequence message must map to a directed architecture relationship (reverse only for response): "
                f"{message['from']} -> {message['to']}"
            )
        if matches and any(item["implementationMode"] != message["implementationMode"] for item in matches):
            raise DesignerError("Architecture/sequence implementation modes disagree; specify an unambiguous relationshipId")
        if message["type"] not in {"response", "self"} and any(item["style"] == "response" for item in matches):
            raise DesignerError("A call or approval cannot use a response-only architecture relationship")
        if message["implementationMode"] == "real" and any(
            component_by_id[identifier]["implementationStatus"] not in real_statuses
            for identifier in (message["from"], message["to"])
        ):
            raise DesignerError("Real sequence interaction conflicts with component implementation status")
        if message["type"] == "approval" and component_by_id[message["to"]]["kind"] != "human":
            raise DesignerError("Approval action must target a classified human approval component")
        if message["implementationMode"] == "simulated" and not message["label"].lstrip().casefold().startswith("simulated:"):
            raise DesignerError(
                "Simulated sequence messages must be visibly labelled as simulated"
            )
    if len(participants) > 8:
        raise DesignerError("Sequence diagrams support at most eight participants")
    if len(participants) < 2:
        raise DesignerError("Sequence diagrams require at least two participants")
    for boundary in model.get("trustBoundaries", []):
        if not set(boundary.get("component_ids", boundary.get("componentIds", []))).issubset(known_ids):
            raise DesignerError("Trust boundary references an unknown component")
    presentation = model.get("presentation", {})
    if not set(presentation.get("primary_path", presentation.get("primaryPath", []))).issubset(known_ids):
        raise DesignerError("Presentation primary path references an unknown component")
    primary_agent = presentation.get("primary_agent_id", presentation.get("primaryAgentId"))
    if primary_agent and (primary_agent not in known_ids or component_by_id[primary_agent]["kind"] != "agent"):
        raise DesignerError("Presentation primary agent must reference an agent")
    _validate_action_controls(model)
    reference_keys = {
        item["key"] for item in _json_load(REFERENCE_MANIFEST)["sources"]
    }
    unknown_references = set(model["referenceKeys"]) - reference_keys
    if unknown_references:
        raise DesignerError(
            f"Design model references unknown guidance keys: {sorted(unknown_references)}"
        )
    if "architecture-diagrams" not in model["referenceKeys"]:
        raise DesignerError("Design model must include architecture-diagrams guidance")
    _validate_business_architecture(model)

def _validate_action_controls(model: dict[str, Any]) -> None:
    component_by_id = {item["id"]: item for item in model["components"]}
    relationships = {item["id"]: item for item in model["relationships"] if "id" in item}
    known_capabilities = {item["id"] for item in model.get("capabilityAssessments", [])}
    expected_controls = {
        item["id"]: {"capabilityId": item["id"], "actionImpact": item.get("action_impact"),
                     "pocTreatment": item["poc_treatment"], "buildContract": item["build_contract"]}
        for item in model.get("capabilityAssessments", []) if item.get("build_contract")
    }
    supplied_controls = {item["capabilityId"]: item for item in model.get("actionControls", [])}
    if expected_controls and supplied_controls != expected_controls:
        raise DesignerError("Normalized actionControls disagree with source capability contracts")
    if known_capabilities:
        for message in model["sequence"]:
            if message.get("capabilityId") and message["capabilityId"] not in known_capabilities:
                raise DesignerError("Sequence references an unknown capabilityId")
    for control in model.get("actionControls", []):
        capability_id = control["capabilityId"]
        contract = control.get("buildContract", {})
        high_impact = control.get("actionImpact") in {"high-impact-write", "irreversible-or-safety-critical"}
        messages = [item for item in model["sequence"] if item.get("capabilityId") == capability_id]
        if any(item.get("actionControl", contract) != contract for item in messages):
            raise DesignerError(f"Sequence actionControl disagrees with classified capability {capability_id}")
        if not high_impact and not contract.get("approval_required"):
            continue
        errors = []
        if not messages:
            errors.append("explicit capability-linked sequence")
        if not contract.get("approval_required"):
            errors.append("classified approval_required control")
        approvals = [item for item in messages if item["type"] == "approval"]
        actions = [
            item for item in messages if item["type"] == "call"
            and component_by_id[item["from"]]["kind"] not in {"actor", "channel", "human"}
            and (
                component_by_id[item["to"]]["kind"] in {"tool", "data", "integration", "external", "flow"}
                or relationships.get(item.get("relationshipId"), {}).get("access") in {"write", "read-write", "execute"}
            )
        ]
        if not approvals:
            errors.append("approval request")
        else:
            first_action = min((model["sequence"].index(item) for item in actions), default=len(model["sequence"]))
            confirmed = any(
                model["sequence"].index(approval) < model["sequence"].index(result) < first_action
                and result["type"] == "response"
                and (result["from"], result["to"]) == (approval["to"], approval["from"])
                and result.get("branchKind") == "success"
                for approval in approvals for result in messages
            )
            if not confirmed:
                errors.append("successful approval result before action")
        branches = {item.get("branchKind") for item in messages}
        required = {"rejection"} if high_impact and contract.get("approval_required") else set()
        for field, branch in (("error_result", "failure"), ("timeout_behavior", "timeout")):
            if high_impact and contract.get(field) and str(contract[field]).casefold() not in {"none", "n/a", "not applicable"}:
                required.add(branch)
        simulated = control.get("pocTreatment") in {"simulate", "static-sample-data"}
        if high_impact and (simulated or contract.get("simulation_disclosure")):
            required.add("simulation")
        errors.extend(f"{branch} branch" for branch in sorted(required - branches))
        if high_impact and simulated and not any(
            item.get("branchKind") == "simulation" and item.get("simulationDisclosure")
            for item in messages
        ):
            errors.append("explicit simulation disclosure")
        if errors:
            raise DesignerError(
                f"Classifier repair required for {capability_id}: missing " + ", ".join(errors)
                + ". No approval, branch, or external success is inferred from prose."
            )

def _slug(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return normalized[:70] or "Agentic_Solution"

BUSINESS_GROUPS = (
    ("knowledge-retrieval", "FIND-EXPLAIN", "Find and explain", "violet"),
    ("adaptive-reasoning", "REASON-RECOMMEND", "Reason and recommend", "blue"),
    ("custom-agent-software", "ORCHESTRATE", "Orchestrate specialist work", "blue"),
    ("delegated-personal-work", "ON-BEHALF", "Work on the user's behalf", "teal"),
    ("deterministic-execution", "EXECUTE", "Execute governed steps", "teal"),
    ("conventional-software", "PROCESS", "Run business processes", "slate"),
)

TREATMENT_TAGS = {
    "block": "BLOCKED", "defer": "DEFERRED", "manual-handoff": "MANUAL",
    "simulate": "SIMULATED", "static-sample-data": "SAMPLE DATA",
    "build": "BUILD", "configure": "CONFIGURE", "existing": "EXISTING",
}

TREATMENT_ORDER = ("block", "defer", "manual-handoff", "simulate", "static-sample-data", "build", "configure", "existing")

BUSINESS_ZONE_ID = "BIZ-CAPABILITIES"

def _names(model: dict[str, Any], kinds: set[str]) -> tuple[list[str], list[str]]:
    selected = [item for item in model["components"] if item["kind"] in kinds]
    return [item["name"] for item in selected], [item["id"] for item in selected]

def _decision_context(classification: dict[str, Any]) -> dict[str, Any]:
    assessment = classification.get("platform_assessment") or {}
    justification = str(classification.get("justification") or "").strip()
    summary = str(assessment.get("decision_summary") or justification.split("\n\n")[0]).strip()
    context: dict[str, Any] = {
        "agenticPlatform": classification["agentic_platform"],
        "harness": classification.get("harness"),
        "codeTier": classification["code_tier"],
        "summary": summary or f"{classification['agentic_platform']} is the selected platform.",
    }
    suitability = classification.get("agentic_suitability")
    if isinstance(suitability, dict) and suitability.get("recommendation"):
        context["suitability"] = {
            "recommendation": suitability["recommendation"],
            "summary": str(suitability.get("summary", "")),
            "deterministicAlternative": str(suitability.get("deterministic_alternative", "")),
        }
    comparison = classification.get("platform_comparison")
    if isinstance(comparison, list) and comparison:
        context["comparison"] = [
            {
                "platform": item["platform"], "fit": item["fit"], "selected": bool(item["selected"]),
                "pros": list(item.get("pros", [])), "cons": list(item.get("cons", [])),
                "rationale": str(item.get("decision_rationale", "")),
            }
            for item in comparison
        ]
    return context

def _business_architecture(model: dict[str, Any]) -> dict[str, Any]:
    """Derive the leadership view deterministically from classified capabilities and components."""
    cards: list[dict[str, Any]] = []
    capabilities = model.get("capabilityAssessments") or []
    actors, actor_ids = _names(model, {"actor"})
    channels, channel_ids = _names(model, {"channel"})
    triggers, trigger_ids = _names(model, {"flow"})
    entry_lines = actors + channels or triggers or ["Scheduled or event trigger"]
    cards.append({
        "id": "BIZ-ENTRY", "role": "entry", "code": "PEOPLE & CHANNELS" if actors + channels else "TRIGGERS",
        "title": "Who starts the work", "tone": "slate", "lines": entry_lines,
        "componentIds": actor_ids + channel_ids if actors + channels else trigger_ids, "capabilityIds": [],
    })
    by_type: dict[str, list[dict[str, Any]]] = {}
    for capability in capabilities:
        by_type.setdefault(capability.get("work_type", "conventional-software"), []).append(capability)
    def capability_name(item: dict[str, Any]) -> str:
        return str(item.get("name") or item["id"])

    for work_type, suffix, title, tone in BUSINESS_GROUPS:
        members = by_type.get(work_type, [])
        if not members:
            continue
        treatments = {item["poc_treatment"] for item in members}
        worst = next(value for value in TREATMENT_ORDER if value in treatments)
        tag = TREATMENT_TAGS[worst] + (" +" if len(treatments) > 1 else "")
        component_ids = list(dict.fromkeys(
            identifier for item in members for identifier in item.get("component_ids", [])
            if any(component["id"] == identifier for component in model["components"])
        ))
        cards.append({
            "id": f"BIZ-{suffix}", "role": "capability", "code": " / ".join(item["id"] for item in members),
            "title": title, "tag": tag, "tone": "red" if worst == "block" else tone,
            "lines": [capability_name(item) for item in members],
            "componentIds": component_ids, "capabilityIds": [item["id"] for item in members],
        })
    if not capabilities:
        names, identifiers = _names(model, {"agent", "tool", "flow"})
        cards.append({
            "id": "BIZ-WORK", "role": "capability", "code": "SOLUTION CAPABILITIES",
            "title": "What the solution does", "tone": "blue", "lines": names or [model["title"]],
            "componentIds": identifiers, "capabilityIds": [],
        })
    approvals = [item for item in capabilities if (item.get("build_contract") or {}).get("approval_required")]
    humans, human_ids = _names(model, {"human"})
    if approvals or humans:
        cards.append({
            "id": "BIZ-DECISION", "role": "decision", "code": "HUMAN DECISION",
            "title": "Approve before acting", "tone": "amber",
            "lines": humans + [f"Approval before: {capability_name(item)}" for item in approvals],
            "componentIds": human_ids, "capabilityIds": [item["id"] for item in approvals],
        })
    priorities = {key: sum(item.get("business_priority") == key for item in capabilities) for key in ("must", "should", "could")}
    objective = str((model.get("pocScope") or {}).get("objective") or model["summary"]).strip()
    coverage = model["coverage"]
    outcome_lines = [objective]
    if capabilities:
        outcome_lines.append(
            f"{priorities['must']} must, {priorities['should']} should, {priorities['could']} could capabilities"
        )
    outcome_lines.append(
        f"Native build {coverage['nativeBuildPercent']}% / PoC demonstration {coverage['pocDemonstrationPercent']}%"
    )
    cards.append({
        "id": "BIZ-OUTCOME", "role": "outcome", "code": "BUSINESS OUTCOME", "title": "What the business gets",
        "tone": "green", "lines": outcome_lines, "componentIds": [],
        "capabilityIds": [item["id"] for item in capabilities if item.get("business_priority") == "must"],
    })
    knowledge, knowledge_ids = _names(model, {"knowledge", "data", "tool", "integration", "external"})
    if knowledge:
        cards.append({
            "id": "BIZ-KNOWLEDGE", "role": "foundation", "code": "KNOWLEDGE & SYSTEMS",
            "title": "Information and systems it uses", "tone": "violet", "lines": knowledge,
            "componentIds": knowledge_ids, "capabilityIds": [],
        })
    decision = model.get("decision") or {}
    platform_names, platform_ids = _names(model, {"agent"})
    platform = decision.get("agenticPlatform")
    platform_lines = ([platform] if platform else []) + [name for name in platform_names if name != platform]
    if platform_lines:
        cards.append({
            "id": "BIZ-PLATFORM", "role": "foundation", "code": "PLATFORM",
            "title": "Where it runs", "tone": "blue", "lines": platform_lines,
            "componentIds": platform_ids, "capabilityIds": [],
        })
    controls, control_ids = _names(model, {"security", "monitoring", "alm"})
    if controls:
        cards.append({
            "id": "BIZ-CONTROLS", "role": "control", "code": "EVERY STAGE",
            "title": "Identity, protection, governance and operations", "tone": "slate", "lines": controls,
            "componentIds": control_ids, "capabilityIds": [],
        })
    has_decision = any(card["role"] == "decision" for card in cards)
    flows = [{"from": "BIZ-ENTRY", "to": BUSINESS_ZONE_ID, "label": "Request or trigger", "tone": "blue"}]
    if has_decision:
        flows += [
            {"from": BUSINESS_ZONE_ID, "to": "BIZ-DECISION", "label": "Proposed action", "tone": "amber", "dashed": True},
            {"from": "BIZ-DECISION", "to": "BIZ-OUTCOME", "label": "Approved outcome", "tone": "green"},
        ]
    else:
        flows.append({"from": BUSINESS_ZONE_ID, "to": "BIZ-OUTCOME", "label": "Delivered outcome", "tone": "green"})
    if knowledge:
        flows.append({"from": "BIZ-KNOWLEDGE", "to": BUSINESS_ZONE_ID, "label": "Information and actions", "tone": "teal"})
    if platform_lines:
        flows.append({"from": "BIZ-PLATFORM", "to": BUSINESS_ZONE_ID, "label": "Runs the work", "tone": "blue"})
    suitability = decision.get("suitability") or {}
    statement = {
        "agentic": "An agent handles the ambiguous work; controls and approvals keep it accountable.",
        "hybrid": "An agent handles judgment; deterministic automation handles fixed rules.",
        "deterministic": "Fixed rules solve this need without an agent.",
    }.get(suitability.get("recommendation"), "Grounded answers first. Governed actions only with accountable approval.")
    return {
        "headline": f"{model['title']} / business operating model",
        "statement": statement,
        "cards": cards,
        "flows": flows,
    }

def _validate_business_architecture(model: dict[str, Any]) -> None:
    business = model["businessArchitecture"]
    card_ids = [card["id"] for card in business["cards"]]
    if len(card_ids) != len(set(card_ids)):
        raise DesignerError("Business architecture card IDs must be unique")
    roles = [card["role"] for card in business["cards"]]
    if roles.count("entry") != 1 or roles.count("outcome") != 1 or not roles.count("capability"):
        raise DesignerError("Business architecture needs one entry, at least one capability, and one outcome")
    if roles.count("decision") > 1 or roles.count("foundation") > 2 or roles.count("control") > 1:
        raise DesignerError("Business architecture supports one decision, two foundations, and one control band")
    known_components = {item["id"] for item in model["components"]}
    known_capabilities = {item["id"] for item in model.get("capabilityAssessments", [])}
    for card in business["cards"]:
        if not set(card["componentIds"]) <= known_components:
            raise DesignerError(f"Business card {card['id']} references unknown components")
        if not set(card["capabilityIds"]) <= known_capabilities:
            raise DesignerError(f"Business card {card['id']} references unknown capabilities")
    endpoints = set(card_ids) | {BUSINESS_ZONE_ID}
    control_ids = {card["id"] for card in business["cards"] if card["role"] == "control"}
    for flow in business["flows"]:
        if flow["from"] not in endpoints or flow["to"] not in endpoints or flow["from"] == flow["to"]:
            raise DesignerError("Business flow references an unknown or identical endpoint")
        if {flow["from"], flow["to"]} & control_ids:
            raise DesignerError("The business control band applies to every stage and takes no flows")
    mapped = {identifier for card in business["cards"] if card["role"] == "capability" for identifier in card["capabilityIds"]}
    if mapped != known_capabilities:
        raise DesignerError("Every classified capability must appear in exactly the business capability cards")

def _component_id(value: str, existing: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    if not base or not base[0].isalpha():
        base = "component-" + base
    base = base[:36] or "component"
    candidate = base
    suffix = 2
    while candidate in existing:
        candidate = f"{base[:32]}-{suffix}"
        suffix += 1
    existing.add(candidate)
    return candidate

def _item_name(item: dict[str, Any], fallback: str) -> str:
    return str(item.get("name") or fallback).strip()

def _summary_text(classification: dict[str, Any], title: str) -> str:
    platform = classification.get("agentic_platform", "the evidenced platform")
    return (
        f"{title} uses {platform} to deliver the evidenced agent interactions, "
        "data access, controls, and human handoffs."
    )[:300]

def _diagram_title(value: str) -> str:
    title = re.sub(r"^conversational\s+", "", value.strip(), flags=re.IGNORECASE)
    return (title.title() if title.islower() else title)[:80] or "Agentic Solution"

def _product_identity(value: str) -> str:
    # Exact aliases tolerate namespace separators, not arbitrary substring matches.
    return re.sub(r"[\W_]+", "", value.casefold())

def _icon_for(
    name: str, kind: str, platform: str, product_service: str = ""
) -> str:
    manifest = _json_load(ICON_MANIFEST)
    keys = {item["key"] for item in manifest["icons"]}
    aliases: dict[str, str] = {}
    for alias, key in manifest["aliases"].items():
        normalized = _product_identity(alias)
        if key not in keys or (normalized in aliases and aliases[normalized] != key):
            raise DesignerError(f"Invalid or ambiguous product icon alias: {alias}")
        aliases[normalized] = key
    for identity in (product_service, name):
        key = aliases.get(_product_identity(identity))
        if key:
            return key
    if kind in {"actor", "human"}:
        return "users"
    return "generic-component"

def _meaningful_summary(component: dict[str, Any]) -> bool:
    text = str(
        component.get("text")
        or component.get("configuration")
        or ""
    ).strip()
    return bool(text and text.casefold() != "none evidenced")

def _identity_text(component: dict[str, Any]) -> str:
    values = [
        str(component.get("platform", "")).strip(),
        str(component.get("tool", "")).strip(),
        str(component.get("configuration", "")).strip(),
    ]
    return "; ".join(value for value in values if value)

def _reference_keys_from_classification(
    classification: dict[str, Any],
) -> list[str]:
    references = ["architecture-diagrams"]
    valid_reference_keys = {
        item["key"] for item in _json_load(REFERENCE_MANIFEST)["sources"]
    }

    def add(key: str) -> None:
        if key in valid_reference_keys and key not in references:
            references.append(key)

    platform = classification["agentic_platform"]
    values = classification["components"]
    if platform in {"Copilot Studio", "Hybrid"}:
        for key in (
            "copilot-studio-overview",
            "copilot-studio-harnesses",
            "copilot-studio-orchestration",
        ):
            add(key)
        if classification.get("harness") == "Copilot chat":
            add("m365-declarative-agents")
    if values.get("knowledge_sources") and platform in {"Copilot Studio", "Hybrid"}:
        add("copilot-studio-knowledge")
    if values.get("tools") and platform in {"Copilot Studio", "Hybrid"}:
        add("copilot-studio-tools")
    if (
        values.get("triggers") or values.get("automation")
    ) and platform in {"Copilot Studio", "Hybrid"}:
        add("copilot-studio-agent-flows")
    if values.get("connected_agents") or len(values.get("agents", [])) > 1:
        add("copilot-studio-connected-agents")
    if _meaningful_summary(values.get("authentication", {})):
        add("copilot-studio-authentication")

    all_component_text = json.dumps(values, ensure_ascii=False).casefold()
    if (
        platform == "Azure AI Foundry"
        or "foundry" in all_component_text
        or (
            platform == "Hybrid"
            and classification.get("code_tier") == "Pro-code"
        )
    ):
        add("foundry-agent-service")
    if "purview" in all_component_text:
        add("microsoft-purview")
    if "data loss" in all_component_text or "dlp" in all_component_text:
        add("power-platform-data-policies")
    if "managed environment" in all_component_text:
        add("power-platform-managed-environments")
    if "alm" in all_component_text or "lifecycle" in all_component_text:
        add("power-platform-alm")
    return references

def _build_design_model_from_topology(
    classification_path: Path,
    classification: dict[str, Any],
) -> dict[str, Any]:
    topology = classification["solution_topology"]
    topology_ids = [item["id"] for item in topology["components"]]
    if len(topology_ids) != len(set(topology_ids)):
        raise DesignerError("Classifier topology component IDs must be unique")
    for collection in ("relationships", "sequence_flows"):
        for item in topology[collection]:
            if not {item["source_id"], item["target_id"]}.issubset(topology_ids):
                raise DesignerError(f"Classifier {collection} references an unknown component")
    platform = classification["agentic_platform"]
    category_layer = {
        "actor": "users",
        "channel": "channels",
        "agent": "agent-platform",
        "agent-platform": "agent-platform",
        "knowledge-source": "agent-platform",
        "tool": "data-integration",
        "automation": "data-integration",
        "integration": "data-integration",
        "data-source": "data-integration",
        "data-store": "data-integration",
        "external-system": "data-integration",
        "identity": "governance",
        "security": "governance",
        "governance": "governance",
        "alm": "monitoring",
        "monitoring": "monitoring",
        "human-approval": "agent-platform",
    }
    category_kind = {
        "actor": "actor",
        "channel": "channel",
        "agent": "agent",
        "agent-platform": "external",
        "knowledge-source": "knowledge",
        "tool": "tool",
        "automation": "flow",
        "integration": "integration",
        "data-source": "data",
        "data-store": "data",
        "external-system": "external",
        "identity": "security",
        "security": "security",
        "governance": "security",
        "alm": "alm",
        "monitoring": "monitoring",
        "human-approval": "human",
    }
    delivery = classification.get("delivery_assessment", {})
    capabilities = delivery.get("capabilities", [])
    included_capabilities = set(
        delivery.get("poc_scope", {}).get("included_capability_ids", [])
    )
    capabilities_by_component: dict[str, list[dict[str, Any]]] = {}
    for capability in capabilities:
        for component_id in capability.get("component_ids", []):
            capabilities_by_component.setdefault(component_id, []).append(capability)

    treatment_priority = {
        "block": 7,
        "defer": 6,
        "manual-handoff": 5,
        "simulate": 4,
        "static-sample-data": 4,
        "build": 3,
        "configure": 2,
        "existing": 1,
    }
    mode_by_treatment = MODE_BY_TREATMENT

    def component_disposition(item: dict[str, Any]) -> tuple[str, str, str, str]:
        mapped = capabilities_by_component.get(item["id"], [])
        # Capabilities describe end-to-end delivery, not the shared runtime they traverse.
        # A sample-data tool must not turn its hosting agent or ingress into sample data.
        if item["category"] in {"actor", "channel", "agent", "agent-platform", "identity", "security", "governance", "alm", "monitoring", "human-approval"}:
            mapped = [value for value in mapped if value.get("component_ids") == [item["id"]]]
        explicit = item.get("implementation_status", item.get("poc_treatment"))
        if explicit is not None and explicit not in mode_by_treatment:
            raise DesignerError(f"Component {item['id']} has an invalid runtime implementation_status")
        if "implementation_status" in item and "poc_treatment" in item and item["implementation_status"] != item["poc_treatment"]:
            raise DesignerError(f"Component {item['id']} runtime implementation_status and poc_treatment disagree")
        if explicit in mode_by_treatment:
            treatment = explicit
            return (
                treatment, item.get("build_owner", "customer" if treatment == "existing" else "agent-builder"),
                item.get("poc_scope", "represented" if treatment in {"simulate", "static-sample-data", "manual-handoff"} else "excluded" if treatment in {"block", "defer"} else "included"),
                item.get("production_status", "ready" if treatment == "existing" else "requires-hardening"),
            )
        if mapped:
            selected = max(
                mapped,
                key=lambda value: treatment_priority[value["poc_treatment"]],
            )
            treatment = selected["poc_treatment"]
            owners = {value["build_owner"] for value in mapped}
            owner = owners.pop() if len(owners) == 1 else "unassigned"
            poc_scope = (
                "represented"
                if treatment in {"simulate", "static-sample-data", "manual-handoff"}
                else "included"
                if any(value["id"] in included_capabilities for value in mapped)
                else "excluded"
            )
            production_status = (
                "ready"
                if all(value["implementation_status"] in {"native", "configurable"} for value in mapped)
                else "requires-hardening"
                if any(value["implementation_status"] == "partial" for value in mapped)
                else "gap"
            )
            return treatment, owner, poc_scope, production_status
        if item["lifecycle"] == "existing":
            return "existing", "customer", "included", "ready"
        return ("build" if item["lifecycle"] == "build" else "configure"), item.get("build_owner", "agent-builder"), "included", "requires-hardening"

    component_modes: dict[str, str] = {}
    design_components = []
    for item in topology["components"]:
        treatment, owner, poc_scope, production_status = component_disposition(item)
        owner = item.get("build_owner", owner)
        poc_scope = item.get("poc_scope", poc_scope)
        production_status = item.get("production_status", production_status)
        component_modes[item["id"]] = mode_by_treatment[treatment]
        visual_status = (
            "existing"
            if treatment == "existing"
            else "tbd"
            if treatment in {"manual-handoff", "defer", "block"}
            else "to-create"
        )
        members = list(
            dict.fromkeys(
                value
                for value in (
                    item["product_service"],
                    item["hosting_runtime"],
                    *item.get("inventory_names", []),
                )
                if value and value.casefold() != item["name"].casefold()
            )
        )
        component = {
            "id": item["id"],
            "name": item["name"],
            "layer": category_layer[item["category"]],
            "kind": category_kind[item["category"]],
            "status": visual_status,
            "implementationStatus": treatment,
            "buildOwner": owner,
            "pocScope": poc_scope,
            "productionStatus": production_status,
            "iconKey": _icon_for(
                item["name"],
                category_kind[item["category"]],
                platform,
                product_service=item["product_service"],
            ),
            "description": (
                f"{item['role']} Runtime: {item['hosting_runtime']}. "
                f"Boundary: {item['deployment_boundary']}."
            ),
            "roleDescription": item["role"],
            "productService": item["product_service"],
            "hostingRuntime": item["hosting_runtime"],
            "deploymentBoundary": item["deployment_boundary"],
        }
        _preserve_fields(item, component, {
            "inventory_names": "inventoryNames", "component_type": "componentType",
            "lifecycle": "lifecycle", "category": "sourceCategory",
            "environment_scope": "environmentScope", "visual_role": "visualRole",
            "visual_group": "visualGroup", "presentation": "presentation",
            "reliability": "reliability", "scalability": "scalability", "security": "security",
            "reference_ids": "referenceIds", "source_refs": "sourceRefs",
        })
        mapped_ids = [value["id"] for value in capabilities_by_component.get(item["id"], [])]
        component["capabilityIds"] = mapped_ids
        if "allowed_tools" in delivery:
            component["allowedToolScope"] = {
                "allowedTools": copy.deepcopy(delivery["allowed_tools"]),
                "capabilityIds": mapped_ids,
                "allowedProducts": list(dict.fromkeys(
                    value["allowed_product"] for value in capabilities_by_component.get(item["id"], [])
                    if value.get("allowed_product")
                )),
            }
        gaps = [gap for gap in delivery.get("production_readiness_gaps", []) if set(gap.get("capability_ids", [])) & set(mapped_ids)]
        if gaps:
            component["productionGaps"] = copy.deepcopy(gaps)
        if members:
            component["members"] = members
        if item["evidence_ids"]:
            component["evidenceIds"] = item["evidence_ids"]
        design_components.append(component)

    style_by_type = {
        "responds": "response",
        "approves": "optional",
        "protects": "optional",
        "governs": "optional",
        "deploys": "optional",
        "monitors": "optional",
    }
    relationships = []
    relationship_sources = topology["relationships"]
    flow_sources = sorted(topology["sequence_flows"], key=lambda value: value["order"])
    capabilities_by_id = {value["id"]: value for value in capabilities}

    def matching_relationship(flow: dict) -> int | None:
        if flow["message_type"] == "self":
            if flow.get("relationship_id"):
                raise DesignerError("Self-call cannot reference an architecture relationship")
            return None
        candidates = [
            index for index, relation in enumerate(relationship_sources)
            if (relation["source_id"], relation["target_id"]) == (flow["source_id"], flow["target_id"])
        ]
        if flow["message_type"] == "response" and (not candidates or flow.get("relationship_id")):
            candidates += [
                index for index, relation in enumerate(relationship_sources)
                if (relation["target_id"], relation["source_id"]) == (flow["source_id"], flow["target_id"])
                and index not in candidates
            ]
        if flow.get("relationship_id"):
            candidates = [index for index in candidates if relationship_sources[index].get("id") == flow["relationship_id"]]
        elif len(candidates) > 1:
            exact = [index for index in candidates if relationship_sources[index]["interaction"] == flow["action"]]
            if exact:
                candidates = exact
        if len(candidates) != 1:
            raise DesignerError(f"Classifier repair required: sequence {flow.get('id', flow['order'])} needs one directed relationship_id")
        return candidates[0]

    flow_relationships = [matching_relationship(flow) for flow in flow_sources]

    def flow_capability(flow: dict) -> dict | None:
        if flow.get("capability_id"):
            if flow["capability_id"] not in capabilities_by_id:
                raise DesignerError(f"Unknown sequence capability_id: {flow['capability_id']}")
            return capabilities_by_id[flow["capability_id"]]
        matches = [
            value for value in capabilities
            if {flow["source_id"], flow["target_id"]}.issubset(value.get("component_ids", []))
        ]
        return max(matches, key=lambda value: (treatment_priority[value["poc_treatment"]], value["id"])) if matches else None

    for index, item in enumerate(relationship_sources):
        linked_flows = [flow for flow, link in zip(flow_sources, flow_relationships) if link == index]
        explicit_modes = [
            value["implementation_mode"] for value in [item, *linked_flows]
            if "implementation_mode" in value
        ]
        if len(set(explicit_modes)) > 1:
            raise DesignerError(f"Architecture/sequence implementation modes disagree for {item.get('id', index)}")
        mapped_modes = [
            mode_by_treatment[capability["poc_treatment"]]
            for flow in linked_flows if (capability := flow_capability(flow))
        ]
        mode = explicit_modes[0] if explicit_modes else _conservative_mode(
            mapped_modes + [component_modes[item["source_id"]], component_modes[item["target_id"]]]
        )
        label = item["interaction"]
        if mode == "simulated" and not label.lstrip().casefold().startswith("simulated:"):
            label = f"Simulated: {label}"
        relationship = {
            "id": item.get("id", f"legacy-rel-{index + 1:03d}"),
            "from": item["source_id"],
            "to": item["target_id"],
            "label": label,
            "style": style_by_type.get(item["relationship_type"], "call"),
            "implementationMode": mode,
            "relationshipType": item["relationship_type"],
        }
        _preserve_fields(item, relationship, {
            "direction": "direction", "integration_method": "integrationMethod",
            "protocol": "protocol", "data_flow": "dataFlow", "access": "access",
            "authentication": "authentication", "synchronous": "synchronous",
            "failure_behavior": "failureBehavior", "reference_ids": "referenceIds",
            "source_refs": "sourceRefs", "presentation": "presentation",
        })
        if item["evidence_ids"]:
            relationship["evidenceIds"] = item["evidence_ids"]
        relationships.append(relationship)

    sequence = []
    for item, relation_index in zip(flow_sources, flow_relationships):
        matching_capability = flow_capability(item)
        mode = relationships[relation_index]["implementationMode"] if relation_index is not None else item.get(
            "implementation_mode", component_modes[item["source_id"]]
        )
        action = item["action"]
        if mode == "simulated" and not action.lstrip().casefold().startswith("simulated:"):
            action = f"Simulated: {action}"
        message = {
            "id": item.get("id", f"legacy-seq-{item['order']:03d}"),
            "order": item["order"],
            "from": item["source_id"],
            "to": item["target_id"],
            "label": action,
            "type": item["message_type"],
            "implementationMode": mode,
            "capabilityId": matching_capability["id"] if matching_capability else None,
            "relationshipId": relationships[relation_index]["id"] if relation_index is not None else None,
            "condition": item["condition"],
            "phase": item["phase"],
            "fragment": (
                f"alt [{item['condition']}]" if item["condition"] else None
            ),
        }
        _preserve_fields(item, message, {
            "branch_kind": "branchKind", "simulation_disclosure": "simulationDisclosure",
            "reference_ids": "referenceIds", "source_refs": "sourceRefs",
            "presentation": "presentation",
        })
        if matching_capability and matching_capability.get("build_contract"):
            message["actionControl"] = copy.deepcopy(matching_capability["build_contract"])
        if item["evidence_ids"]:
            message["evidenceIds"] = item["evidence_ids"]
        sequence.append(message)

    agent_components = [
        item for item in topology["components"] if item["category"] == "agent"
    ]
    title = (
        agent_components[0]["name"]
        if agent_components
        else "Agentic Solution"
    )
    model = {
        "scenarioSlug": _slug(title),
        "title": title,
        "summary": topology["architecture_summary"],
        "complexity": classification["complexity"],
        "coverage": {
            "nativeBuildPercent": classification.get("coverage", {}).get("native_build_percent", 0),
            "pocDemonstrationPercent": classification.get("coverage", {}).get("poc_demonstration_percent", 0),
            "unsupportedPercent": classification.get("coverage", {}).get("unsupported_percent", 0),
            "unknownPercent": classification.get("coverage", {}).get("unknown_percent", 0),
        },
        "sourceClassification": str(classification_path),
        "sourceClassificationSha256": _sha256_file(classification_path),
        "referenceKeys": _reference_keys_from_classification(classification),
        "components": design_components,
        "relationships": relationships,
        "sequence": sequence,
    }
    _preserve_fields(topology, model, {
        "trust_boundaries": "trustBoundaries", "environments": "environments",
        "architecture_principles": "architecturePrinciples", "presentation": "presentation",
    })
    _preserve_fields(delivery, model, {
        "allowed_tools": "allowedTools", "poc_scope": "pocScope",
        "production_readiness_gaps": "productionReadinessGaps", "capabilities": "capabilityAssessments",
    })
    model["actionControls"] = [
        {"capabilityId": value["id"], "actionImpact": value.get("action_impact"),
         "pocTreatment": value["poc_treatment"], "buildContract": copy.deepcopy(value["build_contract"])}
        for value in capabilities if value.get("build_contract")
    ]
    return model

def _build_design_model(
    classification_path: Path, classification: dict[str, Any]
) -> dict[str, Any]:
    required = {
        "complexity",
        "agentic_platform",
        "harness",
        "code_tier",
        "components",
    }
    missing = sorted(required - set(classification))
    if missing:
        raise DesignerError(
            "Classification JSON is missing fields: " + ", ".join(missing)
        )
    builder = (
        _build_design_model_from_topology
        if classification.get("solution_topology")
        else _build_legacy_design_model
    )
    model = builder(classification_path, classification)
    model["decision"] = _decision_context(classification)
    model["businessArchitecture"] = _business_architecture(model)
    _validate_model_semantics(model)
    return model

def _build_legacy_design_model(
    classification_path: Path, classification: dict[str, Any]
) -> dict[str, Any]:
    source_hash = _sha256_file(classification_path)
    components_value = classification["components"]
    agent_items = components_value.get("agents", [])
    platform_capabilities = components_value.get(
        "platform_capabilities", []
    )
    source_agent_name = (
        _item_name(agent_items[0], "Agentic Solution")
        if agent_items
        else "Agentic Solution"
    )
    primary_name = source_agent_name
    title = _diagram_title(primary_name)
    platform = classification["agentic_platform"]
    existing_ids: set[str] = set()
    components: list[dict[str, Any]] = []

    def add_component(
        name: str,
        layer: str,
        kind: str,
        status: str,
        description: str,
        icon_key: str | None = None,
        members: list[str] | None = None,
        evidence_ids: list[str] | None = None,
        implementation_status: str | None = None,
        build_owner: str | None = None,
        poc_scope: str = "included",
        production_status: str = "requires-hardening",
    ) -> str:
        identifier = _component_id(name, existing_ids)
        component = {
                "id": identifier,
                "name": name,
                "layer": layer,
                "kind": kind,
                "status": status,
                "implementationStatus": implementation_status or (
                    "existing" if status == "existing" else "configure" if status == "to-create" else "defer"
                ),
                "buildOwner": build_owner or (
                    "customer" if status == "existing" else "agent-builder" if status == "to-create" else "unassigned"
                ),
                "pocScope": poc_scope,
                "productionStatus": production_status,
                "iconKey": icon_key or _icon_for(name, kind, platform),
                "description": description[:140],
            }
        if members:
            component["members"] = list(dict.fromkeys(members))
        if evidence_ids:
            component["evidenceIds"] = list(dict.fromkeys(evidence_ids))
        components.append(component)
        return identifier

    def item_evidence(items: list[dict[str, Any]]) -> list[str]:
        return list(
            dict.fromkeys(
                identifier
                for item in items
                for identifier in item.get("evidence_ids", [])
            )
        )

    actor_id = add_component(
        "User / Requester",
        "users",
        "actor",
        "tbd",
        "Actor is not explicitly named in the classification",
        "users",
        implementation_status="existing",
        build_owner="customer",
        production_status="ready",
    )
    agent_id = add_component(
        primary_name,
        "agent-platform",
        "agent",
        "to-create",
        f"{platform}; {classification['harness'] or 'no harness'}; instructions and orchestration",
        members=[
            _item_name(item, "Platform capability")
            for item in platform_capabilities
        ],
        evidence_ids=item_evidence(
            agent_items[:1] + platform_capabilities
        ),
    )

    channel_ids: list[str] = []
    for item in components_value.get("communication_channels", []):
        name = _item_name(item, "Evidenced Channel")
        channel_ids.append(
            add_component(
                name,
                "channels",
                "channel",
                "existing",
                "Evidenced interaction channel",
                members=[name],
                evidence_ids=item_evidence([item]),
            )
        )

    knowledge_id = None
    knowledge = components_value.get("knowledge_sources", [])
    if knowledge:
        names = [_item_name(item, "Knowledge source") for item in knowledge]
        knowledge_id = add_component(
            "Knowledge Sources" if len(names) > 1 else names[0],
            "agent-platform",
            "knowledge",
            "existing",
            f"{len(names)} evidenced sources used for grounding",
            members=names,
            evidence_ids=item_evidence(knowledge),
        )

    tool_id = None
    tools = components_value.get("tools", [])
    if tools:
        tool_names = [_item_name(item, "Evidenced Tool") for item in tools]
        name = tool_names[0] if len(tool_names) == 1 else "Agent Tools and Services"
        tool_id = add_component(
            name,
            "data-integration",
            "tool",
            "to-create",
            f"{len(tool_names)} evidenced tools or services",
            members=tool_names,
            evidence_ids=item_evidence(tools),
        )

    data_id = None
    data_items = components_value.get("data", [])
    if data_items:
        names = [_item_name(item, "Data source") for item in data_items]
        data_id = add_component(
            "Data Sources and Stores" if len(names) > 1 else names[0],
            "data-integration",
            "data",
            "existing",
            f"{len(names)} evidenced data sources or stores",
            members=names,
            evidence_ids=item_evidence(data_items),
        )

    automation_id = None
    automation = (
        components_value.get("triggers", [])
        + components_value.get("automation", [])
    )
    if automation:
        names = [_item_name(item, "Automation") for item in automation]
        automation_id = add_component(
            "Automation and Triggers" if len(names) > 1 else names[0],
            "data-integration",
            "flow",
            "to-create",
            f"{len(names)} evidenced automations or triggers",
            members=names,
            evidence_ids=item_evidence(automation),
        )

    integration_id = None
    integrations = components_value.get("integration", [])
    if integrations:
        names = [_item_name(item, "Integration") for item in integrations]
        integration_id = add_component(
            "Integration Endpoints" if len(names) > 1 else names[0],
            "data-integration",
            "integration",
            "tbd",
            f"{len(names)} evidenced integration boundaries",
            members=names,
            evidence_ids=item_evidence(integrations),
        )

    connected_id = None
    delegated = (
        components_value.get("connected_agents", [])
        + agent_items[1:]
    )
    if delegated:
        names = [_item_name(item, "Connected agent") for item in delegated]
        connected_id = add_component(
            "Connected Agents" if len(names) > 1 else names[0],
            "agent-platform",
            "agent",
            "to-create",
            "; ".join(names[:3]),
            members=names,
            evidence_ids=item_evidence(delegated),
        )

    skill_id = None
    skills = components_value.get("skills", [])
    if skills:
        names = [_item_name(item, "Skill") for item in skills]
        skill_id = add_component(
            "Agent Skills" if len(names) > 1 else names[0],
            "agent-platform",
            "tool",
            "to-create",
            "; ".join(names[:3]),
            members=names,
            evidence_ids=item_evidence(skills),
        )

    human_id = None
    authz = components_value.get("authorization", {})
    governance = components_value.get("governance", {})
    governance_controls = components_value.get("governance_controls", [])
    human_text = (
        f"{_identity_text(authz)} "
        + " ".join(_item_name(item, "") for item in governance_controls)
    )
    if re.search(r"\b(human|approval|approver|legal|officer)\b", human_text, re.I):
        human_id = add_component(
            "Human Approval Authorities",
            "agent-platform",
            "human",
            "existing",
            "Human approval and Legal review boundaries",
            "users",
            evidence_ids=list(
                dict.fromkeys(
                    authz.get("evidence_ids", [])
                    + governance.get("evidence_ids", [])
                )
            ),
        )

    governance_id = None
    security = components_value.get("security", {})
    security_controls = components_value.get("security_controls", [])
    auth = components_value.get("authentication", {})
    auth_text = _identity_text(auth) or str(auth.get("text", ""))
    auth_evidenced = _meaningful_summary(auth) and not re.search(
        r"\b(not specified|none evidenced|not evidenced)\b",
        auth_text,
        re.IGNORECASE,
    )
    governance_text = " ".join(
        [
            _identity_text(auth),
            _identity_text(authz),
            str(security.get("text", "")),
            str(governance.get("text", "")),
            "; ".join(_item_name(item, "") for item in security_controls),
            "; ".join(_item_name(item, "") for item in governance_controls),
        ]
    ).strip()
    if governance_text:
        governance_members = list(
            dict.fromkeys(
                [
                    value
                    for value in (
                        str(auth.get("platform", "")).strip(),
                        str(auth.get("tool", "")).strip(),
                        str(authz.get("platform", "")).strip(),
                        str(authz.get("tool", "")).strip(),
                    )
                    if value
                ]
                + [
                    _item_name(item, "")
                    for item in security_controls + governance_controls
                    if _item_name(item, "")
                ]
            )
        )
        governance_id = add_component(
            "Identity, Security, and Governance",
            "governance",
            "security",
            "existing" if auth_evidenced else "tbd",
            (
                "Authentication TBD; policy compliance and approvals governed"
                if not auth_evidenced
                else f"{len(governance_members)} explicit identity, security, and governance tools"
            ),
            members=governance_members,
            evidence_ids=list(
                dict.fromkeys(
                    auth.get("evidence_ids", [])
                    + authz.get("evidence_ids", [])
                    + [
                        evidence_id
                        for item in security_controls + governance_controls
                        for evidence_id in item.get("evidence_ids", [])
                    ]
                )
            ),
        )

    alm_id = None
    alm_items = components_value.get("alm", [])
    if alm_items:
        alm_names = [_item_name(item, "ALM control") for item in alm_items]
        alm_id = add_component(
            "Application Lifecycle Management",
            "monitoring",
            "alm",
            "to-create",
            f"{len(alm_names)} evidenced or mandatory ALM controls",
            members=alm_names,
            evidence_ids=item_evidence(alm_items),
        )

    relationships: list[dict[str, str]] = []

    def interaction_mode(source: str, target: str) -> str:
        statuses = {
            item["implementationStatus"]
            for item in components
            if item["id"] in {source, target}
        }
        if "block" in statuses:
            return "blocked"
        if "defer" in statuses:
            return "deferred"
        if "manual-handoff" in statuses:
            return "manual"
        if statuses & {"simulate", "static-sample-data"}:
            return "simulated"
        return "real"

    def relationship(
        source: str, target: str, label: str, style: str = "call"
    ) -> None:
        if source and target and source != target:
            mode = interaction_mode(source, target)
            visible_label = (
                f"Simulated: {label}" if mode == "simulated" else label
            )
            relationships.append(
                {"id": f"legacy-rel-{len(relationships) + 1:03d}", "from": source, "to": target, "label": visible_label, "style": style, "implementationMode": mode}
            )

    if channel_ids:
        for channel_id in channel_ids:
            relationship(actor_id, channel_id, "Conversation")
            relationship(channel_id, agent_id, "User request")
    else:
        relationship(actor_id, agent_id, "User request")
    if knowledge_id:
        relationship(agent_id, knowledge_id, "Grounded retrieval")
    if tool_id:
        relationship(agent_id, tool_id, "Tool or service call")
    if tool_id and data_id:
        relationship(tool_id, data_id, "Read or update data")
    elif data_id:
        relationship(agent_id, data_id, "Read required data")
    if automation_id:
        relationship(automation_id, agent_id, "Scheduled monitoring")
    if integration_id:
        relationship(tool_id or agent_id, integration_id, "System integration")
    if connected_id:
        relationship(agent_id, connected_id, "Delegate work")
    if skill_id:
        relationship(agent_id, skill_id, "Apply structured skill")
    if human_id:
        relationship(agent_id, human_id, "Approval or review request", "optional")
    if governance_id:
        relationship(governance_id, agent_id, "Guardrails and controls", "optional")
        if auth_evidenced:
            relationship(actor_id, governance_id, "Authenticate user")
    if alm_id:
        relationship(alm_id, agent_id, "Lifecycle and deployment controls", "optional")
    relationship(agent_id, actor_id, "Grounded response", "response")

    sequence: list[dict[str, Any]] = []

    def message(
        source: str,
        target: str,
        label: str,
        message_type: str,
        phase: str,
        fragment: str | None = None,
    ) -> None:
        mode = interaction_mode(source, target)
        visible_label = (
            f"Simulated: {label}" if mode == "simulated" else label
        )
        item: dict[str, Any] = {
            "id": f"legacy-seq-{len(sequence) + 1:03d}",
            "order": len(sequence) + 1,
            "from": source,
            "to": target,
            "label": visible_label,
            "type": message_type,
            "implementationMode": mode,
            "capabilityId": None,
            "phase": phase[:40],
            "fragment": fragment,
        }
        if message_type != "self":
            matches = [relation for relation in relationships if (relation["from"], relation["to"]) == (source, target)]
            if not matches and message_type == "response":
                matches = [relation for relation in relationships if (relation["to"], relation["from"]) == (source, target)]
            if matches:
                item["relationshipId"] = matches[0]["id"]
        sequence.append(item)

    if auth_evidenced:
        message(actor_id, governance_id, "Authenticate user", "call", "Authentication")
        message(governance_id, actor_id, "Return authenticated session", "response", "Authentication")
    message(actor_id, channel_ids[0] if channel_ids else agent_id, "Submit request", "call", "Request")
    if channel_ids:
        message(channel_ids[0], agent_id, "Deliver request", "call", "Request")
    message(agent_id, agent_id, "Plan grounded response", "self", "Orchestration")
    if knowledge_id:
        message(agent_id, knowledge_id, "Retrieve grounded knowledge", "call", "Grounding")
        message(knowledge_id, agent_id, "Return grounded evidence", "response", "Grounding")
    if automation_id:
        current_participants = {
            identifier
            for item in sequence
            for identifier in (item["from"], item["to"])
        }
        future_participants = {
            identifier
            for identifier in (
                tool_id,
                data_id,
                connected_id,
                human_id,
                integration_id if not tool_id else None,
            )
            if identifier
        }
        if len(current_participants | future_participants | {automation_id}) <= 8:
            message(
                automation_id,
                agent_id,
                "Trigger automated cycle",
                "call",
                "Automation",
            )
        else:
            message(
                agent_id,
                agent_id,
                "Handle scheduled or event trigger",
                "self",
                "Automation",
            )
    if tool_id:
        message(agent_id, tool_id, "Invoke tool or service", "call", "Action")
    if tool_id and data_id:
        message(tool_id, data_id, "Read required records", "call", "Action")
        message(data_id, tool_id, "Return data results", "response", "Action")
        message(tool_id, agent_id, "Return action results", "response", "Action")
    if integration_id and not tool_id:
        message(agent_id, integration_id, "Invoke integration", "call", "Action")
        message(integration_id, agent_id, "Return integration result", "response", "Action")
    if connected_id:
        message(agent_id, connected_id, "Delegate specialist work", "call", "Delegation")
        message(connected_id, agent_id, "Return delegated result", "response", "Delegation")
    if human_id:
        message(
            agent_id,
            human_id,
            "Request governed decision",
            "approval",
            "Human decision",
        )
        message(human_id, agent_id, "Return decision", "response", "Human decision")
    message(agent_id, actor_id, "Return response", "response", "Response")
    references = _reference_keys_from_classification(classification)

    model = {
        "scenarioSlug": _slug(primary_name),
        "title": title,
        "summary": _summary_text(classification, title),
        "complexity": classification["complexity"],
        "coverage": {
            "nativeBuildPercent": classification.get("coverage", {}).get("native_build_percent", 0),
            "pocDemonstrationPercent": classification.get("coverage", {}).get("poc_demonstration_percent", 0),
            "unsupportedPercent": classification.get("coverage", {}).get("unsupported_percent", 0),
            "unknownPercent": classification.get("coverage", {}).get("unknown_percent", 0),
        },
        "sourceClassification": str(classification_path),
        "sourceClassificationSha256": source_hash,
        "referenceKeys": references,
        "components": components,
        "relationships": relationships,
        "sequence": sequence,
    }
    delivery = classification.get("delivery_assessment", {})
    _preserve_fields(delivery, model, {
        "allowed_tools": "allowedTools", "poc_scope": "pocScope",
        "production_readiness_gaps": "productionReadinessGaps", "capabilities": "capabilityAssessments",
    })
    if delivery.get("capabilities"):
        model["actionControls"] = [
            {"capabilityId": value["id"], "actionImpact": value.get("action_impact"),
             "pocTreatment": value["poc_treatment"], "buildContract": copy.deepcopy(value["build_contract"])}
            for value in delivery["capabilities"] if value.get("build_contract")
        ]
    return model
