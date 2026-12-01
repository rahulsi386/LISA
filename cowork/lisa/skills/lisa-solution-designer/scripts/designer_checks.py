"""Read-only, offline checks for the Level B renderer's published candidate format."""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import math
import re
import struct
import zlib
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple
from xml.etree import ElementTree as ET


SVG = "{http://www.w3.org/2000/svg}"
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
MODES = {"real", "simulated", "manual", "deferred", "blocked"}
GATES = {"crossings", "shared-lanes", "opposite-lanes", "route-detour", "content-density",
         "fit-width-readability", "agent-emphasis", "geometry-bounds-overlap",
         "relationship-coverage", "style-conformance"}
COLORS = set("""NONE #17273D #53657A #FFFFFF #CBD7E3 #F8FAFC #087F82 #EEF9F7 #80BFBB #285FC7 #EFF4FE
    #9CB6EB #9A5D08 #FFF7E8 #D8B671 #65778D #F4F7FA #B7C5D4 #7250AC #F6F2FB #BCA8D5 #237646
    #EDF8F0 #93BF9E #A63D37 #FFF2F0 #D7A39F""".split())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text_file(root, name):
    path = root / name
    require(path.resolve().parent == root and path.is_file() and not path.is_symlink(),
            f"Missing or nonlocal artifact: {name}")
    require(0 < path.stat().st_size <= 64 * 1024**2, f"Empty or oversized artifact: {name}")
    return path.read_text(encoding="utf-8-sig")


def xml(text):
    require(not re.search(r"<!\s*(?:DOCTYPE|ENTITY)|<\?(?!xml\s)", text, re.I),
            "XML declarations of external resources are not supported")
    return ET.fromstring(text)


def number(raw):
    require(not isinstance(raw, bool), "Boolean instead of a number")
    value = float(raw)
    require(math.isfinite(value), "Nonfinite coordinate or metric")
    return value


def numbers(element, *names):
    return tuple(number(element.attrib[name]) for name in names)


def unique(entries, key):
    result = {}
    for entry in entries:
        identity = key(entry)
        require(isinstance(identity, str) and identity and identity not in result,
                f"Missing or duplicate identity: {identity!r}")
        result[identity] = entry
    return result


def identified(records, prefix):
    reserved = set(unique((r for r in records if "id" in r), lambda r: r["id"]))
    result = {}
    for i, record in enumerate(records, 1):
        identity = record.get("id")
        if identity is None:
            identity = f"{prefix}-{i:04}"
            while identity in reserved:
                identity += "-legacy"
            reserved.add(identity)
        result[identity] = record
    return result


def logical_id(element):
    return element.get("data-component-id") or element.get("data-id") or element.get("id")


def same_fields(actual, expected, pairs):
    for attribute, field in pairs.items():
        require((actual.get(attribute) or "") == (expected.get(field) or ""),
                f"{logical_id(actual)}: {field} differs from model")


def compact(text):
    return "".join(text.split()).casefold()


class Box(NamedTuple):
    x: float
    y: float
    w: float
    h: float

    @classmethod
    def read(cls, element, prefix="data-"):
        box = cls(*numbers(element, *(prefix + k for k in ("x", "y", "width", "height"))))
        require(box.w > 0 and box.h > 0, f"Nonpositive box: {logical_id(element)}")
        return box

    def inside(self, outer, pad=0):
        return (outer.x + pad <= self.x and outer.y + pad <= self.y and
                self.x + self.w <= outer.x + outer.w - pad and self.y + self.h <= outer.y + outer.h - pad)

    def overlaps(self, other, pad=0):
        return (self.x < other.x + other.w + pad and self.x + self.w > other.x - pad and
                self.y < other.y + other.h + pad and self.y + self.h > other.y - pad)

    def anchored(self, p):
        x, y = p
        return (Box(x, y, 0, 0).inside(self, -1) and
                min(abs(x - self.x), abs(x - self.x - self.w), abs(y - self.y), abs(y - self.y - self.h)) <= 1)

    def distance(self, a, b):
        dx = max(0, self.x - max(a[0], b[0]), min(a[0], b[0]) - self.x - self.w)
        dy = max(0, self.y - max(a[1], b[1]), min(a[1], b[1]) - self.y - self.h)
        return math.hypot(dx, dy)

    def hit(self, a, b, pad):
        return (min(a[0], b[0]) <= self.x + self.w + pad and max(a[0], b[0]) >= self.x - pad and
                min(a[1], b[1]) <= self.y + self.h + pad and max(a[1], b[1]) >= self.y - pad)


def canvas_for(element):
    canvas = Box(*(number(x) for x in re.split(r"[\s,]+", element.attrib["viewBox"].strip())))
    require(canvas.w > 0 and canvas.h > 0, "Invalid SVG viewBox")
    return canvas


def css(value, svg=False, ids=()):
    # The renderer uses inline styles, no imports, external sheets, or CSS escapes.
    value = re.sub(r"/\*.*?\*/", "", value, flags=re.S)
    if not svg:
        require(not re.search(r"\burl\s*\(", value, re.I), "Unsupported or external CSS resource")
    require(not re.search(r"\\|@import\b|image(?:-set)?\s*\(|(?:-moz-binding|behavior|expression)\s*[:(]", value, re.I),
            "Unsupported or external CSS resource")
    for match in re.finditer(r"\burl\s*\(\s*([^)]*?)\s*\)", value, re.I):
        target = match[1].strip("'\"")
        require(svg and ((target.startswith("#") and target[1:] in ids) or
                         re.fullmatch(r"data:font/(?:ttf|woff2?);base64,[A-Za-z0-9+/=]+", target)),
                "Nonlocal or unresolved CSS/SVG resource")


