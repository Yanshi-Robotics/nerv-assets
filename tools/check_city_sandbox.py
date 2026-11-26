#!/usr/bin/env python3
"""Verify Virtual City Sandbox geometry, clearances, LiDAR, realistic road-sign legibility, FPS, and Gate S1 renders.

Run with NERV's managed validation Python under CPU software EGL:
    MUJOCO_GL=egl LIBGL_ALWAYS_SOFTWARE=1 CUDA_VISIBLE_DEVICES=-1 \
        "$NERV_PYTHON" tools/check_city_sandbox.py
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

import mujoco
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from robots.kite1 import import_kite1  # noqa: E402
from robots.lekiwi import import_lekiwi  # noqa: E402
from scenes.city_sandbox.generate import CONFIG_PATH, TRAFFIC_LIGHT_PRESETS  # noqa: E402
from scenes.city_sandbox.make_textures import TRIANGLE_CORNER_RADIUS_M  # noqa: E402

SOFTWARE_DEVICE_EXTENSION = "EGL_MESA_device_software"
DEFAULT_OUT_DIR = ROOT / "build" / "city_sandbox_verification"

# LeKiwi kinematic constants (from S2-LeKiwi verified manifest)
WHEEL_RADIUS_M = 0.050797
ROBOT_RADIUS_M = 0.132700
WHEEL_ANGLES_RAD = np.deg2rad([60.0, 180.0, -60.0])  # left, back, right


def configure_software_egl() -> int | None:
    """Select Mesa software EGL device before Renderer init (avoids libgallium segfault on hardware devices)."""
    if os.environ.get("MUJOCO_GL", "egl").lower() != "egl":
        return None
    if os.environ.get("LIBGL_ALWAYS_SOFTWARE", "").lower() not in {"1", "true", "yes"}:
        return None
    from mujoco.egl import egl_ext as egl

    address = egl.eglGetProcAddress("eglQueryDeviceStringEXT")
    if not address:
        raise RuntimeError("EGL device query unavailable for CPU software rendering")
    query = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, egl.EGLint)(address)
    devices = egl.eglQueryDevicesEXT()
    extensions = [(query(device, egl.EGL_EXTENSIONS) or b"").decode() for device in devices]
    candidates = [
        idx for idx, ext in enumerate(extensions) if SOFTWARE_DEVICE_EXTENSION in ext.split()
    ]
    if not candidates:
        raise RuntimeError("CPU software rendering requested, but EGL reports no software device")
    os.environ["MUJOCO_EGL_DEVICE_ID"] = str(candidates[0])
    return candidates[0]


def lekiwi_ik(vx: float, vy: float, wz: float) -> np.ndarray:
    """Compute [left, back, right] wheel angular velocities (rad/s) for body-frame twist."""
    omegas = np.zeros(3, dtype=float)
    for i, theta in enumerate(WHEEL_ANGLES_RAD):
        # Radially inward spin axis: +omega drives CCW tangent (-sin(theta), cos(theta))
        v_tan = -math.sin(theta) * vx + math.cos(theta) * vy + ROBOT_RADIUS_M * wz
        omegas[i] = v_tan / WHEEL_RADIUS_M
    return np.clip(omegas, -6.0, 6.0)


def set_robot_pose(model: mujoco.MjModel, data: mujoco.MjData, pos_xyz, yaw_rad: float) -> None:
    """Place the free-floating LeKiwi root body at (x, y, z, yaw) with zero velocities."""
    mujoco.mj_resetData(model, data)
    data.qpos[0:3] = pos_xyz
    data.qpos[3:7] = [math.cos(yaw_rad * 0.5), 0.0, 0.0, math.sin(yaw_rad * 0.5)]
    data.qvel[:] = 0.0
    data.ctrl[:] = 0.0
    mujoco.mj_forward(model, data)


def set_traffic_light(model: mujoco.MjModel, state: str) -> None:
    preset = TRAFFIC_LIGHT_PRESETS[state]
    for mat_name, (rgba, emission) in preset.items():
        mid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_MATERIAL, mat_name)
        assert mid >= 0, f"missing material {mat_name}"
        model.mat_rgba[mid] = rgba
        model.mat_emission[mid] = emission


def set_junction_sign(model: mujoco.MjModel, mode: str) -> None:
    if mode == "straight":
        mat_name = "mat_sign_straight"
    elif mode in ("right_turn", "right"):
        mat_name = "mat_sign_right_turn"
    else:
        raise ValueError(f"Unsupported junction sign mode: {mode!r}")
    gid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "junction_sign_face")
    mid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_MATERIAL, mat_name)
    assert gid >= 0 and mid >= 0, f"missing junction_sign_face or material {mat_name}"
    model.geom_matid[gid] = mid


def cast_lidar_360(
    model: mujoco.MjModel,
    data: mujoco.MjData,
    *,
    n_rays: int = 450,
    min_range: float = 0.02,
    max_range: float = 12.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Cast 360-deg horizontal LiDAR rays from lidar_site using MuJoCo 12-arg mj_multiRay."""
    site_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_SITE, "lidar_site")
    assert site_id >= 0, "missing lidar_site"
    origin = data.site_xpos[site_id].copy()
    rot = data.site_xmat[site_id].reshape(3, 3)

    angles = np.linspace(0.0, 2.0 * math.pi, n_rays, endpoint=False)
    local_dirs = np.stack([np.cos(angles), np.sin(angles), np.zeros_like(angles)], axis=1)
    world_dirs = (local_dirs @ rot.T).astype(np.float64)
    vec = np.ascontiguousarray(world_dirs.reshape(-1), dtype=np.float64)

    # Filter ONLY group 4 (scene physical colliders); excludes robot groups 2/3 completely.
    geomgroup = np.array([0, 0, 0, 0, 1, 0], dtype=np.uint8)
    geomid = np.full(n_rays, -1, dtype=np.int32)
    dist = np.full(n_rays, -1.0, dtype=np.float64)

    mujoco.mj_multiRay(
        model,
        data,
        origin.astype(np.float64),
        vec,
        geomgroup,
        1,        # flg_static=1
        -1,       # bodyexclude=-1 (group mask already excludes robot groups 2/3)
        geomid,
        dist,
        None,     # normal (optional in 12-arg MuJoCo 3.12+ signature)
        n_rays,
        max_range,
    )
    valid = (dist >= min_range) & (dist <= max_range) & (geomid >= 0)
    ranges = np.where(valid, dist, np.inf)
    hit_xy = origin[:2] + world_dirs[:, :2] * np.where(valid, dist, 0.0)[:, None]
    return angles, ranges, geomid, hit_xy


def check_no_hardcoded_user_paths() -> list[str]:
    text_suffixes = {".py", ".json", ".xml", ".yaml", ".yml", ".md", ".urdf", ".txt"}
    scan_roots = [
        ROOT / "city-sandbox",
        ROOT / "robots" / "lekiwi",
        ROOT / "robots" / "kite1",
        ROOT / "scenes" / "city_sandbox",
    ]
    explicit_files = [
        ROOT / "build" / "city-sandbox-lekiwi.xml",
        ROOT / "build" / "city-sandbox-lekiwi.json",
        ROOT / "build" / "city-sandbox-lekiwi-full.xml",
        ROOT / "build" / "city-sandbox-lekiwi-full.json",
        ROOT / "build" / "city-sandbox-kite1.xml",
        ROOT / "build" / "city-sandbox-kite1.json",
        ROOT / "tools" / "make_city_sandbox.py",
        ROOT / "tools" / "check_city_sandbox.py",
    ]
    targets: list[Path] = list(explicit_files)
    for root_dir in scan_roots:
        if root_dir.is_dir():
            for p in sorted(root_dir.rglob("*")):
                if p.is_file() and "__pycache__" not in p.parts and (p.suffix.lower() in text_suffixes or p.name == "LICENSE"):
                    targets.append(p)
    offenders: list[str] = []
    forbidden = "/home/" + "jeff"
    for path in sorted(set(targets)):
        if path.is_file() and forbidden in path.read_text(encoding="utf-8", errors="ignore"):
            offenders.append(str(path.relative_to(ROOT)))
    return offenders


def check_group_and_geom_discipline(model: mujoco.MjModel) -> dict:
    counts = {g: 0 for g in range(6)}
    robot_body_ids = set()
    root_bid = -1
    for cand in ("lekiwi_base", "lekiwi_full", "kite1"):
        root_bid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, cand)
        if root_bid >= 0:
            break
    assert root_bid >= 0, "Could not locate robot root body (lekiwi_base, lekiwi_full, or kite1)"
    for bid in range(model.nbody):
        cur = bid
        while cur > 0:
            if cur == root_bid:
                robot_body_ids.add(bid)
                break
            cur = int(model.body_parentid[cur])

    city_vis = 0
    city_col = 0
    for gid in range(model.ngeom):
        grp = int(model.geom_group[gid])
        assert 0 <= grp <= 5, f"geom group out of 0..5 range: {gid} group={grp}"
        counts[grp] += 1
        bid = int(model.geom_bodyid[gid])
        name = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, gid) or f"geom_{gid}"
        if bid not in robot_body_ids:
            assert grp not in (2, 3), f"city geom {name} illegally occupies robot group {grp}"
            if grp == 0:
                assert model.geom_contype[gid] == 0 and model.geom_conaffinity[gid] == 0, (
                    f"visual geom {name} must have contype=0 conaffinity=0"
                )
                city_vis += 1
            elif grp == 4:
                assert model.geom_contype[gid] == 1 and model.geom_conaffinity[gid] == 1, (
                    f"collider geom {name} must have contype=1 conaffinity=1"
                )
                assert float(model.geom_rgba[gid, 3]) >= 0.99, (
                    f"collider geom {name} must have opaque alpha=1.0 for mj_multiRay"
                )
                city_col += 1
    return {
        "total_geoms": int(model.ngeom),
        "group_counts": counts,
        "city_visual_geoms": city_vis,
        "city_collision_geoms": city_col,
    }


