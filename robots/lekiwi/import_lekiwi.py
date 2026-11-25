#!/usr/bin/env python3
"""Deterministically import verified S2-LeKiwi robot simulation assets into nerv-assets.

Copies unmodified MuJoCo MJCF variants (`lekiwi_base`, `lekiwi_full`), ROS 2 URDFs,
ASCII STL meshes, and upstream Apache-2.0 license bytes (no symlinks), then writes a
sorted SHA-256 provenance manifest (`UPSTREAM.json`).

Usage:
    python robots/lekiwi/import_lekiwi.py --source <path-to-S2-LeKiwi-sim-models>
    python robots/lekiwi/import_lekiwi.py --verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
UPSTREAM_MANIFEST = HERE / "UPSTREAM.json"
LICENSE_FILE = HERE / "LICENSE"

UPSTREAM_REPOS = [
    {
        "name": "LeKiwi",
        "repository": "https://github.com/SIGRobotics-UIUC/LeKiwi",
        "commit": "efa608d7ee5a495a4803b1d28cd0c955b4f1e033",
        "license": "Apache-2.0",
    },
    {
        "name": "SO-ARM100",
        "repository": "https://github.com/TheRobotStudio/SO-ARM100",
        "commit": "7629d2ad9853d10fb903093a33ef6114099d97e5",
        "license": "Apache-2.0",
    },
]

COPY_SUBDIRS = (
    "mujoco/lekiwi_base",
    "mujoco/lekiwi_full",
    "urdf",
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def find_apache_license(source: Path) -> Path | None:
    """Locate the upstream Apache-2.0 license text relative to the source tree or sibling robots."""
    candidates = [
        source / "LICENSE",
        source / "LICENSE.txt",
        source.parent.parent
        / "官方源文件"
        / "LeKiwi"
        / "efa608d7ee5a495a4803b1d28cd0c955b4f1e033"
        / "LICENSE.txt",
        source.parent.parent
        / "官方依赖"
        / "SO-ARM100"
        / "7629d2ad9853d10fb903093a33ef6114099d97e5"
        / "LICENSE",
        HERE.parent / "so101" / "LICENSE",
    ]
    for cand in candidates:
        if cand.is_file() and not cand.is_symlink():
            return cand
    return None


def copy_tree_no_symlinks(src: Path, dst: Path) -> list[Path]:
    """Copy regular files deterministically from src into dst, rejecting any symlinks."""
    if dst.exists() or dst.is_symlink():
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        else:
            shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for item in sorted(src.rglob("*")):
        if item.is_symlink():
            raise RuntimeError(f"Refusing to import symlink: {item}")
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        if item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            if target.is_symlink():
                raise RuntimeError(f"Copied target unexpectedly became a symlink: {target}")
            copied.append(target)
    return copied


def import_assets(source: Path) -> dict:
    source = source.resolve()
    src_manifest_path = source / "manifest.json"
    if not src_manifest_path.is_file():
        raise FileNotFoundError(f"Expected S2-LeKiwi manifest.json in {source}")
    for rel_dir in COPY_SUBDIRS:
        if not (source / rel_dir).is_dir():
            raise FileNotFoundError(f"Missing required directory {rel_dir} in {source}")

    src_manifest = json.loads(src_manifest_path.read_text(encoding="utf-8"))

    lic = find_apache_license(source)
    if lic is None:
        raise FileNotFoundError("Could not locate upstream Apache-2.0 LICENSE file")
    shutil.copy2(lic, LICENSE_FILE)

    copied_files: list[Path] = [LICENSE_FILE]
    for rel_dir in COPY_SUBDIRS:
        copied_files.extend(copy_tree_no_symlinks(source / rel_dir, HERE / rel_dir))

    readme_text = (
        "# S2-LeKiwi Robot Simulation Assets\n\n"
        "Imported deterministically via `import_lekiwi.py` without modifying model or mesh bytes.\n\n"
        "- **Variants**: `mujoco/lekiwi_base/model.xml` (mobile base, 60 passive omni rollers,\n"
        "  LD19 LiDAR site, IMU, front camera) and `mujoco/lekiwi_full/model.xml` (base + SO-101 arm +\n"
        "  wrist camera), plus matching ROS 2 REP-103/REP-105 URDFs under `urdf/`.\n"
        "- **Coordinate frame**: `+X` forward, `+Y` left, `+Z` up, wheel contact flush at `z = 0`.\n"
        "- **Kinematics**: `wheel_radius = 0.050797 m`, `robot_radius = 0.132700 m`,\n"
        "  wheel angles `+60° / 180° / -60°`.\n"
        "- **Upstream licenses**: Apache-2.0 (see `LICENSE` and `UPSTREAM.json`).\n"
        "- **Mass baseline**: CAD volume + vendor datasheet estimate (`1.946 kg` base /\n"
        "  `2.613 kg` full), pending physical prototype weighing.\n"
    )
    readme_path = HERE / "README.md"
    readme_path.write_text(readme_text, encoding="utf-8")
    copied_files.append(readme_path)

    file_records = []
    for path in sorted(set(copied_files), key=lambda p: p.relative_to(HERE).as_posix()):
        rel_posix = path.relative_to(HERE).as_posix()
        file_records.append(
            {
                "path": rel_posix,
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
        )

    upstream = {
        "schema_version": 1,
        "robot": "lekiwi",
        "variants": ["lekiwi_base", "lekiwi_full"],
        "license": "Apache-2.0",
        "upstream_repositories": UPSTREAM_REPOS,
        "derived_source": {
            "generator_script": src_manifest.get("generator_script", ""),
            "generator_sha256": src_manifest.get("generator_sha256", ""),
            "generated_utc": src_manifest.get("generated_utc", ""),
            "manifest_sha256": sha256_file(src_manifest_path),
            "mass_calibration_status": src_manifest.get("mass_calibration_status", ""),
        },
        "kinematic_parameters": src_manifest.get("kinematic_parameters", {}),
        "mass_summary_kg": src_manifest.get("mass_summary_kg", {}),
        "modifications": [],
        "files": file_records,
    }
    UPSTREAM_MANIFEST.write_text(json.dumps(upstream, indent=2) + "\n", encoding="utf-8")
    return upstream


def verify_assets() -> dict:
    if not UPSTREAM_MANIFEST.is_file():
        raise FileNotFoundError(f"Missing {UPSTREAM_MANIFEST}")
    manifest = json.loads(UPSTREAM_MANIFEST.read_text(encoding="utf-8"))
    if not LICENSE_FILE.is_file() or LICENSE_FILE.is_symlink():
        raise AssertionError("Missing regular LICENSE file")

    # Verify zero symlinks anywhere under robots/lekiwi/
    for item in HERE.rglob("*"):
        if item.is_symlink():
            raise AssertionError(f"Symlink forbidden in imported assets: {item}")

    checked = 0
    for rec in manifest["files"]:
        rel = rec["path"]
        if rel.startswith("/") or ".." in Path(rel).parts:
            raise AssertionError(f"Unsafe manifest path: {rel}")
        target = HERE / rel
        if not target.is_file():
            raise AssertionError(f"Missing imported file: {target}")
        actual_bytes = target.stat().st_size
        actual_sha = sha256_file(target)
        if actual_bytes != rec["bytes"] or actual_sha != rec["sha256"]:
            raise AssertionError(
                f"Hash mismatch for {rel}: expected {rec['sha256']} ({rec['bytes']} B), "
                f"got {actual_sha} ({actual_bytes} B)"
            )
        checked += 1
    return {"verified": True, "files_checked": checked, "variants": manifest["variants"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=Path(os.environ["LEKIWI_SIM_SOURCE"]) if "LEKIWI_SIM_SOURCE" in os.environ else None,
        help="Path to the S2-LeKiwi derived simulation model directory (or set LEKIWI_SIM_SOURCE).",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify imported files against UPSTREAM.json SHA-256 hashes and reject symlinks.",
    )
    args = parser.parse_args(argv)
    if args.verify:
        result = verify_assets()
        print(json.dumps(result, indent=2))
        return 0
    if args.source is None:
        parser.error("Provide --source <dir> (or set LEKIWI_SIM_SOURCE) or pass --verify")
    upstream = import_assets(args.source)
    result = verify_assets()
    print(
        json.dumps(
            {
                "imported_files": len(upstream["files"]),
                "variants": upstream["variants"],
                "verified": result["verified"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