def safe_svg_resources(root, embedded=False):
    require(root.tag == SVG + "svg", "Expected an SVG document")
    ids = unique((e for e in root.iter() if "id" in e.attrib), lambda e: e.get("id"))
    for e in root.iter():
        tag = e.tag.removeprefix(SVG)
        if not embedded:
            require(tag in {"svg", "g", "title", "desc", "defs", "marker", "style", "path", "polygon",
                            "polyline", "circle", "text", "tspan", "rect", "image", "line"},
                    f"Unsupported diagram element: {tag}")
        require(tag not in {"script", "foreignObject", "a", "animate", "animateColor", "animateMotion",
                            "animateTransform", "set", "discard", "handler", "iframe", "audio", "video"},
                f"Active or unsupported SVG element: {tag}")
        for attr, value in e.attrib.items():
            name = attr.rsplit("}", 1)[-1].lower()
            require(not name.startswith("on") and name != "base", "Active SVG attribute")
            if name in {"href", "src"}:
                require((tag == "image" and not embedded and attr == "href" and value.startswith("data:image/")) or
                        (value.startswith("#") and value[1:] in ids), "External or unresolved SVG reference")
            elif name == "style" or re.search(r"url\s*\(", value, re.I):
                css(value, svg=True, ids=ids)
        if tag == "style":
            css(e.text or "", svg=True, ids=ids)
            if not embedded:
                # Geometry is in absolute user coordinates and inline presentation attributes.
                rest = re.sub(r"@font-face\s*\{[^{}]*\}", "", e.text or "", flags=re.I)
                rest = re.sub(r"text\s*\{\s*font-optical-sizing:none;\s*font-kerning:normal;\s*white-space:pre;?\s*\}",
                              "", rest)
                require(not rest.strip(), "Unsupported diagram stylesheet obscures geometry")
    return ids


def embedded_image(element):
    match = re.fullmatch(r"data:(image/(?:svg\+xml|png));base64,([A-Za-z0-9+/=]+)", element.get("href", ""))
    require(match and len(match[2]) <= 16 * 1024**2, "Invalid embedded image data URI")
    payload = base64.b64decode(match[2], validate=True)
    if match[1] == "image/png":
        require(len(payload) >= 33 and payload[:16] == b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" and
                zlib.crc32(payload[12:29]) == int.from_bytes(payload[29:33], "big"), "Invalid embedded PNG header")
        w, h = struct.unpack(">II", payload[16:24])
    else:
        art = xml(payload.decode("utf-8-sig"))
        safe_svg_resources(art, embedded=True)
        if "viewBox" in art.attrib:
            _, _, w, h = canvas_for(art)
        else:
            w, h = (number(art.attrib[k].removesuffix("px")) for k in ("width", "height"))
    require(0 < w <= 32768 and 0 < h <= 32768 and w * h <= 100_000_000, "Invalid embedded image dimensions")
    return match[1], hashlib.sha256(payload).hexdigest()


class Diagram:
    def __init__(self, path, source):
        self.path = path
        self.root = xml(source)
        self.ids = safe_svg_resources(self.root)
        self.canvas = canvas_for(self.root)
        self.groups = defaultdict(list)
        self.parents = {child: e for e in self.root.iter() for child in e}
        self.images = {}
        self.styles = {}
        for e in self.root.iter():
            style = dict(self.styles.get(self.parents.get(e), {}))
            own = dict(e.attrib)
            for declaration in e.get("style", "").split(";"):
                if ":" in declaration:
                    name, value = declaration.split(":", 1)
                    own[name.strip()] = value.strip()
            style.update(own)
            if (self.parents.get(e) is not None and not self.visible(self.parents[e]) or
                    style.get("display") == "none" or style.get("visibility") in {"hidden", "collapse"} or
                    number(style.get("opacity", "1")) <= 0):
                style["_hidden"] = True
            self.styles[e] = style
            if not self.inside_tag(e, SVG + "defs"):
                require(all(own[k].upper() in COLORS for k in ("fill", "stroke") if k in own) and
                        ("stroke-width" not in own or number(own["stroke-width"]) in {.7, 1, 1.2, 1.8, 2, 4}) and
                        ("font-size" not in own or number(own["font-size"]) in {11, 12, 13, 14, 18, 19, 23, 26}),
                        f"{path}: paint or typography outside review style tokens")
                require("transform" not in own or e.get("data-kind") == "generic-icon",
                        f"{path}: transformed diagram geometry")
                require(not {"filter", "clip-path", "mask"} & own.keys(), f"{path}: unsupported diagram masking")
            if e.get("data-kind"):
                require(not self.inside_tag(e, SVG + "defs"), "Non-painted definitions used as visible evidence")
                self.groups[e.get("data-kind")].append(e)
            if e.tag == SVG + "image":
                require(all(v > 0 for v in numbers(e, "width", "height")), "Empty image viewport")
                self.images[e] = embedded_image(e)
        legends = self.groups["legend"]
        require(len(legends) == 1 and self.words(legends[0]), f"{path}: missing visible legend")
        self.texts = {}
        for e in self.root.iter(SVG + "text"):
            if self.inside_tag(e, SVG + "defs"):
                continue
            require(self.painted(e, "fill"), f"{path}: unpainted text")
            value = "".join(e.itertext()).strip()
            require(value and not value.endswith(("...", "…")), f"{path}: empty or truncated text")
            wrapper = self.ancestor(e, "text-box")
            require(wrapper is not None, f"{path}: text lacks measured bounds")
            role = e.get("data-role") or (wrapper.get("data-role") if wrapper is not None else "")
            minimum = 20 if role in {"title", "diagram-title"} else 14 if role in {
                "card-title", "participant-title", "product-title", "phase-title", "section-title", "role-header"} else 11
            for span in (e, *e.iter(SVG + "tspan")):
                size = self.font_size(span)
                require(size >= minimum, f"{path}: undersized {role} text: {value}")
            x, y = numbers(e, "x", "y")
            require(Box(x, y, 0, 0).inside(self.canvas), f"{path}: text anchor outside canvas: {value}")
            b = Box.read(wrapper)
            require(wrapper not in self.texts and wrapper.get("data-owner") and b.inside(self.canvas, 4),
                    f"{path}: missing owner, duplicate or out-of-bounds text box: {value}")
            # A font may have side bearings, ascenders and descenders; catch divorced anchors,
            # without claiming that host font rasterisation matches the renderer estimate.
            tolerance = max(2, size * .5)
            require(abs(b.x - x) <= tolerance and b.y - tolerance <= y <= b.y + b.h + tolerance,
                    f"{path}: painted text anchor differs from declared bounds: {value}")
            self.texts[wrapper] = b
        require(len(self.texts) == len(self.groups["text-box"]), f"{path}: empty or hidden text-box evidence")
        for first, second in itertools.combinations(self.texts.values(), 2):
            require(not first.overlaps(second, -.1), f"{path}: visible text boxes overlap")

    def ancestors(self, e):
        while e is not None:
            yield e
            e = self.parents.get(e)

    def inside_tag(self, e, tag):
        return any(a.tag == tag for a in self.ancestors(e))

    def ancestor(self, e, kind):
        return next((a for a in self.ancestors(e) if a.get("data-kind") == kind), None)

    def visible(self, e):
        return not self.styles[e].get("_hidden", False)

    def painted(self, e, paint):
        style = self.styles[e]
        return (self.visible(e) and style.get(paint, "black" if paint == "fill" else "none").lower() not in
                {"none", "transparent"} and number(style.get(paint + "-opacity", "1")) > 0 and
                (paint != "stroke" or number(style.get("stroke-width", "1").removesuffix("px")) > 0))

    def font_size(self, e):
        return number(self.styles[e].get("font-size", "").removesuffix("px"))

    def words(self, e):
        return " ".join("".join(t.itertext()).strip() for t in e.iter(SVG + "text") if self.painted(t, "fill")).strip()

    def contains_words(self, e, *values):
        words = compact(self.words(e))
        for value in filter(None, values):
            require(compact(value) in words, f"{self.path}: {logical_id(e)} missing visible {value!r}")

    def boxes(self, kind, margin=24, painted=True):
        entries = unique(self.groups[kind], logical_id)
        result = {}
        for key, e in entries.items():
            box = Box.read(e)
            require(self.visible(e) and box.inside(self.canvas, margin), f"{self.path}: {kind} {key} outside margins or hidden")
            if painted:
                rect = e.find(SVG + "rect")
                require(rect is not None and (self.painted(rect, "fill") or self.painted(rect, "stroke")) and
                        all(abs(a - b) <= .1 for a, b in zip(box, Box.read(rect, ""))),
                        f"{self.path}: painted {kind} {key} differs from declared bounds")
            result[key] = box
        return entries, result

    def arrow(self, e, bidirectional=False):
        paths = e.findall(SVG + "path")
        require(len(paths) == 1 and self.painted(paths[0], "stroke"), f"{self.path}: route needs one painted path")
        path = paths[0]
        require(not any("transform" in a.attrib for a in self.ancestors(path)), "Transformed route")
        points = re.fullmatch(rf"\s*M\s*({NUMBER})[\s,]+({NUMBER})((?:\s*L\s*{NUMBER}[\s,]+{NUMBER})+)\s*",
                              path.get("d", ""))
        require(points, f"{self.path}: route must be an explicit absolute M/L path")
        coords = list(map(number, re.findall(NUMBER, path.get("d"))))
        points = list(zip(coords[::2], coords[1::2]))
        for a, b in itertools.pairwise(points):
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            require(min(dx, dy) <= .01 < max(dx, dy), "Zero-length or non-orthogonal route")
        require(all(Box(*p, 0, 0).inside(self.canvas, 4) for p in points), "Route outside canvas")
        if e.get("data-kind") != "business-flow":
            metadata = [p.split(",") for p in e.attrib["data-route"].split(";")]
            require(len(metadata) == len(points) and all(len(m) == 2 and
                    all(abs(x - number(y)) <= .1 for x, y in zip(p, m)) for p, m in zip(points, metadata)),
                    f"{self.path}: route metadata differs from painted path")
        for end in ("start", "end"):
            value = self.styles[path].get("marker-" + end, "none")
            if end == "start" and not bidirectional:
                require(value == "none", "Unidirectional route has a start arrowhead")
                continue
            match = re.fullmatch(r"url\(#([\w.:-]+)\)", value)
            marker = self.ids.get(match[1]) if match else None
            require(marker is not None and marker.tag == SVG + "marker" and self.visible(marker) and
                    all(v > 0 for v in numbers(marker, "markerWidth", "markerHeight")) and
                    any(s.tag in {SVG + "path", SVG + "polygon", SVG + "polyline"} and (s.get("d") or s.get("points"))
                        and (self.painted(s, "fill") or self.painted(s, "stroke")) for s in marker),
                    f"{self.path}: missing or invisible {end} arrowhead")
            if end == "start":
                require(marker.get("orient") == "auto-start-reverse" or
                        (marker.get("orient") == "auto" and numbers(marker, "refX", "refY") == (1, 5) and
                         any(re.sub(r"\s+", "", s.get("d", "")) == "M91L15L99Z" for s in marker)),
                        "Start arrowhead does not point toward source")
        return points