def check_clearances(model: mujoco.MjModel, data: mujoco.MjData, cfg: dict) -> dict:
    """Verify road deck z=0, swept-disc curved circuit clearances (colliders & visuals), bypass, parking bay, and gantry."""
    mujoco.mj_resetData(model, data)
    mujoco.mj_forward(model, data)

    # 0. Reconcile road sign config center_z, OBJ bounds, uniform base support, and group-4 LiDAR colliders
    lidar_z = float(cfg["robot"]["spawn"]["lidar_height_m"])
    mesh_dir = ROOT / "scenes" / "city_sandbox" / "meshes"
    geomgroup_vis = np.array([1, 0, 0, 0, 0, 0], dtype=np.uint8)
    down = np.array([0.0, 0.0, -1.0], dtype=np.float64)
    metal_gid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "city_metal_furniture_vis")
    assert metal_gid >= 0, "missing city_metal_furniture_vis"
    saved_metal_grp = int(model.geom_group[metal_gid])
    try:
        model.geom_group[metal_gid] = 5  # temporarily hide metal posts to probe underlying sidewalk/asphalt support
        for sign in cfg["road_signs"]:
            sname = sign["name"]
            bw = float(sign["board_width_m"])
            bh = float(sign["board_height_m"])
            expected_zc = float(sign["board_bottom_z"]) + bh * 0.5
            actual_zc = float(sign["center_z"])
            assert abs(actual_zc - expected_zc) < 1e-6, (
                f"Sign {sname} center_z={actual_zc} disagrees with board geometry {expected_zc}"
            )
            obj_path = mesh_dir / f"sign_board_{sname}.obj"
            assert obj_path.is_file(), f"Missing sign board OBJ {obj_path}"
            verts = np.array(
                [[float(v) for v in line.split()[1:4]] for line in obj_path.read_text(encoding="utf-8").splitlines() if line.startswith("v ")],
                dtype=float,
            )
            nx, ny, _ = sign["facing_normal"]
            rx, ry = -ny, nx
            px, py = sign["post_xy"]
            proj_r = (verts[:, 0] - px) * rx + (verts[:, 1] - py) * ry
            proj_z = verts[:, 2] - actual_zc
            actual_w = float(proj_r.max() - proj_r.min())
            actual_h = float(proj_z.max() - proj_z.min())
            assert abs(actual_w - bw) <= 0.001 and abs(actual_h - bh) <= 0.001, (
                f"Sign {sname} OBJ span ({actual_w:.4f}x{actual_h:.4f} m) mismatches config ({bw:.4f}x{bh:.4f} m)"
            )
            # Verify post flanged base (r = 0.030 m) rests on a single uniform surface (never straddling a curb step)
            bx, by = px - nx * 0.015, py - ny * 0.015
            base_zs = []
            for ang in np.linspace(0.0, 2.0 * math.pi, 16, endpoint=False):
                gid_out = np.array([-1], dtype=np.int32)
                d = mujoco.mj_ray(
                    model,
                    data,
                    np.array([bx + 0.030 * math.cos(ang), by + 0.030 * math.sin(ang), 0.05], dtype=np.float64),
                    down,
                    geomgroup_vis,
                    1,
                    -1,
                    gid_out,
                )
                assert int(gid_out[0]) >= 0, f"Sign {sname} base ray missed support surface"
                base_zs.append(0.05 - d)
            assert max(base_zs) - min(base_zs) < 0.001, (
                f"Sign {sname} flanged base at ({bx:.3f},{by:.3f}) straddles curb edge: z in [{min(base_zs):.4f}, {max(base_zs):.4f}]"
            )
            # Verify both post & board colliders exist in group 4, span lidar_z, and post stays behind board face
            post_cid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, f"col_{sname}")
            board_cid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, f"col_{sname}_board")
            for col_name, cid in ((f"col_{sname}", post_cid), (f"col_{sname}_board", board_cid)):
                assert cid >= 0, f"Missing group-4 collider {col_name}"
                assert int(model.geom_group[cid]) == 4, f"Sign collider {col_name} must be in group 4"
                cz = float(model.geom_pos[cid, 2])
                hz = float(model.geom_size[cid, 1 if model.geom_type[cid] == mujoco.mjtGeom.mjGEOM_CYLINDER else 2])
                assert (cz - hz) <= lidar_z <= (cz + hz), (
                    f"Sign collider {col_name} z=[{cz - hz:.3f}, {cz + hz:.3f}] misses LiDAR height {lidar_z:.4f}"
                )
            post_r = float(model.geom_size[post_cid, 0])
            post_front_along_n = (
                (float(model.geom_pos[post_cid, 0]) - px) * nx
                + (float(model.geom_pos[post_cid, 1]) - py) * ny
                + post_r
            )
            assert post_front_along_n <= -0.002, (
                f"Sign post collider col_{sname} protrudes toward/past sign face (front_along_n={post_front_along_n:.4f} m)"
            )
    finally:
        model.geom_group[metal_gid] = saved_metal_grp

    # 1. Flat road plane check
    gnd_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "city_ground_col")
    gnd_vis_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "city_ground_deck_vis")
    assert gnd_id >= 0 and model.geom_type[gnd_id] == mujoco.mjtGeom.mjGEOM_PLANE
    assert gnd_vis_id >= 0, "missing city_ground_deck_vis"
    assert abs(float(model.geom_pos[gnd_id, 2])) < 1e-9, "road ground plane must be flush at z=0"

    geomgroup_col = np.array([0, 0, 0, 0, 1, 0], dtype=np.uint8)

    def scan_rect_clear(
        x0: float, x1: float, y0: float, y1: float, z_start: float = 0.375, *, check_visual: bool = True
    ) -> tuple[bool, list[str]]:
        hits: list[str] = []
        xs = np.linspace(x0, x1, max(8, int(round((x1 - x0) / 0.04)) + 1))
        ys = np.linspace(y0, y1, max(8, int(round((y1 - y0) / 0.04)) + 1))
        for x in xs:
            for y in ys:
                for grp_mask, ok_gid, tag in (
                    (geomgroup_col, gnd_id, "col"),
                    *(([(geomgroup_vis, gnd_vis_id, "vis")]) if check_visual else []),
                ):
                    gid_out = np.array([-1], dtype=np.int32)
                    d = mujoco.mj_ray(
                        model, data, np.array([x, y, z_start], dtype=np.float64), down, grp_mask, 1, -1, gid_out
                    )
                    hit_g = int(gid_out[0])
                    if hit_g != ok_gid or abs(d - z_start) > 1e-3:
                        gname = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, hit_g) if hit_g >= 0 else "none"
                        hits.append(f"{tag}:{gname}@({x:.2f},{y:.2f},z={z_start - d:.3f})")
        return len(hits) == 0, hits[:8]

    nb = cfg["circuit"]["clearance_zones"]["north_construction_bypass"]
    nb_ok, nb_hits = scan_rect_clear(nb["x_min"], nb["x_max"], nb["y_min"], nb["y_max"])
    assert nb_ok, f"North construction bypass obstructed: {nb_hits}"

    pb = cfg["circuit"]["clearance_zones"]["central_parking_bay"]
    pb_ok, pb_hits = scan_rect_clear(pb["x_min"], pb["x_max"], pb["y_min"], pb["y_max"] + 0.25)
    assert pb_ok, f"Central parking bay or north entry obstructed: {pb_hits}"

    # Verify overhead traffic light crossbar bottom z >= 0.380 m (clears BOTH lekiwi_base 0.179 m & lekiwi_full 0.361 m)
    bar_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "col_traffic_light_overhead_bar")
    bar_z_bot = float(model.geom_pos[bar_id, 2] - model.geom_size[bar_id, 2])
    assert bar_z_bot >= 0.380, f"Traffic light gantry clearance too low for lekiwi_full: {bar_z_bot:.3f} m"

    # Continuous swept-disc check across ALL straight lanes, 4 R=0.90 m corners, West/East R=0.55 m fillets, bypass & parking!
    # Checks BOTH group-4 colliders (r = 0.225 m clear lane) AND group-0 visual curbs/gantry (r = 0.273 m including tapes) below z = 0.375 m.
    sweep_pts: list[tuple[str, float, float]] = []
    for x in np.linspace(0.60, -0.60, 36):
        sweep_pts.append(("south_straight", float(x), -1.50))
    for a in np.linspace(-math.pi * 0.5, -math.pi, 36):
        sweep_pts.append(("sw_corner", -0.60 + 0.90 * math.cos(a), -0.60 + 0.90 * math.sin(a)))
    for y in np.linspace(-0.60, 0.60, 36):
        sweep_pts.append(("west_straight", -1.50, float(y)))
    for a in np.linspace(math.pi, math.pi * 0.5, 36):
        sweep_pts.append(("nw_corner", -0.60 + 0.90 * math.cos(a), 0.60 + 0.90 * math.sin(a)))
    for x in np.linspace(-0.60, -0.36, 10):
        sweep_pts.append(("north_west_entry", float(x), 1.50))
    for x in np.linspace(0.62, 0.60, 2):
        sweep_pts.append(("north_east_exit", float(x), 1.50))
    for a in np.linspace(math.pi * 0.5, 0.0, 36):
        sweep_pts.append(("ne_corner", 0.60 + 0.90 * math.cos(a), 0.60 + 0.90 * math.sin(a)))
    for y in np.linspace(0.60, -0.60, 36):
        sweep_pts.append(("east_straight", 1.50, float(y)))
    for a in np.linspace(0.0, -math.pi * 0.5, 36):
        sweep_pts.append(("se_corner", 0.60 + 0.90 * math.cos(a), -0.60 + 0.90 * math.sin(a)))
    for a in np.linspace(math.pi, math.pi * 0.5, 24):
        sweep_pts.append(("west_turn_fillet", -0.95 + 0.55 * math.cos(a), -0.25 + 0.55 * math.sin(a)))
    for x in np.linspace(-0.95, 0.95, 42):
        sweep_pts.append(("central_straight", float(x), 0.30))
    for a in np.linspace(math.pi * 0.5, 0.0, 24):
        sweep_pts.append(("east_merge_fillet", 0.95 + 0.55 * math.cos(a), -0.25 + 0.55 * math.sin(a)))

    z_sweep = 0.375
    sweep_hits: list[str] = []
    for seg, cx, cy in sweep_pts:
        for grp_mask, ok_gid, rad, tag in (
            (geomgroup_col, gnd_id, 0.225, "col"),
            (geomgroup_vis, gnd_vis_id, 0.273, "vis"),
        ):
            for th in np.linspace(0.0, 2.0 * math.pi, 16, endpoint=False):
                x = cx + rad * math.cos(th)
                y = cy + rad * math.sin(th)
                gid_out = np.array([-1], dtype=np.int32)
                d = mujoco.mj_ray(
                    model, data, np.array([x, y, z_sweep], dtype=np.float64), down, grp_mask, 1, -1, gid_out
                )
                hit_g = int(gid_out[0])
                if hit_g != ok_gid or abs(d - z_sweep) > 1e-3:
                    gname = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, hit_g) if hit_g >= 0 else "none"
                    sweep_hits.append(f"{seg}:{tag}:{gname}@({x:.3f},{y:.3f},z={z_sweep - d:.3f})")
                    if len(sweep_hits) >= 8:
                        break
            if len(sweep_hits) >= 8:
                break
        if len(sweep_hits) >= 8:
            break
    assert not sweep_hits, f"Curved/straight swept-disc clearance violation below {z_sweep} m: {sweep_hits}"

    return {
        "road_plane_z_m": 0.0,
        "north_bypass_width_m": round(nb["y_max"] - nb["y_min"], 4),
        "north_bypass_clear": nb_ok,
        "parking_bay_size_m": [round(pb["x_max"] - pb["x_min"], 4), round(pb["y_max"] - pb["y_min"], 4)],
        "parking_bay_and_entry_clear": pb_ok,
        "gantry_vertical_clearance_m": round(bar_z_bot, 4),
        "swept_circuit_and_corners_clear_below_m": z_sweep,
        "swept_centerline_samples": len(sweep_pts),
    }


