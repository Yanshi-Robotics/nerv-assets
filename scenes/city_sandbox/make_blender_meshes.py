#!/usr/bin/env python3
"""Build high-fidelity UV-mapped 3D meshes for city_sandbox using Blender 5.2.1 LTS (CPU-only).

Invoked headlessly:
    blender --background --python scenes/city_sandbox/make_blender_meshes.py

All geometry is authored in canonical MuJoCo world coordinates (+X east, +Y north, +Z up)
with explicit UVs and normals, exported via obj_export(forward_axis='Y', up_axis='Z') so
vertices match world coordinates identically.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random

import bmesh
import bpy
from mathutils import Matrix, Vector

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
MESH_DIR = HERE / "meshes"

# Exact UV/contour constants shared with make_textures.py
SIGN_UV_FILL = 0.94
TRIANGLE_CORNER_RADIUS_M = 0.014
ROUNDED_SQUARE_CORNER_RADIUS_M = 0.016
TRIANGLE_TEX_SIZE = (640.0, 568.0)


def sign_contour_points(
    shape: str,
    bw: float,
    bh: float,
    margin: float = 0.0,
) -> list[tuple[float, float]]:
    """Return strictly convex CCW 2D contour points (local_r, local_z) centered at (0, 0)."""
    if shape == "circle":
        rad = bw * 0.5 + margin
        n = 48
        return [(rad * math.cos(2.0 * math.pi * i / n), rad * math.sin(2.0 * math.pi * i / n)) for i in range(n)]
    if shape == "rounded_square":
        rc_base = ROUNDED_SQUARE_CORNER_RADIUS_M
        rc = rc_base + margin
        hx = bw * 0.5 - rc_base
        hy = bh * 0.5 - rc_base
        segs = 8
        corners = [
            (hx, hy, 0.0, 90.0),
            (-hx, hy, 90.0, 180.0),
            (-hx, -hy, 180.0, 270.0),
            (hx, -hy, 270.0, 360.0),
        ]
        pts: list[tuple[float, float]] = []
        for cx, cy, a0, a1 in corners:
            for i in range(segs + 1):
                ang = math.radians(a0 + (a1 - a0) * (i / segs))
                pts.append((cx + rc * math.cos(ang), cy + rc * math.sin(ang)))
        return pts
    if shape == "triangle":
        rc_base = TRIANGLE_CORNER_RADIUS_M
        rc = rc_base + margin
        l_c = bw - 2.0 * rc_base
        r_tri = l_c / (2.0 * math.sqrt(3.0))
        z_top_c = 1.5 * r_tri
        z_bot_c = -1.5 * r_tri
        segs = 12
        corners = [
            (0.0, z_top_c, 30.0, 150.0),
            (-l_c * 0.5, z_bot_c, 150.0, 270.0),
            (l_c * 0.5, z_bot_c, 270.0, 390.0),
        ]
        pts = []
        for cx, cz, a0, a1 in corners:
            for i in range(segs + 1):
                ang = math.radians(a0 + (a1 - a0) * (i / segs))
                pts.append((cx + rc * math.cos(ang), cz + rc * math.sin(ang)))
        return pts
    raise ValueError(f"Unsupported road sign shape: {shape!r}")


def _point_in_poly_2d(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    """Ray-casting 2D point-in-polygon test used to seat street furniture cleanly on raised sidewalks."""
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            x_int = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_int:
                inside = not inside
    return inside


def add_sign_plate_prism(
    bm: bmesh.types.BMesh,
    contour_rz: list[tuple[float, float]],
    px: float,
    py: float,
    z_center: float,
    nx: float,
    ny: float,
    d_front: float,
    d_back: float,
    *,
    front_uv_fn=None,
    back_uv_fn=None,
    edge_uv: tuple[float, float] = (0.02, 0.02),
) -> None:
    """Extrude a shaped traffic sign contour along -normal from d_front to d_back."""
    rx, ry = -ny, nx
    uv_layer = bm.loops.layers.uv.verify()

    f_verts = [
        bm.verts.new((px - nx * d_front + rx * lr, py - ny * d_front + ry * lr, z_center + lz))
        for lr, lz in contour_rz
    ]
    b_verts = [
        bm.verts.new((px - nx * d_back + rx * lr, py - ny * d_back + ry * lr, z_center + lz))
        for lr, lz in contour_rz
    ]

    f_front = bm.faces.new(f_verts)
    for loop, (lr, lz) in zip(f_front.loops, contour_rz):
        loop[uv_layer].uv = front_uv_fn(lr, lz) if front_uv_fn is not None else edge_uv

    f_back = bm.faces.new(list(reversed(b_verts)))
    for loop, (lr, lz) in zip(f_back.loops, reversed(contour_rz)):
        loop[uv_layer].uv = back_uv_fn(lr, lz) if back_uv_fn is not None else edge_uv

    n = len(contour_rz)
    for i in range(n):
        j = (i + 1) % n
        sf = bm.faces.new((f_verts[i], b_verts[i], b_verts[j], f_verts[j]))
        for loop in sf.loops:
            loop[uv_layer].uv = edge_uv


def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def add_box_uv(
    bm: bmesh.types.BMesh,
    center: tuple[float, float, float],
    size: tuple[float, float, float],
    *,
    yaw_rad: float = 0.0,
    uv_scale: tuple[float, float] = (1.0, 1.0),
    uv_rect: tuple[float, float, float, float] | None = None,
    bevel_width: float = 0.0,
) -> list[bmesh.types.BMFace]:
    """Add an oriented box with clean per-face box UVs (or fixed UV sub-rect)."""
    sx, sy, sz = size
    before_verts = set(bm.verts)
    ret = bmesh.ops.create_cube(bm, size=1.0)
    verts = ret["verts"]
    bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=verts)

    if bevel_width > 0.0:
        edges = list({e for v in verts for e in v.link_edges})
        bmesh.ops.bevel(
            bm,
            geom=edges,
            offset=bevel_width,
            segments=2,
            affect="EDGES",
            clamp_overlap=True,
        )
    verts = [v for v in bm.verts if v not in before_verts]
    bm.normal_update()

    # Collect faces belonging to this box before moving to world space so UVs stay local
    vert_set = set(verts)
    faces = [f for f in bm.faces if all(v in vert_set for v in f.verts)]

    uv_layer = bm.loops.layers.uv.verify()
    us, vs = uv_scale
    for f in faces:
        n = f.normal
        ax, ay, az = abs(n.x), abs(n.y), abs(n.z)
        for loop in f.loops:
            co = loop.vert.co
            if uv_rect is not None:
                u0, v0, u1, v1 = uv_rect
                if az >= ax and az >= ay:
                    lu = (co.x / max(sx, 1e-6)) + 0.5
                    lv = (co.y / max(sy, 1e-6)) + 0.5
                elif ax >= ay:
                    lu = (co.y / max(sy, 1e-6)) + 0.5
                    lv = (co.z / max(sz, 1e-6)) + 0.5
                else:
                    lu = (co.x / max(sx, 1e-6)) + 0.5
                    lv = (co.z / max(sz, 1e-6)) + 0.5
                loop[uv_layer].uv = (u0 + lu * (u1 - u0), v0 + lv * (v1 - v0))
            else:
                if az >= ax and az >= ay:
                    loop[uv_layer].uv = ((co.x + sx * 0.5) * us, (co.y + sy * 0.5) * vs)
                elif ax >= ay:
                    loop[uv_layer].uv = ((co.y + sy * 0.5) * us, (co.z + sz * 0.5) * vs)
                else:
                    loop[uv_layer].uv = ((co.x + sx * 0.5) * us, (co.z + sz * 0.5) * vs)

    rot = Matrix.Rotation(yaw_rad, 4, "Z")
    trans = Matrix.Translation(Vector(center))
    bmesh.ops.transform(bm, matrix=trans @ rot, verts=verts)
    return faces


def add_cylinder_uv(
    bm: bmesh.types.BMesh,
    center: tuple[float, float, float],
    radius_bot: float,
    radius_top: float,
    height: float,
    *,
    segments: int = 16,
    rot_euler: tuple[float, float, float] = (0.0, 0.0, 0.0),
    uv_rect: tuple[float, float, float, float] | None = None,
    uv_v_by_height: bool = False,
) -> None:
    """Add a tapered cylinder/frustum with cylindrical UVs."""
    ret = bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segments,
        radius1=radius_bot,
        radius2=radius_top,
        depth=height,
    )
    verts = ret["verts"]
    vert_set = set(verts)
    faces = [f for f in bm.faces if all(v in vert_set for v in f.verts)]
    uv_layer = bm.loops.layers.uv.verify()

    u0, v0, u1, v1 = uv_rect if uv_rect is not None else (0.0, 0.0, 1.0, 1.0)
    for f in faces:
        for loop in f.loops:
            co = loop.vert.co
            ang = (math.atan2(co.y, co.x) + math.pi) / (2.0 * math.pi)
            vz = (co.z / max(height, 1e-6)) + 0.5
            if uv_v_by_height:
                loop[uv_layer].uv = (u0 + ang * (u1 - u0), v0 + vz * (v1 - v0))
            else:
                loop[uv_layer].uv = (u0 + ang * (u1 - u0), v0 + vz * (v1 - v0))

    rx, ry, rz = rot_euler
    mat = (
        Matrix.Translation(Vector(center))
        @ Matrix.Rotation(rz, 4, "Z")
        @ Matrix.Rotation(ry, 4, "Y")
        @ Matrix.Rotation(rx, 4, "X")
    )
    bmesh.ops.transform(bm, matrix=mat, verts=verts)


def add_prism_roof(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    z_base: float,
    sx: float,
    sy: float,
    roof_h: float,
    kind: str,
) -> None:
    """Add architectural gable or hipped roof with overhanging eaves and clean UVs."""
    eave = 0.028
    hx = sx * 0.5 + eave
    hy = sy * 0.5 + eave
    z0 = z_base
    z1 = z_base + roof_h
    uv_layer = bm.loops.layers.uv.verify()

    b0 = bm.verts.new((cx - hx, cy - hy, z0))
    b1 = bm.verts.new((cx + hx, cy - hy, z0))
    b2 = bm.verts.new((cx + hx, cy + hy, z0))
    b3 = bm.verts.new((cx - hx, cy + hy, z0))

    if kind == "gable":
        if sx >= sy:
            r0 = bm.verts.new((cx - hx, cy, z1))
            r1 = bm.verts.new((cx + hx, cy, z1))
            f_list = [
                bm.faces.new((b0, b1, r1, r0)),
                bm.faces.new((b2, b3, r0, r1)),
                bm.faces.new((b1, b2, r1)),
                bm.faces.new((b3, b0, r0)),
                bm.faces.new((b3, b2, b1, b0)),
            ]
        else:
            r0 = bm.verts.new((cx, cy - hy, z1))
            r1 = bm.verts.new((cx, cy + hy, z1))
            f_list = [
                bm.faces.new((b1, b2, r1, r0)),
                bm.faces.new((b3, b0, r0, r1)),
                bm.faces.new((b0, b1, r0)),
                bm.faces.new((b2, b3, r1)),
                bm.faces.new((b3, b2, b1, b0)),
            ]
    else:  # hip
        inset_x = min(hx * 0.45, hy * 0.45) if sx >= sy else hx * 0.92
        inset_y = hy * 0.92 if sx >= sy else min(hx * 0.45, hy * 0.45)
        rx = max(hx - inset_x, 0.03)
        ry = max(hy - inset_y, 0.03)
        t0 = bm.verts.new((cx - rx, cy - ry, z1))
        t1 = bm.verts.new((cx + rx, cy - ry, z1))
        t2 = bm.verts.new((cx + rx, cy + ry, z1))
        t3 = bm.verts.new((cx - rx, cy + ry, z1))
        f_list = [
            bm.faces.new((b0, b1, t1, t0)),
            bm.faces.new((b1, b2, t2, t1)),
            bm.faces.new((b2, b3, t3, t2)),
            bm.faces.new((b3, b0, t0, t3)),
            bm.faces.new((t0, t1, t2, t3)),
            bm.faces.new((b3, b2, b1, b0)),
        ]

    for f in f_list:
        for loop in f.loops:
            co = loop.vert.co
            loop[uv_layer].uv = ((co.x - cx) * 1.8 + 0.5, (co.y - cy) * 1.8 + (co.z - z0) * 2.2)


def add_extruded_poly_uv(
    bm: bmesh.types.BMesh,
    poly_xy: list[tuple[float, float]],
    z_bot: float,
    z_top: float,
    *,
    uv_scale: float = 1.2,
) -> None:
    """Extrude a clean 2D CCW polygon from z_bot to z_top with seamless planar/edge UVs."""
    n = len(poly_xy)
    if n < 3:
        return
    # Ensure CCW winding via signed shoelace area
    area2 = sum(
        poly_xy[i][0] * poly_xy[(i + 1) % n][1] - poly_xy[(i + 1) % n][0] * poly_xy[i][1]
        for i in range(n)
    )
    if area2 < 0.0:
        poly_xy = list(reversed(poly_xy))

    uv_layer = bm.loops.layers.uv.verify()
    vb = [bm.verts.new((x, y, z_bot)) for x, y in poly_xy]
    vt = [bm.verts.new((x, y, z_top)) for x, y in poly_xy]

    f_top = bm.faces.new(vt)
    for loop in f_top.loops:
        co = loop.vert.co
        loop[uv_layer].uv = (co.x * uv_scale, co.y * uv_scale)

    f_bot = bm.faces.new(list(reversed(vb)))
    for loop in f_bot.loops:
        co = loop.vert.co
        loop[uv_layer].uv = (co.x * uv_scale, co.y * uv_scale)

    s_acc = 0.0
    dz = z_top - z_bot
    for i in range(n):
        j = (i + 1) % n
        seg_len = math.hypot(poly_xy[j][0] - poly_xy[i][0], poly_xy[j][1] - poly_xy[i][1])
        sf = bm.faces.new((vb[i], vb[j], vt[j], vt[i]))
        u0 = s_acc * uv_scale
        u1 = (s_acc + seg_len) * uv_scale
        v1 = dz * uv_scale
        for loop, uv in zip(sf.loops, [(u0, 0.0), (u1, 0.0), (u1, v1), (u0, v1)]):
            loop[uv_layer].uv = uv
        s_acc += seg_len


def add_facade_box_uv(
    bm: bmesh.types.BMesh,
    center: tuple[float, float, float],
    size: tuple[float, float, float],
    *,
    u_bays_x: float = 1.0,
    u_bays_y: float = 1.0,
    v_bays_z: float = 1.0,
) -> None:
    """Add a building shaft with clean wall-aligned UVs quantized to whole/half window bays (zero corner seams)."""
    cx, cy, cz = center
    sx, sy, sz = size
    hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
    uv_layer = bm.loops.layers.uv.verify()

    v000 = bm.verts.new((cx - hx, cy - hy, cz - hz))
    v100 = bm.verts.new((cx + hx, cy - hy, cz - hz))
    v110 = bm.verts.new((cx + hx, cy + hy, cz - hz))
    v010 = bm.verts.new((cx - hx, cy + hy, cz - hz))
    v001 = bm.verts.new((cx - hx, cy - hy, cz + hz))
    v101 = bm.verts.new((cx + hx, cy - hy, cz + hz))
    v111 = bm.verts.new((cx + hx, cy + hy, cz + hz))
    v011 = bm.verts.new((cx - hx, cy + hy, cz + hz))

    # Each vertical wall maps u in [0, u_bays], v in [0, v_bays_z] cleanly from bottom to top
    walls = [
        ((v000, v100, v101, v001), u_bays_x),  # South (-Y)
        ((v100, v110, v111, v101), u_bays_y),  # East (+X)
        ((v110, v010, v011, v111), u_bays_x),  # North (+Y)
        ((v010, v000, v001, v011), u_bays_y),  # West (-X)
    ]
    for quad, umax in walls:
        f = bm.faces.new(quad)
        for loop, uv in zip(f.loops, [(0.0, 0.0), (umax, 0.0), (umax, v_bays_z), (0.0, v_bays_z)]):
            loop[uv_layer].uv = uv
    # Top & bottom caps use clean masonry band near top/bottom
    f_top = bm.faces.new((v001, v101, v111, v011))
    for loop in f_top.loops:
        loop[uv_layer].uv = (0.02, 0.98)
    f_bot = bm.faces.new((v010, v110, v100, v000))
    for loop in f_bot.loops:
        loop[uv_layer].uv = (0.02, 0.02)


def add_awning(
    bm: bmesh.types.BMesh,
    cx: float,
    cy: float,
    sx: float,
    sy: float,
    side: str,
    palette_idx: int = 0,
) -> None:
    """Add a slanted café/shopfront awning with front valence drop sampling the 3-palette stripe atlas."""
    z_top = 0.215
    z_front = 0.165
    proj = 0.088
    val_h = 0.024
    span_ratio = 0.78

    if side == "north":
        w = sx * span_ratio
        x0, x1 = cx - w * 0.5, cx + w * 0.5
        y_wall = cy + sy * 0.5
        y_out = y_wall + proj
        pts = [(x0, y_wall, z_top), (x1, y_wall, z_top), (x1, y_out, z_front), (x0, y_out, z_front)]
        val = [(x0, y_out, z_front), (x1, y_out, z_front), (x1, y_out, z_front - val_h), (x0, y_out, z_front - val_h)]
    elif side == "south":
        w = sx * span_ratio
        x0, x1 = cx + w * 0.5, cx - w * 0.5
        y_wall = cy - sy * 0.5
        y_out = y_wall - proj
        pts = [(x0, y_wall, z_top), (x1, y_wall, z_top), (x1, y_out, z_front), (x0, y_out, z_front)]
        val = [(x0, y_out, z_front), (x1, y_out, z_front), (x1, y_out, z_front - val_h), (x0, y_out, z_front - val_h)]
    elif side == "east":
        w = sy * span_ratio
        y0, y1 = cy - w * 0.5, cy + w * 0.5
        x_wall = cx + sx * 0.5
        x_out = x_wall + proj
        pts = [(x_wall, y1, z_top), (x_wall, y0, z_top), (x_out, y0, z_front), (x_out, y1, z_front)]
        val = [(x_out, y1, z_front), (x_out, y0, z_front), (x_out, y0, z_front - val_h), (x_out, y1, z_front - val_h)]
    else:  # west
        w = sy * span_ratio
        y0, y1 = cy + w * 0.5, cy - w * 0.5
        x_wall = cx - sx * 0.5
        x_out = x_wall - proj
        pts = [(x_wall, y1, z_top), (x_wall, y0, z_top), (x_out, y0, z_front), (x_out, y1, z_front)]
        val = [(x_out, y1, z_front), (x_out, y0, z_front), (x_out, y0, z_front - val_h), (x_out, y1, z_front - val_h)]

    # Palette UV v-bands (PNG row 0 = v=1 crimson, mid = emerald, bot = v=0 navy)
    v_bands = [(0.70, 0.96), (0.37, 0.63), (0.04, 0.30)]
    v_lo, v_hi = v_bands[palette_idx % 3]

    uv_layer = bm.loops.layers.uv.verify()
    thick = Vector((0.0, 0.0, -0.006))
    u_rep = max(1.0, round(w * 2.2) * 0.5)
    for quad_pts in (pts, val):
        vs_top = [bm.verts.new(p) for p in quad_pts]
        vs_bot = [bm.verts.new(Vector(p) + thick) for p in quad_pts]
        f_top = bm.faces.new(vs_top)
        f_bot = bm.faces.new(list(reversed(vs_bot)))
        uvs = [(0.0, v_hi), (u_rep, v_hi), (u_rep, v_lo), (0.0, v_lo)]
        for loop, uv in zip(f_top.loops, uvs):
            loop[uv_layer].uv = uv
        for loop, uv in zip(f_bot.loops, reversed(uvs)):
            loop[uv_layer].uv = uv
        for i in range(4):
            j = (i + 1) % 4
            side_f = bm.faces.new((vs_top[i], vs_bot[i], vs_bot[j], vs_top[j]))
            for loop in side_f.loops:
                loop[uv_layer].uv = (0.02, v_lo)


def add_visor_hood(
    bm: bmesh.types.BMesh,
    center: tuple[float, float, float],
    radius: float,
    depth: float,
    thickness: float = 0.003,
    segments: int = 10,
) -> None:
    """Add a sleek upper-only sun visor arch (+28..+152 deg) that never occludes the lens from low cameras."""
    cx, cy, cz = center
    uv_layer = bm.loops.layers.uv.verify()
    r_in = radius + 0.002
    r_out = r_in + thickness
    x0 = cx - depth * 0.45
    x1 = cx + depth * 0.55
    angles = [math.radians(28.0 + 124.0 * i / segments) for i in range(segments + 1)]
    ring_b_in = [bm.verts.new((x0, cy + r_in * math.cos(a), cz + r_in * math.sin(a))) for a in angles]
    ring_f_in = [bm.verts.new((x1, cy + r_in * math.cos(a), cz + r_in * math.sin(a))) for a in angles]
    ring_b_out = [bm.verts.new((x0, cy + r_out * math.cos(a), cz + r_out * math.sin(a))) for a in angles]
    ring_f_out = [bm.verts.new((x1, cy + r_out * math.cos(a), cz + r_out * math.sin(a))) for a in angles]
    for i in range(segments):
        for quad in (
            (ring_b_out[i], ring_f_out[i], ring_f_out[i + 1], ring_b_out[i + 1]),
            (ring_b_in[i + 1], ring_f_in[i + 1], ring_f_in[i], ring_b_in[i]),
            (ring_f_in[i], ring_f_out[i], ring_f_out[i + 1], ring_f_in[i + 1]),
            (ring_b_out[i], ring_b_in[i], ring_b_in[i + 1], ring_b_out[i + 1]),
        ):
            f = bm.faces.new(quad)
            for loop in f.loops:
                loop[uv_layer].uv = (0.5, 0.5)
    for idx in (0, segments):
        f = bm.faces.new((ring_b_in[idx], ring_b_out[idx], ring_f_out[idx], ring_f_in[idx]))
        for loop in f.loops:
            loop[uv_layer].uv = (0.5, 0.5)


def export_bmesh(bm: bmesh.types.BMesh, out_path: Path, *, smooth: bool = False) -> int:
    """Convert bmesh to Blender object, recompute outward normals, export OBJ, and return face count."""
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    if smooth:
        for f in bm.faces:
            f.smooth = True
    n_faces = len(bm.faces)

    reset_scene()
    mesh = bpy.data.meshes.new(out_path.stem)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    obj = bpy.data.objects.new(out_path.stem, mesh)
    bpy.context.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.obj_export(
        filepath=str(out_path),
        export_selected_objects=True,
        export_materials=False,
        export_uv=True,
        export_normals=True,
        forward_axis="Y",
        up_axis="Z",
    )
    return n_faces


def build_ground_deck(cfg: dict) -> int:
    s = float(cfg["sandbox_size_m"])
    half = s * 0.5
    thick = 0.02
    bm = bmesh.new()
    # Solid 6.0 x 6.0 x 0.02 m slab with top face strictly at z = 0.000
    v_top = [
        bm.verts.new((-half, -half, 0.0)),
        bm.verts.new((half, -half, 0.0)),
        bm.verts.new((half, half, 0.0)),
        bm.verts.new((-half, half, 0.0)),
    ]
    v_bot = [
        bm.verts.new((-half, -half, -thick)),
        bm.verts.new((half, -half, -thick)),
        bm.verts.new((half, half, -thick)),
        bm.verts.new((-half, half, -thick)),
    ]
    uv_layer = bm.loops.layers.uv.verify()
    f_top = bm.faces.new(v_top)
    for loop, uv in zip(f_top.loops, [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]):
        loop[uv_layer].uv = uv
    f_bot = bm.faces.new(list(reversed(v_bot)))
    for loop in f_bot.loops:
        loop[uv_layer].uv = (0.02, 0.02)
    for i in range(4):
        j = (i + 1) % 4
        sf = bm.faces.new((v_top[i], v_bot[i], v_bot[j], v_top[j]))
        for loop in sf.loops:
            loop[uv_layer].uv = (0.02, 0.02)
    return export_bmesh(bm, MESH_DIR / "city_ground_deck.obj")


def build_architecture(cfg: dict) -> dict[str, int]:
    """Build all material-batched buildings, stone trim, roofs, awnings, curved sidewalks, and props."""
    styles = ("brick", "stucco", "modern", "sage")
    bm_style = {st: bmesh.new() for st in styles}
    bm_trim = bmesh.new()
    bm_clock = bmesh.new()
    bm_roofs = bmesh.new()
    bm_awnings = bmesh.new()
    bm_curbs = bmesh.new()
    bm_metal = bmesh.new()
    bm_helipads = bmesh.new()

    for b_idx, b in enumerate(cfg["buildings"]):
        cx, cy = b["xy"]
        sx, sy = b["size_xy"]
        h = float(b["height_m"])
        st = b["style"]
        bm_b = bm_style[st]

        # Base dressed limestone plinth (clean stone trim, ZERO windows on horizontal steps!)
        plinth_h = 0.045
        add_box_uv(
            bm_trim,
            (cx, cy, plinth_h * 0.5),
            (sx + 0.018, sy + 0.018, plinth_h),
            uv_scale=(1.4, 1.4),
            bevel_width=0.004,
        )

        # Main architectural shaft with clean bay-aligned UVs (zero sliced windows or corner seams!)
        main_h = h - plinth_h - 0.022
        ux = max(0.5, round(sx * 1.15 * 2.0) * 0.5)
        uy = max(0.5, round(sy * 1.15 * 2.0) * 0.5)
        vz = 1.0 if h >= 0.50 else 0.5
        add_facade_box_uv(
            bm_b,
            (cx, cy, plinth_h + main_h * 0.5),
            (sx, sy, main_h),
            u_bays_x=ux,
            u_bays_y=uy,
            v_bays_z=vz,
        )

        # Crisp limestone architectural corner pilasters (frames corners cleanly and eliminates UV seams)
        pil_w = 0.016
        for dx_s in (-1.0, 1.0):
            for dy_s in (-1.0, 1.0):
                add_box_uv(
                    bm_trim,
                    (cx + dx_s * (sx * 0.5 - pil_w * 0.2), cy + dy_s * (sy * 0.5 - pil_w * 0.2), plinth_h + main_h * 0.5),
                    (pil_w, pil_w, main_h),
                    uv_scale=(1.6, 1.6),
                )

        # Upper architectural limestone cornice ledge
        cornice_h = 0.024
        add_box_uv(
            bm_trim,
            (cx, cy, h - cornice_h * 0.5),
            (sx + 0.028, sy + 0.028, cornice_h),
            uv_scale=(1.5, 1.5),
            bevel_width=0.004,
        )

        # Roof architectural form
        roof_kind = b["roof"]
        if roof_kind == "flat":
            # Dressed limestone parapet coping walls around flat gravel roof
            pt = 0.028
            ph = 0.034
            add_box_uv(bm_trim, (cx, cy + sy * 0.5 - pt * 0.5, h + ph * 0.5), (sx, pt, ph), uv_scale=(1.5, 1.5))
            add_box_uv(bm_trim, (cx, cy - sy * 0.5 + pt * 0.5, h + ph * 0.5), (sx, pt, ph), uv_scale=(1.5, 1.5))
            add_box_uv(bm_trim, (cx - sx * 0.5 + pt * 0.5, cy, h + ph * 0.5), (pt, sy - 2 * pt, ph), uv_scale=(1.5, 1.5))
            add_box_uv(bm_trim, (cx + sx * 0.5 - pt * 0.5, cy, h + ph * 0.5), (pt, sy - 2 * pt, ph), uv_scale=(1.5, 1.5))
            add_box_uv(bm_roofs, (cx, cy, h + 0.006), (sx - 2 * pt, sy - 2 * pt, 0.012), uv_scale=(1.8, 1.8))
        elif roof_kind == "stepped":
            # Main terrace roof + upper stepped penthouse crown
            add_box_uv(bm_roofs, (cx, cy, h + 0.008), (sx - 0.02, sy - 0.02, 0.016), uv_scale=(1.8, 1.8))
            ph_sx, ph_sy, ph_h = sx * 0.62, sy * 0.62, min(0.18, h * 0.22)
            add_facade_box_uv(
                bm_b,
                (cx, cy, h + ph_h * 0.5),
                (ph_sx, ph_sy, ph_h),
                u_bays_x=1.0,
                u_bays_y=1.0,
                v_bays_z=0.5,
            )
            add_box_uv(bm_trim, (cx, cy, h + ph_h + 0.010), (ph_sx + 0.024, ph_sy + 0.024, 0.018), uv_scale=(1.5, 1.5))
            add_box_uv(bm_roofs, (cx, cy, h + ph_h + 0.020), (ph_sx - 0.01, ph_sy - 0.01, 0.012), uv_scale=(1.8, 1.8))
        elif roof_kind in ("gable", "hip"):
            add_prism_roof(bm_roofs, cx, cy, h, sx, sy, min(0.16, min(sx, sy) * 0.24), roof_kind)

        # Café / storefront striped awning (cycling 3 color palettes)
        if b.get("awning"):
            pal_map = {"brick": 0, "stucco": 2, "modern": 2, "sage": 1}
            add_awning(bm_awnings, cx, cy, sx, sy, b["awning"], palette_idx=(pal_map.get(st, 0) + b_idx) % 3)

        # Rooftop mechanical HVAC box + fan cylinder on flat/stepped roofs
        if b.get("hvac") and roof_kind in ("flat", "stepped"):
            z_hvac = h + (min(0.18, h * 0.22) + 0.026 if roof_kind == "stepped" else 0.012)
            add_box_uv(bm_metal, (cx - sx * 0.14, cy + sy * 0.10, z_hvac + 0.026), (0.11, 0.09, 0.052), bevel_width=0.004)
            add_cylinder_uv(bm_metal, (cx + sx * 0.12, cy - sy * 0.08, z_hvac + 0.022), 0.036, 0.036, 0.044, segments=12)

        # Elevated rooftop helipad deck (metal support pedestal + beveled circular deck strictly flush at z = h + 0.040)
        if b.get("helipad") and roof_kind == "flat":
            hp = b["helipad"]
            rad = float(hp["diameter_m"]) * 0.5
            z_deck = float(hp["deck_z_m"])
            z_roof = h + 0.012
            deck_thick = 0.014
            z_deck_bot = z_deck - deck_thick
            ped_h = max(0.004, z_deck_bot - z_roof)
            # Sturdy brushed-metal octagonal support pedestal + cross-beams + outer collar
            add_cylinder_uv(
                bm_metal,
                (cx, cy, z_roof + ped_h * 0.5),
                rad * 0.86,
                rad * 0.90,
                ped_h,
                segments=16,
            )
            for beam_yaw in (0.0, math.pi * 0.25, math.pi * 0.5, math.pi * 0.75):
                add_box_uv(
                    bm_metal,
                    (cx, cy, z_roof + ped_h * 0.5),
                    (rad * 1.92, 0.022, ped_h),
                    yaw_rad=beam_yaw,
                )
            # Outer protective brushed-metal safety lip (strictly 1 mm below top landing deck so skids sit on deck)
            add_cylinder_uv(
                bm_metal,
                (cx, cy, z_deck_bot + deck_thick * 0.45),
                rad + 0.010,
                rad + 0.006,
                deck_thick * 0.90,
                segments=48,
            )
            # Beveled circular concrete helipad landing slab with exact planar top UVs at z = z_deck (h + 0.040)
            segs = 48
            bevel_r = 0.004
            bevel_z = 0.003
            uv_layer_hp = bm_helipads.loops.layers.uv.verify()
            v_bot = []
            v_mid = []
            v_top = []
            for i in range(segs):
                ang = 2.0 * math.pi * i / segs
                ca, sa = math.cos(ang), math.sin(ang)
                v_bot.append(bm_helipads.verts.new((cx + rad * ca, cy + rad * sa, z_deck_bot)))
                v_mid.append(bm_helipads.verts.new((cx + rad * ca, cy + rad * sa, z_deck - bevel_z)))
                v_top.append(bm_helipads.verts.new((cx + (rad - bevel_r) * ca, cy + (rad - bevel_r) * sa, z_deck)))
            f_top = bm_helipads.faces.new(v_top)
            for loop in f_top.loops:
                co = loop.vert.co
                u = 0.5 + ((co.x - cx) / max(rad, 1e-6)) * 0.49
                v = 0.5 + ((co.y - cy) / max(rad, 1e-6)) * 0.49
                loop[uv_layer_hp].uv = (u, v)
            f_bot = bm_helipads.faces.new(list(reversed(v_bot)))
            for loop in f_bot.loops:
                loop[uv_layer_hp].uv = (0.04, 0.04)
            for i in range(segs):
                j = (i + 1) % segs
                f_bev = bm_helipads.faces.new((v_mid[i], v_mid[j], v_top[j], v_top[i]))
                for loop in f_bev.loops:
                    co = loop.vert.co
                    u = 0.5 + ((co.x - cx) / max(rad, 1e-6)) * 0.49
                    v = 0.5 + ((co.y - cy) / max(rad, 1e-6)) * 0.49
                    loop[uv_layer_hp].uv = (u, v)
                f_side = bm_helipads.faces.new((v_bot[i], v_bot[j], v_mid[j], v_mid[i]))
                for loop in f_side.loops:
                    loop[uv_layer_hp].uv = (0.03, 0.03)

    # Central South Plaza Clock Tower Monument (sculpted dressed-limestone tower + 4 crisp clock dials + spire)
    mon = cfg["central_monument"]
    mx, my = mon["xy"]
    bsx, bsy = mon["base_size_xy"]
    mh = float(mon["height_m"])
    # Stepped limestone base pedestal
    add_box_uv(bm_trim, (mx, my, 0.020), (bsx + 0.03, bsy + 0.03, 0.040), uv_scale=(1.8, 1.8), bevel_width=0.004)
    add_box_uv(bm_trim, (mx, my, 0.055), (bsx * 0.86, bsy * 0.86, 0.034), uv_scale=(1.8, 1.8), bevel_width=0.004)
    # Tapered limestone clock shaft + upper belfry cornice
    shaft_w = bsx * 0.66
    shaft_h = mh - 0.145
    add_box_uv(bm_trim, (mx, my, 0.072 + shaft_h * 0.5), (shaft_w, shaft_w, shaft_h), uv_scale=(2.0, 2.0), bevel_width=0.004)
    add_box_uv(bm_trim, (mx, my, mh - 0.068), (shaft_w * 1.18, shaft_w * 1.18, 0.024), uv_scale=(2.0, 2.0), bevel_width=0.004)
    add_prism_roof(bm_roofs, mx, my, mh - 0.056, shaft_w * 1.06, shaft_w * 1.06, 0.095, "hip")
    # 4 crisp clock dial plaques on the E/W/N/S faces of the upper shaft
    dial_s = shaft_w * 0.66
    dial_z = mh - 0.128
    dial_off = shaft_w * 0.5 + 0.003
    add_box_uv(bm_clock, (mx + dial_off, my, dial_z), (0.005, dial_s, dial_s), uv_rect=(0.0, 0.0, 1.0, 1.0))
    add_box_uv(bm_clock, (mx - dial_off, my, dial_z), (0.005, dial_s, dial_s), uv_rect=(0.0, 0.0, 1.0, 1.0))
    add_box_uv(bm_clock, (mx, my + dial_off, dial_z), (dial_s, 0.005, dial_s), uv_rect=(0.0, 0.0, 1.0, 1.0))
    add_box_uv(bm_clock, (mx, my - dial_off, dial_z), (dial_s, 0.005, dial_s), uv_rect=(0.0, 0.0, 1.0, 1.0))

    # Raised curved-corner granite sidewalks STRICTLY outside all roads, curves, bypass lane, parking bay & car lay-bys
    sw_h = 0.014
    r_in_curb = 0.555    # Inner corner curve around (+-0.60, +-0.60): 40 mm inside road asphalt edge (0.595 m)!
    r_out_curb = 1.250   # Outer corner curve around (+-0.60, +-0.60): 45 mm outside road asphalt edge (1.205 m)!
    n_arc = 14
    raised_sidewalk_polys: list[list[tuple[float, float]]] = []

    def add_sidewalk_poly(poly: list[tuple[float, float]]) -> None:
        raised_sidewalk_polys.append(poly)
        add_extruded_poly_uv(bm_curbs, poly, 0.0, sw_h, uv_scale=1.2)

    # 1) Inner South-Central courtyard plaza island (Y in [-1.12, -0.70], curved SW & SE corners!)
    y_bot, y_top = -1.12, -0.70
    a_sw0 = math.asin((y_bot - (-0.60)) / r_in_curb)   # ~ -69.5 deg
    a_sw1 = math.asin((y_top - (-0.60)) / r_in_curb)   # ~ -10.4 deg
    sw_arc = [
        (-0.60 - r_in_curb * math.cos(a), -0.60 + r_in_curb * math.sin(a))
        for a in [a_sw1 + (a_sw0 - a_sw1) * i / n_arc for i in range(n_arc + 1)]
    ]
    se_arc = [
        (0.60 + r_in_curb * math.cos(a), -0.60 + r_in_curb * math.sin(a))
        for a in [a_sw0 + (a_sw1 - a_sw0) * i / n_arc for i in range(n_arc + 1)]
    ]
    # Trim X within +-1.04 so west/east flanks stay comfortably clear of the vertical straight roads (X = +-1.195)
    inner_plaza_poly = [(max(x, -1.04), y) for x, y in sw_arc] + [(min(x, 1.04), y) for x, y in se_arc]
    add_sidewalk_poly(inner_plaza_poly)

    # 2) Two curved North crescent islands flanking the >=0.60 m North bypass (X strictly outside [-0.92, +0.92])
    y_c_bot = 0.63
    x_c_in = 0.96
    # Angle on NW inner circle (center (-0.60, 0.60), r=0.555) from x=-0.96 to y=0.63
    a_nw_top = math.acos((x_c_in - 0.60) / r_in_curb)      # ~ 49.6 deg (gives y = 0.60 + 0.422 = 1.022)
    a_nw_bot = math.asin((y_c_bot - 0.60) / r_in_curb)     # ~ 3.1 deg
    nw_crescent = [(-x_c_in, y_c_bot)] + [
        (-0.60 - r_in_curb * math.cos(a), 0.60 + r_in_curb * math.sin(a))
        for a in [a_nw_bot + (a_nw_top - a_nw_bot) * i / 10 for i in range(11)]
    ]
    add_sidewalk_poly(nw_crescent)
    ne_crescent = [(-x, y) for x, y in reversed(nw_crescent)]
    add_sidewalk_poly(ne_crescent)

    # 3) Four outer curved corner sidewalk plazas (each hugs the R=1.25 m outer curve cleanly out to +-2.96 m)
    for sx_sign, sy_sign, a0, a1 in (
        (-1.0, -1.0, math.pi, 1.5 * math.pi),        # SW corner: (-1.85, -0.60) -> (-0.60, -1.85)
        (1.0, -1.0, 1.5 * math.pi, 2.0 * math.pi),   # SE corner: (+0.60, -1.85) -> (+1.85, -0.60)
        (1.0, 1.0, 0.0, 0.5 * math.pi),              # NE corner: (+1.85, +0.60) -> (+0.60, +1.85)
        (-1.0, 1.0, 0.5 * math.pi, math.pi),         # NW corner: (-0.60, +1.85) -> (-1.85, +0.60)
    ):
        ccx, ccy = sx_sign * 0.60, sy_sign * 0.60
        arc_pts = [
            (ccx + r_out_curb * math.cos(a), ccy + r_out_curb * math.sin(a))
            for a in [a0 + (a1 - a0) * i / n_arc for i in range(n_arc + 1)]
        ]
        if sx_sign < 0 and sy_sign < 0:
            corner_poly = [(-2.96, -0.60), (-2.96, -2.96), (-0.60, -2.96)] + list(reversed(arc_pts))
        elif sx_sign > 0 and sy_sign < 0:
            corner_poly = [(0.60, -2.96), (2.96, -2.96), (2.96, -0.60)] + list(reversed(arc_pts))
        elif sx_sign > 0 and sy_sign > 0:
            corner_poly = [(2.96, 0.60), (2.96, 2.96), (0.60, 2.96)] + list(reversed(arc_pts))
        else:
            corner_poly = [(-0.60, 2.96), (-2.96, 2.96), (-2.96, 0.60)] + list(reversed(arc_pts))
        add_sidewalk_poly(corner_poly)

    # 4) Four outer straight sidewalk strips with recessed parallel-parking lay-by notches for the 5 parked cars!
    # South straight X in [-0.60, +0.60] (no car inside [-0.60, 0.60]; car_south_teal is at X=+1.06 in SE)
    # Wait: cars on straights: car_west_cream at (-1.94, -0.22), car_east_navy at (1.94, 0.14).
    # Cars near corners (car_south_teal at (1.06,-1.94), car_north_burgundy at (-1.14,1.94), car_east_teal at (1.94,-1.42))
    # sit on outer corner plazas; place all 5 cars cleanly at z_base matching local ground/curb!
    # To make all 5 parked cars sit cleanly on recessed flush asphalt bays (z=0.0), carve lay-by cutouts on straight strips
    # and raise corner-plaza cars cleanly onto flush parking pads (or sit on z=0.014 if on sidewalk).
    # Even cleaner: keep outer straight strips at Y=+-1.85..+-2.96, X=+-1.85..+-2.96 with notches for straight cars:
    # South straight strip X in [-0.60, +0.60], Y in [-2.96, -1.85]
    add_sidewalk_poly([(-0.60, -2.96), (0.60, -2.96), (0.60, -1.85), (-0.60, -1.85)])
    # North straight strip X in [-0.60, +0.60], Y in [+1.85, +2.96]
    add_sidewalk_poly([(-0.60, 1.85), (0.60, 1.85), (0.60, 2.96), (-0.60, 2.96)])
    # West straight strip X in [-2.96, -1.85], Y in [-0.60, +0.60] with recessed notch around car_west_cream (y in [-0.43, -0.01])
    west_strip = [
        (-2.96, -0.60), (-1.85, -0.60), (-1.85, -0.43), (-2.06, -0.43),
        (-2.06, -0.01), (-1.85, -0.01), (-1.85, 0.60), (-2.96, 0.60),
    ]
    add_sidewalk_poly(west_strip)
    # East straight strip X in [+1.85, +2.96], Y in [-0.60, +0.60] with recessed notch around car_east_navy (y in [-0.07, +0.35])
    east_strip = [
        (1.85, -0.60), (2.96, -0.60), (2.96, 0.60), (1.85, 0.60),
        (1.85, 0.35), (2.06, 0.35), (2.06, -0.07), (1.85, -0.07),
    ]
    add_sidewalk_poly(east_strip)

    # Low decorative perimeter urban boundary walls between corner buildings (keeps robot inside 6x6 m)
    wall_h = 0.14
    wall_t = 0.045
    add_box_uv(bm_trim, (0.0, -2.975, wall_h * 0.5), (5.96, wall_t, wall_h), uv_scale=(1.5, 1.5), bevel_width=0.004)
    add_box_uv(bm_trim, (0.0, 2.975, wall_h * 0.5), (5.96, wall_t, wall_h), uv_scale=(1.5, 1.5), bevel_width=0.004)
    add_box_uv(bm_trim, (-2.975, 0.0, wall_h * 0.5), (wall_t, 5.96, wall_h), uv_scale=(1.5, 1.5), bevel_width=0.004)
    add_box_uv(bm_trim, (2.975, 0.0, wall_h * 0.5), (wall_t, 5.96, wall_h), uv_scale=(1.5, 1.5), bevel_width=0.004)

    # Traffic Light Gantry + Streetlamps + Signposts + Bench Frames (all in bm_metal)
    bm_globes = bmesh.new()
    tl = cfg["traffic_light"]
    rx, ry = tl["right_pillar_xy"]
    lx, ly = tl["left_pillar_xy"]
    z_bar_bot = float(tl["crossbar_bottom_z"])
    z_bar_top = float(tl["crossbar_top_z"])
    z_bar_mid = 0.5 * (z_bar_bot + z_bar_top)
    bar_h = z_bar_top - z_bar_bot

    # Right & left gantry pillars with flanged bases
    for px, py in ((rx, ry), (lx, ly)):
        add_cylinder_uv(bm_metal, (px, py, 0.015), 0.042, 0.034, 0.030, segments=12)
        add_cylinder_uv(bm_metal, (px, py, z_bar_top * 0.5), 0.019, 0.015, z_bar_top, segments=12)
    # Overhead crossbar spanning Y from ly to ry (strictly >= z_bar_bot so lekiwi_full clears easily!)
    add_box_uv(
        bm_metal,
        (rx, 0.5 * (ry + ly), z_bar_mid),
        (0.034, abs(ry - ly) + 0.04, bar_h * 0.54),
        bevel_width=0.004,
    )
    # Curbside matte-black vertical traffic light housing + high-contrast backboard + 3 sleek upper sun visors
    add_box_uv(bm_metal, (rx - 0.002, ry, 0.212), (0.044, 0.088, 0.184), bevel_width=0.005)
    add_box_uv(bm_metal, (rx - 0.022, ry, 0.212), (0.012, 0.126, 0.212), bevel_width=0.003)
    for lens in tl["roadside_lenses"]:
        lx0, ly0, lz0 = lens["pos"]
        add_visor_hood(bm_metal, (lx0 + 0.002, ly0, lz0), float(lens["radius_m"]), 0.022)
    # Overhead horizontal signal housing + backboard strictly >= 0.382 m (clears lekiwi_full 0.361 m arm!)
    add_box_uv(bm_metal, (rx - 0.002, -1.50, z_bar_mid), (0.044, 0.32, 0.050), bevel_width=0.004)
    add_box_uv(bm_metal, (rx - 0.020, -1.50, z_bar_mid), (0.012, 0.36, 0.058), bevel_width=0.003)
    for lens in tl["gantry_lenses"]:
        lx0, ly0, lz0 = lens["pos"]
        add_visor_hood(bm_metal, (lx0 + 0.002, ly0, lz0), float(lens["radius_m"]), 0.018)

    # 8 Urban Streetlamps with curved arm & glowing frosted globe
    for lamp in cfg["streetlamps"]:
        sx0, sy0 = lamp["xy"]
        yaw = math.radians(lamp["yaw_deg"])
        dx, dy = math.cos(yaw), math.sin(yaw)
        add_cylinder_uv(bm_metal, (sx0, sy0, 0.025), 0.028, 0.020, 0.050, segments=10)
        add_cylinder_uv(bm_metal, (sx0, sy0, 0.23), 0.012, 0.008, 0.42, segments=10)
        # Cantilever arm extending 0.09 m toward road
        add_box_uv(
            bm_metal,
            (sx0 + dx * 0.045, sy0 + dy * 0.045, 0.435),
            (0.095, 0.014, 0.014),
            yaw_rad=yaw,
            bevel_width=0.002,
        )
        # Lantern cap + frosted globe
        gx, gy, gz = sx0 + dx * 0.088, sy0 + dy * 0.088, 0.408
        add_cylinder_uv(bm_metal, (gx, gy, gz + 0.024), 0.026, 0.008, 0.016, segments=10)
        ret_s = bmesh.ops.create_icosphere(bm_globes, subdivisions=2, radius=0.022)
        bmesh.ops.translate(bm_globes, vec=Vector((gx, gy, gz)), verts=ret_s["verts"])

    # 3 Realistic Road Signposts, mounting collars & shaped metallic backing plates
    for sign in cfg["road_signs"]:
        px, py = sign["post_xy"]
        nx, ny, _ = sign["facing_normal"]
        bw = float(sign["board_width_m"])
        bh = float(sign["board_height_m"])
        z_bot = float(sign["board_bottom_z"])
        z_mid = float(sign["center_z"])
        shape = sign.get("shape", "rounded_square")
        yaw = math.atan2(ny, nx)
        # Flanged base & slender urban metal pole cleanly tucked behind the sign head and seated on local surface
        bx = px - nx * 0.015
        by = py - ny * 0.015
        z_base = sw_h if any(_point_in_poly_2d(bx, by, poly) for poly in raised_sidewalk_polys) else 0.0
        pole_top = z_bot + bh * (0.66 if shape == "triangle" else 0.78)
        pole_h = max(pole_top - z_base, 0.02)
        add_cylinder_uv(bm_metal, (bx, by, z_base + 0.008), 0.030, 0.022, 0.016, segments=12)
        add_cylinder_uv(bm_metal, (bx, by, z_base + pole_h * 0.5), 0.0075, 0.0075, pole_h, segments=12)
        # Two rear clamping brackets connecting pole to sign backing plate
        for dz_br in (-0.024, 0.020):
            add_box_uv(
                bm_metal,
                (px - nx * 0.012, py - ny * 0.012, z_mid + dz_br),
                (0.014, 0.024, 0.010),
                yaw_rad=yaw,
                bevel_width=0.0015,
            )
        # Shaped dark-metal backing bezel (extends +3.5 mm cleanly around the sign silhouette)
        back_contour = sign_contour_points(shape, bw, bh, margin=0.0035)
        metal_uv = lambda lr, lz, _bw=bw, _bh=bh: (0.5 + lr / max(_bw, 1e-6), 0.5 + lz / max(_bh, 1e-6))
        add_sign_plate_prism(
            bm_metal,
            back_contour,
            px,
            py,
            z_mid,
            nx,
            ny,
            d_front=0.003,
            d_back=0.008,
            front_uv_fn=metal_uv,
            back_uv_fn=metal_uv,
            edge_uv=(0.5, 0.5),
        )

    # Park Bench metal legs + wood slats
    bm_wood = bmesh.new()
    for bench in cfg["benches"]:
        bx, by = bench["xy"]
        yaw = math.radians(bench["yaw_deg"])
        # 2 cast-iron leg frames
        for off_y in (-0.075, 0.075):
            lx_w = bx - math.sin(yaw) * off_y
            ly_w = by + math.cos(yaw) * off_y
            add_box_uv(bm_metal, (lx_w, ly_w, 0.026), (0.068, 0.012, 0.052), yaw_rad=yaw)
        # Warm timber seat + slanted backrest
        add_box_uv(bm_wood, (bx, by, 0.055), (0.065, 0.19, 0.012), yaw_rad=yaw, uv_scale=(3.0, 3.0), bevel_width=0.002)
        back_x = bx - math.cos(yaw) * 0.028
        back_y = by - math.sin(yaw) * 0.028
        add_box_uv(bm_wood, (back_x, back_y, 0.090), (0.012, 0.19, 0.052), yaw_rad=yaw, uv_scale=(3.0, 3.0), bevel_width=0.002)

    # Sculpted Multi-Canopy Trees (7-lobe crowns + upper branches) + Manicured Hedges
    bm_foliage = bmesh.new()
    rng = random.Random(42)
    for idx, tree in enumerate(cfg["trees"]):
        tx, ty = tree["xy"]
        th = float(tree["height_m"])
        cr = float(tree["canopy_r"])
        trunk_h = th * 0.56
        add_cylinder_uv(bm_wood, (tx, ty, trunk_h * 0.5), 0.024, 0.013, trunk_h, segments=10)
        # Flared root collar + two subtle angled upper branches
        add_cylinder_uv(bm_wood, (tx, ty, 0.016), 0.036, 0.022, 0.032, segments=10)
        add_cylinder_uv(bm_wood, (tx + 0.018, ty + 0.010, trunk_h * 0.96), 0.010, 0.006, cr * 0.65, segments=8, rot_euler=(0.25, 0.42, 0.4))
        add_cylinder_uv(bm_wood, (tx - 0.016, ty - 0.012, trunk_h * 0.94), 0.010, 0.006, cr * 0.60, segments=8, rot_euler=(-0.30, -0.38, -0.3))
        # 7 overlapping organic canopy lobes for lush rounded botanical silhouette
        lobe_offsets = [
            (0.0, 0.0, trunk_h + cr * 0.80, cr * 0.94),
            (cr * 0.48, cr * 0.22, trunk_h + cr * 0.36, cr * 0.72),
            (-cr * 0.46, cr * 0.28, trunk_h + cr * 0.40, cr * 0.70),
            (cr * 0.22, -cr * 0.48, trunk_h + cr * 0.34, cr * 0.72),
            (-cr * 0.28, -cr * 0.42, trunk_h + cr * 0.42, cr * 0.68),
            (cr * 0.28, cr * 0.36, trunk_h + cr * 0.68, cr * 0.60),
            (-cr * 0.30, -cr * 0.14, trunk_h + cr * 0.70, cr * 0.58),
        ]
        uv_layer = bm_foliage.loops.layers.uv.verify()
        for ox, oy, oz, rad in lobe_offsets:
            ret = bmesh.ops.create_icosphere(bm_foliage, subdivisions=2, radius=rad)
            vs = ret["verts"]
            for v in vs:
                jitter = 1.0 + rng.uniform(-0.11, 0.11)
                v.co.x *= jitter
                v.co.y *= jitter
                v.co.z *= (0.88 + rng.uniform(-0.08, 0.08))
            vset = set(vs)
            for f in bm_foliage.faces:
                if all(v in vset for v in f.verts):
                    for loop in f.loops:
                        co = loop.vert.co
                        u = (math.atan2(co.y, co.x) + math.pi) / (2.0 * math.pi)
                        vv = (co.z / max(rad, 1e-6)) * 0.5 + 0.5
                        loop[uv_layer].uv = (u * 2.0 + idx * 0.17, vv * 2.0)
            bmesh.ops.translate(bm_foliage, vec=Vector((tx + ox, ty + oy, oz)), verts=vs)

    # Manicured boxwood hedges flanking the South-Central plaza monument (raised on stone planter bases!)
    hedges = [
        ((-0.34, -0.78, 0.056), (0.20, 0.06, 0.068)),
        ((0.34, -0.78, 0.056), (0.20, 0.06, 0.068)),
        ((-0.34, -1.06, 0.056), (0.20, 0.06, 0.068)),
        ((0.34, -1.06, 0.056), (0.20, 0.06, 0.068)),
    ]
    for pos, sz in hedges:
        add_box_uv(bm_trim, (pos[0], pos[1], 0.020), (sz[0] + 0.018, sz[1] + 0.018, 0.020), uv_scale=(2.0, 2.0), bevel_width=0.003)
        add_box_uv(bm_foliage, pos, sz, uv_scale=(4.0, 4.0), bevel_width=0.018)

    counts = {}
    for st in styles:
        counts[f"city_buildings_{st}.obj"] = export_bmesh(bm_style[st], MESH_DIR / f"city_buildings_{st}.obj")
    counts["city_arch_trim.obj"] = export_bmesh(bm_trim, MESH_DIR / "city_arch_trim.obj")
    counts["city_clock_faces.obj"] = export_bmesh(bm_clock, MESH_DIR / "city_clock_faces.obj")
    counts["city_roofs.obj"] = export_bmesh(bm_roofs, MESH_DIR / "city_roofs.obj")
    counts["city_awnings.obj"] = export_bmesh(bm_awnings, MESH_DIR / "city_awnings.obj")
    counts["city_curbs_sidewalks.obj"] = export_bmesh(bm_curbs, MESH_DIR / "city_curbs_sidewalks.obj")
    counts["city_metal_furniture.obj"] = export_bmesh(bm_metal, MESH_DIR / "city_metal_furniture.obj")
    counts["city_lamp_globes.obj"] = export_bmesh(bm_globes, MESH_DIR / "city_lamp_globes.obj", smooth=True)
    counts["city_wood_bark.obj"] = export_bmesh(bm_wood, MESH_DIR / "city_wood_bark.obj")
    counts["city_foliage.obj"] = export_bmesh(bm_foliage, MESH_DIR / "city_foliage.obj", smooth=True)
    counts["city_helipads.obj"] = export_bmesh(bm_helipads, MESH_DIR / "city_helipads.obj")
    return counts


def build_parked_cars(cfg: dict) -> int:
    """Build 5 sculpted miniature urban sedans with tapered windshields & unburied wheels."""
    bm = bmesh.new()
    for car in cfg["parked_cars"]:
        cx, cy = car["xy"]
        yaw = math.radians(car["yaw_deg"])
        cidx = int(car["color_idx"]) % 4
        # Corner-plaza cars sit on the 0.014 m raised sidewalk; straight lay-by cars sit flush on asphalt z=0.0
        on_straight_bay = (abs(cx) > 1.80 and abs(cy) < 0.60)
        z_ground = 0.0 if on_straight_bay else 0.014
        u0 = cidx * 0.25 + 0.02
        u1 = (cidx + 1) * 0.25 - 0.02
        paint_uv = (u0, 0.50, u1, 0.96)
        glass_uv = (u0, 0.26, u1, 0.42)
        wheel_uv = (u0 + 0.08, 0.04, u1 - 0.08, 0.16)
        head_uv = (u0 + 0.01, 0.08, u0 + 0.05, 0.16)
        tail_uv = (u1 - 0.05, 0.08, u1 - 0.01, 0.16)

        local_verts_before = set(bm.verts)
        # Lower sculpted chassis body (0.30 m long x 0.144 m wide x 0.052 m tall, clearance 0.022 m)
        add_box_uv(bm, (0.0, 0.0, 0.048), (0.30, 0.144, 0.052), uv_rect=paint_uv, bevel_width=0.012)
        # Tapered cabin greenhouse (sloped windshield + rear glass)
        cabin_before = set(bm.verts)
        add_box_uv(bm, (-0.012, 0.0, 0.090), (0.175, 0.126, 0.042), uv_rect=glass_uv, bevel_width=0.006)
        for v in bm.verts:
            if v not in cabin_before and v.co.z > 0.095:
                v.co.x = -0.016 + (v.co.x + 0.012) * 0.72
                v.co.y *= 0.88
        add_box_uv(bm, (-0.016, 0.0, 0.112), (0.128, 0.112, 0.009), uv_rect=paint_uv, bevel_width=0.003)
        # Front headlights & rear taillights
        for sy_off in (-0.048, 0.048):
            add_box_uv(bm, (0.149, sy_off, 0.052), (0.008, 0.026, 0.014), uv_rect=head_uv)
            add_box_uv(bm, (-0.149, sy_off, 0.052), (0.008, 0.026, 0.014), uv_rect=tail_uv)
        # 4 sculpted cylindrical wheels touching z=0 cleanly
        for wx in (-0.095, 0.095):
            for wy in (-0.068, 0.068):
                add_cylinder_uv(
                    bm,
                    (wx, wy, 0.026),
                    0.026,
                    0.026,
                    0.020,
                    segments=14,
                    rot_euler=(math.pi * 0.5, 0.0, 0.0),
                    uv_rect=wheel_uv,
                )

        new_verts = [v for v in bm.verts if v not in local_verts_before]
        mat = Matrix.Translation(Vector((cx, cy, z_ground))) @ Matrix.Rotation(yaw, 4, "Z")
        bmesh.ops.transform(bm, matrix=mat, verts=new_verts)

    return export_bmesh(bm, MESH_DIR / "city_parked_cars.obj")


def build_construction_zone(cfg: dict) -> dict[str, int]:
    """Build 3 striped safety cones (h = 0.28 m) and a reflective A-frame barricade (h = 0.30 m)."""
    cz = cfg["construction_zone"]
    bm_cones = bmesh.new()
    for cone in cz["cones"]:
        cx, cy = cone["xy"]
        h = float(cone["height_m"])
        bs = float(cone["base_size_m"])
        # Heavy dark rubber square base (v in [0.02, 0.10] -> dark rubber band)
        add_box_uv(bm_cones, (cx, cy, 0.012), (bs, bs, 0.024), uv_rect=(0.1, 0.02, 0.9, 0.10), bevel_width=0.005)
        # Tapered safety cone body with exact height-mapped UVs (v = 0.14..0.99 -> orange + 2 white bands)
        add_cylinder_uv(
            bm_cones,
            (cx, cy, 0.022 + (h - 0.022) * 0.5),
            0.056,
            0.018,
            h - 0.022,
            segments=16,
            uv_rect=(0.0, 0.15, 1.0, 0.99),
            uv_v_by_height=True,
        )

    bar = cz["barricade"]
    bx, by = bar["xy"]
    sx, sy, sz = bar["size_xyz"]
    bm_bar = bmesh.new()
    # A-frame side legs (dark aluminum trim UV edge)
    leg_uv = (0.01, 0.01, 0.025, 0.025)
    for dy_leg in (-sy * 0.42, sy * 0.42):
        add_box_uv(bm_bar, (bx - 0.024, by + dy_leg, sz * 0.5), (0.018, 0.024, sz), uv_rect=leg_uv, bevel_width=0.003)
        add_box_uv(bm_bar, (bx + 0.024, by + dy_leg, sz * 0.5), (0.018, 0.024, sz), uv_rect=leg_uv, bevel_width=0.003)
        add_box_uv(bm_bar, (bx, by + dy_leg, 0.016), (sx, 0.030, 0.032), uv_rect=leg_uv, bevel_width=0.003)
    # Two horizontal hazard-striped reflective boards (covering LD19 height z = 0.1571 m & camera view!)
    add_box_uv(bm_bar, (bx, by, 0.145), (0.032, sy, 0.082), uv_rect=(0.04, 0.20, 0.96, 0.80), bevel_width=0.003)
    add_box_uv(bm_bar, (bx, by, 0.252), (0.032, sy, 0.082), uv_rect=(0.04, 0.20, 0.96, 0.80), bevel_width=0.003)

    return {
        "city_construction_cones.obj": export_bmesh(bm_cones, MESH_DIR / "city_construction_cones.obj"),
        "city_construction_barricade.obj": export_bmesh(bm_bar, MESH_DIR / "city_construction_barricade.obj"),
    }


def build_sign_boards(cfg: dict) -> dict[str, int]:
    """Build 3 shaped, undistorted UV-mapped realistic traffic sign faceboards."""
    counts: dict[str, int] = {}
    for sign in cfg["road_signs"]:
        px, py = sign["post_xy"]
        nx, ny, _ = sign["facing_normal"]
        bw = float(sign["board_width_m"])
        bh = float(sign["board_height_m"])
        z_mid = float(sign["center_z"])
        shape = sign.get("shape", "rounded_square")
        thick = 0.003

        contour = sign_contour_points(shape, bw, bh, margin=0.0)
        if shape == "triangle":
            tex_w, tex_h = TRIANGLE_TEX_SIZE
            scale = (tex_w * SIGN_UV_FILL) / bw

            def uv_fn(lr: float, lz: float, _s=scale, _tw=tex_w, _th=tex_h) -> tuple[float, float]:
                return (0.5 + (lr * _s) / _tw, 0.5 + (lz * _s) / _th)
        else:

            def uv_fn(lr: float, lz: float, _bw=bw, _bh=bh) -> tuple[float, float]:
                return (0.5 + (lr / _bw) * SIGN_UV_FILL, 0.5 + (lz / _bh) * SIGN_UV_FILL)

        bm = bmesh.new()
        add_sign_plate_prism(
            bm,
            contour,
            px,
            py,
            z_mid,
            nx,
            ny,
            d_front=0.0,
            d_back=thick,
            front_uv_fn=uv_fn,
            edge_uv=(0.02, 0.02),
        )

        fname = f"sign_board_{sign['name']}.obj"
        counts[fname] = export_bmesh(bm, MESH_DIR / fname)
    return counts


def build_skyline_backdrop() -> dict[str, int]:
    """Build distant stepped architectural skyline silhouettes encircling the 6.0 m sandbox."""
    bm_glass = bmesh.new()
    bm_stone = bmesh.new()
    rng = random.Random(77)

    n_towers = 32
    for i in range(n_towers):
        ang = (2.0 * math.pi * i / n_towers) + rng.uniform(-0.04, 0.04)
        rad = rng.uniform(8.4, 11.6)
        tx = rad * math.cos(ang)
        ty = rad * math.sin(ang)
        sx = rng.uniform(1.2, 2.2)
        sy = rng.uniform(1.2, 2.2)
        h = rng.uniform(2.0, 4.8)
        target_bm = bm_glass if (i % 2 == 0) else bm_stone
        # Stepped two-tier skyline tower (podium + setback upper crown)
        h1 = h * 0.68
        h2 = h * 0.32
        add_box_uv(target_bm, (tx, ty, h1 * 0.5 - 0.04), (sx, sy, h1), yaw_rad=ang, uv_scale=(0.42, 0.42))
        add_box_uv(
            target_bm,
            (tx, ty, h1 + h2 * 0.5 - 0.04),
            (sx * 0.70, sy * 0.70, h2),
            yaw_rad=ang,
            uv_scale=(0.42, 0.42),
        )

    return {
        "city_skyline_glass.obj": export_bmesh(bm_glass, MESH_DIR / "city_skyline_glass.obj"),
        "city_skyline_stone.obj": export_bmesh(bm_stone, MESH_DIR / "city_skyline_stone.obj"),
    }


def main() -> int:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    MESH_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict[str, int] = {}
    summary["city_ground_deck.obj"] = build_ground_deck(cfg)
    summary.update(build_architecture(cfg))
    summary["city_parked_cars.obj"] = build_parked_cars(cfg)
    summary.update(build_construction_zone(cfg))
    summary.update(build_sign_boards(cfg))
    summary.update(build_skyline_backdrop())
    print(json.dumps({"generated_meshes_triangles": summary}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