def no_overlaps(boxes, description, pad=0):
    for (a, first), (b, second) in itertools.combinations(boxes.items(), 2):
        require(not first.overlaps(second, pad), f"Overlapping {description}: {a}, {b}")


def business_view(d, model, quality):
    business = model["businessArchitecture"]
    expected = unique(business["cards"], lambda c: c["id"])
    nodes, boxes = d.boxes("business-card")
    require(nodes.keys() == expected.keys() and nodes, "Business card coverage differs from model")
    no_overlaps(boxes, "business cards")
    for key, card in expected.items():
        e = nodes[key]
        require(e.get("data-role") == card["role"], f"Wrong business role: {key}")
        d.contains_words(e, card["title"], card["code"], card.get("tag"), *card["lines"])
        for t in e.iter(SVG + "text"):
            require(Box(*numbers(t, "x", "y"), 0, 0).inside(boxes[key]), f"Business text outside {key}")
    _, zones = d.boxes("business-zone")
    zone = zones.get("BIZ-CAPABILITIES")
    require(zone is not None, "Missing business capability zone")
    for key, card in expected.items():
        require(boxes[key].inside(zone, 8) if card["role"] == "capability" else not boxes[key].overlaps(zone),
                f"Business card {key} inconsistent with capability zone")
    endpoints = {**zones, **boxes}
    flows = d.groups["business-flow"]
    actual = Counter((f.get("data-from"), f.get("data-to"), f.get("data-label")) for f in flows)
    require(actual == Counter((f["from"], f["to"], f["label"]) for f in business["flows"]),
            "Business flow coverage differs from model")
    d.contains_words(d.root, business["headline"], business["statement"])
    for e in flows:
        start, end = e.get("data-from"), e.get("data-to")
        d.contains_words(d.root, e.get("data-label"))
        points = d.arrow(e)
        require(endpoints[start].anchored(points[0]) and endpoints[end].anchored(points[-1]), "Unanchored business flow")
        for a, b in itertools.pairwise(points):
            for key, box in boxes.items():
                require(not box.hit(a, b, -.1 if key in {start, end} else 0), "Business flow crosses card")
            require(not any(t.hit(a, b, 1) for t in d.texts.values()), "Business flow crosses text")
    for t, b in d.texts.items():
        parent = d.ancestor(t, "business-card")
        for key, card in boxes.items():
            if parent is not None and logical_id(parent) == key:
                require(b.inside(card, -.1), f"Business copy exceeds {key}")
            else:
                require(not b.overlaps(card), f"Unrelated business copy overlaps {key}")
    require(quality["cardCount"] == len(nodes) and quality["flowCount"] == len(flows), "Business quality counts differ")