def check_gantry_traversal(model: mujoco.MjModel, variant_label: str) -> dict:
    """Physically drive the robot straight through the South traffic light gantry and assert zero non-ground contacts."""
    data = mujoco.MjData(model)
    gnd_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "city_ground_col")
    set_robot_pose(model, data, [0.05, -1.50, 0.0], math.pi)
    data.ctrl[0:3] = lekiwi_ik(0.24, 0.0, 0.0)
    contacts: set[str] = set()
    for _ in range(round(5.0 / model.opt.timestep)):
        mujoco.mj_step(model, data)
        for ci in range(data.ncon):
            con = data.contact[ci]
            for g in (con.geom1, con.geom2):
                if model.geom_group[g] == 4 and g != gnd_id:
                    contacts.add(mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, g) or f"geom_{g}")
    final_x = float(data.qpos[0])
    assert not contacts, f"{variant_label} collided under South gantry: {sorted(contacts)}"
    assert final_x < -0.90, f"{variant_label} failed to traverse past South gantry (final_x={final_x:.3f})"
    return {"variant": variant_label, "final_x_m": round(final_x, 3), "non_ground_contacts": sorted(contacts)}


def check_physics_and_holonomic_drive(model: mujoco.MjModel, cfg: dict) -> dict:
    """Settle robot on flat road deck, test straight/holonomic drive, and execute closed-loop corner/bypass/parking traversal."""
    data = mujoco.MjData(model)
    spawn = cfg["robot"]["spawn"]
    gnd_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, "city_ground_col")
    set_robot_pose(model, data, spawn["pos"], float(spawn["yaw_rad"]))

    # 1. Zero-command settle for 0.5 s
    steps_settle = round(0.5 / model.opt.timestep)
    for _ in range(steps_settle):
        mujoco.mj_step(model, data)
    warnings = sum(int(w.number) for w in data.warning)
    assert warnings == 0 and np.isfinite(data.qpos).all(), "unstable settle physics"
    settle_z = float(data.qpos[2])
    assert abs(settle_z) < 0.005, f"unexpected settle z={settle_z:.4f}"

    # 2. Forward drive (+0.20 m/s in body +X -> world -X) for 0.6 s
    p0 = data.qpos[0:2].copy()
    data.ctrl[0:3] = lekiwi_ik(0.20, 0.0, 0.0)
    for _ in range(round(0.6 / model.opt.timestep)):
        mujoco.mj_step(model, data)
    p1 = data.qpos[0:2].copy()
    fwd_dx = float(p0[0] - p1[0])  # moving in -X world
    fwd_dy = float(abs(p1[1] - p0[1]))
    assert fwd_dx > 0.07, f"forward motion too small: {fwd_dx:.4f} m"
    assert fwd_dy < 0.03, f"excessive lateral drift during forward drive: {fwd_dy:.4f} m"

    # 3. Lateral holonomic strafe (-0.20 m/s in body Y -> right of -X heading -> world +Y) for 0.6 s
    set_robot_pose(model, data, spawn["pos"], float(spawn["yaw_rad"]))
    p2 = data.qpos[0:2].copy()
    data.ctrl[0:3] = lekiwi_ik(0.0, -0.20, 0.0)
    for _ in range(round(0.6 / model.opt.timestep)):
        mujoco.mj_step(model, data)
    p3 = data.qpos[0:2].copy()
    strafe_dy = float(p3[1] - p2[1])
    strafe_dx = float(abs(p3[0] - p2[0]))
    assert strafe_dy > 0.06, f"holonomic lateral strafe failed: dy={strafe_dy:.4f} m"
    assert strafe_dx < 0.04, f"excessive longitudinal drift during strafe: dx={strafe_dx:.4f} m"

    # 4. Closed-loop physical navigation tests: North bypass maneuver + West turn + Central Parking Bay strafe
    def run_waypoints(start_xy, start_yaw, wps):
        set_robot_pose(model, data, [start_xy[0], start_xy[1], 0.0], start_yaw)
        hits: set[str] = set()
        max_abs_z = 0.0
        for label, tx, ty, tyaw in wps:
            reached = False
            for _ in range(round(6.0 / model.opt.timestep)):
                x, y, z = float(data.qpos[0]), float(data.qpos[1]), float(data.qpos[2])
                max_abs_z = max(max_abs_z, abs(z))
                w, qx, qy, qz = data.qpos[3:7]
                yaw = math.atan2(2.0 * (w * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz))
                dx, dy = tx - x, ty - y
                dyaw = (tyaw - yaw + math.pi) % (2.0 * math.pi) - math.pi
                if math.hypot(dx, dy) < 0.035 and abs(dyaw) < 0.08:
                    reached = True
                    break
                c, s = math.cos(yaw), math.sin(yaw)
                bx = c * dx + s * dy
                by = -s * dx + c * dy
                data.ctrl[0:3] = lekiwi_ik(
                    float(np.clip(bx * 1.6, -0.25, 0.25)),
                    float(np.clip(by * 1.6, -0.25, 0.25)),
                    float(np.clip(dyaw * 2.2, -1.2, 1.2)),
                )
                mujoco.mj_step(model, data)
                for ci in range(data.ncon):
                    con = data.contact[ci]
                    for g in (con.geom1, con.geom2):
                        if model.geom_group[g] == 4 and g != gnd_id:
                            hits.add(f"{label}:{mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, g)}")
            assert reached, f"Closed-loop maneuver failed to reach {label} ({tx:.2f},{ty:.2f})"
        assert not hits, f"Unexpected obstacle contacts during maneuver: {sorted(hits)}"
        assert max_abs_z < 0.002, f"Road deck vertical bounce exceeded 2 mm: {max_abs_z:.5f} m"
        return max_abs_z

    z_bypass = run_waypoints(
        (-0.52, 1.50),
        0.0,
        [
            ("bypass_strafe_in", -0.52, 0.90, 0.0),
            ("bypass_drive_past", 0.58, 0.90, 0.0),
            ("bypass_strafe_out", 0.58, 1.50, 0.0),
        ],
    )
    z_park = run_waypoints(
        (-1.50, -0.32),
        math.pi * 0.5,
        [
            ("west_fillet_mid", -0.95 - 0.55 * math.cos(math.pi * 0.25), -0.25 + 0.55 * math.sin(math.pi * 0.25), math.pi * 0.25),
            ("central_entry", -0.95, 0.30, 0.0),
            ("parking_align", 0.0, 0.30, 0.0),
            ("parking_bay_in", 0.0, -0.30, 0.0),
            ("parking_bay_out", 0.0, 0.30, 0.0),
        ],
    )

    return {
        "physics_warnings": warnings,
        "settle_z_m": round(settle_z, 5),
        "forward_0p6s_disp_m": round(fwd_dx, 4),
        "forward_lateral_drift_m": round(fwd_dy, 4),
        "holonomic_strafe_0p6s_disp_m": round(strafe_dy, 4),
        "holonomic_strafe_x_drift_m": round(strafe_dx, 4),
        "north_bypass_maneuver_max_z_m": round(z_bypass, 5),
        "west_turn_and_parking_maneuver_max_z_m": round(z_park, 5),
    }


def project_road_sign_bbox(
    model: mujoco.MjModel, data: mujoco.MjData, sign_cfg: dict, img_w: int = 640, img_h: int = 480
) -> dict:
    """Compute exact pinhole projected bounding box and pixel size of a realistic road sign face."""
    cam_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "front_camera")
    cam_pos = data.cam_xpos[cam_id]
    cam_mat = data.cam_xmat[cam_id].reshape(3, 3)  # columns: right (+x), up (+y), back (+z; camera looks -z)
    fovy_rad = math.radians(float(model.cam_fovy[cam_id]))
    fy = (img_h * 0.5) / math.tan(fovy_rad * 0.5)
    fx = fy

    px, py = sign_cfg["post_xy"]
    nx, ny, _ = sign_cfg["facing_normal"]
    rx, ry = -ny, nx
    hw = float(sign_cfg["board_width_m"]) * 0.5
    hh = float(sign_cfg["board_height_m"]) * 0.5
    zc = float(sign_cfg["center_z"])
    corners_w = [
        np.array([px - rx * hw, py - ry * hw, zc - hh]),
        np.array([px + rx * hw, py + ry * hw, zc - hh]),
        np.array([px + rx * hw, py + ry * hw, zc + hh]),
        np.array([px - rx * hw, py - ry * hw, zc + hh]),
    ]
    uvs = []
    depths = []
    for cw in corners_w:
        rel = cam_mat.T @ (cw - cam_pos)
        depth = -float(rel[2])
        depths.append(depth)
        u = img_w * 0.5 + fx * (float(rel[0]) / max(depth, 1e-6))
        v = img_h * 0.5 - fy * (float(rel[1]) / max(depth, 1e-6))
        uvs.append((u, v))
    us = [p[0] for p in uvs]
    vs = [p[1] for p in uvs]
    in_frame = all(depth > 0.15 for depth in depths) and (
        min(us) >= 4.0 and max(us) <= img_w - 4.0 and min(vs) >= 4.0 and max(vs) <= img_h - 4.0
    )
    width_px = max(us) - min(us)
    height_px = max(vs) - min(vs)
    return {
        "sign": sign_cfg["name"],
        "shape": sign_cfg.get("shape", "rounded_square"),
        "distance_m": round(float(np.mean(depths)), 3),
        "in_frame": in_frame,
        "sign_width_px": round(width_px, 2),
        "sign_height_px": round(height_px, 2),
        "bbox_uv": [round(min(us), 1), round(min(vs), 1), round(max(us), 1), round(max(vs), 1)],
    }


