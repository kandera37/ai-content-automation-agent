"""Allowlisted publication gate; reports paths/categories, never matched secrets."""

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "private_key": r"-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----",
    "credential": r"(?:sk-[A-Za-z0-9_-]{20,}|gyw-sk-[A-Za-z0-9_-]{20,}|qx_[A-Za-z0-9_-]{20,}|\d{8,12}:[A-Za-z0-9_-]{30,})",
    "personal_path": r"[A-Z]:[\\/]Users[\\/]",
}


def check():
    allowed = set(
        json.loads((ROOT / "publication_manifest.json").read_text(encoding="utf-8"))
    )
    try:
        top = (
            subprocess.check_output(
                ["git", "rev-parse", "--show-toplevel"],
                cwd=ROOT,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )
        if Path(top).resolve() != ROOT.resolve():
            raise ValueError("not this repo")
        tracked = (
            subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
            .decode()
            .split("\0")
        )
        files = {p for p in tracked if p}
    except (subprocess.CalledProcessError, ValueError):
        files = allowed
    issues = [(name, "manifest_entry_not_tracked") for name in sorted(allowed - files)]
    for name in sorted(files):
        if name not in allowed:
            issues.append((name, "not_allowlisted"))
            continue
        path = ROOT / name
        if not path.is_file():
            issues.append((name, "missing"))
            continue
        if path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
            from PIL import Image

            with Image.open(path) as image:
                safe_metadata = {
                    "dpi",
                    "jfif",
                    "jfif_version",
                    "jfif_unit",
                    "jfif_density",
                }
                if image.getexif() or any(k not in safe_metadata for k in image.info):
                    issues.append((name, "unexpected_image_metadata"))
            continue
        text = path.read_text(encoding="utf-8")
        for label, pattern in PATTERNS.items():
            if re.search(pattern, text):
                issues.append((name, label))
    if issues:
        print(json.dumps({"passed": False, "issues": issues}))
        raise SystemExit(1)
    print(json.dumps({"passed": True, "tracked_or_allowlisted_files": len(files)}))


if __name__ == "__main__":
    check()