def icon_index(model, manifest):
    # Only the shipped metadata is trusted; never read art, URLs or policy from the candidate to resolve a product.
    packaged = Path(__file__).resolve().parents[1] / "resources" / "icon-lock.json"
    lock = json.loads(packaged.read_bytes())
    definitions = unique(lock["icons"], lambda r: r["key"])
    normalize = lambda s: re.sub(r"[^a-z0-9]", "", s.casefold())
    aliases = {normalize(k): v for k, v in lock["aliases"].items()}
    icons = unique(manifest["icons"], lambda r: r["componentId"])
    require(icons.keys() == {c["id"] for c in model["components"]}, "Icon manifest component coverage differs")
    for c in model["components"]:
        row = icons[c["id"]]
        requested = c["iconKey"]
        key = requested if requested in definitions else aliases.get(normalize(requested), "generic-component")
        honest_generic = row["verified"] is False and row["key"] == "generic-component"
        require(row["component"] == c["name"] and (row["key"] == key or honest_generic) and
                row["requestedKey"] == requested,
                f"Wrong product icon identity: {c['id']}")
        entry = definitions[key]
        if row["verified"] is True:
            require(key != "generic-component" and row.get("sha256") == entry["sha256"] and
                    row.get("mediaType") == entry["mediaType"] and row.get("displayName") == entry["displayName"],
                    f"Icon is not the pinned product artwork: {key}")
        else:
            require(row["verified"] is False and row.get("reason") and not row.get("sha256") and not row.get("icon"),
                    f"Unverified icon lacks an honest fallback: {key}")
    return icons


def card_icon(d, e, component, row, architecture):
    key = component["id"]
    images = list(e.iter(SVG + "image"))
    generic = [g for g in e.iter() if g.get("data-kind") == "generic-icon"]
    if row["verified"]:
        require(not generic and len(images) == 1 and d.visible(images[0]) and
                d.images[images[0]] == (row["mediaType"], row["sha256"]) and
                images[0].get("data-sha256") == row["sha256"] and images[0].get("data-icon-key") == row["key"],
                f"Painted icon differs from verified identity: {key}")
        require(Box.read(images[0], "").inside(Box.read(e)), f"Product image outside {key}")
    else:
        require(not images and len(generic) == 1 and generic[0].get("data-icon-key") == row["key"] and
                generic[0].get("data-reason") == row["reason"] and d.visible(generic[0]) and
                any(s.tag in {SVG + k for k in ("rect", "path", "circle", "polygon")} and
                    (d.painted(s, "fill") or d.painted(s, "stroke")) for s in generic[0].iter()),
                f"Unverified product needs disclosed neutral artwork: {key}")
        pos = re.fullmatch(rf"translate\(({NUMBER})[ ,]+({NUMBER})\)\s*scale\(({NUMBER})\)",
                           generic[0].get("transform", ""))
        require(pos, f"Generic symbol lacks viewport placement: {key}")
        x, y, scale = map(number, pos.groups())
        require(scale > 0 and Box(x, y, 24 * scale, 24 * scale).inside(Box.read(e)),
                f"Generic symbol is outside {key}")
        if architecture:
            d.contains_words(e, "Generic component")
    role = "card-title" if architecture else "participant-title"
    title = " ".join(d.words(t) for t in e.iter() if t.get("data-role") == role)
    require(compact(title) == compact(component["name"]), f"Wrong visible {role} for {key}")
    if architecture:
        d.contains_words(e, component.get("productService"))
        if row["verified"]:
            d.contains_words(e, row["displayName"])


def label_checks(d, routes, cards, kind):
    owners = {}
    labels = {}
    for e in d.groups[kind]:
        parent = d.ancestor(e, "message")
        owner = e.get("data-owner") or (logical_id(parent) if parent is not None else None)
        require(owner in routes and owner not in owners, f"{d.path}: missing or duplicate label owner")
        box = Box.read(e)
        require(d.visible(e) and d.words(e) and box.inside(d.canvas, 8), f"Hidden, empty or off-canvas label: {owner}")
        require(not any(box.overlaps(c, 2) for c in cards.values()), f"Label overlaps a card: {owner}")
        for t, b in d.texts.items():
            if d.ancestor(t, kind) is e:
                require(b.inside(box, -.1), "Label text exceeds its background")
            else:
                require(not box.overlaps(b, 1), "Label overlaps unrelated text")
        near = math.inf
        for key, points in routes.items():
            for a, b in itertools.pairwise(points):
                require(not box.hit(a, b, 3.99), f"Label {owner} crosses route {key}")
                if key == owner:
                    near = min(near, box.distance(a, b))
        require(near <= 24.1, f"Label floats away from route {owner}")
        owners[owner] = e
        labels[owner] = box
    require(routes.keys() == owners.keys(), "Not every route has a visible label")
    no_overlaps(labels, "route labels", 2)
    return owners, labels


def check_positions(d, cards, routes, route_elements, kind):
    no_overlaps(cards, "component cards")
    for t, b in d.texts.items():
        parent = d.ancestor(t, kind)
        for key, card in cards.items():
            if parent is not None and logical_id(parent) == key:
                require(t.get("data-owner") == key and b.inside(card, -.1), f"Text outside its card {key}")
            else:
                require(not b.overlaps(card), f"Unrelated text overlaps {key}")
    for key, points in routes.items():
        e = route_elements[key]
        for a, b in itertools.pairwise(points):
            for identity, card in cards.items():
                pad = -.1 if kind == "node" and identity in {e.get("data-from"), e.get("data-to")} else 1
                require(not card.hit(a, b, pad), f"Route {key} crosses card {identity}")
            require(not any(t.hit(a, b, 2) for t in d.texts.values()), f"Route {key} crosses text")


def check_pattern(d, e, expected):
    line = e.find(SVG + "path")
    actual = d.styles[line].get("stroke-dasharray", "none")
    require(re.split(r"[\s,]+", actual.strip()) == expected.split(), f"Wrong visible line pattern: {logical_id(e)}")


