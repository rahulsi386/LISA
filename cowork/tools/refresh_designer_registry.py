"""Maintainer-only: match current official downloads to read-only upstream reference artwork."""

import io
import json
import sys
import zipfile

from designer_package import DESIGNER, SOURCE

sys.dont_write_bytecode = True  # Never create __pycache__ in the editable release.
sys.path.insert(0, str(DESIGNER / "scripts"))
from designer_icons import ICON_LIMIT, PACK_LIMIT, digest, download

RESOURCES = SOURCE / "resources"
LOCK = DESIGNER / "resources/icon-lock.json"


def refresh():
    manifest = json.loads((RESOURCES / "icon-manifest.json").read_bytes())
    packs = {}
    records = []
    for asset in manifest["icons"]:
        record = {"key": asset["key"], "displayName": asset.get("displayName", asset["key"])}
        records.append(record)
        if not asset["official"]:
            continue
        pack = manifest["packs"][asset["sourcePack"]]
        url = asset.get("sourceUrl") or pack["downloadUrl"]
        url = url.replace("github.com/microsoft/fabric-samples/blob/",
                          "raw.githubusercontent.com/microsoft/fabric-samples/")
        reference = (RESOURCES / asset["file"]).read_bytes()
        media_type = "image/png" if asset["file"].endswith(".png") else "image/svg+xml"
        def comparable(b):
            # A text-mode Git checkout may have normalized line endings. Pin the vendor bytes.
            return digest(b.replace(b"\r\n", b"\n") if media_type == "image/svg+xml" else b)

        if url.endswith(".zip"):
            if url not in packs:
                raw = download(url, PACK_LIMIT)
                entries = {}
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    for info in archive.infolist():
                        if info.filename.lower().endswith(".svg") and info.file_size <= ICON_LIMIT:
                            data = archive.read(info)
                            entries.setdefault(comparable(data), (info.filename, digest(data)))
                packs[url] = digest(raw), entries
            pack_hash, entries = packs[url]
            member, sha = entries[comparable(reference)]
            record.update(member=member, packSha256=pack_hash)
        else:
            data = download(url, ICON_LIMIT)
            if comparable(data) != comparable(reference):
                raise ValueError(f"Official artwork changed: {asset['key']}")
            sha = digest(data)
        record.update(sourceUrl=url, terms=pack["sourcePage"], sha256=sha, mediaType=media_type)
    lock = {"schemaVersion": 1, "aliases": manifest["aliases"], "icons": records}
    LOCK.write_text(json.dumps(lock, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    refresh()
