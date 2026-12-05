"""Export an allowlisted source tree and build the public online Windows installer."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
PACKAGING = ROOT / "packaging/github"
VERSION = "0.4.0-preview.4"
OUTPUT = ROOT / "dist/github" / ("v" + VERSION)
KEY_PATTERNS = [
    rb"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{22,}",
    rb"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}",
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    rb"AQAAANCMnd8BFdERjHoAwE_?/",
    rb"""["'](?:key_dpapi|api_key|access_token)["']\s*:\s*["'][A-Za-z0-9+/=_-]{20,}["']""",
    rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
]


def check_file(path):
    raw = path.read_bytes()
    for data in (raw, raw.replace(b"\x00", b"")):
        if any(re.search(pattern, data) for pattern in KEY_PATTERNS):
            raise ValueError(f"Potential credential in {path.name}")


def export_file(source, destination):
    if not source.resolve().is_relative_to(ROOT) or source.is_symlink() or not source.is_file():
        raise ValueError(f"Invalid release source: {source.name}")
    check_file(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", help="Path to Inno Setup 6 or newer")
    args = parser.parse_args()
    compiler = args.iscc or shutil.which("ISCC") or str(Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6/ISCC.exe")
    if not Path(compiler).is_file():
        raise SystemExit("Install Inno Setup, or pass --iscc PATH.")
    output = OUTPUT
    output.mkdir(parents=True, exist_ok=True)
    source = output / "source"
    with tempfile.TemporaryDirectory(dir=output) as temporary:
        work = Path(temporary)
        staging = work / "source"
        files = (PACKAGING / "public-files.txt").read_text("utf-8").splitlines()
        for name in files:
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                raise ValueError(f"Invalid manifest entry: {name}")
            export_file(ROOT / relative, staging / relative)
        export_file(PACKAGING / "README-public.md", staging / "README.md")
        export_file(PACKAGING / "Start-Studio.ps1", staging / "Start-Studio.ps1")
        ui = (ROOT / "requirements-desktop.txt").read_text().splitlines()
        (staging / "requirements-ui.txt").write_text("\n".join(line for line in ui if not line.startswith("pyinstaller==")) + "\n", encoding="ascii")
        (staging / "package.json").write_text(json.dumps({"application": "hardware-studio", "version": VERSION, "edition": "arduino", "default_framework": "arduino"}, indent=2) + "\n", encoding="ascii")
        rows = []
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(staging)
            if relative.parts[0] in {"tests", "packaging", ".gitignore", "requirements-desktop.txt"}:
                continue
            dest = str(Path("{app}") / relative.parent)
            rows.append(f'Source: "{path}"; DestDir: "{dest}"; Flags: ignoreversion')
        include = work / "files.iss"
        include.write_text("\n".join(rows) + "\n", encoding="utf-8-sig")
        subprocess.run([compiler, "/Qp", f"/DPayloadRoot={staging}", f"/DFileList={include}",
                        f"/DReleaseOutput={work}", f"/DReleaseVersion={VERSION}", str(PACKAGING / "online.iss")], check=True)
        binary = next(work.glob("*-Setup.exe"))
        with binary.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if source.exists():
            # Never merge an old source export (possibly containing user data) into a release.
            raise SystemExit(f"Source export already exists. Move it aside before rebuilding: {source}")
        staging.replace(source)
        binary.replace(output / binary.name)
        (output / "SHA256SUMS.txt").write_text(f"{digest}  {binary.name}\n", encoding="ascii")
    print(f"Built {VERSION}: {len(rows)} installer payload files, SHA-256 {digest}")


if __name__ == "__main__":
    main()