def route_quality(d, routes, elements, cards):
    length = shared = opposed = crossings = 0
    detours = []
    bridges = [numbers(e, "data-x", "data-y") for e in d.groups["connector-bridge"] if d.visible(e) and len(e)]
    for key, points in routes.items():
        distance = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in itertools.pairwise(points))
        length += distance
        e = elements[key]
        baseline = max(abs(points[0][0] - points[-1][0]) + abs(points[0][1] - points[-1][1]),
                       min(cards[e.get(k)].w + cards[e.get(k)].h for k in ("data-from", "data-to")))
        detours.append(round(distance / baseline, 4))
    for (first, points), (second, others) in itertools.combinations(routes.items(), 2):
        related = {elements[first].get(k) for k in ("data-from", "data-to")} & {
            elements[second].get(k) for k in ("data-from", "data-to")}
        for (a, b), (c, e) in itertools.product(itertools.pairwise(points), itertools.pairwise(others)):
            av, cv = a[0] == b[0], c[0] == e[0]
            if av == cv:
                ax = 1 if av else 0
                if a[1 - ax] == c[1 - ax]:
                    common = max(0, min(max(a[ax], b[ax]), max(c[ax], e[ax])) -
                                 max(min(a[ax], b[ax]), min(c[ax], e[ax])))
                    shared += common
                    opposed += common if (a[ax] - b[ax]) * (c[ax] - e[ax]) < 0 else 0
            else:
                v, w, h, i = (a, b, c, e) if av else (c, e, a, b)
                if min(h[0], i[0]) < v[0] < max(h[0], i[0]) and min(v[1], w[1]) < h[1] < max(v[1], w[1]):
                    crossings += 1
                    require(related or any(abs(v[0] - x) <= .1 and abs(h[1] - y) <= .1 for x, y in bridges),
                            "Unrelated connectors cross without a bridge")
    p95 = sorted(detours)[math.ceil(.95 * len(detours)) - 1] if detours else 0
    return {"crossings": crossings / max(1, len(routes)), "shared-lanes": shared / max(1, length),
            "opposite-lanes": opposed / max(1, length), "route-detour": {"p95": p95, "maximum": max(detours, default=0)}}


def numeric_quality(d, cards, routes, elements, model, quality):
    gates = unique(quality["gates"], lambda g: g["name"])
    require(GATES <= gates.keys() and all(g["passed"] is True for g in gates.values()), "Missing or failed layout quality gate")
    require(0 <= number(quality["score"]) <= 100, "Invalid layout quality score")
    computed = route_quality(d, routes, elements, cards)
    density = {}
    titles = {}
    for key, card in cards.items():
        owned = [(t, b) for t, b in d.texts.items() if t.get("data-owner") == key]
        density[key] = sum(b.w * b.h for _, b in owned) / (card.w * card.h)
        sizes = [d.font_size(e) for t, _ in owned if t.get("data-role") == "card-title" for e in t.iter(SVG + "text")]
        require(sizes, f"Missing card title: {key}")
        titles[key] = min(sizes)
    occupancy = sum(b.w * b.h for b in cards.values()) / (d.canvas.w * d.canvas.h)
    scale = min(1, 1800 / d.canvas.w)
    computed["content-density"] = {"occupancy": occupancy, "maximumCard": max(density.values()),
                                   "maximumCardAspect": max(b.h / b.w for b in cards.values())}
    computed["fit-width-readability"] = {"title": min(titles.values()) * scale, "body": 14 * scale,
                                         "metadata": 11 * scale, "scale": scale}
    hero = max(titles, key=titles.get)
    agents = {c["id"] for c in model["components"] if c["kind"] == "agent"}
    emphasis = titles[hero] / max(1, *(size for key, size in titles.items() if key != hero)) if agents else 1
    computed["agent-emphasis"] = emphasis
    for gate, actual in computed.items():
        recorded = gates[gate]["actual"]
        values = [(v, recorded[k]) for k, v in actual.items()] if isinstance(actual, dict) else [(actual, recorded)]
        require(all(abs(v - number(r)) <= .001 for v, r in values), f"Layout quality {gate} differs from diagram")
    require(computed["crossings"] <= .35 and computed["shared-lanes"] <= .08 and computed["opposite-lanes"] <= .015,
            "Route crossing/shared/opposed lane budget exceeded")
    require(computed["route-detour"]["p95"] <= 3.5 and computed["route-detour"]["maximum"] <= 6, "Excessive route detours")
    require(.16 <= occupancy <= .72 and max(density.values()) <= .4801 and
            computed["content-density"]["maximumCardAspect"] <= 2.8001, "Card density or aspect budget exceeded")
    require(min(titles.values()) * scale >= 15 and 14 * scale >= 11 and 11 * scale >= 9, "Unreadable at preview width")
    require(not agents or (hero in agents and emphasis >= 1.15), "Missing primary agent emphasis")
    require(all(gates[k]["actual"] == [] for k in ("geometry-bounds-overlap", "style-conformance")),
            "Defects in reported layout gates")
    zones = quality["zones"]
    penalty = 8 if len(set(zones["evidencedBoundaries"])) >= 2 and not d.groups["zone"] else 0
    require(zones["penalty"] == penalty, "Incorrect zone penalty")
    score = max(0, 100 - computed["crossings"] * 24 - computed["shared-lanes"] * 40 -
                computed["opposite-lanes"] * 200 - max(0, computed["route-detour"]["p95"] - 1) * 3 -
                abs(occupancy - .38) * 18 - max(0, d.canvas.w / 1800 - 1) * 8 - penalty)
    require(abs(number(quality["score"]) - score) <= .002, "Candidate score differs from independent geometry")
    return computed


