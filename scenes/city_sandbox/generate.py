"""Compile the 6.0 m x 6.0 m Virtual City Sandbox MJCF scenes and NERV world descriptor.

Produces:
  - build/city-sandbox-lekiwi.xml (+ .json metadata)       for mobile-lekiwi (lekiwi_base)
  - build/city-sandbox-lekiwi-full.xml (+ .json metadata)  for mobile-manipulator-lekiwi (lekiwi_full)
  - build/city-sandbox-kite1.xml (+ .json metadata)        for drone-kite1 (kite1)
  - city-sandbox/world.yaml and city-sandbox/guidance.md

Enforces nerv-assets geom-group discipline:
  - group 0: city visual meshes & traffic-light lenses (contype=0 conaffinity=0)
  - group 2: robot visual meshes (untouched from robots/lekiwi)
  - group 3: robot collision geoms & 60 passive omni rollers (untouched from robots/lekiwi)
  - group 4: city physical collision geoms (contype=1 conaffinity=1, opaque alpha=1.0 for mj_multiRay)
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
MESH_DIR = HERE / "meshes"
TEX_DIR = HERE / "textures"

TRAFFIC_LIGHT_PRESETS = {
    "red": {
        "mat_tl_red": ([1.0, 0.10, 0.08, 1.0], 0.95),
        "mat_tl_yellow": ([0.16, 0.13, 0.04, 1.0], 0.04),
        "mat_tl_green": ([0.04, 0.14, 0.07, 1.0], 0.04),
    },
    "yellow": {
        "mat_tl_red": ([0.18, 0.04, 0.04, 1.0], 0.04),
        "mat_tl_yellow": ([1.0, 0.80, 0.08, 1.0], 0.95),
        "mat_tl_green": ([0.04, 0.14, 0.07, 1.0], 0.04),
    },
    "green": {
        "mat_tl_red": ([0.18, 0.04, 0.04, 1.0], 0.04),
        "mat_tl_yellow": ([0.16, 0.13, 0.04, 1.0], 0.04),
        "mat_tl_green": ([0.06, 0.95, 0.22, 1.0], 0.95),
    },
}


def vec(values) -> str:
    return " ".join(f"{0.0 if abs(float(v)) < 1e-12 else float(v):.9g}" for v in values)


def element(parent: ET.Element, tag: str, **attributes) -> ET.Element:
    return ET.SubElement(
        parent,
        tag,
        {k: vec(v) if isinstance(v, (list, tuple)) else str(v) for k, v in attributes.items()},
    )


def yaw_quat(yaw_rad: float) -> list[float]:
    return [math.cos(yaw_rad * 0.5), 0.0, 0.0, math.sin(yaw_rad * 0.5)]


def camera_axes(position, target, up) -> list[float]:
    z = np.asarray(position, dtype=float) - np.asarray(target, dtype=float)
    z /= np.linalg.norm(z)
    x = np.cross(np.asarray(up, dtype=float), z)
    if np.linalg.norm(x) < 1e-8:
        raise ValueError("camera up vector is parallel to viewing direction")
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    return [*x.tolist(), *y.tolist()]


def rel_from(target: Path, base_dir: Path) -> str:
    return Path(os.path.relpath(target.resolve(), base_dir.resolve())).as_posix()


def build_variant(variant_key: str, cfg: dict, output: Path | None = None) -> dict:
    vspec = cfg["robot"]["variants"][variant_key]
    out_path = (output or (ROOT / vspec["output"])).resolve()
    out_dir = out_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    robot_xml_path = (ROOT / vspec["model"]).resolve()
    if not robot_xml_path.is_file():
        raise FileNotFoundError(
            f"Missing imported robot MJCF {robot_xml_path}; run the robot importer script first."
        )

    robot_root = ET.parse(robot_xml_path).getroot()
    robot_meshdir = robot_xml_path.parent / robot_root.find("compiler").get("meshdir", "meshes")

    model = ET.Element("mujoco", model=f"city-sandbox-{variant_key}")
    element(model, "compiler", angle="radian", meshdir=".", texturedir=".", autolimits="true")

    phys = cfg["physics"]
    element(
        model,
        "option",
        timestep=phys["timestep_s"],
        gravity=phys["gravity"],
        integrator=phys["integrator"],
        iterations=phys["iterations"],
        cone=phys["cone"],
    )

    # Explicit scene extent keeps MuJoCo near-clip (0.004 * 4.0 = 1.6 cm) and shadow maps crisp on the 6x6 m city
    element(model, "statistic", extent=4.0, center=[0.0, 0.0, 0.2])

    # Visual settings: bright crisp daylight, 2048 shadow map for fast CPU EGL, subtle horizon fog
    visual = element(model, "visual")
    element(
        visual,
        "headlight",
        ambient=[0.35, 0.36, 0.38],
        diffuse=[0.22, 0.22, 0.22],
        specular=[0.05, 0.05, 0.05],
    )
    element(visual, "quality", shadowsize=2048)
    element(visual, "map", fogstart=4.8, fogend=13.5, znear=0.004, zfar=38.0)
    element(visual, "rgba", fog=[0.74, 0.83, 0.91, 1.0])
    element(visual, "global", offwidth=1920, offheight=1080)

    # Defaults: preserve robot defaults verbatim and add dedicated city_visual (group 0) & city_collision (group 4)
    default_root = ET.SubElement(model, "default")
    robot_default = robot_root.find("default")
    if robot_default is not None:
        for child in robot_default:
            default_root.append(copy.deepcopy(child))
    city_vis_def = element(default_root, "default", **{"class": "city_visual"})
    element(
        city_vis_def,
        "geom",
        group=0,
        type="mesh",
        contype=0,
        conaffinity=0,
        density=0,
        mass=0,
    )
    city_col_def = element(default_root, "default", **{"class": "city_collision"})
    element(
        city_col_def,
        "geom",
        group=4,
        contype=1,
        conaffinity=1,
        condim=3,
        friction=[0.9, 0.01, 0.001],
        solref=[0.005, 1.0],
        solimp=[0.95, 0.99, 0.001],
        rgba=[0.20, 0.55, 0.85, 1.0],
    )

    # Asset block: robot materials/meshes (with rewritten relative paths) + city skybox/textures/materials/meshes
    asset = ET.SubElement(model, "asset")
    robot_asset = robot_root.find("asset")
    if robot_asset is not None:
        for child in robot_asset:
            c = copy.deepcopy(child)
            if c.tag == "mesh" and c.get("file"):
                c.set("file", rel_from(robot_meshdir / c.get("file"), out_dir))
            asset.append(c)

    # Calibrated CC0 daytime skybox (reused from textures/house3/)
    sky_dir = ROOT / "textures" / "house3"
    element(
        asset,
        "texture",
        name="city_skybox",
        type="skybox",
        fileright=rel_from(sky_dir / "sky_fileright.png", out_dir),
        fileleft=rel_from(sky_dir / "sky_fileleft.png", out_dir),
        fileup=rel_from(sky_dir / "sky_fileup.png", out_dir),
        filedown=rel_from(sky_dir / "sky_filedown.png", out_dir),
        filefront=rel_from(sky_dir / "sky_filefront.png", out_dir),
        fileback=rel_from(sky_dir / "sky_fileback.png", out_dir),
    )

    # City textures (all 2D UV-mapped on Blender meshes)
    tex_files = {
        "tex_city_ground": TEX_DIR / "city_ground_albedo.png",
        "tex_facade_brick": TEX_DIR / "facade_brick_warm.png",
        "tex_facade_stucco": TEX_DIR / "facade_stucco_cream.png",
        "tex_facade_modern": TEX_DIR / "facade_modern_teal.png",
        "tex_facade_sage": TEX_DIR / "facade_bakery_sage.png",
        "tex_awning_stripes": TEX_DIR / "awning_stripes.png",
        "tex_roof_slate": TEX_DIR / "roof_slate_gravel.png",
        "tex_sidewalk_curb": TEX_DIR / "sidewalk_curb_stone.png",
        "tex_arch_trim": TEX_DIR / "arch_trim_limestone.png",
        "tex_clock_face": TEX_DIR / "clock_face.png",
        "tex_foliage_canopy": TEX_DIR / "foliage_canopy.png",
        "tex_bark_wood": TEX_DIR / "bark_wood.png",
        "tex_metal_urban": TEX_DIR / "metal_urban_dark.png",
        "tex_cone_stripe": TEX_DIR / "construction_cone_stripe.png",
        "tex_barricade_hazard": TEX_DIR / "barricade_hazard.png",
        "tex_parked_cars": TEX_DIR / "parked_car_atlas.png",
        "tex_sign_straight": TEX_DIR / "sign_straight.png",
        "tex_sign_right_turn": TEX_DIR / "sign_right_turn.png",
        "tex_sign_parking": TEX_DIR / "sign_parking.png",
        "tex_sign_construction": TEX_DIR / "sign_construction.png",
        "tex_skyline_glass": ROOT / "textures" / "residences" / "city" / "glass.png",
        "tex_skyline_stone": ROOT / "textures" / "residences" / "city" / "stone.png",
        "tex_outer_surround": TEX_DIR / "outer_surround.png",
        "tex_helipad_deck": TEX_DIR / "helipad_deck.png",
    }
    for tname, tpath in tex_files.items():
        if not tpath.is_file():
            raise FileNotFoundError(f"Missing required texture {tpath}; run make_textures.py first.")
        element(asset, "texture", name=tname, type="2d", file=rel_from(tpath, out_dir), colorspace="sRGB")

    # City materials
    mat_specs = [
        ("mat_city_ground", "tex_city_ground", 0.05, 0.15, 0.0, 0.0),
        ("mat_facade_brick", "tex_facade_brick", 0.12, 0.25, 0.0, 0.0),
        ("mat_facade_stucco", "tex_facade_stucco", 0.10, 0.20, 0.0, 0.0),
        ("mat_facade_modern", "tex_facade_modern", 0.42, 0.65, 0.06, 0.0),
        ("mat_facade_sage", "tex_facade_sage", 0.12, 0.22, 0.0, 0.0),
        ("mat_awning_stripes", "tex_awning_stripes", 0.06, 0.12, 0.0, 0.0),
        ("mat_roof_slate", "tex_roof_slate", 0.10, 0.20, 0.0, 0.0),
        ("mat_sidewalk_curb", "tex_sidewalk_curb", 0.08, 0.18, 0.0, 0.0),
        ("mat_arch_trim", "tex_arch_trim", 0.10, 0.22, 0.0, 0.0),
        ("mat_clock_face", "tex_clock_face", 0.15, 0.30, 0.0, 0.12),
        ("mat_foliage_canopy", "tex_foliage_canopy", 0.06, 0.15, 0.0, 0.0),
        ("mat_bark_wood", "tex_bark_wood", 0.08, 0.18, 0.0, 0.0),
        ("mat_metal_urban", "tex_metal_urban", 0.35, 0.55, 0.0, 0.0),
        ("mat_cone_stripe", "tex_cone_stripe", 0.22, 0.45, 0.06, 0.0),
        ("mat_barricade_hazard", "tex_barricade_hazard", 0.20, 0.40, 0.06, 0.0),
        ("mat_parked_cars", "tex_parked_cars", 0.50, 0.72, 0.04, 0.0),
        ("mat_skyline_glass", "tex_skyline_glass", 0.25, 0.40, 0.0, 0.0),
        ("mat_skyline_stone", "tex_skyline_stone", 0.08, 0.18, 0.0, 0.0),
        # Crisp retroreflective traffic sign materials (self-illumination keeps shaded -X signs vivid in daylight)
        ("mat_sign_straight", "tex_sign_straight", 0.10, 0.25, 0.0, 0.28),
        ("mat_sign_right_turn", "tex_sign_right_turn", 0.10, 0.25, 0.0, 0.28),
        ("mat_sign_parking", "tex_sign_parking", 0.10, 0.25, 0.0, 0.28),
        ("mat_sign_construction", "tex_sign_construction", 0.10, 0.25, 0.0, 0.28),
        ("mat_helipad_deck", "tex_helipad_deck", 0.12, 0.22, 0.0, 0.04),
    ]
    for mname, tname, spec, shin, refl, emis in mat_specs:
        element(
            asset,
            "material",
            name=mname,
            texture=tname,
            rgba=[1.0, 1.0, 1.0, 1.0],
            specular=spec,
            shininess=shin,
            reflectance=refl,
            emission=emis,
        )
    element(
        asset,
        "material",
        name="mat_outer_surround",
        texture="tex_outer_surround",
        texrepeat=[8, 8],
        rgba=[1.0, 1.0, 1.0, 1.0],
        specular=0.02,
        shininess=0.10,
    )

    # Warm glowing streetlamp globe material
    element(
        asset,
        "material",
        name="mat_lamp_globe",
        rgba=[1.0, 0.94, 0.78, 1.0],
        specular=0.35,
        shininess=0.6,
        emission=0.65,
    )

    # 3 switchable emissive traffic-light lens materials
    init_state = cfg["traffic_light"]["initial_state"]
    for mname, (rgba, emis) in TRAFFIC_LIGHT_PRESETS[init_state].items():
        element(
            asset,
            "material",
            name=mname,
            rgba=rgba,
            specular=0.25,
            shininess=0.5,
            emission=emis,
        )

    # City visual OBJ meshes (inertia="shell" to prevent thin-mesh volume errors)
    city_mesh_pairs = [
        ("city_ground_deck", "mat_city_ground"),
        ("city_buildings_brick", "mat_facade_brick"),
        ("city_buildings_stucco", "mat_facade_stucco"),
        ("city_buildings_modern", "mat_facade_modern"),
        ("city_buildings_sage", "mat_facade_sage"),
        ("city_arch_trim", "mat_arch_trim"),
        ("city_clock_faces", "mat_clock_face"),
        ("city_roofs", "mat_roof_slate"),
        ("city_awnings", "mat_awning_stripes"),
        ("city_curbs_sidewalks", "mat_sidewalk_curb"),
        ("city_metal_furniture", "mat_metal_urban"),
        ("city_lamp_globes", "mat_lamp_globe"),
        ("city_wood_bark", "mat_bark_wood"),
        ("city_foliage", "mat_foliage_canopy"),
        ("city_parked_cars", "mat_parked_cars"),
        ("city_construction_cones", "mat_cone_stripe"),
        ("city_construction_barricade", "mat_barricade_hazard"),
        ("city_skyline_glass", "mat_skyline_glass"),
        ("city_skyline_stone", "mat_skyline_stone"),
        ("city_helipads", "mat_helipad_deck"),
    ]
    for mkey, _ in city_mesh_pairs:
        mpath = MESH_DIR / f"{mkey}.obj"
        if not mpath.is_file():
            raise FileNotFoundError(f"Missing Blender mesh {mpath}; run make_blender_meshes.py first.")
        element(asset, "mesh", name=f"mesh_{mkey}", file=rel_from(mpath, out_dir), inertia="shell")

    for sign in cfg["road_signs"]:
        sname = sign["name"]
        mpath = MESH_DIR / f"sign_board_{sname}.obj"
        if not mpath.is_file():
            raise FileNotFoundError(f"Missing sign board mesh {mpath}; run make_blender_meshes.py first.")
        element(asset, "mesh", name=f"mesh_sign_{sname}", file=rel_from(mpath, out_dir), inertia="shell")

    # Worldbody
    world = ET.SubElement(model, "worldbody")

    # High sunlit afternoon daylight + cool sky bounce (keeps all roads/stop-lines sunlit with crisp sidewalk shadows)
    element(
        world,
        "light",
        name="city_sun",
        directional="true",
        pos=[3.0, -3.2, 12.0],
        dir=[-0.23, 0.24, -0.94],
        diffuse=[0.88, 0.85, 0.79],
        specular=[0.24, 0.23, 0.21],
        castshadow="true",
    )
    element(
        world,
        "light",
        name="city_sky_fill",
        directional="true",
        pos=[-4.0, 4.5, 9.0],
        dir=[0.35, -0.35, -0.87],
        diffuse=[0.32, 0.36, 0.42],
        specular=[0.04, 0.04, 0.05],
        castshadow="false",
    )

    # Fixed operator / verification cameras
    for cam_name, cam in cfg["cameras"].items():
        element(
            world,
            "camera",
            name=cam_name,
            pos=cam["position"],
            xyaxes=camera_axes(cam["position"], cam["target"], cam["up"]),
            fovy=cam["fovy_deg"],
        )

    # Extended visual surround skirt under the 6x6 m deck (group 0, non-colliding)
    element(
        world,
        "geom",
        name="city_outer_surround_vis",
        type="box",
        group=0,
        contype=0,
        conaffinity=0,
        density=0,
        mass=0,
        pos=[0.0, 0.0, -0.045],
        size=[15.0, 15.0, 0.02],
        material="mat_outer_surround",
    )

    # Static visual city meshes (group 0, contype=0, conaffinity=0)
    for mkey, mat_name in city_mesh_pairs:
        element(
            world,
            "geom",
            name=f"{mkey}_vis",
            **{"class": "city_visual"},
            mesh=f"mesh_{mkey}",
            material=mat_name,
        )

    # 3 Realistic road sign faceboards (group 0, individual geoms so junction_sign_face is runtime-swappable)
    for sign in cfg["road_signs"]:
        element(
            world,
            "geom",
            name=sign["geom_name"],
            **{"class": "city_visual"},
            mesh=f"mesh_sign_{sign['name']}",
            material=sign["default_material"],
        )

    # Traffic light switchable emissive lenses (group 0, sharing mat_tl_red / mat_tl_yellow / mat_tl_green)
    tl = cfg["traffic_light"]
    for lens in (*tl["roadside_lenses"], *tl["gantry_lenses"]):
        element(
            world,
            "geom",
            name=lens["name"],
            type="sphere",
            group=0,
            contype=0,
            conaffinity=0,
            density=0,
            mass=0,
            pos=lens["pos"],
            size=[lens["radius_m"]],
            material=lens["material"],
        )

    # Physical city collision geoms (group 4, contype=1, conaffinity=1, OPAQUE alpha=1.0 for mj_multiRay!)
    # 1. Flat mathematically level road ground plane at z = 0.000 m
    element(
        world,
        "geom",
        name="city_ground_col",
        **{"class": "city_collision"},
        type="plane",
        pos=[0.0, 0.0, 0.0],
        size=[4.0, 4.0, 0.05],
        friction=[1.0, 0.01, 0.001],
    )

    # 2. Buildings, rooftop helipads, parapets, penthouses, pitched roofs, HVAC & central plaza clock tower colliders
    for b in cfg["buildings"]:
        cx, cy = b["xy"]
        sx, sy = b["size_xy"]
        h = float(b["height_m"])
        roof_kind = b["roof"]
        element(
            world,
            "geom",
            name=f"col_{b['id']}",
            **{"class": "city_collision"},
            type="box",
            pos=[cx, cy, h * 0.5],
            size=[sx * 0.5, sy * 0.5, h * 0.5],
        )
        # 3D rooftop airspace colliders (opaque group 4)
        if roof_kind == "flat":
            # Dressed parapet coping walls (z = h .. h + 0.034 m)
            pt = 0.028
            ph = 0.034
            element(world, "geom", name=f"col_{b['id']}_parapet_n", **{"class": "city_collision"}, type="box", pos=[cx, cy + sy * 0.5 - pt * 0.5, h + ph * 0.5], size=[sx * 0.5, pt * 0.5, ph * 0.5])
            element(world, "geom", name=f"col_{b['id']}_parapet_s", **{"class": "city_collision"}, type="box", pos=[cx, cy - sy * 0.5 + pt * 0.5, h + ph * 0.5], size=[sx * 0.5, pt * 0.5, ph * 0.5])
            element(world, "geom", name=f"col_{b['id']}_parapet_w", **{"class": "city_collision"}, type="box", pos=[cx - sx * 0.5 + pt * 0.5, cy, h + ph * 0.5], size=[pt * 0.5, (sy - 2 * pt) * 0.5, ph * 0.5])
            element(world, "geom", name=f"col_{b['id']}_parapet_e", **{"class": "city_collision"}, type="box", pos=[cx + sx * 0.5 - pt * 0.5, cy, h + ph * 0.5], size=[pt * 0.5, (sy - 2 * pt) * 0.5, ph * 0.5])
        elif roof_kind == "stepped":
            ph_sx, ph_sy = sx * 0.62, sy * 0.62
            ph_h = min(0.18, h * 0.22) + 0.026
            element(
                world,
                "geom",
                name=f"col_{b['id']}_penthouse",
                **{"class": "city_collision"},
                type="box",
                pos=[cx, cy, h + ph_h * 0.5],
                size=[ph_sx * 0.5, ph_sy * 0.5, ph_h * 0.5],
            )
        elif roof_kind in ("gable", "hip"):
            roof_h = min(0.16, min(sx, sy) * 0.24)
            element(
                world,
                "geom",
                name=f"col_{b['id']}_roof",
                **{"class": "city_collision"},
                type="box",
                pos=[cx, cy, h + roof_h * 0.5],
                size=[sx * 0.48, sy * 0.48, roof_h * 0.5],
            )
        # Rooftop helipad landing deck cylinder (top strictly flush at z = deck_z_m = h + 0.040 m)
        if b.get("helipad") and roof_kind == "flat":
            hp = b["helipad"]
            rad = float(hp["diameter_m"]) * 0.5
            z_deck = float(hp["deck_z_m"])
            slab_h = z_deck - h
            element(
                world,
                "geom",
                name=f"col_helipad_{hp['id'].lower()}",
                **{"class": "city_collision"},
                type="cylinder",
                pos=[cx, cy, h + slab_h * 0.5],
                size=[rad, slab_h * 0.5],
                friction=[1.0, 0.01, 0.001],
            )
        # Rooftop mechanical HVAC collider (opaque group 4)
        if b.get("hvac") and roof_kind in ("flat", "stepped"):
            z_hvac = h + (min(0.18, h * 0.22) + 0.026 if roof_kind == "stepped" else 0.012)
            element(
                world,
                "geom",
                name=f"col_{b['id']}_hvac",
                **{"class": "city_collision"},
                type="box",
                pos=[cx, cy, z_hvac + 0.026],
                size=[sx * 0.24, sy * 0.18, 0.026],
            )
    mon = cfg["central_monument"]
    element(
        world,
        "geom",
        name=f"col_{mon['id']}",
        **{"class": "city_collision"},
        type="box",
        pos=[mon["xy"][0], mon["xy"][1], mon["height_m"] * 0.5],
        size=[mon["base_size_xy"][0] * 0.5, mon["base_size_xy"][1] * 0.5, mon["height_m"] * 0.5],
    )
    element(
        world,
        "geom",
        name=f"col_{mon['id']}_spire",
        **{"class": "city_collision"},
        type="box",
        pos=[mon["xy"][0], mon["xy"][1], mon["height_m"] + 0.025],
        size=[mon["base_size_xy"][0] * 0.34, mon["base_size_xy"][1] * 0.34, 0.032],
    )

    # 3. Tree trunks + clamped aerial canopy colliders, streetlamps, parked cars, benches, signposts, traffic light gantry
    for tree in cfg["trees"]:
        tx, ty = tree["xy"]
        th = float(tree["height_m"])
        cr = float(tree["canopy_r"])
        element(
            world,
            "geom",
            name=f"col_{tree['id']}",
            **{"class": "city_collision"},
            type="cylinder",
            pos=[tx, ty, th * 0.35],
            size=[0.026, th * 0.35],
        )
        # Aerial tree canopy collider clamped strictly z_bot >= 0.175 m (> LeKiwi lidar_z = 0.1571 m!)
        canopy_z = max(th * 0.72, 0.175 + cr)
        element(
            world,
            "geom",
            name=f"col_{tree['id']}_canopy",
            **{"class": "city_collision"},
            type="sphere",
            pos=[tx, ty, canopy_z],
            size=[cr],
        )
    for lamp in cfg["streetlamps"]:
        lx, ly = lamp["xy"]
        element(
            world,
            "geom",
            name=f"col_{lamp['id']}",
            **{"class": "city_collision"},
            type="cylinder",
            pos=[lx, ly, 0.22],
            size=[0.018, 0.22],
        )
    for car in cfg["parked_cars"]:
        cx, cy = car["xy"]
        yaw = math.radians(car["yaw_deg"])
        element(
            world,
            "geom",
            name=f"col_{car['id']}",
            **{"class": "city_collision"},
            type="box",
            pos=[cx, cy, 0.06],
            size=[0.15, 0.072, 0.06],
            quat=yaw_quat(yaw),
        )
    for bench in cfg["benches"]:
        bx, by = bench["xy"]
        yaw = math.radians(bench["yaw_deg"])
        element(
            world,
            "geom",
            name=f"col_{bench['id']}",
            **{"class": "city_collision"},
            type="box",
            pos=[bx, by, 0.055],
            size=[0.036, 0.095, 0.055],
            quat=yaw_quat(yaw),
        )
    for sign in cfg["road_signs"]:
        px, py = sign["post_xy"]
        nx, ny, _ = sign["facing_normal"]
        bw = float(sign["board_width_m"])
        bh = float(sign["board_height_m"])
        z_bot = float(sign["board_bottom_z"])
        z_mid = float(sign["center_z"])
        shape = sign.get("shape", "rounded_square")
        pole_top = z_bot + bh * (0.66 if shape == "triangle" else 0.78)
        yaw = math.atan2(ny, nx)
        # Rear signpost cylinder stays strictly behind sign face (d = 0.015 +- 0.012 -> [0.003, 0.027])
        element(
            world,
            "geom",
            name=f"col_{sign['name']}",
            **{"class": "city_collision"},
            type="cylinder",
            pos=[px - nx * 0.015, py - ny * 0.015, pole_top * 0.5],
            size=[0.012, pole_top * 0.5],
        )
        # Thin oriented rigid sign-board collider matching the visual sign plate for realistic LiDAR & collision
        element(
            world,
            "geom",
            name=f"col_{sign['name']}_board",
            **{"class": "city_collision"},
            type="box",
            pos=[px - nx * 0.006, py - ny * 0.006, z_mid],
            size=[0.006, bw * 0.5, bh * 0.5],
            quat=yaw_quat(yaw),
        )

    # Inner plaza boxwood hedge colliders (strictly inside the South-Central plaza island)
    for h_idx, (hx, hy) in enumerate(((-0.34, -0.78), (0.34, -0.78), (-0.34, -1.06), (0.34, -1.06))):
        element(
            world,
            "geom",
            name=f"col_plaza_hedge_{h_idx}",
            **{"class": "city_collision"},
            type="box",
            pos=[hx, hy, 0.045],
            size=[0.105, 0.036, 0.045],
        )

    # Traffic light gantry pillars + overhead crossbar collider (leaving z < 0.382 m completely open for lekiwi_full!)
    rx, ry = tl["right_pillar_xy"]
    lx, ly = tl["left_pillar_xy"]
    z_top = float(tl["crossbar_top_z"])
    z_bot = float(tl["crossbar_bottom_z"])
    z_bar_col_bot = z_bot - 0.004  # aligns with visual backboard bottom (0.382 m > lekiwi_full 0.361 m)
    z_bar_col_top = z_top + 0.004
    element(
        world,
        "geom",
        name="col_traffic_light_pillar_right",
        **{"class": "city_collision"},
        type="cylinder",
        pos=[rx, ry, z_top * 0.5],
        size=[0.032, z_top * 0.5],
    )
    element(
        world,
        "geom",
        name="col_traffic_light_pillar_left",
        **{"class": "city_collision"},
        type="cylinder",
        pos=[lx, ly, z_top * 0.5],
        size=[0.024, z_top * 0.5],
    )
    element(
        world,
        "geom",
        name="col_traffic_light_overhead_bar",
        **{"class": "city_collision"},
        type="box",
        pos=[rx, 0.5 * (ry + ly), 0.5 * (z_bar_col_bot + z_bar_col_top)],
        size=[0.024, abs(ry - ly) * 0.5, (z_bar_col_top - z_bar_col_bot) * 0.5],
    )

    # 4. North construction zone: 3 cones (base + LiDAR body) + barricade (h >= 0.26 m, solid group-4 colliders!)
    cz = cfg["construction_zone"]
    for cone in cz["cones"]:
        cx, cy = cone["xy"]
        ch = float(cone["height_m"])
        cr = float(cone["lidar_radius_m"])
        bs = float(cone["base_size_m"])
        element(
            world,
            "geom",
            name=f"col_{cone['name']}_base",
            **{"class": "city_collision"},
            type="box",
            pos=[cx, cy, 0.012],
            size=[bs * 0.5, bs * 0.5, 0.012],
            rgba=[0.25, 0.25, 0.28, 1.0],
        )
        element(
            world,
            "geom",
            name=f"col_{cone['name']}",
            **{"class": "city_collision"},
            type="cylinder",
            pos=[cx, cy, ch * 0.5],
            size=[cr, ch * 0.5],
            rgba=[0.95, 0.45, 0.12, 1.0],
        )
    bar = cz["barricade"]
    bx, by = bar["xy"]
    bsx, bsy, bsz = bar["size_xyz"]
    element(
        world,
        "geom",
        name=f"col_{bar['name']}",
        **{"class": "city_collision"},
        type="box",
        pos=[bx, by, bsz * 0.5],
        size=[bsx * 0.5, bsy * 0.5, bsz * 0.5],
        rgba=[0.95, 0.45, 0.12, 1.0],
    )

    # 5. Low perimeter containment boundary colliders at +-2.975 m
    for wname, wpos, wsz in (
        ("col_perimeter_south", [0.0, -2.975, 0.12], [3.0, 0.025, 0.12]),
        ("col_perimeter_north", [0.0, 2.975, 0.12], [3.0, 0.025, 0.12]),
        ("col_perimeter_west", [-2.975, 0.0, 0.12], [0.025, 3.0, 0.12]),
        ("col_perimeter_east", [2.975, 0.0, 0.12], [0.025, 3.0, 0.12]),
    ):
        element(world, "geom", name=wname, **{"class": "city_collision"}, type="box", pos=wpos, size=wsz)

    # Attach robot root body with freejoint at variant-specific spawn pose (fallback to default ground spawn)
    spawn = vspec.get("spawn", cfg["robot"]["spawn"])
    robot_world = robot_root.find("worldbody")
    attached = False
    for child in robot_world:
        c = copy.deepcopy(child)
        if c.tag == "body" and c.get("name") == vspec["root_body"]:
            c.set("pos", vec(spawn["pos"]))
            c.set("quat", vec(yaw_quat(float(spawn["yaw_rad"]))))
            fj = ET.Element("freejoint", name=f"{vspec['root_body']}_freejoint")
            c.insert(0, fj)
            attached = True
        world.append(c)
    if not attached:
        raise RuntimeError(f"Could not find robot root body {vspec['root_body']!r} in {robot_xml_path}")

    # Copy robot contact exclusions, equality, actuators, sensors verbatim
    for section in ("contact", "equality", "actuator", "sensor"):
        sec = robot_root.find(section)
        if sec is not None:
            model.append(copy.deepcopy(sec))

    ET.indent(model, space="  ")
    ET.ElementTree(model).write(out_path, encoding="utf-8", xml_declaration=True)

    upstream_manifest = ROOT / vspec.get("upstream_manifest", "robots/lekiwi/UPSTREAM.json")
    helipads = [
        {"building_id": b["id"], "xy": b["xy"], **b["helipad"]}
        for b in cfg["buildings"]
        if b.get("helipad")
    ]
    metadata = {
        "schema_version": 1,
        "scene": cfg["name"],
        "variant": variant_key,
        "body_name": vspec["body_name"],
        "arena": out_path.name,
        "source_config_sha256": hashlib.sha256(CONFIG_PATH.read_bytes()).hexdigest(),
        "robot_upstream_sha256": hashlib.sha256(upstream_manifest.read_bytes()).hexdigest(),
        "spawn": spawn,
        "circuit": cfg["circuit"],
        "traffic_light": cfg["traffic_light"],
        "road_signs": cfg["road_signs"],
        "construction_zone": cfg["construction_zone"],
        "helipads": helipads,
    }
    out_path.with_suffix(".json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def write_world_descriptor(cfg: dict) -> Path:
    """Emit nerv-assets/city-sandbox/world.yaml and guidance.md."""
    world_dir = ROOT / cfg["name"]
    world_dir.mkdir(parents=True, exist_ok=True)
    default_spawn = {
        "pos": cfg["robot"]["spawn"]["pos"],
        "yaw_rad": cfg["robot"]["spawn"]["yaw_rad"],
    }
    by_body = {}
    for v in cfg["robot"]["variants"].values():
        sp = v.get("spawn", cfg["robot"]["spawn"])
        by_body[v["body_name"]] = {"pos": sp["pos"], "yaw_rad": sp["yaw_rad"]}

    yaml_path = world_dir / "world.yaml"
    existing_catalog: dict = {}
    if yaml_path.is_file():
        try:
            prev = json.loads(yaml_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict):
                for key in (
                    "label_zh",
                    "max_robots",
                    "cover",
                    "description",
                    "description_zh",
                    "highlights",
                    "highlights_zh",
                ):
                    if key in prev:
                        existing_catalog[key] = prev[key]
        except Exception:
            existing_catalog = {}

    catalog_defaults = {
        "label_zh": "虚拟城市沙盘（6m × 6m 智能城市场景 · 地面环路 + 屋顶停机坪）",
        "max_robots": 1,
        "cover": "/worlds/city-sandbox/cover.webp",
        "description": "A 6.0 m x 6.0 m miniature smart-city arena with two-way lanes, real road signs, dynamic traffic lights, switchable junction signage, LiDAR obstacles, dual rooftop helipads (H1/H2), and a live ROS 2 Jazzy bridge.",
        "description_zh": "6.0 m × 6.0 m 城市智能微型沙盘，配备双向车道、标准交通标志、动态红绿灯、可切换路口指示牌、激光雷达障碍物、屋顶双停机坪（H1/H2）与原生 ROS 2 Jazzy 仿真桥接。",
        "highlights": [
            "Two-way urban circuit with intersections and crosswalks",
            "Interactive traffic lights and dynamic junction sign controls",
            "Dual elevated rooftop helipads (H1/H2) and full 3D airspace colliders",
            "360-degree planar LiDAR, downward ToF rangefinder, and ROS 2 topic/odometry bridge",
        ],
        "highlights_zh": [
            "双向城市环路、十字路口与人行横道",
            "支持实时切换红绿灯与路口方向路牌",
            "双高架屋顶停机坪（H1/H2）与完整 3D 空中碰撞体",
            "360° 平面激光雷达、下视 ToF 测距与原生 ROS 2 话题桥接",
        ],
    }

    descriptor = {
        "name": cfg["name"],
        "kind": "sim",
        "engine": "mujoco",
        "label": cfg["label"],
        **{k: existing_catalog.get(k, v) for k, v in catalog_defaults.items()},
        "assets_root": "nerv-assets",
        "supports": {
            v["body_name"]: v["output"]
            for v in cfg["robot"]["variants"].values()
        },
        "spawn": {
            **default_spawn,
            "by_body": by_body,
        },
        "command": [
            "nerv-world-ros2",
            "--host",
            "{host}",
            "--port",
            "{port}",
            "--world",
            cfg["name"],
            "--configuration",
            "{configuration}",
        ],
        "env": {
            "AMENT_PREFIX_PATH": "/opt/ros/jazzy",
            "ROS_DISTRO": "jazzy",
            "ROS_PYTHON_VERSION": "3",
            "PYTHONPATH": "/opt/ros/jazzy/lib/python3.12/site-packages",
            "LD_LIBRARY_PATH": "/opt/ros/jazzy/lib:/opt/ros/jazzy/lib/x86_64-linux-gnu",
            "ROS_DOMAIN_ID": "${ROS_DOMAIN_ID}",
        },
        "ambient": [],
        "physics": {
            "dt": cfg["physics"]["timestep_s"],
            **cfg["runtime"],
        },
    }
    yaml_path.write_text(json.dumps(descriptor, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    guidance_text = (
        "# Virtual City Sandbox (`city-sandbox`)\n\n"
        "A 6.0 m x 6.0 m miniature smart-city arena built around the S2-LeKiwi 3.6 m x 3.6 m\n"
        "clockwise \"日\" autonomous-driving circuit and dual elevated rooftop helipads for\n"
        "S6-Kite1 (`drone-kite1`).\n\n"
        "## Ground Circuit Landmarks (S2-LeKiwi)\n"
        "- **South Straight (Start & Dynamic Traffic Light)**: Stop before the 48 mm red stop line\n"
        "  when the signal is red or yellow; proceed on green.\n"
        "- **West T-Junction**: Stop before the red line and read the blue circular regulatory\n"
        "  road sign (white upward arrow = continue straight along the outer yellow line;\n"
        "  white right-turn arrow = turn right onto the Central Cross-Street following the inner\n"
        "  white line).\n"
        "- **North Construction Zone**: Amber-yellow Roadwork warning triangle plus three striped\n"
        "  safety cones and an A-frame barricade (`h >= 0.26 m`) block the main lane; a flat,\n"
        "  obstruction-free `>= 0.60 m` inner lane permits holonomic lateral bypass (`-Y` right,\n"
        "  forward, `+Y` left).\n"
        "- **Central Cross-Street & Parking Bay**: Read the blue `P` parking sign and strafe\n"
        "  right (`-Y`) into the open-entry `0.60 m x 0.60 m` white-bordered parking bay.\n\n"
        "## Rooftop Helipads & 3D Airspace (S6-Kite1)\n"
        "- **Primary Helipad H1 (`b_s_tech` rooftop)**: 0.56 m circular landing deck flush at\n"
        "  `z = 0.960 m` (+6 mm above parapet coping), centered at `[0.88, -2.52]`, overlooking\n"
        "  the South straight and central plaza.\n"
        "- **Secondary Helipad H2 (`b_n_lofts` rooftop)**: 0.56 m circular landing deck flush at\n"
        "  `z = 0.760 m`, centered at `[-1.22, 2.54]`, forming a 5.48 m cross-city flight corridor\n"
        "  with 0.20 m elevation change over the central clock tower.\n"
        "- **Full 3D Airspace Colliders**: Parapets, stepped penthouses, pitched roofs, rooftop\n"
        "  HVAC units, and tree canopies (`z_bot >= 0.175 m`) are solid group-4 colliders.\n\n"
        "## Sensor & Control Boundaries\n"
        "- Ground robots observe only onboard camera (`/front_camera/image_raw`), 2D LiDAR\n"
        "  (`/scan`), IMU (`/imu/data`), and wheel odometry (`/base_controller/odom`).\n"
        "- `drone-kite1` observes only onboard front camera (`/front_camera/image_raw`),\n"
        "  downward 2.5 m ToF rangefinder (`/range/down`), IMU (`/imu/data`), and 3D odometry\n"
        "  (`/base_controller/odom`). Operator cameras and ground-truth coordinates are never\n"
        "  agent observations.\n"
        "- This world provides physics and sensor simulation only; no policy is bundled.\n"
    )
    (world_dir / "guidance.md").write_text(guidance_text, encoding="utf-8")
    return yaml_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--variant",
        choices=("lekiwi_base", "lekiwi_full", "kite1", "all"),
        default="all",
        help="Which robot variant scene(s) to build.",
    )
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    args = parser.parse_args(argv)
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    keys = list(cfg["robot"]["variants"].keys()) if args.variant == "all" else [args.variant]
    built = [build_variant(k, cfg) for k in keys]
    world_yaml = write_world_descriptor(cfg)
    print(
        json.dumps(
            {
                "built_arenas": [m["arena"] for m in built],
                "world_descriptor": str(world_yaml.relative_to(ROOT)),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