def _sample_sign_face_grid(
    model: mujoco.MjModel,
    data: mujoco.MjData,
    sign_cfg: dict,
    rendered_rgb: np.ndarray,
    grid_n: int = 41,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Project a grid_n x grid_n normalized sign-plane grid (U, V in [-0.46, +0.46]) into rendered_rgb."""
    img_h, img_w = rendered_rgb.shape[:2]
    cam_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "front_camera")
    cam_pos = data.cam_xpos[cam_id]
    cam_mat = data.cam_xmat[cam_id].reshape(3, 3)
    fovy_rad = math.radians(float(model.cam_fovy[cam_id]))
    fy = (img_h * 0.5) / math.tan(fovy_rad * 0.5)
    fx = fy

    px, py = sign_cfg["post_xy"]
    nx, ny, _ = sign_cfg["facing_normal"]
    rx, ry = -ny, nx
    bw = float(sign_cfg["board_width_m"])
    bh = float(sign_cfg["board_height_m"])
    zc = float(sign_cfg["center_z"])

    coords = np.linspace(-0.46, 0.46, grid_n)
    U, V = np.meshgrid(coords, coords)  # U: left(-)->right(+), V: bottom(-)->top(+)
    sampled = np.zeros((grid_n, grid_n, 3), dtype=np.float32)
    for r_idx in range(grid_n):
        for c_idx in range(grid_n):
            lr = float(U[r_idx, c_idx]) * bw
            lz = float(V[r_idx, c_idx]) * bh
            pt_w = np.array([px + rx * lr, py + ry * lr, zc + lz], dtype=float)
            rel = cam_mat.T @ (pt_w - cam_pos)
            depth = -float(rel[2])
            u_px = img_w * 0.5 + fx * (float(rel[0]) / max(depth, 1e-6))
            v_px = img_h * 0.5 - fy * (float(rel[1]) / max(depth, 1e-6))
            ui, vi = int(round(u_px)), int(round(v_px))
            assert 1 <= ui < img_w - 1 and 1 <= vi < img_h - 1, (
                f"Sign {sign_cfg['name']} sample ({r_idx},{c_idx}) projected out of frame: ({ui},{vi})"
            )
            sampled[r_idx, c_idx] = rendered_rgb[vi, ui]
    return U, V, sampled


def verify_rendered_road_sign(
    model: mujoco.MjModel,
    data: mujoco.MjData,
    sign_cfg: dict,
    rendered_rgb: np.ndarray,
    expected_type: str,
) -> dict:
    """Verify realistic traffic-sign color fidelity, icon geometry legibility, and zero QR artifacts."""
    U, V, rgb = _sample_sign_face_grid(model, data, sign_cfg, rendered_rgb, grid_n=41)
    R, G, B = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]

    is_blue = (B > 110.0) & ((B - R) > 55.0) & ((B - G) > 25.0)
    is_white = (R > 180.0) & (G > 180.0) & (B > 180.0) & (np.abs(R - B) < 40.0)
    is_amber = (R > 180.0) & (G > 125.0) & (B < 75.0) & ((R - B) > 120.0) & (R > G)
    is_dark = (R < 85.0) & (G < 85.0) & (B < 90.0)

    if expected_type in ("straight", "right_turn"):
        face_mask = (U * U + V * V) <= (0.44 * 0.44)
        blue_frac = float(np.mean(is_blue[face_mask]))
        white_frac = float(np.mean(is_white[face_mask]))
        dark_frac = float(np.mean(is_dark[face_mask]))
        assert blue_frac >= 0.40, f"{expected_type} sign missing vivid traffic-blue plate (blue_frac={blue_frac:.3f})"
        assert white_frac >= 0.15, f"{expected_type} sign missing crisp white arrow/ring (white_frac={white_frac:.3f})"
        assert dark_frac < 0.02, f"{expected_type} sign contains unexpected dark/QR pixels (dark_frac={dark_frac:.3f})"

        # Distinct symmetric spatial probes proving upward straight arrow vs curved right-turn arrow (rejects inversions/mirrors)
        top_center = (np.abs(U) <= 0.025) & (V >= 0.28) & (V <= 0.34)
        lower_center = (np.abs(U) <= 0.035) & (V >= -0.26) & (V <= -0.08)
        upper_left_wing = (U >= -0.15) & (U <= -0.08) & (V >= 0.11) & (V <= 0.19)
        upper_right_wing = (U >= 0.08) & (U <= 0.15) & (V >= 0.11) & (V <= 0.19)
        lower_left_stem = (U >= -0.20) & (U <= -0.13) & (V >= -0.26) & (V <= -0.08)
        lower_right_flank = (U >= 0.12) & (U <= 0.22) & (V >= -0.26) & (V <= -0.08)
        right_head = (U >= 0.16) & (U <= 0.25) & (V >= 0.07) & (V <= 0.13)

        top_white = float(np.mean(is_white[top_center]))
        low_center_white = float(np.mean(is_white[lower_center]))
        up_left_white = float(np.mean(is_white[upper_left_wing]))
        up_right_white = float(np.mean(is_white[upper_right_wing]))
        low_left_white = float(np.mean(is_white[lower_left_stem]))
        low_right_white = float(np.mean(is_white[lower_right_flank]))
        right_head_white = float(np.mean(is_white[right_head]))

        if expected_type == "straight":
            assert top_white >= 0.70 and low_center_white >= 0.70, (
                f"Straight arrow centerline not crisp white: top={top_white:.2f}, low_center={low_center_white:.2f}"
            )
            assert up_left_white >= 0.65 and up_right_white >= 0.65, (
                f"Straight upward chevron wings missing (possible inverted/bar arrow): left={up_left_white:.2f}, right={up_right_white:.2f}"
            )
            assert low_left_white <= 0.10 and low_right_white <= 0.10, (
                f"Straight sign unexpectedly white on lower flanks: left={low_left_white:.2f}, right={low_right_white:.2f}"
            )
        else:
            assert low_left_white >= 0.65 and right_head_white >= 0.65, (
                f"Right-turn arrow stem/head not crisp white: low_left={low_left_white:.2f}, right_head={right_head_white:.2f}"
            )
            assert top_white <= 0.15 and low_center_white <= 0.10 and low_right_white <= 0.10, (
                f"Right-turn sign unexpectedly white outside curved right-turn path: "
                f"top={top_white:.2f}, low_center={low_center_white:.2f}, low_right={low_right_white:.2f}"
            )

        return {
            "expected_type": expected_type,
            "blue_frac": round(blue_frac, 3),
            "white_frac": round(white_frac, 3),
            "dark_frac": round(dark_frac, 4),
            "icon_probes": {
                "top_center_white": round(top_white, 3),
                "lower_center_white": round(low_center_white, 3),
                "upper_left_wing_white": round(up_left_white, 3),
                "upper_right_wing_white": round(up_right_white, 3),
                "lower_left_stem_white": round(low_left_white, 3),
                "lower_right_flank_white": round(low_right_white, 3),
                "right_head_white": round(right_head_white, 3),
            },
            "legible": True,
        }

    if expected_type == "parking":
        face_mask = (np.abs(U) <= 0.46) & (np.abs(V) <= 0.46)
        blue_frac = float(np.mean(is_blue[face_mask]))
        white_frac = float(np.mean(is_white[face_mask]))
        dark_frac = float(np.mean(is_dark[face_mask]))
        assert blue_frac >= 0.42, f"Parking sign missing traffic-blue field (blue_frac={blue_frac:.3f})"
        assert white_frac >= 0.16, f"Parking sign missing crisp white 'P'/border (white_frac={white_frac:.3f})"
        assert dark_frac < 0.02, f"Parking sign contains unexpected dark/QR pixels (dark_frac={dark_frac:.3f})"

        p_stem = (U >= -0.19) & (U <= -0.11) & (V >= -0.26) & (V <= 0.26)
        p_bowl = (U >= 0.15) & (U <= 0.22) & (V >= 0.08) & (V <= 0.17)
        p_counter = (U >= -0.03) & (U <= 0.05) & (V >= 0.09) & (V <= 0.16)
        p_lower_right = (U >= 0.06) & (U <= 0.26) & (V >= -0.28) & (V <= -0.14)

        stem_w = float(np.mean(is_white[p_stem]))
        bowl_w = float(np.mean(is_white[p_bowl]))
        counter_b = float(np.mean(is_blue[p_counter]))
        low_right_b = float(np.mean(is_blue[p_lower_right]))
        assert stem_w >= 0.75 and bowl_w >= 0.65, f"Parking 'P' strokes illegible: stem={stem_w:.2f}, bowl={bowl_w:.2f}"
        assert counter_b >= 0.70 and low_right_b >= 0.80, (
            f"Parking 'P' blue openings illegible: counter={counter_b:.2f}, lower_right={low_right_b:.2f}"
        )
        return {
            "expected_type": expected_type,
            "blue_frac": round(blue_frac, 3),
            "white_frac": round(white_frac, 3),
            "dark_frac": round(dark_frac, 4),
            "icon_probes": {
                "p_stem_white": round(stem_w, 3),
                "p_bowl_white": round(bowl_w, 3),
                "p_counter_blue": round(counter_b, 3),
                "p_lower_right_blue": round(low_right_b, 3),
            },
            "legible": True,
        }

    if expected_type == "construction":
        bw = float(sign_cfg["board_width_m"])
        bh = float(sign_cfg["board_height_m"])
        lr_m = U * bw
        lz_m = V * bh
        l_c = bw - 2.0 * TRIANGLE_CORNER_RADIUS_M
        r_tri = l_c / (2.0 * math.sqrt(3.0))
        z_inc = -0.5 * r_tri
        d_bot = -(lz_m - z_inc)
        d_right = 0.8660254 * lr_m + 0.5 * (lz_m - z_inc)
        d_left = -0.8660254 * lr_m + 0.5 * (lz_m - z_inc)
        tri_max = np.maximum.reduce([d_bot, d_right, d_left])

        face_mask = tri_max <= 0.049
        border_ring = (tri_max >= 0.039) & (tri_max <= 0.046)
        inner_mask = tri_max <= 0.035
        upper_inner = (tri_max <= 0.032) & (lz_m >= 0.014)
        lower_inner = (tri_max <= 0.032) & (lz_m < 0.014)

        amber_frac = float(np.mean(is_amber[face_mask]))
        dark_frac = float(np.mean(is_dark[face_mask]))
        white_frac = float(np.mean(is_white[face_mask]))
        blue_frac = float(np.mean(is_blue[face_mask]))
        border_dark_frac = float(np.mean(is_dark[border_ring]))
        inner_amber_frac = float(np.mean(is_amber[inner_mask]))
        inner_dark_frac = float(np.mean(is_dark[inner_mask]))
        upper_amber_frac = float(np.mean(is_amber[upper_inner]))
        lower_dark_frac = float(np.mean(is_dark[lower_inner]))

        assert amber_frac >= 0.45, (
            f"Construction sign missing high-vis amber face (amber_frac={amber_frac:.3f}, "
            f"mean_rgb={np.mean(rgb[face_mask], axis=0).round(1).tolist()}, "
            f"p90_rgb={np.percentile(rgb[face_mask], 90, axis=0).round(1).tolist()})"
        )
        assert 0.20 <= dark_frac <= 0.55, f"Construction sign black border/icon out of range (dark_frac={dark_frac:.3f})"
        assert border_dark_frac >= 0.70, f"Construction warning triangle border not crisp black (border_dark={border_dark_frac:.3f})"
        assert inner_amber_frac >= 0.50 and inner_dark_frac >= 0.12, (
            f"Construction Men-at-Work icon illegible inside amber triangle: "
            f"inner_amber={inner_amber_frac:.3f}, inner_dark={inner_dark_frac:.3f}"
        )
        assert upper_amber_frac >= 0.80 and lower_dark_frac >= 0.16, (
            f"Construction upright warning triangle / lower Men-at-Work silhouette failed: "
            f"upper_amber={upper_amber_frac:.3f}, lower_dark={lower_dark_frac:.3f}"
        )
        assert white_frac < 0.02 and blue_frac < 0.02, (
            f"Construction sign has stray white/blue pixels (white={white_frac:.3f}, blue={blue_frac:.3f})"
        )
        return {
            "expected_type": expected_type,
            "amber_frac": round(amber_frac, 3),
            "dark_frac": round(dark_frac, 3),
            "border_dark_frac": round(border_dark_frac, 3),
            "inner_amber_frac": round(inner_amber_frac, 3),
            "inner_dark_frac": round(inner_dark_frac, 3),
            "upper_amber_frac": round(upper_amber_frac, 3),
            "lower_dark_frac": round(lower_dark_frac, 3),
            "white_frac": round(white_frac, 4),
            "legible": True,
        }

    raise ValueError(f"Unsupported expected_type: {expected_type!r}")


def check_no_residual_apriltag_symbols(model: mujoco.MjModel, variant_label: str) -> None:
    """Assert zero leftover AprilTag / tag36h11 / sign_tag identifiers exist in the compiled MJCF model."""
    forbidden = ("apriltag", "tag36h11", "sign_tag")
    for obj_type, count in (
        (mujoco.mjtObj.mjOBJ_GEOM, model.ngeom),
        (mujoco.mjtObj.mjOBJ_MATERIAL, model.nmat),
        (mujoco.mjtObj.mjOBJ_TEXTURE, model.ntex),
        (mujoco.mjtObj.mjOBJ_MESH, model.nmesh),
    ):
        for idx in range(count):
            name = (mujoco.mj_id2name(model, obj_type, idx) or "").lower()
            assert not any(tok in name for tok in forbidden), (
                f"{variant_label} still contains residual AprilTag asset {name!r}"
            )


def verify_variant_road_signs_front_camera(model: mujoco.MjModel, cfg: dict) -> dict:
    """Verify live junction-sign switching and all 4 road-sign faces are unoccluded & legible on any robot variant."""
    data = mujoco.MjData(model)
    poses = cfg["inspection_poses"]
    sign_by_name = {s["name"]: s for s in cfg["road_signs"]}
    out: dict[str, dict] = {}
    with mujoco.Renderer(model, height=480, width=640) as r_cam:
        for pose_key, sign_name, mode in (
            ("west_junction", "west_junction_sign", "straight"),
            ("west_junction", "west_junction_sign", "right_turn"),
            ("north_construction", "north_construction_sign", "construction"),
            ("central_parking", "central_parking_sign", "parking"),
        ):
            set_robot_pose(model, data, poses[pose_key]["pos"], float(poses[pose_key]["yaw_rad"]))
            if mode in ("straight", "right_turn"):
                set_junction_sign(model, mode)
            r_cam.update_scene(data, camera="front_camera")
            im = r_cam.render().copy()
            proj = project_road_sign_bbox(model, data, sign_by_name[sign_name])
            assert proj["in_frame"] and proj["sign_width_px"] >= 40.0 and proj["sign_height_px"] >= 35.0, (
                f"Variant sign {mode} clipped or too small: {proj}"
            )
            out[mode] = {**proj, **verify_rendered_road_sign(model, data, sign_by_name[sign_name], im, mode)}
        set_junction_sign(model, "straight")
    return out


def render_gate_s1_images_and_benchmark(
    model: mujoco.MjModel, cfg: dict, out_dir: Path
) -> tuple[dict, dict, dict]:
    """Verify LiDAR, front camera readability, dynamic switching, CPU EGL FPS, and emit Gate S1 4:3 renders."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data = mujoco.MjData(model)

    # 1. LiDAR verification at Start pose, North Construction approach, and all 3 road-sign approaches
    spawn = cfg["robot"]["spawn"]
    set_robot_pose(model, data, spawn["pos"], float(spawn["yaw_rad"]))
    _, ranges_start, gids_start, hits_start = cast_lidar_360(model, data)
    valid_start = int(np.isfinite(ranges_start).sum())
    assert valid_start >= 420, f"Too few 360-deg LiDAR hits at start: {valid_start}/450"

    # Verify front-approach LiDAR hits each sign board collider cleanly with zero protruding post hits
    sign_lidar_hits: dict[str, dict[str, int]] = {}
    poses = cfg["inspection_poses"]
    for pose_key, sname in (
        ("west_junction", "west_junction_sign"),
        ("north_construction", "north_construction_sign"),
        ("central_parking", "central_parking_sign"),
    ):
        set_robot_pose(model, data, poses[pose_key]["pos"], float(poses[pose_key]["yaw_rad"]))
        _, s_ranges, s_gids, _ = cast_lidar_360(model, data)
        c_post = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, f"col_{sname}")
        c_board = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, f"col_{sname}_board")
        post_n = int(np.sum((s_gids == c_post) & np.isfinite(s_ranges)))
        board_n = int(np.sum((s_gids == c_board) & np.isfinite(s_ranges)))
        assert board_n >= 5 and post_n == 0, (
            f"Front LiDAR on {sname} expected >=5 board hits and 0 protruding post hits; got board={board_n}, post={post_n}"
        )
        sign_lidar_hits[sname] = {"board_hits": board_n, "post_hits": post_n}

    # North construction approach at (-0.52, 1.50, yaw=0) -> cones at X=0.00, 0.15, barricade at X=0.29
    set_robot_pose(model, data, [-0.52, 1.50, 0.0], 0.0)
    angles_con, ranges_con, gids_con, hits_con = cast_lidar_360(model, data)
    con_hit_counts: dict[str, int] = {}
    for target_name in (
        "col_construction_cone_0",
        "col_construction_cone_1",
        "col_construction_cone_2",
        "col_construction_barricade",
    ):
        tid = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_GEOM, target_name)
        assert tid >= 0
        con_hit_counts[target_name] = int(np.sum((gids_con == tid) & np.isfinite(ranges_con)))
    assert con_hit_counts["col_construction_cone_0"] >= 4, f"Front cone missed by LiDAR: {con_hit_counts}"
    assert con_hit_counts["col_construction_barricade"] >= 4, f"Barricade missed by LiDAR: {con_hit_counts}"
    total_con_hits = sum(con_hit_counts.values())
    assert total_con_hits >= 16, f"Too few total construction LiDAR hits: {con_hit_counts}"

    # Verify right-side bypass direction (-Y = -90 deg in robot frame at yaw=0) is open > 0.70 m
    right_mask = np.abs(((angles_con + math.pi) % (2 * math.pi)) - math.pi + math.pi * 0.5) < math.radians(15.0)
    min_right_range = float(np.min(ranges_con[right_mask]))
    assert min_right_range > 0.70, f"Right bypass blocked in LiDAR: {min_right_range:.3f} m"

    lidar_report = {
        "rays_per_scan": 450,
        "start_pose_valid_hits": valid_start,
        "road_sign_front_hits": sign_lidar_hits,
        "construction_hits_by_geom": con_hit_counts,
        "construction_front_min_range_m": round(
            float(np.min(ranges_con[(angles_con < 0.25) | (angles_con > 2 * math.pi - 0.25)])), 3
        ),
        "construction_right_bypass_min_range_m": round(min_right_range, 3),
    }

    # 2. High-res 4:3 (1280x960) Gate S1 Overview & Street Chase renders
    set_traffic_light(model, "red")
    set_junction_sign(model, "straight")
    set_robot_pose(model, data, spawn["pos"], float(spawn["yaw_rad"]))

    with mujoco.Renderer(model, height=960, width=1280) as r_hi:
        r_hi.update_scene(data, camera="overview")
        Image.fromarray(r_hi.render()).save(out_dir / "gate_s1_city_overview.png")

        r_hi.update_scene(data, camera="street_chase")
        Image.fromarray(r_hi.render()).save(out_dir / "gate_s1_street_chase.png")

        r_hi.update_scene(data, camera="top_down")
        top_img = Image.fromarray(r_hi.render()).copy()

    # 3. 640x480 Front-Camera Station Captures + Dynamic Traffic Light & Road Sign Checks + FPS Benchmark
    poses = cfg["inspection_poses"]
    sign_by_name = {s["name"]: s for s in cfg["road_signs"]}
    front_frames: dict[str, np.ndarray] = {}
    sign_metrics: dict[str, dict] = {}

    with mujoco.Renderer(model, height=480, width=640) as r_cam:
        # Station A: South stop line -> Red vs Yellow vs Green dynamic traffic light test
        set_robot_pose(model, data, poses["south_traffic_light"]["pos"], float(poses["south_traffic_light"]["yaw_rad"]))
        set_traffic_light(model, "red")
        r_cam.update_scene(data, camera="front_camera")
        img_tl_red = r_cam.render().copy()

        set_traffic_light(model, "yellow")
        r_cam.update_scene(data, camera="front_camera")
        img_tl_yellow = r_cam.render().copy()

        set_traffic_light(model, "green")
        r_cam.update_scene(data, camera="front_camera")
        img_tl_green = r_cam.render().copy()

        # Verify Red / Yellow / Green lens pixel selectivity above the front_camera horizon (y < 185, excludes sunlit yellow lane & red stop line!)
        def count_signal_colors(im: np.ndarray) -> tuple[int, int, int]:
            roi = im[:185, :, :]
            r_px = int(np.sum((roi[:, :, 0] > 180) & (roi[:, :, 1] < 80) & (roi[:, :, 2] < 80)))
            y_px = int(np.sum((roi[:, :, 0] > 180) & (roi[:, :, 1] > 140) & (roi[:, :, 2] < 80)))
            g_px = int(np.sum((roi[:, :, 1] > 180) & (roi[:, :, 0] < 90) & (roi[:, :, 2] < 130)))
            return r_px, y_px, g_px

        r_on, r_y_leak, r_g_leak = count_signal_colors(img_tl_red)
        y_r_leak, y_on, y_g_leak = count_signal_colors(img_tl_yellow)
        g_r_leak, g_y_leak, g_on = count_signal_colors(img_tl_green)
        red_pixels, yellow_pixels, green_pixels = r_on, y_on, g_on
        assert r_on > 150 and r_y_leak < 15 and r_g_leak < 15, f"Red signal check failed: {(r_on, r_y_leak, r_g_leak)}"
        assert y_on > 150 and y_r_leak < 15 and y_g_leak < 15, f"Yellow signal check failed: {(y_r_leak, y_on, y_g_leak)}"
        assert g_on > 150 and g_r_leak < 15 and g_y_leak < 15, f"Green signal check failed: {(g_r_leak, g_y_leak, g_on)}"
        set_traffic_light(model, "red")
        front_frames["south_traffic_light"] = img_tl_red

        # Save raw 640x480 station frames as we capture them so visual evidence is always available
        raw_dir = out_dir / "front_cam_raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        Image.fromarray(img_tl_red).save(raw_dir / "south_tl_red.png")
        Image.fromarray(img_tl_yellow).save(raw_dir / "south_tl_yellow.png")
        Image.fromarray(img_tl_green).save(raw_dir / "south_tl_green.png")

        # Station B: West T-junction -> Straight-Ahead regulatory sign and live switch to Turn-Right
        set_robot_pose(model, data, poses["west_junction"]["pos"], float(poses["west_junction"]["yaw_rad"]))
        set_junction_sign(model, "straight")
        r_cam.update_scene(data, camera="front_camera")
        img_junc_straight = r_cam.render().copy()
        Image.fromarray(img_junc_straight).save(raw_dir / "west_sign_straight.png")
        junc_proj = project_road_sign_bbox(model, data, sign_by_name["west_junction_sign"])
        sign_metrics["straight"] = {
            **junc_proj,
            **verify_rendered_road_sign(model, data, sign_by_name["west_junction_sign"], img_junc_straight, "straight"),
        }

        set_junction_sign(model, "right_turn")
        r_cam.update_scene(data, camera="front_camera")
        img_junc_right = r_cam.render().copy()
        Image.fromarray(img_junc_right).save(raw_dir / "west_sign_right_turn.png")
        full_diff = float(np.mean(np.abs(img_junc_straight.astype(float) - img_junc_right.astype(float))))
        u0, v0, u1, v1 = [int(round(x)) for x in junc_proj["bbox_uv"]]
        roi_diff = float(
            np.mean(np.abs(img_junc_straight[v0:v1, u0:u1].astype(float) - img_junc_right[v0:v1, u0:u1].astype(float)))
        )
        assert full_diff > 0.05 and roi_diff > 12.0, (
            f"West junction sign switch did not clearly change arrow pixels (full_diff={full_diff:.4f}, roi_diff={roi_diff:.2f})"
        )
        sign_metrics["right_turn"] = {
            **project_road_sign_bbox(model, data, sign_by_name["west_junction_sign"]),
            **verify_rendered_road_sign(model, data, sign_by_name["west_junction_sign"], img_junc_right, "right_turn"),
            "switch_full_frame_diff": round(full_diff, 4),
            "switch_sign_roi_diff": round(roi_diff, 2),
        }
        set_junction_sign(model, "straight")
        front_frames["west_junction"] = img_junc_straight

        # Station C: North construction zone -> Cones + Barricade + Roadwork warning sign + 0.60 m right bypass
        set_robot_pose(model, data, poses["north_construction"]["pos"], float(poses["north_construction"]["yaw_rad"]))
        r_cam.update_scene(data, camera="front_camera")
        img_con = r_cam.render().copy()
        Image.fromarray(img_con).save(raw_dir / "north_sign_construction.png")
        sign_metrics["construction"] = {
            **project_road_sign_bbox(model, data, sign_by_name["north_construction_sign"]),
            **verify_rendered_road_sign(model, data, sign_by_name["north_construction_sign"], img_con, "construction"),
        }
        front_frames["north_construction"] = img_con

        # Station D: Central cross-street -> Parking 'P' sign + 0.60 m parking bay
        set_robot_pose(model, data, poses["central_parking"]["pos"], float(poses["central_parking"]["yaw_rad"]))
        r_cam.update_scene(data, camera="front_camera")
        img_park = r_cam.render().copy()
        Image.fromarray(img_park).save(raw_dir / "central_sign_parking.png")
        sign_metrics["parking"] = {
            **project_road_sign_bbox(model, data, sign_by_name["central_parking_sign"]),
            **verify_rendered_road_sign(model, data, sign_by_name["central_parking_sign"], img_park, "parking"),
        }
        front_frames["central_parking"] = img_park

        # Assert every traffic sign is completely inside frame and crisp (>= 40 px wide, >= 35 px tall)
        for key in ("straight", "right_turn", "parking", "construction"):
            m = sign_metrics[key]
            assert m["in_frame"], f"Road sign {key} clipped out of front_camera frame: {m}"
            assert m["sign_width_px"] >= 40.0 and m["sign_height_px"] >= 35.0, (
                f"Road sign {key} too small ({m['sign_width_px']}x{m['sign_height_px']} px): {m}"
            )

        # 4. CPU software EGL FPS benchmark (60 frames at 640x480 with live physics stepping)
        set_robot_pose(model, data, spawn["pos"], float(spawn["yaw_rad"]))
        data.ctrl[0:3] = lekiwi_ik(0.18, 0.0, 0.0)
        # Warmup 5 frames
        for _ in range(5):
            mujoco.mj_step(model, data)
            r_cam.update_scene(data, camera="front_camera")
            _ = r_cam.render()
        n_bench = 60
        frame_times = []
        for _ in range(n_bench):
            t0 = time.perf_counter()
            mujoco.mj_step(model, data)
            r_cam.update_scene(data, camera="front_camera")
            _ = r_cam.render()
            frame_times.append(time.perf_counter() - t0)
        mean_ms = float(np.mean(frame_times) * 1000.0)
        med_ms = float(np.median(frame_times) * 1000.0)
        fps = 1000.0 / max(mean_ms, 1e-6)
        bench_report = {
            "resolution": [640, 480],
            "frames": n_bench,
            "mean_ms": round(mean_ms, 2),
            "median_ms": round(med_ms, 2),
            "fps": round(fps, 2),
            "traffic_light_red_px": red_pixels,
            "traffic_light_yellow_px": yellow_pixels,
            "traffic_light_green_px": green_pixels,
        }

    # 5. Assemble 4:3 (1280x960) Gate S1 2x2 Front-Camera Inspection Grid (bottom caption strips keep signs & gantry 100% unoccluded)
    grid = Image.new("RGB", (1280, 960), (20, 22, 26))
    draw = ImageDraw.Draw(grid, "RGBA")
    panels = [
        ("south_traffic_light", (0, 0), f"1. South Stop Line -> Traffic Light (R={red_pixels}px, Y={yellow_pixels}px, G={green_pixels}px)"),
        (
            "west_junction",
            (640, 0),
            f"2. West T-Junction -> Straight/Right-Turn Sign ({sign_metrics['straight']['sign_width_px']}px @ {sign_metrics['straight']['distance_m']}m)",
        ),
        (
            "north_construction",
            (0, 480),
            f"3. North Construction -> Roadwork Sign ({sign_metrics['construction']['sign_width_px']}px) + 3 Cones + 0.60m Bypass",
        ),
        (
            "central_parking",
            (640, 480),
            f"4. Central Street -> Parking 'P' Sign ({sign_metrics['parking']['sign_width_px']}px) + 0.60x0.60m Parking Bay",
        ),
    ]
    for key, (ox, oy), caption in panels:
        grid.paste(Image.fromarray(front_frames[key]), (ox, oy))
        draw.rectangle((ox, oy + 452, ox + 640, oy + 480), fill=(14, 18, 24, 215))
        draw.text((ox + 10, oy + 460), caption, fill=(244, 246, 250, 255))
    draw.line([(640, 0), (640, 960)], fill=(230, 234, 240, 255), width=2)
    draw.line([(0, 480), (1280, 480)], fill=(230, 234, 240, 255), width=2)
    grid.save(out_dir / "gate_s1_front_cam_grid.png")

    # 6. Assemble 4:3 (1280x960) Top-Down LiDAR & Clearance Verification Diagnostic Image
    ov = top_img.copy()
    d2 = ImageDraw.Draw(ov, "RGBA")
    # Compute exact world-to-pixel projection for top_down camera
    set_robot_pose(model, data, spawn["pos"], float(spawn["yaw_rad"]))
    cam_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "top_down")
    cam_pos = data.cam_xpos[cam_id]
    cam_mat = data.cam_xmat[cam_id].reshape(3, 3)
    fy_td = (960 * 0.5) / math.tan(math.radians(float(model.cam_fovy[cam_id])) * 0.5)

    def proj_td(wx: float, wy: float, wz: float = 0.02) -> tuple[float, float]:
        rel = cam_mat.T @ (np.array([wx, wy, wz]) - cam_pos)
        depth = -float(rel[2])
        return (1280 * 0.5 + fy_td * float(rel[0]) / depth, 960 * 0.5 - fy_td * float(rel[1]) / depth)

    # Highlight guaranteed obstruction-free clearance zones (green translucent boxes)
    nb = cfg["circuit"]["clearance_zones"]["north_construction_bypass"]
    p_tl = proj_td(nb["x_min"], nb["y_max"])
    p_br = proj_td(nb["x_max"], nb["y_min"])
    d2.rectangle((p_tl[0], p_tl[1], p_br[0], p_br[1]), fill=(40, 220, 110, 68), outline=(40, 255, 130, 235), width=3)
    d2.text((p_tl[0] + 8, p_tl[1] + 6), "CLEAR BYPASS >= 0.60 m", fill=(235, 255, 240, 255))

    pb = cfg["circuit"]["clearance_zones"]["central_parking_bay"]
    p_tl2 = proj_td(pb["x_min"], pb["y_max"])
    p_br2 = proj_td(pb["x_max"], pb["y_min"])
    d2.rectangle((p_tl2[0], p_tl2[1], p_br2[0], p_br2[1]), fill=(50, 175, 255, 72), outline=(80, 210, 255, 235), width=3)
    d2.text((p_tl2[0] + 6, p_br2[1] - 18), "0.60x0.60m BAY", fill=(235, 248, 255, 255))

    # Draw 360-deg LiDAR rays & hit points at North Construction (-0.52, 1.50) (cyan) and South Start (0.55, -1.50) (magenta)
    for (rx, ry), ranges, hits, ray_rgba, dot_rgba in (
        ((-0.52, 1.50), ranges_con, hits_con, (0, 235, 255, 55), (0, 255, 255, 235)),
        ((spawn["pos"][0], spawn["pos"][1]), ranges_start, hits_start, (255, 90, 220, 45), (255, 110, 235, 235)),
    ):
        o_px = proj_td(rx, ry, 0.157)
        for idx in range(0, len(ranges), 3):
            if np.isfinite(ranges[idx]):
                h_px = proj_td(float(hits[idx, 0]), float(hits[idx, 1]), 0.157)
                d2.line([o_px, h_px], fill=ray_rgba, width=1)
        for idx in range(len(ranges)):
            if np.isfinite(ranges[idx]):
                h_px = proj_td(float(hits[idx, 0]), float(hits[idx, 1]), 0.157)
                d2.ellipse((h_px[0] - 2, h_px[1] - 2, h_px[0] + 2, h_px[1] + 2), fill=dot_rgba)
        d2.ellipse((o_px[0] - 6, o_px[1] - 6, o_px[0] + 6, o_px[1] + 6), fill=(255, 255, 255, 255), outline=(20, 20, 20, 255), width=2)

    # Legend banner
    d2.rectangle((0, 0, 1280, 42), fill=(16, 20, 26, 225))
    d2.text(
        (16, 12),
        (
            f"Gate S1 LiDAR & Clearance Audit (z=0.1571 m, 450 rays) | "
            f"Cyan: Construction scan (cone/barricade hits={total_con_hits}, right bypass={min_right_range:.2f} m) | "
            f"Magenta: South start scan ({valid_start}/450 hits) | Green: >=0.60 m bypass | Blue: 0.60x0.60 m bay"
        ),
        fill=(245, 248, 252, 255),
    )
    ov.save(out_dir / "gate_s1_lidar_clearance.png")

    return lidar_report, sign_metrics, bench_report