def architecture_view(d, model, quality, icons):
    components = unique(model["components"], lambda c: c["id"])
    nodes, cards = d.boxes("node")
    require(nodes.keys() == components.keys() and nodes, "Architecture does not cover every component exactly once")
    layers, bounds = d.boxes("semantic-layer", painted=False)
    containers, container_bounds = d.boxes("container")
    require(not layers.keys() & containers.keys() and layers.keys() <= {
        "users", "channels", "agent-platform", "data-integration", "governance", "monitoring"},
        "Unknown or duplicate semantic layer")
    layers.update(containers)
    bounds.update(container_bounds)
    for key, e in nodes.items():
        c = components[key]
        same_fields(e, c, {"data-component-kind": "kind", "data-parent": "layer", "data-build-owner": "buildOwner",
                           "data-implementation-status": "implementationStatus", "data-poc-scope": "pocScope",
                           "data-production-status": "productionStatus"})
        parent = c["layer"]
        require((c["kind"] != "actor" or parent == "users") and (c["kind"] != "channel" or parent == "channels"),
                f"Wrong semantic layer for {key}")
        outer, card = bounds[parent], cards[key]
        header = number(layers[parent].get("data-header-height", 24))
        require(header > 0 and card.x >= outer.x + 24 and card.y >= outer.y + header and
                card.x + card.w <= outer.x + outer.w - 24 and card.y + card.h <= outer.y + outer.h - 16,
                f"Component {key} outside parent bounds")
        members = unique((g for g in e.iter() if g.get("data-kind") == "member"), lambda g: g.get("data-name"))
        require(set(members) == set(c.get("members", [])) | set(c.get("inventoryNames", [])) and
                int(e.attrib["data-members-count"]) == len(members), f"Missing grouped member in {key}")
        for name, g in members.items():
            d.contains_words(g, name)
        card_icon(d, e, c, icons[key], True)
        owner = {"agent-builder": "Agent builder", "external-team": "External team", "unassigned": "Owner TBD"}
        production = {"ready": "Production ready", "requires-hardening": "Needs hardening", "gap": "Production gap"}
        d.contains_words(e, c.get("roleDescription"), c.get("hostingRuntime"), production.get(c.get("productionStatus")),
                         owner.get(c.get("buildOwner"), c.get("buildOwner")), "PoC " + c["pocScope"], "ID " + key)
    zone_elements, zones = d.boxes("zone")
    no_overlaps(zones, "deployment zones")
    for key, z in zone_elements.items():
        members = json.loads(z.attrib["data-components"])
        require(isinstance(members, list) and members and len(set(members)) == len(members) and set(members) <= cards.keys(),
                f"Unknown or duplicate zone member: {key}")
        for member, card in cards.items():
            require(card.inside(zones[key], 8) if member in members else not card.overlaps(zones[key]),
                    f"Component {member} inconsistent with zone {key}")
    reported_zones = unique(quality["zones"]["painted"], lambda z: z["id"])
    require(reported_zones.keys() == zones.keys() and all(
        reported_zones[key]["name"] == z.get("data-name") and
        reported_zones[key]["componentIds"] == json.loads(z.attrib["data-components"])
        for key, z in zone_elements.items()), "Painted deployment zones differ from manifest")

    expected = identified(model["relationships"], "relationship")
    coverage = unique(quality["relationshipCoverage"], lambda edge: edge["id"])
    evidence = unique(d.groups["connector"] + d.groups["control-annotation"], logical_id)
    require(evidence.keys() == expected.keys() == coverage.keys(), "Relationship coverage differs from model")
    routes = {}
    for key, e in evidence.items():
        edge, entry = expected[key], coverage[key]
        fields = {"data-from": "from", "data-to": "to", "data-label": "label", "data-style": "style",
                  "data-implementation-mode": "implementationMode", "data-relationship-type": "relationshipType"}
        same_fields(e, edge, fields)
        direction = edge.get("direction") or "unidirectional"
        require(all(entry.get(f) == edge.get(f) for f in fields.values()) and
                (entry.get("direction") or "unidirectional") == (e.get("data-direction") or "unidirectional") == direction and
                edge["implementationMode"] in MODES and edge["from"] in cards and edge["to"] in cards,
                f"Mismatch in relationship evidence: {key}")
        if e.get("data-kind") == "connector":
            require(entry["representation"] == "routed", f"Missing routed representation: {key}")
            points = routes[key] = d.arrow(e, direction == "bidirectional")
            check_pattern(d, e, "2 5" if edge["implementationMode"] in {"simulated", "manual", "deferred"} else
                          "none" if edge["style"] == "call" else "7 5")
            require(cards[edge["from"]].anchored(points[0]) and cards[edge["to"]].anchored(points[-1]),
                    f"Unanchored connector {key}")
        else:
            owner = d.ancestor(e, "node")
            require(owner is not None and logical_id(owner) == entry.get("owner") in (edge["from"], edge["to"]) and
                    entry.get("representation") == "scoped-control-annotation", f"Invalid scoped control {key}")
            d.contains_words(e, key, edge["label"], edge["style"], edge["implementationMode"],
                             edge["from"] + ("↔" if direction == "bidirectional" else "→") + edge["to"])
    check_positions(d, cards, routes, evidence, "node")
    labels, _ = label_checks(d, routes, cards, "connector-label")
    for key, e in labels.items():
        edge = expected[key]
        d.contains_words(e, edge["label"], edge["implementationMode"] if edge["implementationMode"] != "real" else None)
    metrics = numeric_quality(d, cards, routes, evidence, model, quality)
    require(next(g for g in quality["gates"] if g["name"] == "relationship-coverage")["actual"] ==
            {"expected": len(expected), "represented": len(evidence)}, "Wrong relationship counts in quality gate")
    return metrics


