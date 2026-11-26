#!/usr/bin/env python3
"""Deterministically import verified S6-Kite1 (木鸢一号) simulation assets into nerv-assets.

Copies unmodified MuJoCo MJCF (`mujoco/kite1`), ROS 2 URDF (`urdf/`), and meter-scaled STL
meshes (zero symlinks, zero hardcoded user paths), then writes a sorted SHA-256 provenance
manifest (`UPSTREAM.json`).

Usage:
    python robots/kite1/import_kite1.py --source <path-to-S6-Kite1-simulation-dir>
    python robots/kite1/import_kite1.py --verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
UPSTREAM_MANIFEST = HERE / "UPSTREAM.json"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def import_assets(source_dir: Path) -> dict:
    src_mj = source_dir / "mujoco" / "kite1"
    src_urdf = source_dir / "urdf"
    src_manifest = source_dir / "manifest.json"
    if not (src_mj / "model.xml").is_file():
        raise FileNotFoundError(f"Missing MuJoCo model: {src_mj / 'model.xml'}")
    if not (src_urdf / "kite1.urdf").is_file():
        raise FileNotFoundError(f"Missing URDF model: {src_urdf / 'kite1.urdf'}")

    dst_mj = HERE / "mujoco" / "kite1"
    dst_urdf = HERE / "urdf"
    for d in (dst_mj, dst_urdf):
        if d.exists():
            shutil.rmtree(d)
    shutil.copytree(src_mj, dst_mj, symlinks=False)
    shutil.copytree(src_urdf, dst_urdf, symlinks=False)

    files = []
    for p in sorted(list(dst_mj.rglob("*")) + list(dst_urdf.rglob("*"))):
        if p.is_file():
            files.append(
                {
                    "path": str(p.relative_to(HERE)).replace("\\", "/"),
                    "bytes": p.stat().st_size,
                    "sha256": _sha256(p),
                }
            )

    source_meta = {}
    if src_manifest.is_file():
        raw = json.loads(src_manifest.read_text(encoding="utf-8"))
        source_meta = {
            "schema_version": raw.get("schema_version", "1.0.0"),
            "total_mass_kg": raw.get("total_mass_kg"),
            "max_thrust_per_rotor_n": raw.get("max_thrust_per_rotor_n"),
        }

    manifest = {
        "schema_version": 1,
        "robot": "kite1",
        "origin": "First-party single-source CadQuery 2.8.0 parametric design (S6-Kite1 / 木鸢一号)",
        "license": "MIT",
        "source_metadata": source_meta,
        "files": files,
    }
    UPSTREAM_MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"imported_files": len(files), "manifest": str(UPSTREAM_MANIFEST)}


def verify_assets() -> dict:
    if not UPSTREAM_MANIFEST.is_file():
        raise FileNotFoundError(f"Missing manifest: {UPSTREAM_MANIFEST}")
    manifest = json.loads(UPSTREAM_MANIFEST.read_text(encoding="utf-8"))
    checked = 0
    for entry in manifest.get("files", []):
        p = HERE / entry["path"]
        if not p.is_file() or p.is_symlink():
            raise AssertionError(f"Missing or symlinked kite1 asset: {p}")
        got = _sha256(p)
        if got != entry["sha256"]:
            raise AssertionError(f"SHA-256 mismatch for {entry['path']}: {got} != {entry['sha256']}")
        checked += 1
    assert checked >= 15, f"Expected >=15 imported kite1 files, got {checked}"
    return {"robot": "kite1", "verified_files": checked, "ok": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=None, help="Path to S6-Kite1 01-硬件与研发/simulation directory")
    parser.add_argument("--verify", action="store_true", help="Verify imported files against UPSTREAM.json")
    args = parser.parse_args(argv)
    if args.source is not None:
        print(json.dumps(import_assets(args.source), indent=2))
    if args.verify or args.source is None:
        print(json.dumps(verify_assets(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
