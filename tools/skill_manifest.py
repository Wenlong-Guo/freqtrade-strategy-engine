"""Rebuild the public skill inventory from the reviewed sources."""
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build():
    skills = ROOT / "skills"
    return {p.relative_to(skills).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in sorted(skills.rglob("*.md"))}


if __name__ == "__main__":
    (ROOT / "src/fse/skill_manifest.json").write_text(
        json.dumps(build(), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
