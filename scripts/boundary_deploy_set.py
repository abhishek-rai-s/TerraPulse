#!/usr/bin/env python3
"""Assemble the administrative-boundary files to deploy, and nothing else.

Copies the active archive, its sub-district names file and its manifest (plus, with
--rollback VERSION, one older archive set) into <out>/boundaries/, laid out exactly as the
app expects under DATA_DIR. Excluded by construction: data/boundaries/cache/, test-builds/,
*.partial files, other archives, and the source GeoPackages (those stay on the backend's
data volume, where terrapulse.boundaries reads them for AOI and report names).

usage: python scripts/boundary_deploy_set.py --out DIR [--rollback VERSION] [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from terrapulse.boundary_tiles import VERSION_PATTERN, active_manifest  # noqa: E402
from build_boundary_tiles import BOUNDARY_DIR  # noqa: E402  (same DATA_DIR resolution as the app)


class DeployError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(8 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def version_files(boundary_dir: Path, version: str) -> list[tuple[Path, str]]:
    """(source path, path relative to boundaries/) for one archive version."""
    if not VERSION_PATTERN.fullmatch(version):
        raise DeployError(f"Invalid version {version!r}")
    saved = boundary_dir / "manifests" / f"{version}.json"
    if not saved.is_file():
        raise DeployError(f"No saved manifest for {version} ({saved})")
    manifest = json.loads(saved.read_text(encoding="utf-8"))
    if manifest.get("version") != version or manifest.get("archive") != f"{version}.pmtiles":
        raise DeployError(f"{saved.name} does not describe {version}")
    files = [(saved, f"manifests/{version}.json"), (boundary_dir / "tiles" / manifest["archive"], f"tiles/{manifest['archive']}")]
    if manifest.get("parent_names"):
        files.append((boundary_dir / "tiles" / manifest["parent_names"], f"tiles/{manifest['parent_names']}"))
    for path, _ in files:
        if not path.is_file():
            raise DeployError(f"Missing {path}")
    return files


def plan(boundary_dir: Path, rollback: str | None) -> tuple[str, list[tuple[Path, str]]]:
    active = json.loads((boundary_dir / "manifest.json").read_text(encoding="utf-8"))
    version = active["version"]
    files = [(boundary_dir / "manifest.json", "manifest.json"), *version_files(boundary_dir, version)]
    if rollback:
        if rollback == version:
            raise DeployError("--rollback must be a different version from the active one")
        files += version_files(boundary_dir, rollback)
    return version, files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, type=Path, help="output DATA_DIR (must not exist or be empty)")
    parser.add_argument("--rollback", metavar="VERSION", help="also include this saved version for rollback")
    parser.add_argument("--dry-run", action="store_true", help="list the files and total size only")
    args = parser.parse_args()
    try:
        version, files = plan(BOUNDARY_DIR, args.rollback)
        total = sum(path.stat().st_size for path, _ in files)
        for path, rel in files:
            print(f"{path.stat().st_size:>14,}  boundaries/{rel}")
        print(f"{total:>14,}  total ({len(files)} files); active {version}" + (f", rollback {args.rollback}" if args.rollback else ""))
        if args.dry_run:
            return 0
        out = args.out.resolve()
        if out.exists() and any(out.iterdir()):
            raise DeployError(f"{out} is not empty; choose a new folder")
        if out == BOUNDARY_DIR.parent.resolve() or BOUNDARY_DIR.resolve() in out.parents or out in BOUNDARY_DIR.resolve().parents:
            raise DeployError("--out must be outside the app's data folder")
        for path, rel in files:
            target = out / "boundaries" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            if sha256(target) != sha256(path):
                raise DeployError(f"Copy of {path.name} does not match the original")
        served = active_manifest(out)   # the app's own validation, against the copied set
        print(f"Verified: {out / 'boundaries'} serves {served['version']} ({served['url']})")
    except (DeployError, OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