def sequence_view(d, model, quality, icons):
    expected = identified(model["sequence"], "sequence")
    components = {c["id"]: c for c in model["components"]}
    used = {edge[k] for edge in expected.values() for k in ("from", "to")}
    participants = model.get("sequenceParticipants")
    participants = ([p.get("componentId", p.get("id")) if isinstance(p, dict) else p for p in participants]
                    if participants is not None else [c for c in components if c in used])
    lines, cards = d.boxes("lifeline")
    require(len(set(participants)) == len(participants) and 2 <= len(participants) <= 8 and
            used <= lines.keys() <= components.keys() and participants == quality["participantIds"] and
            sorted(cards, key=lambda k: cards[k].x) == participants, "Sequence lifeline coverage or order differs")
    ranges = {}
    for key, header in lines.items():
        card_icon(d, header, components[key], icons[key], False)
        line = header.find(SVG + "line[@data-kind='lifeline-line']")
        require(line is not None and d.painted(line, "stroke"), f"Missing painted lifeline: {key}")
        x1, x2, y1, y2 = numbers(line, "x1", "x2", "y1", "y2")
        box = cards[key]
        center = box.x + box.w / 2
        require(max(abs(x1 - center), abs(x2 - center), abs(y1 - box.y - box.h)) <= 1 and
                y1 < y2 <= d.canvas.y + d.canvas.h - 4, f"Lifeline geometry differs from header {key}")
        ranges[key] = (center, y1, y2)
    evidence = unique(d.groups["message"], logical_id)
    require(list(evidence) == list(expected), "Sequence occurrences/order differ from model")
    coverage = unique(quality["messageCoverage"], lambda c: c["id"])
    require(list(coverage) == list(expected), "Missing ordered sequence coverage evidence")
    routes = {}
    last_y = -math.inf
    for i, (key, edge) in enumerate(expected.items(), 1):
        order = edge.get("order", i)
        e, recorded = evidence[key], coverage[key]
        fields = {"data-from": "from", "data-to": "to", "data-label": "label", "data-type": "type",
                  "data-implementation-mode": "implementationMode", "data-condition": "condition",
                  "data-relationship-id": "relationshipId"}
        same_fields(e, edge, fields)
        require(edge["implementationMode"] in MODES and int(e.attrib["data-order"]) == recorded["order"] == order and
                int(e.attrib["data-occurrence"]) == recorded["occurrence"] == i and
                json.loads(e.attrib["data-action-control"]) == edge.get("actionControl") == recorded.get("actionControl") and
                all(recorded.get(f) == edge.get(f) for f in fields.values() if f != "label"),
                f"Wrong sequence evidence: {key}")
        points = routes[key] = d.arrow(e)
        check_pattern(d, e, "2 5" if edge["implementationMode"] in {"simulated", "manual", "deferred"} else
                      "7 5" if edge["type"] == "response" else "none")
        for endpoint, point in ((edge["from"], points[0]), (edge["to"], points[-1])):
            x, y1, y2 = ranges[endpoint]
            require(abs(x - point[0]) <= 1 and y1 <= point[1] <= y2, f"Message {key} not anchored to {endpoint}")
        require(points[0][1] > last_y, f"Sequence message {key} appears out of visual order")
        last_y = points[-1][1]
        if edge["from"] == edge["to"]:
            require(len(points) >= 4 and last_y > points[0][1], f"Collapsed self-message {key}")
        marker = [s for s in e if s.get("data-kind") == "step-marker"]
        require(len(marker) == 1 and d.words(marker[0]) == str(order), f"Missing visible order on {key}")
    check_positions(d, cards, routes, evidence, "lifeline")
    labels, label_bounds = label_checks(d, routes, cards, "message-label")
    for key, label in labels.items():
        edge = expected[key]
        d.contains_words(label, edge["label"], "simulat" if edge["implementationMode"] == "simulated" else None)
        if edge.get("condition") and edge["condition"] not in (edge.get("fragment") or ""):
            d.contains_words(label, edge["condition"])
    phases = [(name, list(items)) for name, items in itertools.groupby(expected.values(), lambda m: m.get("phase") or "Interaction")]
    phase_elements, phase_boxes = d.boxes("phase")
    require(len(phases) == len(phase_elements) == quality["phaseCount"] and quality["fullWidthSingleMessagePanels"] == 0 and
            quality["compactPhaseCount"] == sum(len(items) == 1 for _, items in phases), "Sequence phase evidence differs")
    fragments = []
    for (name, items), e in zip(phases, phase_elements.values()):
        group_id = logical_id(e)
        require(int(e.attrib["data-message-count"]) == len(items) and
                (len(items) != 1 or e.get("data-treatment") == "compact-label"), "Malformed sequence phase treatment")
        heading = " ".join(d.words(t) for t in d.texts if t.get("data-owner") == group_id)
        require(compact(name) in compact(heading), f"Missing visible phase {name!r}")
        fragments.extend(fragment for fragment, _ in itertools.groupby(items, lambda m: m.get("fragment")) if fragment)
    fragment_elements, fragment_boxes = d.boxes("fragment")
    require(len(fragments) == len(fragment_elements), "Sequence fragment coverage differs")
    for name, e in zip(fragments, fragment_elements.values()):
        d.contains_words(e, name)
    for key, box in {**phase_boxes, **fragment_boxes}.items():
        headings = [b for t, b in d.texts.items() if t.get("data-owner") == key]
        require(headings and all(b.inside(box) for b in headings), f"Sequence heading outside {key}")
        row = Box(box.x, box.y, box.w, max(t.y + t.h for t in headings) + 4 - box.y)
        require(not any(row.overlaps(b) for b in label_bounds.values()) and not any(
                row.overlaps(b) for t, b in d.texts.items() if t.get("data-owner") != key) and not any(
                row.hit(a, b, 0) for points in routes.values() for a, b in itertools.pairwise(points)),
                f"Reserved heading overlaps sequence content: {key}")