def check_helipads_and_kite1(model_kite1: mujoco.MjModel, cfg: dict, out_dir: Path) -> dict:
    """Verify dual rooftop helipads H1/H2, tree-canopy clamp, Kite-1 settle, takeoff/hover ToF & Gate S1 renders."""
    out_dir.mkdir(parents=True, exist_ok=True)
    data = mujoco.MjData(model_kite1)
    mujoco.mj_resetData(model_kite1, data)
    mujoco.mj_forward(model_kite1, data)

    # 1. Verify tree canopy group-4 colliders stay strictly z_bot >= 0.175 m (> LeKiwi lidar_z = 0.1571 m)
    lidar_z = float(cfg["robot"]["spawn"]["lidar_height_m"])
    min_canopy_z_bot = math.inf
    for tree in cfg["trees"]:
        cid = mujoco.mj_name2id(model_kite1, mujoco.mjtObj.mjOBJ_GEOM, f"col_{tree['id']}_canopy")
        assert cid >= 0, f"Missing aerial canopy collider for {tree['id']}"
        z_bot = float(model_kite1.geom_pos[cid, 2] - model_kite1.geom_size[cid, 0])
        min_canopy_z_bot = min(min_canopy_z_bot, z_bot)
        assert z_bot >= 0.1749 and z_bot > lidar_z + 0.015, (
            f"Tree canopy {tree['id']} z_bot={z_bot:.4f} m encroaches on lidar_z={lidar_z:.4f} m"
        )

    # 2. Verify H1 & H2 rooftop helipad ray surface accuracy (both group-4 collider and group-0 visual mesh)
    down = np.array([0.0, 0.0, -1.0], dtype=np.float64)
    grp_col = np.array([0, 0, 0, 0, 1, 0], dtype=np.uint8)
    grp_vis = np.array([1, 0, 0, 0, 0, 0], dtype=np.uint8)
    helipad_checks = {}
    for b in cfg["buildings"]:
        hp = b.get("helipad")
        if not hp:
            continue
        cx, cy = b["xy"]
        h = float(b["height_m"])
        expected_z = float(hp["deck_z_m"])
        parapet_top_z = h + 0.034
        z_start = expected_z + 0.50
        col_zs = []
        vis_zs = []
        for ox, oy in ((0.0, 0.0), (0.12, 0.0), (-0.12, 0.0), (0.0, 0.12), (0.0, -0.12)):
            p0 = np.array([cx + ox, cy + oy, z_start], dtype=np.float64)
            gid_c = np.array([-1], dtype=np.int32)
            dc = mujoco.mj_ray(model_kite1, data, p0, down, grp_col, 1, -1, gid_c)
            assert int(gid_c[0]) >= 0, f"Helipad {hp['id']} collider ray missed"
            col_zs.append(z_start - dc)
            gid_v = np.array([-1], dtype=np.int32)
            dv = mujoco.mj_ray(model_kite1, data, p0, down, grp_vis, 1, -1, gid_v)
            assert int(gid_v[0]) >= 0, f"Helipad {hp['id']} visual ray missed"
            vis_zs.append(z_start - dv)
        assert all(abs(z - expected_z) < 0.0015 for z in col_zs), f"Helipad {hp['id']} collider z mismatch: {col_zs}"
        assert all(abs(z - expected_z) < 0.0015 for z in vis_zs), f"Helipad {hp['id']} visual z mismatch: {vis_zs}"
        clearance_above_parapet = expected_z - parapet_top_z
        assert clearance_above_parapet >= 0.0055, (
            f"Helipad {hp['id']} must stand >=6 mm above parapet ({clearance_above_parapet:.4f} m)"
        )
        helipad_checks[hp["id"]] = {
            "building": b["id"],
            "xy": [cx, cy],
            "deck_z_col_m": round(float(np.mean(col_zs)), 5),
            "deck_z_vis_m": round(float(np.mean(vis_zs)), 5),
            "above_parapet_mm": round(clearance_above_parapet * 1000.0, 2),
        }
    assert set(helipad_checks.keys()) == {"H1", "H2"}, f"Expected H1 and H2 helipads, got {helipad_checks}"

    # 3. Kite-1 rest settle on H1 for 0.5 s (|z - 0.960| < 0.005 m, 0 warnings)
    vspec = cfg["robot"]["variants"]["kite1"]
    spawn = vspec["spawn"]
    set_robot_pose(model_kite1, data, spawn["pos"], float(spawn["yaw_rad"]))
    for _ in range(round(0.5 / model_kite1.opt.timestep)):
        mujoco.mj_step(model_kite1, data)
    settle_warnings = sum(int(w.number) for w in data.warning)
    settle_z = float(data.qpos[2])
    assert settle_warnings == 0 and np.isfinite(data.qpos).all(), f"Kite-1 settle unstable (warnings={settle_warnings})"
    assert abs(settle_z - 0.960) < 0.005, f"Kite-1 settle z={settle_z:.5f} m drifted from H1 0.960 m"

    # Capture 4:3 (1280x960) Gate S1 Helipad Closeup with Kite-1 resting cleanly on H1
    with mujoco.Renderer(model_kite1, height=960, width=1280) as r_hi:
        r_hi.update_scene(data, camera="helipad_closeup")
        Image.fromarray(r_hi.render()).save(out_dir / "gate_s1_helipad_closeup.png")

    # 4. Closed-loop vertical takeoff & hover above H1 (+0.50 m AGL -> z = 1.46 m), verify ToF & FPV
    drone_bid = mujoco.mj_name2id(model_kite1, mujoco.mjtObj.mjOBJ_BODY, "kite1")
    mass_kg = float(model_kite1.body_subtreemass[drone_bid])
    thrust_ids = [mujoco.mj_name2id(model_kite1, mujoco.mjtObj.mjOBJ_ACTUATOR, f"rotor_{i}_thrust") for i in range(4)]
    spin_ids = [mujoco.mj_name2id(model_kite1, mujoco.mjtObj.mjOBJ_ACTUATOR, f"rotor_{i}_spin") for i in range(4)]
    tof_sid = mujoco.mj_name2id(model_kite1, mujoco.mjtObj.mjOBJ_SENSOR, "tof_down_range")
    assert all(a >= 0 for a in thrust_ids) and tof_sid >= 0
    tof_adr = int(model_kite1.sensor_adr[tof_sid])

    z_target = 1.460
    hover_f_total = mass_kg * 9.81
    for _ in range(round(2.5 / model_kite1.opt.timestep)):
        z_cur = float(data.qpos[2])
        vz_cur = float(data.qvel[2])
        # Simple vertical PD + attitude damping keeping drone level during climb/hover
        w, qx, qy, qz = [float(v) for v in data.qpos[3:7]]
        roll = math.atan2(2.0 * (w * qx + qy * qz), 1.0 - 2.0 * (qx * qx + qy * qy))
        pitch = math.asin(max(-1.0, min(1.0, 2.0 * (w * qy - qz * qx))))
        wx, wy, wz = [float(v) for v in data.qvel[3:6]]
        fz = max(0.0, min(8.2, hover_f_total + 4.0 * (z_target - z_cur) - 2.4 * vz_cur))
        mx = -0.08 * roll - 0.015 * wx
        my = -0.08 * pitch - 0.015 * wy
        mz = -0.01 * wz
        L = 0.055
        k_tau = 0.016
        f0 = 0.25 * (fz - mx / L - my / L - mz / k_tau)
        f1 = 0.25 * (fz + mx / L + my / L - mz / k_tau)
        f2 = 0.25 * (fz + mx / L - my / L + mz / k_tau)
        f3 = 0.25 * (fz - mx / L + my / L + mz / k_tau)
        for idx, fi in enumerate((f0, f1, f2, f3)):
            fi_c = max(0.0, min(2.2, fi))
            data.ctrl[thrust_ids[idx]] = fi_c
            if spin_ids[idx] >= 0:
                sign = 1.0 if idx in (0, 1) else -1.0
                data.ctrl[spin_ids[idx]] = sign * 260.0 * math.sqrt(max(fi_c, 0.0) / 0.65)
        mujoco.mj_step(model_kite1, data)

    hover_z = float(data.qpos[2])
    tof_hover = float(data.sensordata[tof_adr])
    expected_tof = (hover_z - 0.960) + 0.0065
    assert abs(hover_z - z_target) < 0.04, f"Kite-1 failed to hold z={z_target} m (got {hover_z:.4f} m)"
    assert abs(tof_hover - expected_tof) < 0.025, (
        f"Kite-1 hover ToF mismatch: got {tof_hover:.4f} m, expected {expected_tof:.4f} m"
    )

    # Render unobstructed 640x480 onboard front_camera FPV overlooking the city from H1 hover
    with mujoco.Renderer(model_kite1, height=480, width=640) as r_fpv:
        r_fpv.update_scene(data, camera="front_camera")
        fpv_rgb = r_fpv.render().copy()
        Image.fromarray(fpv_rgb).save(out_dir / "gate_s1_kite1_fpv.png")
        r_fpv.enable_segmentation_rendering()
        r_fpv.update_scene(data, camera="front_camera")
        seg = r_fpv.render()
        r_fpv.disable_segmentation_rendering()

    drone_gids = {
        gid for gid in range(model_kite1.ngeom)
        if (mujoco.mj_id2name(model_kite1, mujoco.mjtObj.mjOBJ_BODY, int(model_kite1.geom_bodyid[gid])) or "").startswith(("kite1", "rotor_"))
    }
    self_px = int(np.sum((seg[:, :, 1] == int(mujoco.mjtObj.mjOBJ_GEOM)) & np.isin(seg[:, :, 0], list(drone_gids))))
    self_occ_pct = 100.0 * self_px / (640.0 * 480.0)
    assert self_occ_pct < 0.5, f"Kite-1 front_camera self-occluded in city-sandbox: {self_occ_pct:.2f}%"

    return {
        "min_tree_canopy_z_bot_m": round(min_canopy_z_bot, 4),
        "helipads": helipad_checks,
        "kite1_settle_z_m": round(settle_z, 5),
        "kite1_settle_warnings": settle_warnings,
        "kite1_hover_z_m": round(hover_z, 4),
        "kite1_hover_tof_m": round(tof_hover, 4),
        "kite1_fpv_self_occlusion_pct": round(self_occ_pct, 4),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    egl_dev = configure_software_egl()
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))

    # 1. Verify imported LeKiwi & Kite-1 robot assets & zero hardcoded user paths
    robot_verify = import_lekiwi.verify_assets()
    kite1_verify = import_kite1.verify_assets()
    bad_paths = check_no_hardcoded_user_paths()
    assert not bad_paths, f"Found hardcoded user home paths in: {bad_paths}"

    # 2. Verify world.yaml & config hash freshness + road_signs schema on ALL THREE variants
    world_yaml = ROOT / "city-sandbox" / "world.yaml"
    world_doc = json.loads(world_yaml.read_text(encoding="utf-8"))
    assert world_doc["name"] == "city-sandbox"
    for cat_key in ("label_zh", "max_robots", "cover", "description", "description_zh", "highlights", "highlights_zh"):
        assert cat_key in world_doc, f"city-sandbox/world.yaml missing catalog key {cat_key!r}"
    assert "mobile-lekiwi" in world_doc["supports"]
    assert "mobile-manipulator-lekiwi" in world_doc["supports"]
    assert "drone-kite1" in world_doc["supports"]
    assert "drone-kite1" in world_doc["spawn"].get("by_body", {})

    cfg_sha = hashlib.sha256(CONFIG_PATH.read_bytes()).hexdigest()
    robot_sha = hashlib.sha256((ROOT / "robots/lekiwi/UPSTREAM.json").read_bytes()).hexdigest()
    kite1_sha = hashlib.sha256((ROOT / "robots/kite1/UPSTREAM.json").read_bytes()).hexdigest()
    arena_base = ROOT / "build" / "city-sandbox-lekiwi.xml"
    arena_full = ROOT / "build" / "city-sandbox-lekiwi-full.xml"
    arena_kite1 = ROOT / "build" / "city-sandbox-kite1.xml"
    for label, arena, expected_rsha in (
        ("lekiwi_base", arena_base, robot_sha),
        ("lekiwi_full", arena_full, robot_sha),
        ("kite1", arena_kite1, kite1_sha),
    ):
        meta = json.loads(arena.with_suffix(".json").read_text(encoding="utf-8"))
        assert meta["source_config_sha256"] == cfg_sha, f"{label} metadata config hash stale"
        assert meta["robot_upstream_sha256"] == expected_rsha, f"{label} metadata robot hash stale"
        assert "apriltag_signs" not in meta, f"{label} metadata still contains stale apriltag_signs key"
        assert meta.get("road_signs") == cfg["road_signs"], f"{label} metadata road_signs disagrees with config.json"

    # 3. Compile all three variants cleanly and verify zero AprilTag symbols, geom discipline, clearances & signs!
    model_base = mujoco.MjModel.from_xml_path(str(arena_base))
    model_full = mujoco.MjModel.from_xml_path(str(arena_full))
    model_kite1 = mujoco.MjModel.from_xml_path(str(arena_kite1))
    check_no_residual_apriltag_symbols(model_base, "lekiwi_base")
    check_no_residual_apriltag_symbols(model_full, "lekiwi_full")
    check_no_residual_apriltag_symbols(model_kite1, "kite1")
    data_full = mujoco.MjData(model_full)
    set_robot_pose(model_full, data_full, cfg["robot"]["spawn"]["pos"], float(cfg["robot"]["spawn"]["yaw_rad"]))
    for _ in range(round(0.3 / model_full.opt.timestep)):
        mujoco.mj_step(model_full, data_full)
    full_warnings = sum(int(w.number) for w in data_full.warning)
    assert full_warnings == 0 and np.isfinite(data_full.qpos).all(), "lekiwi_full settle unstable"

    # 4. Run full discipline, clearance, physics, gantry traversal, LiDAR, road signs, FPS, Kite-1 & Gate S1 renders
    group_report = check_group_and_geom_discipline(model_base)
    group_report_full = check_group_and_geom_discipline(model_full)
    group_report_kite1 = check_group_and_geom_discipline(model_kite1)
    assert 150 <= group_report["total_geoms"] <= 400, f"base geom count outside 150-400 budget: {group_report}"
    assert 150 <= group_report_full["total_geoms"] <= 400, f"full geom count outside 150-400 budget: {group_report_full}"
    assert 150 <= group_report_kite1["total_geoms"] <= 400, f"kite1 geom count outside 150-400 budget: {group_report_kite1}"

    data_base = mujoco.MjData(model_base)
    clearance_report = check_clearances(model_base, data_base, cfg)
    _ = check_clearances(model_full, data_full, cfg)
    physics_report = check_physics_and_holonomic_drive(model_base, cfg)
    gantry_base = check_gantry_traversal(model_base, "lekiwi_base")
    gantry_full = check_gantry_traversal(model_full, "lekiwi_full")
    lidar_report, sign_report, bench_report = render_gate_s1_images_and_benchmark(model_base, cfg, args.out_dir)
    sign_report_full = verify_variant_road_signs_front_camera(model_full, cfg)
    helipad_kite1_report = check_helipads_and_kite1(model_kite1, cfg, args.out_dir)

    report = {
        "status": "PASS",
        "mujoco_version": mujoco.__version__,
        "software_egl_device_id": egl_dev,
        "robot_import": robot_verify,
        "kite1_import": kite1_verify,
        "lekiwi_full_compile_and_settle": {
            "geoms": int(model_full.ngeom),
            "warnings": full_warnings,
            "geom_discipline": group_report_full,
            "road_signs_front_camera_verified": sorted(sign_report_full.keys()),
        },
        "kite1_helipads_and_flight": {
            "geoms": int(model_kite1.ngeom),
            "geom_discipline": group_report_kite1,
            **helipad_kite1_report,
        },
        "geom_discipline": group_report,
        "clearances": clearance_report,
        "physics_and_holonomic_drive": physics_report,
        "gantry_traversal": {"lekiwi_base": gantry_base, "lekiwi_full": gantry_full},
        "lidar_360": lidar_report,
        "road_signs_front_camera": sign_report,
        "cpu_software_egl_benchmark": bench_report,
        "gate_s1_renders": [
            "gate_s1_city_overview.png",
            "gate_s1_street_chase.png",
            "gate_s1_front_cam_grid.png",
            "gate_s1_lidar_clearance.png",
            "gate_s1_helipad_closeup.png",
            "gate_s1_kite1_fpv.png",
        ],
    }
    (args.out_dir / "verification_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
