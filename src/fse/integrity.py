"""Read-only checks for packaged and host-installed research instructions."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path


def skill_report(root: Path) -> dict:
    expected = json.loads(Path(__file__).with_name("skill_manifest.json").read_text(encoding="utf-8"))
    reference = Path(sys.prefix) / "share/fse/skills"
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "src/fse/integrity.py").is_file() and (checkout / "skills/fse/SKILL.md").is_file():
        reference = checkout / "skills"
    project = root / ".agents/skills"

    def audit(directory: Path) -> dict:
        missing, changed = [], []
        for name, digest in expected.items():
            path = directory / name
            try:
                if not path.is_file() or path.stat().st_size > 1_048_576:
                    missing.append(name)
                    continue
                data = path.read_bytes().replace(b"\r\n", b"\n")
            except OSError:
                missing.append(name)
                continue
            if hashlib.sha256(data).hexdigest() != digest:
                changed.append(name)
        return {"valid": not (missing or changed), "missing": missing, "changed": changed}

    return {"files": len(expected), "distribution": audit(reference), "project": audit(project),
            "manifest_sha256": hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()}