class Preview(HTMLParser):
    """Parse only the static HTML subset used by the renderer; never navigate or fetch."""

    tags = set("""html head meta title style body header nav main section h1 h2 h3 h4 article p span div
        a strong em small ol ul li figure figcaption img label input details summary table thead tbody tr th
        td br hr footer aside b i code dl dt dd""".split())
    void = {"img", "meta", "input", "br", "hr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.ids = set()
        self.targets = set()
        self.images = {}
        self.links = defaultdict(set)
        self.figures = set()
        self.csp = []
        self.title = []
        self.content = defaultdict(list)

    def handle_starttag(self, tag, attrs):
        require(tag in self.tags, f"Non-static/unsupported preview element: {tag}")
        attrs_dict = {k: v or "" for k, v in attrs}
        require(len(attrs_dict) == len(attrs), "Duplicate preview attribute")
        figure = self.stack[-1][1] if self.stack else None
        for k, v in attrs_dict.items():
            require(not k.startswith("on") and k not in {"srcdoc", "srcset", "formaction", "action", "ping", "background",
                                                          "poster", "manifest", "data", "xlink:href"},
                    f"Active or additional resource attribute: {k}")
            if k in {"href", "src"}:
                require((tag, k) in {("a", "href"), ("img", "src")}, "Unsupported preview resource")
            if k == "id":
                require(v and v not in self.ids, f"Duplicate or empty preview id {v!r}")
                self.ids.add(v)
            if k in {"for", "aria-describedby", "aria-labelledby"}:
                self.targets.update(v.split())
            if k == "style":
                css(v)
        if tag == "meta" and "http-equiv" in attrs_dict:
            require(attrs_dict["http-equiv"].lower() == "content-security-policy", "Active preview meta directive")
            self.csp.append(attrs_dict.get("content", ""))
        if tag == "input":
            require(attrs_dict.get("type") in {"radio", "checkbox"}, "Non-static preview input")
        if tag == "figure":
            figure = attrs_dict.get("id")
            require(figure and figure not in self.figures, "Missing or duplicate preview figure")
            self.figures.add(figure)
        if tag == "a":
            href = attrs_dict.get("href", "")
            if href.startswith("#"):
                self.targets.add(href[1:])
            else:
                self.links[figure].add(href.removeprefix("./"))
        if tag == "img":
            require(figure and figure not in self.images and attrs_dict.get("alt", "").strip(), "Missing figure or alt text")
            self.images[figure] = attrs_dict
        if tag not in self.void:
            section = attrs_dict.get("id") if tag == "section" else self.stack[-1][2] if self.stack else None
            self.stack.append((tag, figure, section))

    def handle_endtag(self, tag):
        require(self.stack and self.stack[-1][0] == tag, f"Unbalanced preview </{tag}>")
        self.stack.pop()

    def handle_data(self, data):
        if self.stack:
            if self.stack[-1][0] == "style":
                css(data)
            if self.stack[-1][0] == "title":
                self.title.append(data)
            if self.stack[-1][2] and data.strip():
                self.content[self.stack[-1][2]].append(data.strip())


def review(root, model, diagrams, icons):
    slug = model["scenarioSlug"]
    html = Preview()
    html.feed(text_file(root, "preview.html"))
    html.close()
    require(not html.stack and compact(model["title"]) in compact("".join(html.title)), "Missing or incomplete review title")
    require(html.targets <= html.ids, f"Broken preview fragment/label references: {sorted(html.targets - html.ids)}")
    require(len(html.csp) == 1, "Missing review CSP")
    directives = {}
    for directive in filter(None, map(str.strip, html.csp[0].lower().split(";"))):
        name, *values = directive.split()
        require(name not in directives, "Duplicate CSP directive")
        directives[name] = set(values)
    require(directives.get("default-src") == {"'none'"} and directives.get("script-src", {"'none'"}) == {"'none'"} and
            directives.get("img-src", set()) <= {"'self'", "file:", "data:"} and
            directives.get("img-src", set()) & {"'self'", "file:"} and
            "'unsafe-inline'" in directives.get("style-src", set()) <= {"'unsafe-inline'", "'self'"} and
            all(values == {"'none'"} for name, values in directives.items() if name not in
                {"default-src", "img-src", "style-src"}), "Permissive review CSP")
    ids = ("business", "architecture", "sequence")
    require(html.figures == set(ids) == html.images.keys(), "Preview requires three distinct diagram figures")
    required = {f"Design_{slug}.drawio"}
    optional = set()
    for figure, d in zip(ids, diagrams):
        svg, mmd, png = d.path, d.path[:-3] + "mmd", d.path[:-3] + "png"
        image = html.images[figure]
        require(image.get("src", "").removeprefix("./") == svg, f"Preview does not display {svg}")
        if "width" in image or "height" in image:
            require((number(image["width"]), number(image["height"])) == (d.canvas.w, d.canvas.h),
                    f"Preview dimensions differ for {svg}")
        require({svg, mmd} <= html.links[figure], f"Missing SVG or editable source link for {figure}")
        required.update({svg, mmd})
        optional.add(png)
    links = set().union(*html.links.values())
    require(required <= links <= required | optional, "Review has missing, external or unexpected file links")
    for name in links:
        path = root / name
        require(path.resolve().parent == root and path.is_file() and not path.is_symlink() and path.stat().st_size,
                f"Unresolved preview file: {name}")
    reference = compact(" ".join(html.content["reference"]))
    for c in model["components"]:
        require(all(compact(s) in reference for s in (c["id"], c["name"], c.get("productService", ""))),
                f"Component {c['id']} missing from preview index")
    for edge in model["relationships"]:
        require(compact(edge["label"]) in reference, "Relationship missing from preview index")
    disclosure = compact(" ".join(html.content["artwork-disclosure"]))
    for row in icons.values():
        if not row["verified"]:
            require(all(compact(row[k]) in disclosure for k in ("displayName", "component", "reason")),
                    "Preview lacks product artwork fallback disclosure")
    # Bind source downloads to their upstream report. Full semantic equivalence belongs to the source stage.
    drawio = xml(text_file(root, f"Design_{slug}.drawio"))
    require(drawio.tag == "mxfile" and [p.get("name") for p in drawio.findall("diagram")] ==
            ["Business Architecture", "Engineering Architecture", "Sequence Diagram"], "Missing editable Draw.io pages")
    for prefix in ("BA", "SA", "SD"):
        source = text_file(root, f"{prefix}_{slug}.mmd").splitlines()
        require(len(source) > 1 and source[0].strip() == ("sequenceDiagram" if prefix == "SD" else "flowchart LR"),
                f"Wrong editable Mermaid source: {prefix}")
    report = json.loads(text_file(root, "source-report.json"))
    entries = unique(report["sources"].values(), lambda e: e["path"])
    require(report["validation"] == "passed" and report["scenarioSlug"] == slug and
            entries.keys() == {name for name in links if name.endswith((".drawio", ".mmd"))},
            "Editable source report differs from preview")
    for name, entry in entries.items():
        payload = (root / name).read_bytes()
        require(hashlib.sha256(payload).hexdigest() == entry["sha256"] and len(payload) == entry["bytes"],
                f"Editable source digest differs: {name}")
    return {"figures": list(ids), "localFiles": sorted(links)}


def check_candidate(root: Path, model: dict) -> dict:
    """Validate candidate files against the caller's canonical model, without writing or rendering."""
    try:
        root = root.resolve(strict=True)
        slug = model["scenarioSlug"]
        require(isinstance(slug, str) and re.fullmatch(r"[A-Za-z0-9_]+", slug), "Invalid scenario slug")
        diagrams = []
        for prefix in ("BA", "SA", "SD"):
            name = f"{prefix}_{slug}.svg"
            diagrams.append(Diagram(name, text_file(root, name)))
        ba, sa, sd = diagrams
        manifest = json.loads(text_file(root, "diagram-manifest.json"))
        require(manifest["scenarioSlug"] == slug and manifest["htmlPreview"] == "preview.html" and
                [manifest[k] for k in ("businessArchitecture", "solutionArchitecture", "sequenceDiagram")] ==
                [d.path for d in diagrams] and manifest["editableSources"] ==
                {"validation": "passed", "sources": True, "report": "source-report.json"},
                "Wrong or nonportable candidate manifest")
        quality = manifest["layoutQuality"]
        for q in (quality, quality["business"], quality["sequence"]):
            require(q.get("validation") == "passed" and q.get("issues") == [], "Failed or missing quality evidence")
        require(all(quality[k]["styleConformance"] == "passed" for k in ("business", "sequence")), "Failed style report")
        require(quality["dimensions"] == {"width": sa.canvas.w, "height": sa.canvas.h}, "Layout dimensions differ")
        icons = icon_index(model, manifest)
        business_view(ba, model, quality["business"])
        metrics = architecture_view(sa, model, quality, icons)
        sequence_view(sd, model, quality["sequence"], icons)
        for d in (sa, sd):
            if any(not row["verified"] for row in icons.values()):
                d.contains_words(d.groups["legend"][0], "Generic component")
        preview = review(root, model, diagrams, icons)
        return {"validation": "passed", "scope": "static candidate only", "issues": [], "layoutMetrics": metrics,
                "diagrams": {d.path: {"width": d.canvas.w, "height": d.canvas.h,
                                      "textBoxes": len(d.texts)} for d in diagrams},
                "preview": preview, "browserInspection": "not observed", "visualReview": "not observed",
                "rasterValidation": "not performed"}
    except (OSError, ET.ParseError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(f"Malformed or missing candidate evidence: {exc}") from exc
