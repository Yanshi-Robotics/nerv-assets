#!/usr/bin/env python3
"""Generate procedural PBR/AO textures and realistic traffic sign artwork for city_sandbox.

All textures are authored deterministically with NumPy and Pillow (MIT license, no
network downloads, no OpenCV dependency).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
TEX_DIR = HERE / "textures"

# Shared normalized UV fill fraction for traffic sign plates (exact match with make_blender_meshes.py)
SIGN_UV_FILL = 0.94
TRIANGLE_CORNER_RADIUS_M = 0.014
ROUNDED_SQUARE_CORNER_RADIUS_M = 0.016


def _periodic_bilinear(base: np.ndarray, h: int, w: int) -> np.ndarray:
    """Strictly periodic (toroidal) bilinear upsampling so tiled textures have zero edge seams."""
    gh, gw = base.shape
    ys = (np.arange(h, dtype=np.float32) / h) * gh
    xs = (np.arange(w, dtype=np.float32) / w) * gw
    y0 = np.floor(ys).astype(np.int32) % gh
    x0 = np.floor(xs).astype(np.int32) % gw
    y1 = (y0 + 1) % gh
    x1 = (x0 + 1) % gw
    fy = (ys - np.floor(ys))[:, None]
    fx = (xs - np.floor(xs))[None, :]
    # Smoothstep for organic C1 continuity without grid creases
    fy = fy * fy * (3.0 - 2.0 * fy)
    fx = fx * fx * (3.0 - 2.0 * fx)
    v00 = base[y0[:, None], x0[None, :]]
    v01 = base[y0[:, None], x1[None, :]]
    v10 = base[y1[:, None], x0[None, :]]
    v11 = base[y1[:, None], x1[None, :]]
    return (v00 * (1.0 - fx) + v01 * fx) * (1.0 - fy) + (v10 * (1.0 - fx) + v11 * fx) * fy


def _fbm_noise(h: int, w: int, seed: int, octaves: tuple[tuple[int, float], ...]) -> np.ndarray:
    """Fast strictly seamless tileable multi-octave value noise in [0, 1]."""
    rng = np.random.default_rng(seed)
    acc = np.zeros((h, w), dtype=np.float32)
    total = 0.0
    for grid, weight in octaves:
        base = rng.random((grid, grid), dtype=np.float32)
        acc += _periodic_bilinear(base, h, w) * weight
        total += weight
    return acc / max(total, 1e-6)


def _smooth_band(val: np.ndarray, lo: float, hi: float, aa: float) -> np.ndarray:
    """Smooth anti-aliased coverage mask in [0, 1] for val in [lo, hi]."""
    up = np.clip((val - (lo - aa)) / max(2.0 * aa, 1e-6), 0.0, 1.0)
    dn = np.clip(((hi + aa) - val) / max(2.0 * aa, 1e-6), 0.0, 1.0)
    up = up * up * (3.0 - 2.0 * up)
    dn = dn * dn * (3.0 - 2.0 * dn)
    return np.minimum(up, dn)


def _save_rgb(arr: np.ndarray, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clamped = np.clip(np.rint(arr), 0, 255).astype(np.uint8)
    Image.fromarray(clamped, mode="RGB").save(path, optimize=True)


def generate_ground_albedo(cfg: dict, size: int = 4096) -> Path:
    """Render the 6.0 m x 6.0 m ground deck with asphalt, exact S2 markings, pavers, and baked AO."""
    s = float(cfg["sandbox_size_m"])
    half = s / 2.0
    circ = cfg["circuit"]
    lane_w = float(circ["lane_width_m"])
    tape_w = float(circ["tape_width_m"])
    half_lane = lane_w / 2.0
    r_corner = float(circ["corner_radius_m"])
    r_junc = float(circ["junction_turn_radius_m"])

    # Pixel coordinates in world meters: u left->right (-half..+half), row top->bottom (+half..-half)
    xs = np.linspace(-half, half, size, dtype=np.float32)
    ys = np.linspace(half, -half, size, dtype=np.float32)
    X, Y = np.meshgrid(xs, ys)

    # 1. Warm sunlit limestone/granite sidewalk & plaza base paving
    n_coarse = _fbm_noise(size, size, 101, ((16, 0.45), (64, 0.35), (256, 0.20)))
    n_fine = _fbm_noise(size, size, 102, ((512, 0.6), (1024, 0.4)))
    tile_m = 0.15
    gx = np.floor((X + half) / tile_m).astype(np.int32)
    gy = np.floor((Y + half) / tile_m).astype(np.int32)
    fy = ((Y + half) / tile_m) - gy
    # Staggered running-bond stone pavers
    fx_stagger = ((X + half + (gy % 2) * (tile_m * 0.5)) / tile_m) % 1.0
    grout = (fx_stagger < 0.032) | (fx_stagger > 0.968) | (fy < 0.032) | (fy > 0.968)
    tile_hash = (((gx * 73856093) ^ (gy * 19349663)) & 255).astype(np.float32) / 255.0

    img = np.zeros((size, size, 3), dtype=np.float32)
    base_tone = 196.0 + (tile_hash - 0.5) * 14.0 + (n_coarse - 0.5) * 16.0 + (n_fine - 0.5) * 8.0
    img[:, :, 0] = base_tone * 1.02
    img[:, :, 1] = base_tone * 0.99
    img[:, :, 2] = base_tone * 0.93
    img[grout] *= 0.80

    # Decorative warm courtyard paving + lush central lawn beds inside South-Central plaza
    in_plaza = (X >= -1.16) & (X <= 1.16) & (Y >= -1.16) & (Y <= -0.66)
    plaza_tile = 0.09
    px_f = ((X + half) / plaza_tile) % 1.0
    py_f = ((Y + half) / plaza_tile) % 1.0
    plaza_grout = (px_f < 0.06) | (py_f < 0.06)
    img[in_plaza, 0] = 206.0 + (n_coarse[in_plaza] - 0.5) * 18.0
    img[in_plaza, 1] = 192.0 + (n_coarse[in_plaza] - 0.5) * 16.0
    img[in_plaza, 2] = 172.0 + (n_coarse[in_plaza] - 0.5) * 14.0
    img[in_plaza & plaza_grout] *= 0.84

    # Manicured park grass beds flanking the central clock tower
    grass_beds = [
        (-0.44, -0.24, -1.04, -0.82),
        (0.24, 0.44, -1.04, -0.82),
    ]
    for x0, x1, y0, y1 in grass_beds:
        m = (X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)
        img[m, 0] = 74.0 + n_fine[m] * 26.0
        img[m, 1] = 128.0 + n_coarse[m] * 30.0 + n_fine[m] * 18.0
        img[m, 2] = 62.0 + n_fine[m] * 18.0

    # Sidewalk tree-pit soil/grate squares around trees
    for tree in cfg["trees"]:
        tx, ty = tree["xy"]
        pit = (np.abs(X - tx) <= 0.075) & (np.abs(Y - ty) <= 0.075)
        pit_rim = pit & ((np.abs(X - tx) >= 0.062) | (np.abs(Y - ty) >= 0.062))
        img[pit, 0] = 88.0 + n_fine[pit] * 18.0
        img[pit, 1] = 74.0 + n_fine[pit] * 14.0
        img[pit, 2] = 58.0 + n_fine[pit] * 12.0
        img[pit_rim] = np.array([138.0, 136.0, 132.0], dtype=np.float32)

    # 2. Signed distance fields to the exact S2 "日" circuit centerlines
    # Outer loop: rounded square with half-extent 1.50 m and corner radius 0.90 m
    # Centerline distance d_outer: signed (+ = outside/left of CW path, - = inside/right)
    q_x = np.abs(X) - 0.60
    q_y = np.abs(Y) - 0.60
    # Distance from the inner 1.2x1.2 square [-0.6, 0.6]^2
    outside_dist = np.hypot(np.maximum(q_x, 0.0), np.maximum(q_y, 0.0))
    inside_dist = np.minimum(np.maximum(q_x, q_y), 0.0)
    dist_from_inner_box = outside_dist + inside_dist
    d_outer = dist_from_inner_box - r_corner  # 0 on outer loop centerline!

    # Central cross-street straight: Y = 0.30, X in [-0.95, +0.95]
    in_central_x = (X >= -0.95) & (X <= 0.95)
    # West T-junction arc: center (-0.95, -0.25), R = 0.55, quadrant X <= -0.95 & Y >= -0.25
    wcx, wcy = circ["west_junction_center"]
    in_west_arc = (X <= wcx) & (Y >= wcy)
    r_west = np.hypot(X - wcx, Y - wcy)
    d_west_arc = r_west - r_junc  # + = left/outer (yellow), - = right/inner (white)

    # East merge arc: center (+0.95, -0.25), R = 0.55, quadrant X >= +0.95 & Y >= -0.25
    ecx, ecy = circ["east_merge_center"]
    in_east_arc = (X >= ecx) & (Y >= ecy)
    r_east = np.hypot(X - ecx, Y - ecy)
    d_east_arc = r_east - r_junc  # + = left/outer (yellow), - = right/inner (white)

    # Road asphalt surface masks
    road_half = half_lane + tape_w + 0.032  # extends cleanly to curb gutter
    mask_outer_road = np.abs(d_outer) <= road_half
    mask_central_road = in_central_x & (np.abs(Y - 0.30) <= road_half)
    mask_west_turn_road = in_west_arc & (np.abs(d_west_arc) <= road_half) & (X >= -1.725)
    mask_east_turn_road = in_east_arc & (np.abs(d_east_arc) <= road_half) & (X <= 1.725)
    # Fill central-to-outer junction mouths smoothly out to X = +-1.227
    mask_west_mouth_asphalt = (X >= -1.32) & (X <= -0.95) & (Y >= 0.30 - road_half) & (Y <= 0.30 + road_half)
    mask_east_mouth_asphalt = (X >= 0.95) & (X <= 1.32) & (Y >= 0.30 - road_half) & (Y <= 0.30 + road_half)

    # Recessed curbside parallel-parking lay-by asphalt bays for the 5 parked cars
    mask_car_bays = np.zeros((size, size), dtype=bool)
    for car in cfg["parked_cars"]:
        cx, cy = car["xy"]
        yaw = math.radians(car["yaw_deg"])
        bx, by = (0.21, 0.12) if abs(math.cos(yaw)) > 0.5 else (0.12, 0.21)
        mask_car_bays |= (np.abs(X - cx) <= bx) & (np.abs(Y - cy) <= by)

    # North bypass flat asphalt apron (guaranteed >= 0.60 m clear strafing lane)
    nb = circ["clearance_zones"]["north_construction_bypass"]
    mask_north_bypass = (
        (X >= nb["x_min"] - 0.08)
        & (X <= nb["x_max"] + 0.08)
        & (Y >= nb["y_min"] - 0.02)
        & (Y <= nb["y_max"] + 0.08)
    )

    # Central parking bay flat asphalt apron (0.60 m x 0.60 m + open north entry)
    pb = circ["clearance_zones"]["central_parking_bay"]
    mask_parking_asphalt = (
        (X >= pb["x_min"] - 0.06)
        & (X <= pb["x_max"] + 0.06)
        & (Y >= pb["y_min"] - 0.06)
        & (Y <= pb["y_max"] + 0.12)
    )

    mask_asphalt = (
        mask_outer_road
        | mask_central_road
        | mask_west_turn_road
        | mask_east_turn_road
        | mask_west_mouth_asphalt
        | mask_east_mouth_asphalt
        | mask_north_bypass
        | mask_parking_asphalt
        | mask_car_bays
    )

    # Subtle granite curb highlight right outside the asphalt edge
    asphalt_im = Image.fromarray((mask_asphalt.astype(np.uint8) * 255), mode="L")
    curb_dilated = np.asarray(asphalt_im.filter(ImageFilter.MaxFilter(19)), dtype=np.uint8) > 128
    curb_ring = curb_dilated & (~mask_asphalt)
    img[curb_ring] = np.array([178.0, 175.0, 169.0], dtype=np.float32) * (
        0.95 + 0.10 * n_fine[curb_ring, None]
    )

    # Paint realistic sunlit medium-charcoal urban asphalt with fine mineral aggregate & faint tire tracks
    asphalt_tone = 98.0 + (n_coarse - 0.5) * 14.0 + (n_fine - 0.5) * 16.0
    # Subtle lighter mineral polish along twin wheel tracks (~+-0.11 m from centerline)
    tire_wear = np.exp(-((np.abs(np.abs(d_outer) - 0.11) / 0.045) ** 2)) * 5.0
    asphalt_tone = asphalt_tone + tire_wear
    img[mask_asphalt, 0] = asphalt_tone[mask_asphalt] * 0.97
    img[mask_asphalt, 1] = asphalt_tone[mask_asphalt] * 1.00
    img[mask_asphalt, 2] = asphalt_tone[mask_asphalt] * 1.04

    # Subtle lighter weathered service-apron tone on North bypass outside the main road
    bypass_only = mask_north_bypass & (~mask_outer_road) & (~mask_central_road)
    img[bypass_only, 0] += 14.0
    img[bypass_only, 1] += 15.0
    img[bypass_only, 2] += 16.0

    # 3. Crisp Anti-Aliased 48 mm S2-LeKiwi Road Markings
    px_m = s / float(size)
    aa = px_m * 1.35
    COL_YELLOW = np.array([244.0, 200.0, 20.0], dtype=np.float32)
    COL_WHITE = np.array([246.0, 248.0, 250.0], dtype=np.float32)
    COL_RED = np.array([228.0, 32.0, 36.0], dtype=np.float32)

    # Outer loop YELLOW line (continuous outer/left edge of clockwise loop)
    y_outer_cov = _smooth_band(d_outer, half_lane, half_lane + tape_w, aa)

    # Outer loop WHITE line (inner/right edge), broken cleanly at West T-junction & East merge mouths
    # Connects cleanly to the Central Cross-Street north yellow edge at Y = 0.525 and inner white turn arc at Y = -0.25
    mouth_top = 0.30 + half_lane + tape_w  # 0.573 m
    in_west_mouth = (X < -1.10) & (Y > -0.25) & (Y < mouth_top)
    in_east_mouth = (X > 1.10) & (Y > -0.25) & (Y < mouth_top)
    w_outer_cov = _smooth_band(d_outer, -(half_lane + tape_w), -half_lane, aa)
    w_outer_cov = np.where(in_west_mouth | in_east_mouth, 0.0, w_outer_cov)

    # Central cross-street YELLOW line (north/left side of Eastbound central road, cleanly spanning X in [-1.227, +1.227])
    x_inner_edge = 1.50 - half_lane - tape_w  # 1.227 m
    y_central_cov = (
        _smooth_band(X, -x_inner_edge, x_inner_edge, aa)
        * _smooth_band(Y, 0.30 + half_lane, 0.30 + half_lane + tape_w, aa)
    )

    # Central cross-street WHITE line (south/right side), broken cleanly across the 0.60 m parking bay entry!
    in_parking_opening = (X > pb["x_min"]) & (X < pb["x_max"])
    w_central_cov = (
        _smooth_band(X, -0.95, 0.95, aa)
        * _smooth_band(Y, 0.30 - half_lane - tape_w, 0.30 - half_lane, aa)
    )
    w_central_cov = np.where(in_parking_opening, 0.0, w_central_cov)

    w_west_arc_cov = np.where(
        in_west_arc,
        _smooth_band(d_west_arc, -(half_lane + tape_w), -half_lane, aa),
        0.0,
    )
    w_east_arc_cov = np.where(
        in_east_arc,
        _smooth_band(d_east_arc, -(half_lane + tape_w), -half_lane, aa),
        0.0,
    )

    # Parking bay 3-sided 48 mm white border box (open on North edge Y = 0.00)
    t = tape_w
    pb_west_cov = _smooth_band(X, pb["x_min"] - t, pb["x_min"], aa) * _smooth_band(
        Y, pb["y_min"] - t, 0.30 - half_lane, aa
    )
    pb_east_cov = _smooth_band(X, pb["x_max"], pb["x_max"] + t, aa) * _smooth_band(
        Y, pb["y_min"] - t, 0.30 - half_lane, aa
    )
    pb_south_cov = _smooth_band(X, pb["x_min"] - t, pb["x_max"] + t, aa) * _smooth_band(
        Y, pb["y_min"] - t, pb["y_min"], aa
    )

    yellow_cov = np.maximum(y_outer_cov, y_central_cov)
    white_cov = np.maximum.reduce(
        [w_outer_cov, w_central_cov, w_west_arc_cov, w_east_arc_cov, pb_west_cov, pb_east_cov, pb_south_cov]
    )

    # Apply crisp anti-aliased paint with ultra-subtle asphalt micro-grain (keeps paint realistic yet HSV-pure!)
    paint_grain = 0.97 + 0.03 * n_fine
    img = img * (1.0 - yellow_cov[:, :, None]) + (COL_YELLOW * paint_grain[:, :, None]) * yellow_cov[:, :, None]
    img = img * (1.0 - white_cov[:, :, None]) + (COL_WHITE * paint_grain[:, :, None]) * white_cov[:, :, None]

    # Red Stop Lines (48 mm wide across the 0.45 m clear lane, anti-aliased)
    sl_south = circ["stop_lines"]["south_traffic_light"]
    red_south_cov = _smooth_band(
        X, sl_south["x"] - sl_south["width_m"] * 0.5, sl_south["x"] + sl_south["width_m"] * 0.5, aa
    ) * _smooth_band(Y, sl_south["y_min"], sl_south["y_max"], aa)
    sl_west = circ["stop_lines"]["west_junction"]
    red_west_cov = _smooth_band(
        Y, sl_west["y"] - sl_west["width_m"] * 0.5, sl_west["y"] + sl_west["width_m"] * 0.5, aa
    ) * _smooth_band(X, sl_west["x_min"], sl_west["x_max"], aa)
    red_cov = np.maximum(red_south_cov, red_west_cov)
    img = img * (1.0 - red_cov[:, :, None]) + (COL_RED * paint_grain[:, :, None]) * red_cov[:, :, None]

    # Clean blue/white 'P' stencil centered in the Parking Bay (X=0, Y=-0.30)
    pil_img = Image.fromarray(np.clip(np.rint(img), 0, 255).astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(pil_img)

    def w2p(wx: float, wy: float) -> tuple[int, int]:
        px = int(round((wx + half) / s * (size - 1)))
        py = int(round((half - wy) / s * (size - 1)))
        return px, py

    # Parking badge circle (radius 0.12 m centered at (0.0, -0.30))
    p_cx, p_cy = w2p(0.0, -0.30)
    r_px = int(round(0.115 / s * size))
    draw.ellipse(
        (p_cx - r_px, p_cy - r_px, p_cx + r_px, p_cy + r_px),
        fill=(32, 92, 168),
        outline=(235, 240, 246),
        width=max(4, r_px // 14),
    )
    # Crisp geometric 'P' letter inside circle
    sw = max(8, r_px // 5)
    # Stem
    draw.rectangle(
        (p_cx - int(r_px * 0.32), p_cy - int(r_px * 0.48), p_cx - int(r_px * 0.32) + sw, p_cy + int(r_px * 0.48)),
        fill=(242, 245, 248),
    )
    # Top bowl
    draw.pieslice(
        (p_cx - int(r_px * 0.25), p_cy - int(r_px * 0.48), p_cx + int(r_px * 0.42), p_cy + int(r_px * 0.08)),
        start=270,
        end=90,
        fill=(242, 245, 248),
    )
    draw.rectangle(
        (p_cx - int(r_px * 0.24), p_cy - int(r_px * 0.48), p_cx + int(r_px * 0.12), p_cy + int(r_px * 0.08)),
        fill=(242, 245, 248),
    )
    draw.pieslice(
        (p_cx - int(r_px * 0.14), p_cy - int(r_px * 0.48) + sw, p_cx + int(r_px * 0.42) - sw, p_cy + int(r_px * 0.08) - sw),
        start=270,
        end=90,
        fill=(32, 92, 168),
    )
    draw.rectangle(
        (p_cx - int(r_px * 0.32) + sw, p_cy - int(r_px * 0.48) + sw, p_cx + int(r_px * 0.10), p_cy + int(r_px * 0.08) - sw),
        fill=(32, 92, 168),
    )

    # 4. Bake soft Ground Contact Ambient Occlusion (AO) around buildings, monument, cars, cones
    img = np.asarray(pil_img, dtype=np.float32)
    ao = np.ones((size, size), dtype=np.float32)

    def add_box_ao(cx: float, cy: float, sx: float, sy: float, radius: float, strength: float) -> None:
        dx = np.maximum(np.abs(X - cx) - sx * 0.5, 0.0)
        dy = np.maximum(np.abs(Y - cy) - sy * 0.5, 0.0)
        d = np.hypot(dx, dy)
        falloff = np.exp(-d / radius)
        ao[:] *= 1.0 - strength * falloff

    def add_disc_ao(cx: float, cy: float, r: float, radius: float, strength: float) -> None:
        d = np.maximum(np.hypot(X - cx, Y - cy) - r, 0.0)
        ao[:] *= 1.0 - strength * np.exp(-d / radius)

    for b in cfg["buildings"]:
        add_box_ao(b["xy"][0], b["xy"][1], b["size_xy"][0], b["size_xy"][1], 0.11, 0.34)
    mon = cfg["central_monument"]
    add_box_ao(mon["xy"][0], mon["xy"][1], mon["base_size_xy"][0], mon["base_size_xy"][1], 0.08, 0.30)
    for car in cfg["parked_cars"]:
        yaw = math.radians(car["yaw_deg"])
        # Approximate car footprint (0.30 m long x 0.15 m wide)
        sx, sy = (0.30, 0.15) if abs(math.cos(yaw)) > 0.5 else (0.15, 0.30)
        add_box_ao(car["xy"][0], car["xy"][1], sx, sy, 0.06, 0.36)
    for tree in cfg["trees"]:
        add_disc_ao(tree["xy"][0], tree["xy"][1], tree["canopy_r"] * 0.85, 0.08, 0.22)
    for cone in cfg["construction_zone"]["cones"]:
        add_disc_ao(cone["xy"][0], cone["xy"][1], 0.06, 0.04, 0.25)
    bar = cfg["construction_zone"]["barricade"]
    add_box_ao(bar["xy"][0], bar["xy"][1], bar["size_xyz"][0], bar["size_xyz"][1], 0.05, 0.26)

    img *= ao[:, :, None]
    out_path = TEX_DIR / "city_ground_albedo.png"
    _save_rgb(img, out_path)
    return out_path


def _draw_window_grid(
    img: np.ndarray,
    rows: int,
    cols: int,
    *,
    frame_rgb: tuple[float, float, float],
    glass_top: tuple[float, float, float],
    glass_bot: tuple[float, float, float],
    warm_lit_seed: int,
    sill_rgb: tuple[float, float, float],
    ground_shopfront: bool = True,
) -> None:
    """Paint crisp architectural windows with recessed sills, lintels, mullions, and warm interiors."""
    h, w, _ = img.shape
    rng = np.random.default_rng(warm_lit_seed)
    cell_h = h // rows
    cell_w = w // cols

    for r in range(rows):
        y0 = r * cell_h
        is_ground = ground_shopfront and (r == rows - 1)
        for c in range(cols):
            x0 = c * cell_w
            pad_x = int(cell_w * (0.12 if is_ground else 0.22))
            pad_top = int(cell_h * (0.14 if is_ground else 0.18))
            pad_bot = int(cell_h * (0.10 if is_ground else 0.22))
            wx0, wx1 = x0 + pad_x, x0 + cell_w - pad_x
            wy0, wy1 = y0 + pad_top, y0 + cell_h - pad_bot

            # Stone lintel & sill
            lintel_h = max(4, cell_h // 16)
            img[max(0, wy0 - lintel_h):wy0, max(0, wx0 - 4):min(w, wx1 + 4)] = sill_rgb
            img[wy1:min(h, wy1 + lintel_h), max(0, wx0 - 6):min(w, wx1 + 6)] = sill_rgb
            # Subtle shadow under sill
            img[min(h, wy1 + lintel_h):min(h, wy1 + lintel_h + 6), max(0, wx0 - 4):min(w, wx1 + 4)] *= 0.72

            # Outer frame
            img[wy0:wy1, wx0:wx1] = frame_rgb
            ft = max(4, cell_w // 26)
            gx0, gx1 = wx0 + ft, wx1 - ft
            gy0, gy1 = wy0 + ft, wy1 - ft
            if gx1 <= gx0 or gy1 <= gy0:
                continue

            # Sky reflection / warm interior gradient
            gh = gy1 - gy0
            grad = np.linspace(0.0, 1.0, gh, dtype=np.float32)[:, None, None]
            lit = is_ground or (rng.random() < 0.38)
            if lit:
                top_c = np.array([150.0, 138.0, 118.0], dtype=np.float32) if not is_ground else np.array([185.0, 152.0, 108.0], dtype=np.float32)
                bot_c = np.array([225.0, 196.0, 146.0], dtype=np.float32) if not is_ground else np.array([235.0, 198.0, 138.0], dtype=np.float32)
            else:
                top_c = np.array(glass_top, dtype=np.float32)
                bot_c = np.array(glass_bot, dtype=np.float32)
            pane = top_c * (1.0 - grad) + bot_c * grad
            # Diagonal subtle glass reflection sheen
            xx = np.linspace(0.0, 1.0, gx1 - gx0, dtype=np.float32)[None, :]
            yy = np.linspace(0.0, 1.0, gh, dtype=np.float32)[:, None]
            sheen = np.clip(1.0 - np.abs((xx * 0.7 + yy * 0.6) - 0.55) * 4.5, 0.0, 1.0) * 28.0
            img[gy0:gy1, gx0:gx1] = np.clip(pane + sheen[:, :, None], 0.0, 255.0)

            # Mullion crossbars
            mx = (gx0 + gx1) // 2
            my = (gy0 + gy1) // 2
            mt = max(2, ft // 2)
            img[gy0:gy1, mx - mt:mx + mt] = frame_rgb
            if not is_ground:
                img[my - mt:my + mt, gx0:gx1] = frame_rgb


def generate_facades_and_materials() -> list[Path]:
    outputs: list[Path] = []

    # 1. Warm Brick Facade (1024x1024)
    h = w = 1024
    n = _fbm_noise(h, w, 201, ((16, 0.4), (64, 0.35), (256, 0.25)))
    brick = np.zeros((h, w, 3), dtype=np.float32)
    bh, bw = 16, 36
    row_idx = np.arange(h)[:, None] // bh
    col_idx = (np.arange(w)[None, :] + (row_idx % 2) * (bw // 2)) // bw
    ry = np.arange(h)[:, None] % bh
    cx = (np.arange(w)[None, :] + (row_idx % 2) * (bw // 2)) % bw
    mortar = (ry < 2) | (cx < 2)
    bhash = (((row_idx * 911) ^ (col_idx * 353)) & 63).astype(np.float32) / 63.0
    brick[:, :, 0] = 158.0 + (bhash - 0.5) * 34.0 + (n - 0.5) * 18.0
    brick[:, :, 1] = 84.0 + (bhash - 0.5) * 20.0 + (n - 0.5) * 14.0
    brick[:, :, 2] = 62.0 + (bhash - 0.5) * 16.0 + (n - 0.5) * 10.0
    brick[mortar] = np.array([182.0, 174.0, 162.0], dtype=np.float32)
    # Stone plinth along bottom floor
    brick[int(h * 0.78):, :] = np.array([96.0, 92.0, 86.0], dtype=np.float32) + (n[int(h * 0.78):, :, None] - 0.5) * 16.0
    # Cornice bands between floors
    for fy in (0, 256, 512, 768):
        brick[fy:min(h, fy + 14), :] = np.array([204.0, 194.0, 178.0], dtype=np.float32)
    _draw_window_grid(
        brick, 4, 4,
        frame_rgb=(44.0, 42.0, 44.0),
        glass_top=(62.0, 88.0, 114.0),
        glass_bot=(96.0, 126.0, 152.0),
        warm_lit_seed=210,
        sill_rgb=(210.0, 200.0, 184.0),
    )
    # Subtle vertical AO gradient (slightly darker near street base)
    v_ao = np.linspace(1.02, 0.84, h, dtype=np.float32)[:, None, None]
    brick *= v_ao
    p = TEX_DIR / "facade_brick_warm.png"
    _save_rgb(brick, p)
    outputs.append(p)

    # 2. Sunlit Cream Stucco Facade (1024x1024)
    n2 = _fbm_noise(h, w, 202, ((12, 0.45), (48, 0.35), (256, 0.20)))
    stucco = np.zeros((h, w, 3), dtype=np.float32)
    stucco[:, :, 0] = 224.0 + (n2 - 0.5) * 18.0
    stucco[:, :, 1] = 212.0 + (n2 - 0.5) * 16.0
    stucco[:, :, 2] = 188.0 + (n2 - 0.5) * 16.0
    # Rusticated limestone ground base
    stucco[int(h * 0.76):, :] = np.array([178.0, 172.0, 160.0], dtype=np.float32) + (n2[int(h * 0.76):, :, None] - 0.5) * 14.0
    for fy in (0, 252, 508, 764):
        stucco[fy:min(h, fy + 18), :] = np.array([238.0, 232.0, 218.0], dtype=np.float32)
        stucco[min(h, fy + 18):min(h, fy + 24), :] *= 0.84
    _draw_window_grid(
        stucco, 4, 4,
        frame_rgb=(66.0, 74.0, 82.0),
        glass_top=(72.0, 108.0, 138.0),
        glass_bot=(126.0, 162.0, 186.0),
        warm_lit_seed=211,
        sill_rgb=(236.0, 230.0, 216.0),
    )
    stucco *= np.linspace(1.02, 0.86, h, dtype=np.float32)[:, None, None]
    p = TEX_DIR / "facade_stucco_cream.png"
    _save_rgb(stucco, p)
    outputs.append(p)

    # 3. Modern Smart-City Teal Glass & Aluminum Curtain Wall (1024x1024)
    n3 = _fbm_noise(h, w, 203, ((16, 0.5), (64, 0.3), (256, 0.2)))
    modern = np.zeros((h, w, 3), dtype=np.float32)
    modern[:, :, 0] = 74.0 + (n3 - 0.5) * 16.0
    modern[:, :, 1] = 118.0 + (n3 - 0.5) * 20.0
    modern[:, :, 2] = 142.0 + (n3 - 0.5) * 22.0
    # Spandrel bands & vertical brushed aluminum mullions
    for r in range(5):
        y0 = int(r * h / 5)
        modern[y0:y0 + 36, :] = np.array([186.0, 194.0, 200.0], dtype=np.float32)
        modern[y0 + 36:y0 + 44, :] = np.array([52.0, 62.0, 72.0], dtype=np.float32)
    for c in range(8):
        x0 = int(c * w / 8)
        modern[:, x0:x0 + 10] = np.array([170.0, 178.0, 186.0], dtype=np.float32)
    # Subtle warm interior office lights in select bays
    rng = np.random.default_rng(212)
    for r in range(5):
        y0 = int(r * h / 5) + 46
        y1 = int((r + 1) * h / 5) - 6
        for c in range(8):
            if rng.random() < 0.32:
                x0 = int(c * w / 8) + 12
                x1 = int((c + 1) * w / 8) - 2
                modern[y0:y1, x0:x1, 0] = modern[y0:y1, x0:x1, 0] * 0.35 + 150.0
                modern[y0:y1, x0:x1, 1] = modern[y0:y1, x0:x1, 1] * 0.45 + 115.0
                modern[y0:y1, x0:x1, 2] = modern[y0:y1, x0:x1, 2] * 0.50 + 62.0
    modern *= np.linspace(1.04, 0.86, h, dtype=np.float32)[:, None, None]
    p = TEX_DIR / "facade_modern_teal.png"
    _save_rgb(modern, p)
    outputs.append(p)

    # 4. Boutique Sage Plaster Storefront Facade (1024x1024)
    n4 = _fbm_noise(h, w, 204, ((12, 0.45), (64, 0.35), (256, 0.20)))
    sage = np.zeros((h, w, 3), dtype=np.float32)
    sage[:, :, 0] = 148.0 + (n4 - 0.5) * 16.0
    sage[:, :, 1] = 172.0 + (n4 - 0.5) * 16.0
    sage[:, :, 2] = 152.0 + (n4 - 0.5) * 14.0
    sage[int(h * 0.76):, :] = np.array([76.0, 88.0, 82.0], dtype=np.float32) + (n4[int(h * 0.76):, :, None] - 0.5) * 12.0
    for fy in (0, 256, 512, 768):
        sage[fy:min(h, fy + 14), :] = np.array([228.0, 224.0, 212.0], dtype=np.float32)
    _draw_window_grid(
        sage, 4, 4,
        frame_rgb=(232.0, 228.0, 218.0),
        glass_top=(64.0, 96.0, 118.0),
        glass_bot=(108.0, 142.0, 160.0),
        warm_lit_seed=213,
        sill_rgb=(228.0, 224.0, 212.0),
    )
    sage *= np.linspace(1.02, 0.86, h, dtype=np.float32)[:, None, None]
    p = TEX_DIR / "facade_bakery_sage.png"
    _save_rgb(sage, p)
    outputs.append(p)

    # 5. Striped Fabric Café Awnings 3-Palette Atlas (512x512: top=crimson, mid=emerald, bot=navy)
    s = 512
    na = _fbm_noise(s, s, 205, ((64, 0.5), (256, 0.5)))
    awning = np.zeros((s, s, 3), dtype=np.float32)
    stripe = (np.arange(s)[None, :] // 64) % 2 == 0
    cream_c = np.array([244.0, 238.0, 224.0], dtype=np.float32)
    palettes = [
        (0, 170, np.array([186.0, 52.0, 46.0], dtype=np.float32)),     # Classic café crimson
        (170, 341, np.array([38.0, 112.0, 74.0], dtype=np.float32)),   # Botanical bistro green
        (341, 512, np.array([38.0, 72.0, 128.0], dtype=np.float32)),   # Coastal gallery navy
    ]
    for y0, y1, col in palettes:
        awning[y0:y1, :, :] = np.where(stripe[:, :, None], col, cream_c)
        # Subtle valance edge shadow at bottom of each band
        awning[max(y0, y1 - 24):y1, :] *= 0.85
    awning *= (0.93 + 0.10 * na[:, :, None])
    rib = (np.arange(s)[None, :] % 64) < 3
    awning[:, rib[0]] *= 0.84
    p = TEX_DIR / "awning_stripes.png"
    _save_rgb(awning, p)
    outputs.append(p)

    # 6. Roof Slate / Terracotta Shingle & Gravel Texture (1024x1024)
    nr = _fbm_noise(h, w, 206, ((16, 0.35), (64, 0.35), (256, 0.30)))
    roof = np.zeros((h, w, 3), dtype=np.float32)
    sh, sw = 24, 32
    r_i = np.arange(h)[:, None] // sh
    c_i = (np.arange(w)[None, :] + (r_i % 2) * (sw // 2)) // sw
    shash = (((r_i * 613) ^ (c_i * 271)) & 31).astype(np.float32) / 31.0
    seam = ((np.arange(h)[:, None] % sh) < 2) | (((np.arange(w)[None, :] + (r_i % 2) * (sw // 2)) % sw) < 2)
    roof[:, :, 0] = 94.0 + (shash - 0.5) * 20.0 + (nr - 0.5) * 18.0
    roof[:, :, 1] = 88.0 + (shash - 0.5) * 18.0 + (nr - 0.5) * 16.0
    roof[:, :, 2] = 94.0 + (shash - 0.5) * 18.0 + (nr - 0.5) * 18.0
    roof[seam] *= 0.78
    p = TEX_DIR / "roof_slate_gravel.png"
    _save_rgb(roof, p)
    outputs.append(p)

    # 7. Sidewalk Dressed Granite Curbstone (512x512, clean seamless blocks without noisy curb edges)
    nc = _fbm_noise(s, s, 207, ((16, 0.4), (64, 0.4), (192, 0.2)))
    curb = np.zeros((s, s, 3), dtype=np.float32)
    curb[:, :, 0] = 204.0 + (nc - 0.5) * 16.0
    curb[:, :, 1] = 200.0 + (nc - 0.5) * 15.0
    curb[:, :, 2] = 191.0 + (nc - 0.5) * 14.0
    joint = ((np.arange(s)[None, :] % 128) < 2) | ((np.arange(s)[:, None] % 128) < 2)
    curb[joint] *= 0.87
    p = TEX_DIR / "sidewalk_curb_stone.png"
    _save_rgb(curb, p)
    outputs.append(p)

    # 7b. Warm Dressed Architectural Limestone Trim (512x512: plinths, cornices, parapets, clock tower shaft)
    nt = _fbm_noise(s, s, 227, ((12, 0.45), (48, 0.35), (160, 0.20)))
    trim = np.zeros((s, s, 3), dtype=np.float32)
    trim[:, :, 0] = 216.0 + (nt - 0.5) * 18.0
    trim[:, :, 1] = 207.0 + (nt - 0.5) * 16.0
    trim[:, :, 2] = 190.0 + (nt - 0.5) * 14.0
    ashlar = ((np.arange(s)[:, None] % 64) < 2) | (
        ((np.arange(s)[None, :] + ((np.arange(s)[:, None] // 64) % 2) * 64) % 128) < 2
    )
    trim[ashlar] *= 0.89
    p = TEX_DIR / "arch_trim_limestone.png"
    _save_rgb(trim, p)
    outputs.append(p)

    # 7c. Central Plaza Clock Tower Dial Face (256x256, crisp antique cream & navy clock face)
    cs = 256
    cim = Image.new("RGB", (cs, cs), (212, 204, 188))
    cdraw = ImageDraw.Draw(cim)
    cc = cs // 2
    cdraw.ellipse((14, 14, cs - 14, cs - 14), fill=(36, 44, 58), outline=(176, 146, 86), width=8)
    cdraw.ellipse((28, 28, cs - 28, cs - 28), fill=(246, 242, 232), outline=(44, 52, 66), width=4)
    for hr in range(12):
        ang = math.radians(hr * 30.0 - 90.0)
        r_in = 76 if hr % 3 == 0 else 84
        r_out = 94
        cdraw.line(
            [
                (cc + r_in * math.cos(ang), cc + r_in * math.sin(ang)),
                (cc + r_out * math.cos(ang), cc + r_out * math.sin(ang)),
            ],
            fill=(30, 36, 46),
            width=6 if hr % 3 == 0 else 3,
        )
    # Classic 10:10 clock hands
    for ang_deg, length, wid in ((210.0, 52, 7), (330.0, 74, 5)):
        ang = math.radians(ang_deg)
        cdraw.line(
            [(cc, cc), (cc + length * math.cos(ang), cc + length * math.sin(ang))],
            fill=(24, 30, 40),
            width=wid,
        )
    cdraw.ellipse((cc - 8, cc - 8, cc + 8, cc + 8), fill=(176, 146, 86))
    p = TEX_DIR / "clock_face.png"
    cim.save(p, optimize=True)
    outputs.append(p)

    # 8. Botanical Tree Foliage Leaf Canopy (512x512, rich sunlit dappled leaf clusters)
    nf1 = _fbm_noise(s, s, 208, ((16, 0.35), (48, 0.35), (192, 0.30)))
    nf2 = _fbm_noise(s, s, 209, ((32, 0.45), (128, 0.55)))
    leaf_pop = np.clip((nf2 - 0.42) * 2.4, 0.0, 1.0)
    fol = np.zeros((s, s, 3), dtype=np.float32)
    fol[:, :, 0] = 52.0 + nf1 * 56.0 + leaf_pop * 46.0
    fol[:, :, 1] = 104.0 + nf1 * 76.0 + leaf_pop * 48.0
    fol[:, :, 2] = 42.0 + nf1 * 34.0 + leaf_pop * 16.0
    p = TEX_DIR / "foliage_canopy.png"
    _save_rgb(fol, p)
    outputs.append(p)

    # 8b. Organic sunlit parkbelt lawn surround (512x512, strictly seamless periodic grass meadow)
    ns1 = _fbm_noise(s, s, 219, ((4, 0.40), (16, 0.35), (64, 0.25)))
    ns2 = _fbm_noise(s, s, 220, ((32, 0.5), (128, 0.5)))
    sur = np.zeros((s, s, 3), dtype=np.float32)
    sur[:, :, 0] = 108.0 + (ns1 - 0.5) * 24.0 + (ns2 - 0.5) * 14.0
    sur[:, :, 1] = 140.0 + (ns1 - 0.5) * 26.0 + (ns2 - 0.5) * 16.0
    sur[:, :, 2] = 92.0 + (ns1 - 0.5) * 18.0 + (ns2 - 0.5) * 12.0
    p = TEX_DIR / "outer_surround.png"
    _save_rgb(sur, p)
    outputs.append(p)

    # 9. Natural Timber / Tree Bark (512x512)
    nb = _fbm_noise(s, s, 214, ((8, 0.35), (32, 0.35), (128, 0.30)))
    grain = np.sin(np.linspace(0.0, 28.0 * math.pi, s, dtype=np.float32)[None, :] + nb * 6.0) * 0.5 + 0.5
    bark = np.zeros((s, s, 3), dtype=np.float32)
    bark[:, :, 0] = 112.0 + grain * 32.0 + (nb - 0.5) * 18.0
    bark[:, :, 1] = 82.0 + grain * 24.0 + (nb - 0.5) * 14.0
    bark[:, :, 2] = 56.0 + grain * 16.0 + (nb - 0.5) * 10.0
    p = TEX_DIR / "bark_wood.png"
    _save_rgb(bark, p)
    outputs.append(p)

    # 10. Brushed Dark Urban Metal (512x512)
    nm = _fbm_noise(s, s, 215, ((16, 0.4), (128, 0.6)))
    metal = np.zeros((s, s, 3), dtype=np.float32)
    metal[:, :, 0] = 52.0 + (nm - 0.5) * 14.0
    metal[:, :, 1] = 56.0 + (nm - 0.5) * 14.0
    metal[:, :, 2] = 62.0 + (nm - 0.5) * 16.0
    p = TEX_DIR / "metal_urban_dark.png"
    _save_rgb(metal, p)
    outputs.append(p)

    # 11. Construction Cone Texture (512x512): v=0 bottom rubber base, v=1 orange cone tip + 2 white reflective bands
    nc2 = _fbm_noise(s, s, 216, ((32, 0.5), (128, 0.5)))
    cone = np.zeros((s, s, 3), dtype=np.float32)
    # Remember PNG row 0 = v=1 (top), row s-1 = v=0 (bottom)
    v_coord = np.linspace(1.0, 0.0, s, dtype=np.float32)[:, None]
    cone[:, :, 0] = 242.0 + (nc2 - 0.5) * 10.0
    cone[:, :, 1] = 88.0 + (nc2 - 0.5) * 10.0
    cone[:, :, 2] = 18.0 + (nc2 - 0.5) * 8.0
    # Two bright white retroreflective bands
    band = ((v_coord >= 0.36) & (v_coord <= 0.50)) | ((v_coord >= 0.64) & (v_coord <= 0.76))
    cone[np.broadcast_to(band, (s, s))] = np.array([246.0, 248.0, 250.0], dtype=np.float32)
    # Dark heavy rubber base
    base_m = v_coord < 0.14
    cone[np.broadcast_to(base_m, (s, s))] = np.array([34.0, 36.0, 40.0], dtype=np.float32)
    p = TEX_DIR / "construction_cone_stripe.png"
    _save_rgb(cone, p)
    outputs.append(p)

    # 12. Construction Barricade Diagonal Hazard Stripes (512x512)
    xx, yy = np.meshgrid(np.arange(s), np.arange(s))
    diag = ((xx + yy) // 48) % 2 == 0
    bar = np.where(
        diag[:, :, None],
        np.array([238.0, 92.0, 20.0], dtype=np.float32),
        np.array([246.0, 248.0, 250.0], dtype=np.float32),
    )
    # Dark aluminum edge trim
    edge = (xx < 16) | (xx >= s - 16) | (yy < 16) | (yy >= s - 16)
    bar[edge] = np.array([58.0, 62.0, 68.0], dtype=np.float32)
    p = TEX_DIR / "barricade_hazard.png"
    _save_rgb(bar, p)
    outputs.append(p)

    # 13. Parked Car 4-Color Atlas (1024x512): 4 horizontal UV quadrants for 4 car colors + dark glass/wheel strip at bottom
    cw, ch = 1024, 512
    car_tex = np.zeros((ch, cw, 3), dtype=np.float32)
    ncar = _fbm_noise(ch, cw, 217, ((32, 0.5), (128, 0.5)))
    car_colors = [
        (38.0, 124.0, 138.0),   # Metallic Teal
        (214.0, 210.0, 198.0),  # Warm Silver-Cream
        (146.0, 42.0, 52.0),    # Deep Burgundy
        (46.0, 66.0, 108.0),    # Slate Navy
    ]
    for idx, col in enumerate(car_colors):
        x0, x1 = idx * 256, (idx + 1) * 256
        # Top half (v in [0.45, 1.0]): metallic car body paint
        car_tex[:280, x0:x1] = np.array(col, dtype=np.float32) + (ncar[:280, x0:x1, None] - 0.5) * 10.0
        # Mid strip (v in [0.22, 0.45]): tinted windshield glass
        car_tex[280:400, x0:x1] = np.array([38.0, 48.0, 62.0], dtype=np.float32)
        # Bottom strip (v in [0.0, 0.22]): dark rubber wheels & grille trim
        car_tex[400:, x0:x1] = np.array([30.0, 32.0, 36.0], dtype=np.float32)
        # Headlight / taillight accents in bottom corners of each cell
        car_tex[420:460, x0 + 20:x0 + 80] = np.array([242.0, 238.0, 212.0], dtype=np.float32)
        car_tex[420:460, x0 + 176:x0 + 236] = np.array([218.0, 38.0, 34.0], dtype=np.float32)
    p = TEX_DIR / "parked_car_atlas.png"
    _save_rgb(car_tex, p)
    outputs.append(p)

    return outputs


def _make_brushed_metal_canvas(w: int, h: int, seed: int) -> np.ndarray:
    """Create a clean brushed-aluminum backing canvas for sign edges and standalone previews."""
    n = _fbm_noise(h, w, seed, ((16, 0.35), (64, 0.35), (256, 0.30)))
    # Horizontal brushed-metal micro-streaks
    rng = np.random.default_rng(seed + 17)
    row_streaks = rng.normal(0.0, 4.5, size=(h, 1)).astype(np.float32)
    base = 186.0 + (n - 0.5) * 14.0 + row_streaks
    out = np.zeros((h, w, 3), dtype=np.float32)
    out[:, :, 0] = base * 0.98
    out[:, :, 1] = base * 1.00
    out[:, :, 2] = base * 1.03
    return np.clip(out, 0.0, 255.0)


def _apply_reflective_sheen(im: Image.Image, seed: int) -> Image.Image:
    """Apply subtle 3M-style retroreflective sheeting daylight gradient + micro-grain."""
    arr = np.asarray(im, dtype=np.float32)
    h, w, _ = arr.shape
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    # Very gentle top-left daylight sheen (+3% upper, -2% lower) so sign stays vivid & natural
    sheen = 1.025 - 0.045 * yy + 0.012 * (0.5 - xx)
    n = _fbm_noise(h, w, seed, ((64, 0.4), (256, 0.6)))
    grain = 0.985 + 0.030 * n
    arr = np.clip(arr * sheen[:, :, None] * grain[:, :, None], 0.0, 255.0)
    return Image.fromarray(np.rint(arr).astype(np.uint8), mode="RGB")


def _rounded_triangle_poly_px(
    cx: float,
    cy_inc: float,
    r_edge_px: float,
    r_corner_px: float,
    segs_per_corner: int = 18,
) -> list[tuple[float, float]]:
    """Build exact convex rounded equilateral triangle polygon in Pillow coordinates (+y down)."""
    r_tri = max(r_edge_px - r_corner_px, 1.0)
    centers_and_arcs = [
        # Top corner: arc from -30 deg to -150 deg (passing through -90 deg = UP)
        (cx, cy_inc - 2.0 * r_tri, -30.0, -150.0),
        # Bottom-left corner: arc from -150 deg to -270 deg (180 -> +90 deg = DOWN)
        (cx - math.sqrt(3.0) * r_tri, cy_inc + r_tri, -150.0, -270.0),
        # Bottom-right corner: arc from +90 deg to -30 deg (passing through 0 deg = RIGHT)
        (cx + math.sqrt(3.0) * r_tri, cy_inc + r_tri, 90.0, -30.0),
    ]
    pts: list[tuple[float, float]] = []
    for acx, acy, a0_deg, a1_deg in centers_and_arcs:
        for i in range(segs_per_corner + 1):
            ang = math.radians(a0_deg + (a1_deg - a0_deg) * (i / segs_per_corner))
            pts.append((acx + r_corner_px * math.cos(ang), acy + r_corner_px * math.sin(ang)))
    return pts


def _draw_capsule(
    draw: ImageDraw.ImageDraw,
    p0: tuple[float, float],
    p1: tuple[float, float],
    radius: float,
    fill: tuple[int, int, int],
) -> None:
    """Draw a smooth anti-aliased rounded-end capsule segment between p0 and p1."""
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        draw.ellipse((x0 - radius, y0 - radius, x0 + radius, y0 + radius), fill=fill)
        return
    nx, ny = -dy / dist * radius, dx / dist * radius
    draw.polygon(
        [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)],
        fill=fill,
    )
    draw.ellipse((x0 - radius, y0 - radius, x0 + radius, y0 + radius), fill=fill)
    draw.ellipse((x1 - radius, y1 - radius, x1 + radius, y1 + radius), fill=fill)


def _render_circular_regulatory_sign(kind: str, seed: int) -> Image.Image:
    """Render 4x-supersampled circular blue regulatory Straight-Ahead or Turn-Right traffic sign (640x640)."""
    out_s = 640
    ss = 4
    S = out_s * ss  # 2560
    cx = cy = S * 0.5

    # Brushed-aluminum outer backing canvas
    bg = Image.fromarray(_make_brushed_metal_canvas(S, S, seed).astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(bg)

    TRAFFIC_BLUE = (20, 114, 212)
    SIGN_WHITE = (248, 250, 252)

    # Concentric plate radii (mesh UV outer edge sits at R = 0.5 * SIGN_UV_FILL * S = 1203.2 px)
    r_bleed = int(round((0.5 * SIGN_UV_FILL + 0.014) * S))  # 1239 px (bleeds cleanly past mesh edge)
    r_ring_out = int(round(0.456 * S))  # 1167 px
    r_ring_in = int(round(0.422 * S))   # 1080 px

    draw.ellipse((cx - r_bleed, cy - r_bleed, cx + r_bleed, cy + r_bleed), fill=TRAFFIC_BLUE)
    draw.ellipse((cx - r_ring_out, cy - r_ring_out, cx + r_ring_out, cy + r_ring_out), fill=SIGN_WHITE)
    draw.ellipse((cx - r_ring_in, cy - r_ring_in, cx + r_ring_in, cy + r_ring_in), fill=TRAFFIC_BLUE)

    if kind == "straight":
        # Crisp Vienna-Convention / GB-5768 swept upward regulatory arrow
        arrow_poly = [
            (cx, 440),          # top apex
            (cx + 550, 1020),   # right wing outer tip
            (cx + 395, 1175),   # right wing inner bevel
            (cx + 132, 925),    # right neck
            (cx + 132, 2060),   # shaft bottom-right
            (cx - 132, 2060),   # shaft bottom-left
            (cx - 132, 925),    # left neck
            (cx - 395, 1175),   # left wing inner bevel
            (cx - 550, 1020),   # left wing outer tip
        ]
        draw.polygon(arrow_poly, fill=SIGN_WHITE)
    elif kind == "right_turn":
        # Smooth 90-degree curved stem turning right into matching swept chevron arrowhead
        # Stem: x in [740, 1004] (width 264), rising from y=2040 to bend center y=1360
        stem_x0, stem_x1 = 740.0, 1004.0
        bend_cx, bend_cy = 1196.0, 1360.0
        r_in = 192.0
        r_out = 456.0  # r_in + 264

        # Build smooth 90-deg curved elbow band from angle pi (left) to -pi/2 (top) in Pillow (+y down)
        n_arc = 36
        outer_arc = [
            (bend_cx + r_out * math.cos(a), bend_cy + r_out * math.sin(a))
            for a in [math.pi + (0.5 * math.pi) * (i / n_arc) for i in range(n_arc + 1)]
        ]
        inner_arc = [
            (bend_cx + r_in * math.cos(a), bend_cy + r_in * math.sin(a))
            for a in [1.5 * math.pi - (0.5 * math.pi) * (i / n_arc) for i in range(n_arc + 1)]
        ]
        # Horizontal arm: y in [904, 1168], centerline y = 1036
        arm_y0 = bend_cy - r_out  # 904
        arm_y1 = bend_cy - r_in   # 1168
        arm_ym = 0.5 * (arm_y0 + arm_y1)  # 1036

        # Stem + curved elbow + horizontal arm into arrowhead neck
        stem_elbow_poly = [
            (stem_x0, 2040.0),
            *outer_arc,
            (1560.0, arm_y0),
            (1560.0, arm_y1),
            *inner_arc,
            (stem_x1, 2040.0),
        ]
        draw.polygon(stem_elbow_poly, fill=SIGN_WHITE)

        # Swept chevron arrowhead pointing RIGHT (+X)
        head_poly = [
            (1980.0, arm_ym),          # right tip
            (1420.0, arm_ym - 520.0),  # top outer wing tip
            (1275.0, arm_ym - 372.0),  # top inner bevel
            (1520.0, arm_y0),          # top neck
            (1520.0, arm_y1),          # bottom neck
            (1275.0, arm_ym + 372.0),  # bottom inner bevel
            (1420.0, arm_ym + 520.0),  # bottom outer wing tip
        ]
        draw.polygon(head_poly, fill=SIGN_WHITE)
    else:
        raise ValueError(f"Unsupported circular regulatory sign kind: {kind!r}")

    down = bg.resize((out_s, out_s), resample=Image.Resampling.LANCZOS)
    return _apply_reflective_sheen(down, seed + 100)


def _render_parking_sign(seed: int) -> Image.Image:
    """Render 4x-supersampled blue rounded-square 'P' Parking traffic sign (640x640)."""
    out_s = 640
    ss = 4
    S = out_s * ss  # 2560

    bg = Image.fromarray(_make_brushed_metal_canvas(S, S, seed).astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(bg)

    TRAFFIC_BLUE = (20, 114, 212)
    SIGN_WHITE = (248, 250, 252)

    # Mesh UV outer edge sits at [76.8, 2483.2] with corner radius ~256 px; bleed outward to [40, 2520]
    draw.rounded_rectangle((40, 40, S - 40, S - 40), radius=292, fill=TRAFFIC_BLUE)
    draw.rounded_rectangle((124, 124, S - 124, S - 124), radius=220, fill=SIGN_WHITE)
    draw.rounded_rectangle((204, 204, S - 204, S - 204), radius=156, fill=TRAFFIC_BLUE)

    # Bold DIN / Highway-Sans geometric 'P' optically centered in the plate
    # Total height: y in [480, 2080] (1600 px); stem x in [750, 1080] (330 px thick)
    draw.rectangle((750, 480, 1080, 2080), fill=SIGN_WHITE)
    # Upper bowl: y in [480, 1480] (height 1000 -> radius 500 centered at (1380, 980))
    draw.rectangle((1060, 480, 1380, 1480), fill=SIGN_WHITE)
    draw.ellipse((1380 - 500, 480, 1380 + 500, 1480), fill=SIGN_WHITE)
    # Crisp inner blue counter: y in [760, 1200] (height 440 -> radius 220 centered at (1360, 980))
    draw.rectangle((1080, 760, 1360, 1200), fill=TRAFFIC_BLUE)
    draw.ellipse((1360 - 220, 760, 1360 + 220, 1200), fill=TRAFFIC_BLUE)

    down = bg.resize((out_s, out_s), resample=Image.Resampling.LANCZOS)
    return _apply_reflective_sheen(down, seed + 100)


def _render_construction_warning_sign(seed: int) -> Image.Image:
    """Render 4x-supersampled amber-yellow equilateral warning triangle Roadwork / Men-at-Work sign (640x568)."""
    out_w, out_h = 640, 568
    ss = 4
    W, H = out_w * ss, out_h * ss  # 2560 x 2272

    bg = Image.fromarray(_make_brushed_metal_canvas(W, H, seed).astype(np.uint8), mode="RGB")
    draw = ImageDraw.Draw(bg)

    AMBER_YELLOW = (254, 218, 22)
    SIGN_BLACK = (22, 24, 28)

    # Exact metric-to-pixel scale matching make_blender_meshes.py (0.160 m wide, rc = 0.014 m)
    bw_m = 0.160
    rc_m = TRIANGLE_CORNER_RADIUS_M
    l_c_m = bw_m - 2.0 * rc_m
    r_tri_m = l_c_m / (2.0 * math.sqrt(3.0))
    r_edge_mesh_m = r_tri_m + rc_m
    scale4 = (W * SIGN_UV_FILL) / bw_m  # 15040.0 px/m

    cx = W * 0.5
    cy = H * 0.5
    # BBox vertical midpoint sits 0.5 * r_tri_m above the equilateral triangle incenter
    cy_inc = cy + 0.5 * r_tri_m * scale4

    # 1. Outer amber-yellow bleed triangle (extends +3.0 mm past mesh edge for zero UV edge bleed)
    outer_poly = _rounded_triangle_poly_px(
        cx, cy_inc, (r_edge_mesh_m + 0.0030) * scale4, (rc_m + 0.0030) * scale4
    )
    draw.polygon(outer_poly, fill=AMBER_YELLOW)

    # 2. Bold black warning border (inset 4.2 mm from mesh edge, 9.5 mm bold black stroke)
    black_outer = _rounded_triangle_poly_px(
        cx, cy_inc, (r_edge_mesh_m - 0.0042) * scale4, (rc_m - 0.0042) * scale4
    )
    draw.polygon(black_outer, fill=SIGN_BLACK)

    # 3. High-visibility amber-yellow inner warning field
    inner_field = _rounded_triangle_poly_px(
        cx, cy_inc, (r_edge_mesh_m - 0.0137) * scale4, 0.0035 * scale4
    )
    draw.polygon(inner_field, fill=AMBER_YELLOW)

    # 4. Crisp bold black Roadwork / Men-at-Work (worker shoveling gravel pile) silhouette
    # Centered optically inside the inner triangle field
    ox = cx + 10.0
    oy = cy_inc - 15.0
    ground_y = oy + 395.0

    # Gravel / earth mound on lower-left (clean classic triangular/mounded roadwork heap)
    mound_poly = [
        (ox - 565, ground_y),
        (ox - 475, oy + 225),
        (ox - 395, oy + 160),
        (ox - 310, oy + 155),
        (ox - 235, oy + 218),
        (ox - 135, ground_y),
    ]
    draw.polygon(mound_poly, fill=SIGN_BLACK)
    # Classic flying dirt clods tossed up by the shovel
    draw.ellipse((ox - 405, oy + 55, ox - 335, oy + 118), fill=SIGN_BLACK)
    draw.ellipse((ox - 300, oy + 25, ox - 242, oy + 80), fill=SIGN_BLACK)

    # Worker standing right of the mound, leaning forward to shovel
    # Head (slightly forward-tilted)
    head_cx, head_cy, head_r = ox + 102, oy - 315, 96
    draw.ellipse((head_cx - head_r, head_cy - head_r, head_cx + head_r, head_cy + head_r), fill=SIGN_BLACK)

    # Clean leaning torso with rounded shoulders & crisp waist (no protruding hip bulge or collar notch)
    torso_poly = [
        (ox + 112, oy - 196),  # front shoulder
        (ox + 258, oy - 145),  # back shoulder
        (ox + 308, oy + 92),   # rear hip
        (ox + 148, oy + 105),  # front hip
    ]
    draw.polygon(torso_poly, fill=SIGN_BLACK)
    _draw_capsule(draw, (ox + 152, oy - 165), (ox + 215, oy - 140), 58.0, SIGN_BLACK)

    # Braced wide-stance legs with clean flat-soled feet on ground_y
    # Front leg (hip -> bent knee -> ankle)
    _draw_capsule(draw, (ox + 178, oy + 82), (ox + 85, oy + 220), 50.0, SIGN_BLACK)
    draw.polygon(
        [
            (ox + 38, oy + 218),
            (ox + 132, oy + 225),
            (ox + 104, ground_y),
            (ox + 12, ground_y),
        ],
        fill=SIGN_BLACK,
    )
    # Rear leg (hip -> rear ankle)
    draw.polygon(
        [
            (ox + 218, oy + 78),
            (ox + 308, oy + 68),
            (ox + 448, ground_y),
            (ox + 344, ground_y),
        ],
        fill=SIGN_BLACK,
    )
    # Clean boot toes slightly forward on ground_y (never protruding below ground_y)
    draw.rounded_rectangle((ox - 28, ground_y - 46, ox + 106, ground_y), radius=16, fill=SIGN_BLACK)
    draw.rounded_rectangle((ox + 325, ground_y - 46, ox + 462, ground_y), radius=16, fill=SIGN_BLACK)

    # Shovel shaft line: from upper grip near rear hand (ox + 205, oy - 25) down-left to blade (ox - 265, oy + 265)
    sh_p0 = (ox + 205.0, oy - 25.0)
    sh_p1 = (ox - 265.0, oy + 265.0)
    _draw_capsule(draw, sh_p0, sh_p1, 24.0, SIGN_BLACK)

    # Front (left) arm reaching down to clasp firmly ON the shovel shaft at t=0.48
    grip_front = (sh_p0[0] * 0.52 + sh_p1[0] * 0.48, sh_p0[1] * 0.52 + sh_p1[1] * 0.48)
    _draw_capsule(draw, (ox + 118, oy - 150), (ox - 22, oy - 35), 42.0, SIGN_BLACK)
    _draw_capsule(draw, (ox - 22, oy - 35), grip_front, 38.0, SIGN_BLACK)

    # Rear (right) arm reaching forward to grip upper shovel shaft at t=0.14
    grip_rear = (sh_p0[0] * 0.86 + sh_p1[0] * 0.14, sh_p0[1] * 0.86 + sh_p1[1] * 0.14)
    _draw_capsule(draw, (ox + 225, oy - 125), grip_rear, 42.0, SIGN_BLACK)

    # Crisp shovel blade scooping into the mound
    blade_poly = [
        (ox - 225, oy + 190),
        (ox - 340, oy + 268),
        (ox - 292, oy + 340),
        (ox - 178, oy + 262),
    ]
    draw.polygon(blade_poly, fill=SIGN_BLACK)

    down = bg.resize((out_w, out_h), resample=Image.Resampling.LANCZOS)
    return _apply_reflective_sheen(down, seed + 100)


def generate_road_signs() -> list[Path]:
    """Render 4 realistic full-face traffic sign textures (zero AprilTag/QR patterns)."""
    TEX_DIR.mkdir(parents=True, exist_ok=True)
    renders = [
        ("sign_straight.png", _render_circular_regulatory_sign("straight", seed=301)),
        ("sign_right_turn.png", _render_circular_regulatory_sign("right_turn", seed=302)),
        ("sign_parking.png", _render_parking_sign(seed=303)),
        ("sign_construction.png", _render_construction_warning_sign(seed=304)),
    ]
    outputs: list[Path] = []
    for filename, im in renders:
        out_path = TEX_DIR / filename
        im.save(out_path, optimize=True)
        outputs.append(out_path)
    return outputs


def generate_helipad_texture() -> Path:
    """Render 1024x1024 weathered rooftop concrete helipad deck with yellow safety circle & crisp white 'H'."""
    S = 1024
    rng = np.random.default_rng(20261125)
    yy, xx = np.mgrid[0:S, 0:S].astype(np.float32)
    cx = cy = (S - 1) * 0.5
    dx = (xx - cx) / (S * 0.5)
    dy = (yy - cy) / (S * 0.5)
    rr = np.sqrt(dx * dx + dy * dy)

    # Weathered dark slate-concrete deck with subtle radial AO + fine aggregate speckle
    coarse = rng.normal(0.0, 5.5, (S // 8, S // 8)).astype(np.float32)
    coarse = np.asarray(
        Image.fromarray(np.clip(coarse + 128.0, 0, 255).astype(np.uint8)).resize((S, S), Image.Resampling.BILINEAR),
        dtype=np.float32,
    ) - 128.0
    fine = rng.normal(0.0, 3.2, (S, S)).astype(np.float32)
    radial_ao = 1.0 - 0.14 * np.clip((rr - 0.65) / 0.35, 0.0, 1.0)
    base_r = np.clip((88.0 + coarse * 0.9 + fine) * radial_ao, 36, 145)
    base_g = np.clip((92.0 + coarse * 0.9 + fine) * radial_ao, 38, 150)
    base_b = np.clip((98.0 + coarse * 0.9 + fine) * radial_ao, 42, 158)
    arr = np.stack([base_r, base_g, base_b], axis=-1).astype(np.uint8)

    # Subtle concrete panel expansion seams
    arr[S // 2 - 2 : S // 2 + 2, :, :] = np.clip(arr[S // 2 - 2 : S // 2 + 2, :, :].astype(np.int16) - 14, 0, 255).astype(np.uint8)
    arr[:, S // 2 - 2 : S // 2 + 2, :] = np.clip(arr[:, S // 2 - 2 : S // 2 + 2, :].astype(np.int16) - 14, 0, 255).astype(np.uint8)

    # 2x supersampled paint overlay for razor-sharp aviation markings
    SS = 2
    P = S * SS
    pc = P * 0.5
    paint = Image.new("RGBA", (P, P), (0, 0, 0, 0))
    pd = ImageDraw.Draw(paint)

    # Outer dark rubber/tar rim & high-visibility amber-yellow perimeter warning circle
    YELLOW = (244, 198, 26, 242)
    WHITE = (246, 248, 252, 244)
    CHARCOAL = (42, 46, 52, 240)

    def draw_ring(r_out_norm: float, r_in_norm: float, color: tuple[int, int, int, int]) -> None:
        ro = r_out_norm * (P * 0.5)
        ri = r_in_norm * (P * 0.5)
        pd.ellipse((pc - ro, pc - ro, pc + ro, pc + ro), fill=color)
        pd.ellipse((pc - ri, pc - ri, pc + ri, pc + ri), fill=(0, 0, 0, 0))

    # Draw outer rim ring, yellow warning circle, and dashed inner landing aiming ring
    ro_rim = 0.98 * (P * 0.5)
    ri_rim = 0.91 * (P * 0.5)
    pd.ellipse((pc - ro_rim, pc - ro_rim, pc + ro_rim, pc + ro_rim), fill=CHARCOAL)
    pd.ellipse((pc - ri_rim, pc - ri_rim, pc + ri_rim, pc + ri_rim), fill=(0, 0, 0, 0))

    # Yellow high-contrast safety circle (ICAO / FAA rooftop FATO perimeter ring)
    ro_y = 0.89 * (P * 0.5)
    ri_y = 0.78 * (P * 0.5)
    pd.ellipse((pc - ro_y, pc - ro_y, pc + ro_y, pc + ro_y), fill=YELLOW)
    pd.ellipse((pc - ri_y, pc - ri_y, pc + ri_y, pc + ri_y), fill=(0, 0, 0, 0))

    # Subtle cardinal aiming ticks between outer rim and yellow ring
    for ang_deg in range(0, 360, 45):
        ang = math.radians(ang_deg)
        r0 = 0.915 * (P * 0.5)
        r1 = 0.965 * (P * 0.5)
        p0 = (pc + r0 * math.cos(ang), pc + r0 * math.sin(ang))
        p1 = (pc + r1 * math.cos(ang), pc + r1 * math.sin(ang))
        pd.line([p0, p1], fill=YELLOW, width=26 if ang_deg % 90 == 0 else 14)

    # Crisp white inner TLOF aiming circle
    ro_w = 0.69 * (P * 0.5)
    ri_w = 0.625 * (P * 0.5)
    pd.ellipse((pc - ro_w, pc - ro_w, pc + ro_w, pc + ro_w), fill=WHITE)
    pd.ellipse((pc - ri_w, pc - ri_w, pc + ri_w, pc + ri_w), fill=(0, 0, 0, 0))

    # Bold aviation 'H' centered inside the white circle (aligned so top of H faces +Y / north)
    h_half_h = 0.36 * (P * 0.5)
    h_half_w = 0.28 * (P * 0.5)
    stroke = 0.115 * (P * 0.5)
    # Left & right vertical bars of H
    pd.rectangle((pc - h_half_w, pc - h_half_h, pc - h_half_w + stroke, pc + h_half_h), fill=WHITE)
    pd.rectangle((pc + h_half_w - stroke, pc - h_half_h, pc + h_half_w, pc + h_half_h), fill=WHITE)
    # Crossbar of H
    pd.rectangle((pc - h_half_w, pc - stroke * 0.52, pc + h_half_w, pc + stroke * 0.52), fill=WHITE)

    # Composite with gentle paint micro-wear
    paint_ds = paint.resize((S, S), resample=Image.Resampling.LANCZOS)
    p_arr = np.asarray(paint_ds, dtype=np.float32)
    wear = np.clip(0.94 + rng.normal(0.0, 0.035, (S, S, 1)), 0.80, 1.0)
    alpha = (p_arr[:, :, 3:4] / 255.0) * wear
    comp = arr.astype(np.float32) * (1.0 - alpha) + p_arr[:, :, :3] * alpha
    out_im = Image.fromarray(np.clip(comp, 0, 255).astype(np.uint8), mode="RGB")
    out_path = TEX_DIR / "helipad_deck.png"
    out_im.save(out_path, optimize=True)
    return out_path


def generate_all(config_path: Path = CONFIG_PATH) -> list[Path]:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    TEX_DIR.mkdir(parents=True, exist_ok=True)
    files = [generate_ground_albedo(cfg)]
    files.extend(generate_facades_and_materials())
    files.extend(generate_road_signs())
    files.append(generate_helipad_texture())
    return files


def main() -> int:
    files = generate_all()
    print(json.dumps({"generated_textures": [p.name for p in files]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
