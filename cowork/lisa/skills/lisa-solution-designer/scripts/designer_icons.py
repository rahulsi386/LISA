"""Resolve selected, pinned public assets. No request URLs come from project data."""

import hashlib
import http.client
import io
import os
import re
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path


HOSTS = {
    "learn.microsoft.com", "static2.sharepointonline.com", "download.microsoft.com",
    "arch-center.azureedge.net", "raw.githubusercontent.com", "res-1.cdn.office.net",
}
PACK_LIMIT = 40_000_000
ICON_LIMIT = 1_000_000


class ArtworkUnavailable(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _public_url(url):
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme != "https" or parts.hostname not in HOSTS or parts.port not in (443, None)
            or parts.username is not None or parts.password is not None or parts.fragment
            or parts.query not in ("", "view=o365-worldwide")):
        raise ArtworkUnavailable("source not allowed")
    return url


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _public_url(newurl))


def download(url, limit):
    request = urllib.request.Request(_public_url(url), headers={"User-Agent": "LISA-Cowork-Designer"})
    try:
        with urllib.request.build_opener(_PublicRedirect()).open(request, timeout=10) as response:
            data = response.read(limit + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise ArtworkUnavailable("download unavailable") from exc
    if not data or len(data) > limit:
        raise ArtworkUnavailable("empty or oversized download")
    return data


def check_image(data, entry):
    if len(data) > ICON_LIMIT or digest(data) != entry["sha256"]:
        raise ArtworkUnavailable("asset digest mismatch")
    if entry["mediaType"] == "image/png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ArtworkUnavailable("invalid PNG")
        return
    if entry["mediaType"] != "image/svg+xml" or b"<!ENTITY" in data.upper():
        raise ArtworkUnavailable("unsupported SVG content")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ArtworkUnavailable("invalid SVG") from exc
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ArtworkUnavailable("invalid SVG root")
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1].lower() in {"script", "foreignobject", "iframe", "image", "animate", "set"}:
            raise ArtworkUnavailable("non-static SVG")
        for key, value in node.attrib.items():
            name = key.rsplit("}", 1)[-1].lower()
            if name.startswith("on") or (name in {"href", "src", "base"} and not value.startswith("#")):
                raise ArtworkUnavailable("external or active SVG content")
        for value in [node.text or "", *node.attrib.values()]:
            targets = re.findall(r"url\(([^)]*)\)", value, re.I)
            if "@import" in value.lower() or any(not t.strip().strip("\"'").startswith("#") for t in targets):
                raise ArtworkUnavailable("external SVG resource")


def resolve_icons(keys, registry, cache, fetch=download):
    """Return one renderer record per used key and the neutral fallback, never artwork in reports."""
    cache.mkdir(parents=True, exist_ok=True)
    if cache.resolve() != cache or cache.is_symlink():
        raise ValueError("Linked icon cache directory")
    definitions = {item["key"]: item for item in registry["icons"]}
    selected, packs = [], {}
    for key in sorted(set(keys) | {"generic-component"}):
        entry = definitions[key]
        record = {"key": key, "displayName": entry["displayName"], "file": None, "official": False}
        selected.append(record)
        if key == "generic-component":
            record["reason"] = "No verified product match"
            continue
        url = entry["sourceUrl"]
        record["sourceUrl"] = url
        name = entry["sha256"] + (".png" if entry["mediaType"] == "image/png" else ".svg")
        path = cache / name
        if path.resolve() != path or path.is_symlink():
            raise ValueError("Linked icon cache entry")
        try:
            data = path.read_bytes() if path.exists() and path.stat().st_size <= ICON_LIMIT else None
            if data is None or digest(data) != entry["sha256"]:
                if "member" in entry:
                    if url not in packs:
                        try:
                            raw = fetch(url, PACK_LIMIT)
                            if digest(raw) != entry["packSha256"]:
                                raise ArtworkUnavailable("archive digest mismatch")
                            packs[url] = zipfile.ZipFile(io.BytesIO(raw))
                        except (ArtworkUnavailable, zipfile.BadZipFile) as exc:
                            packs[url] = str(exc)
                    archive = packs[url]
                    if isinstance(archive, str):
                        raise ArtworkUnavailable(archive)
                    try:
                        member = archive.getinfo(entry["member"])
                        if member.file_size > ICON_LIMIT or member.is_dir():
                            raise ArtworkUnavailable("invalid archive member")
                        with archive.open(member) as handle:
                            data = handle.read(ICON_LIMIT + 1)
                    except (KeyError, zipfile.BadZipFile) as exc:
                        raise ArtworkUnavailable("missing or invalid archive member") from exc
                else:
                    data = fetch(url, ICON_LIMIT)
                check_image(data, entry)
                with tempfile.NamedTemporaryFile(dir=cache, delete=False) as handle:
                    temp = Path(handle.name)
                    handle.write(data)
                try:
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
            check_image(data, entry)
        except ArtworkUnavailable as exc:
            record["reason"] = str(exc)
            continue
        record.update(file=name, official=True, sha256=entry["sha256"], mediaType=entry["mediaType"])
    for archive in packs.values():
        if isinstance(archive, zipfile.ZipFile):
            archive.close()
    return {"aliases": registry["aliases"], "icons": selected}
