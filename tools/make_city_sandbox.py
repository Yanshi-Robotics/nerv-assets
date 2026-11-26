#!/usr/bin/env python3
"""Build all Virtual City Sandbox textures, Blender 5.2.1 meshes, MJCF arenas, and world.yaml.

Usage:
    python tools/make_city_sandbox.py
    python tools/make_city_sandbox.py --skip-blender   # reuse existing Blender OBJ meshes
    python tools/make_city_sandbox.py --blender /path/to/blender
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scenes.city_sandbox import generate as scene_generate  # noqa: E402
from scenes.city_sandbox import make_textures  # noqa: E402


def find_blender(explicit: str | None) -> str:
    if explicit:
        return explicit
    env_bin = os.environ.get("BLENDER_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    on_path = shutil.which("blender")
    if on_path:
        return on_path
    user_local = Path.home() / ".local" / "bin" / "blender"
    if user_local.is_file():
        return str(user_local)
    raise FileNotFoundError("Could not locate blender executable; pass --blender or set BLENDER_BIN.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blender", default=None, help="Path to Blender 4.2+/5.x executable.")
    parser.add_argument(
        "--skip-textures",
        action="store_true",
        help="Skip regenerating procedural textures and traffic sign PNGs.",
    )
    parser.add_argument(
        "--skip-blender",
        action="store_true",
        help="Skip invoking Blender to regenerate OBJ meshes.",
    )
    parser.add_argument(
        "--variant",
        choices=("lekiwi_base", "lekiwi_full", "kite1", "all"),
        default="all",
    )
    args = parser.parse_args(argv)

    if not args.skip_textures:
        make_textures.generate_all()

    if not args.skip_blender:
        blender_bin = find_blender(args.blender)
        script = ROOT / "scenes" / "city_sandbox" / "make_blender_meshes.py"
        env = dict(os.environ)
        env["CUDA_VISIBLE_DEVICES"] = "-1"
        subprocess.run(
            [blender_bin, "--background", "--python-exit-code", "1", "--python", str(script)],
            check=True,
            env=env,
        )

    return scene_generate.main(["--variant", args.variant])


if __name__ == "__main__":
    raise SystemExit(main())
