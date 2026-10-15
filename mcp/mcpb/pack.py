"""MCPB is a ZIP; normalize order, timestamps, modes and SBOM metadata."""
import json
import sys
import uuid
import zipfile
from pathlib import Path

root, target = Path(sys.argv[1]), Path(sys.argv[2])
sbom = json.loads((root / "sbom.json").read_text())
sbom.get("metadata", {}).pop("timestamp", None)
sbom["serialNumber"] = "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL,
                                                  (root / "package-lock.json").read_text()))
(root / "sbom.json").write_text(json.dumps(sbom, sort_keys=True, indent=2) + "\n")
with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink() or ".bin" in path.parts:
            continue
        info = zipfile.ZipInfo(path.relative_to(root).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
        info.external_attr = 0o100644 << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        bundle.writestr(info, path.read_bytes())
with zipfile.ZipFile(target) as bundle:
    assert bundle.testzip() is None
    assert {"manifest.json", "index.mjs", "package-lock.json", "sbom.json"} <= set(bundle.namelist())
