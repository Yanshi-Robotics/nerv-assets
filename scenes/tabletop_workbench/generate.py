"""Build multi-arm tabletop manipulation arenas from one layout and object catalogue.

Scene parameters live in JSON. Imported robot assets remain unmodified. Flexible
objects use native MuJoCo flexes; annular disks are convex sectors with a real hole.
Per-robot mount, pose, bench-size, and workspace parameters live under config.json -> robots.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).with_name("config.json")
CATALOG = Path(__file__).with_name("objects.json")
IDENTIFIER = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")
# Palette only: colors encode disk identity, never a computed task outcome.
DISK_COLORS = [
    (0.65, 0.25, 0.7, 1),
    (0.25, 0.45, 0.9, 1),
    (0.2, 0.7, 0.6, 1),
    (0.95, 0.65, 0.2, 1),
    (0.9, 0.3, 0.3, 1),
]


def vec(values):
    return " ".join(f"{float(v):.9g}" for v in values)


def element(parent, tag, **attributes):
    return ET.SubElement(
        parent,
        tag,
        {k: vec(v) if isinstance(v, (list, tuple)) else str(v) for k, v in attributes.items()},
    )


def camera_axes(position, target, up):
    import numpy as np

    z = np.asarray(position, float) - np.asarray(target, float)
    z /= np.linalg.norm(z)
    x = np.cross(np.asarray(up, float), z)
    if np.linalg.norm(x) < 1e-8:
        raise ValueError("camera up vector is parallel to viewing direction")
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    return [*x, *y]


def read_configuration(config=CONFIG, catalog=CATALOG):
    cfg = json.loads(Path(config).read_text(encoding="utf-8"))
    objects = json.loads(Path(catalog).read_text(encoding="utf-8"))
    if cfg.get("schema_version") != 2:
        raise ValueError("unsupported workbench configuration schema")
    if not cfg.get("robots"):
        raise ValueError("workbench configuration must declare at least one robot profile")
    for key, obj in objects.items():
        if not IDENTIFIER.fullmatch(key):
            raise ValueError(f"invalid object identifier: {key}")
        if obj["kind"] not in ("box", "cylinder", "flex_volume", "flex_sheet", "mesh"):
            raise ValueError(f"unsupported object kind: {obj['kind']}")
        for value in [*obj["size_m"], obj["mass_kg"]]:
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{key}: sizes and mass must be finite positive numbers")
        if obj["kind"].startswith("flex_"):
            dim = 3 if obj["kind"] == "flex_volume" else 2
            if len(obj["grid"]) != 3 or any(int(n) != n or n < 2 for n in obj["grid"][:dim]):
                raise ValueError(f"{key}: invalid flex grid")
            if not 0 <= obj["poisson"] < 0.5 or obj["young_pa"] <= 0:
                raise ValueError(f"{key}: invalid elasticity")
            if dim == 2 and obj["grid"][2] != 1:
                raise ValueError(f"{key}: sheet grid must have one layer")
        if obj["kind"] == "mesh":
            mesh = Path(obj["mesh_file"]).expanduser()
            obj["mesh_file"] = str((Path(catalog).resolve().parent / mesh).resolve())
    return cfg, objects


def resolve_robot(cfg, body=None):
    robots = cfg["robots"]
    body_name = body or cfg["default_robot"]
    if body_name not in robots:
        raise ValueError(f"unknown robot profile {body_name!r}; supported: {sorted(robots)}")
    return body_name, robots[body_name]


def resolve_table(cfg, robot_spec, table_size=None):
    sizes = cfg.get("table_sizes") or {}
    size_key = table_size or robot_spec.get("default_table_size") or cfg.get("default_table_size", "compact")
    if size_key not in sizes:
        raise ValueError(f"unknown table_size {size_key!r}; supported: {sorted(sizes)}")
    merged = {
        **cfg["table"],
        **{k: v for k, v in sizes[size_key].items() if k in ("center_xy", "size_xy", "height_m", "thickness_m", "leg_width_m", "rgba")},
        **(robot_spec.get("table_override") or {}),
    }
    return size_key, merged


def _transform_xy(xy, robot_spec):
    scale = float(robot_spec.get("workspace_scale", 1.0))
    ox, oy = robot_spec.get("workspace_offset_xy", [0.0, 0.0])
    return [float(xy[0]) * scale + float(ox), float(xy[1]) * scale + float(oy)]


def compute_prop_bounds(table_spec, robot_spec):
    cx, cy = table_spec["center_xy"]
    sx, sy = table_spec["size_xy"]
    margin = 0.06
    rx = float(robot_spec["position_xy"][0])
    base_clear = float(robot_spec.get("base_clearance_x_m", 0.10))
    x_min = max(cx - sx / 2 + margin, rx + base_clear)
    x_max = cx + sx / 2 - margin
    y_min = cy - sy / 2 + margin
    y_max = cy + sy / 2 - margin
    return {
        "x_m": [round(x_min, 4), round(x_max, 4)],
        "y_m": [round(y_min, 4), round(y_max, 4)],
        "min_spacing_m": 0.06,
    }


def build(preset, output, *, replacements=None, body=None, table_size=None, config=CONFIG, catalog=CATALOG):
    cfg, objects = read_configuration(config, catalog)
    if preset not in cfg["presets"]:
        raise ValueError(f"unknown preset {preset!r}")
    body_name, robot_spec = resolve_robot(cfg, body)
    size_key, table = resolve_table(cfg, robot_spec, table_size)
    scene = copy.deepcopy(cfg["presets"][preset])
    replacements = dict(replacements or {})
    slots = {obj["id"] for obj in scene["objects"]}
    if set(replacements) - slots:
        raise ValueError(f"unknown object slots: {set(replacements) - slots}")
    for obj in scene["objects"]:
        obj["type"] = replacements.get(obj["id"], obj["type"])
        if obj["type"] not in objects:
            raise ValueError(f"unknown object {obj['type']!r}")
        obj["xy"] = _transform_xy(obj["xy"], robot_spec)
    for basket in scene["baskets"]:
        basket["xy"] = _transform_xy(basket["xy"], robot_spec)

    out = Path(output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    robot_path = (ROOT / robot_spec["model"]).resolve()
    robot = ET.parse(robot_path).getroot()
    model = ET.Element("mujoco", model=f"{cfg.get('world_name', 'tabletop-workbench')}-{preset}")
    compiler = copy.deepcopy(robot.find("compiler"))
    compiler.set(
        "meshdir",
        os.path.relpath(robot_path.parent / compiler.get("meshdir", "assets"), out.parent),
    )
    model.append(compiler)
    physics = cfg["physics"]
    element(
        model,
        "option",
        timestep=physics["timestep_s"],
        gravity=physics["gravity"],
        integrator=physics["integrator"],
        iterations=physics["iterations"],
    )
    for child in robot:
        if child.tag in ("default", "asset", "contact", "equality", "actuator", "sensor"):
            model.append(copy.deepcopy(child))
    asset = model.find("asset")
    if asset is None:
        asset = ET.SubElement(model, "asset")
    element(
        asset,
        "texture",
        name="bench_grid",
        type="2d",
        builtin="checker",
        rgb1=[0.19, 0.22, 0.27],
        rgb2=[0.23, 0.26, 0.31],
        width=256,
        height=256,
    )
    element(asset, "material", name="floor_material", texture="bench_grid", texrepeat=[4, 4])
    world = ET.SubElement(model, "worldbody")
    surface = table["height_m"]
    for child in robot.find("worldbody"):
        c = copy.deepcopy(child)
        if c.tag == "body" and c.get("name") == robot_spec["base_body"]:
            c.set("pos", vec([*robot_spec["position_xy"], surface]))
            yaw = robot_spec["yaw_rad"]
            c.set("quat", vec([math.cos(yaw / 2), 0, 0, math.sin(yaw / 2)]))
            wrist_cam_name = robot_spec.get("wrist_camera")
            if wrist_cam_name:
                camera = next(
                    cam for cam in c.iter("camera") if cam.get("name") == wrist_cam_name
                )
                camera.set("name", "wrist")
        world.append(c)
    element(world, "light", pos=[0, -0.3, 2], dir=[0, 0, -1], diffuse=[0.8, 0.8, 0.8])
    element(world, "geom", name="floor", type="plane", size=[2, 2, 0.02], material="floor_material")
    x, y = table["center_xy"]
    sx, sy = table["size_xy"]
    t = table["thickness_m"]
    element(
        world,
        "geom",
        name="table",
        type="box",
        pos=[x, y, surface - t / 2],
        size=[sx / 2, sy / 2, t / 2],
        rgba=table["rgba"],
    )
    leg = table["leg_width_m"]
    for i, (dx, dy) in enumerate(((-1, -1), (-1, 1), (1, -1), (1, 1))):
        element(
            world,
            "geom",
            name=f"leg_{i}",
            type="box",
            pos=[x + dx * (sx / 2 - leg), y + dy * (sy / 2 - leg), (surface - t) / 2],
            size=[leg / 2, leg / 2, (surface - t) / 2],
            rgba=[0.22, 0.25, 0.3, 1],
        )
    cameras = {**cfg["cameras"], **(robot_spec.get("cameras_override") or {})}
    for name, cam in cameras.items():
        element(
            world,
            "camera",
            name=name,
            pos=cam["position"],
            xyaxes=camera_axes(cam["position"], cam["target"], cam["up"]),
            fovy=cam["fovy_deg"],
        )

    prop_bounds = compute_prop_bounds(table, robot_spec)
    scatterable_props = [slot["id"] for slot in scene["objects"]] if scene.get("scatterable") else []
    metadata = {
        "schema_version": 2,
        "robot": body_name,
        "preset": preset,
        "table_size": size_key,
        "label": scene["label"],
        "source_config_sha256": hashlib.sha256(Path(config).read_bytes()).hexdigest(),
        "source_catalog_sha256": hashlib.sha256(Path(catalog).read_bytes()).hexdigest(),
        "surface_z": surface,
        "objects": [],
        "baskets": [],
        "validation": cfg["validation"],
        "initial_joints": robot_spec["initial_joints"],
        "scene_controls": {
            "prop_bounds": prop_bounds,
            "scatterable_props": scatterable_props,
        },
    }
    for basket in scene["baskets"]:
        meta = add_basket(world, basket, cfg["basket"], surface)
        metadata["baskets"].append(meta)
    for slot in scene["objects"]:
        metadata["objects"].append(add_object(world, asset, slot, objects[slot["type"]], cfg, out))
    if preset == "hanoi-five":
        hanoi_spec = copy.deepcopy(cfg["hanoi"])
        hanoi_spec["peg_xy"] = [_transform_xy(xy, robot_spec) for xy in hanoi_spec["peg_xy"]]
        metadata["hanoi"] = add_hanoi(world, asset, hanoi_spec, surface)
    visual = element(model, "visual")
    element(visual, "headlight", ambient=[0.3, 0.3, 0.3], diffuse=[0.6, 0.6, 0.6])
    element(visual, "global", offwidth=1280, offheight=960)
    ET.indent(model)
    ET.ElementTree(model).write(out, encoding="utf-8", xml_declaration=True)
    metadata["arena"] = out.name
    out.with_suffix(".json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def add_basket(world, basket, spec, surface):
    x, y = basket["xy"]
    sx, sy = spec["inner_size_xy"]
    h = spec["height_m"]
    w = spec["wall_m"]
    body = element(world, "body", name=basket["id"], pos=[x, y, surface])
    walls = [
        ("bottom", [0, 0, w / 2], [sx / 2 + w, sy / 2 + w, w / 2]),
        ("left", [-sx / 2 - w / 2, 0, h / 2], [w / 2, sy / 2 + w, h / 2]),
        ("right", [sx / 2 + w / 2, 0, h / 2], [w / 2, sy / 2 + w, h / 2]),
        ("back", [0, -sy / 2 - w / 2, h / 2], [sx / 2, w / 2, h / 2]),
        ("front", [0, sy / 2 + w / 2, h / 2], [sx / 2, w / 2, h / 2]),
    ]
    for name, pos, size in walls:
        element(
            body,
            "geom",
            name=f"{basket['id']}_{name}",
            type="box",
            pos=pos,
            size=size,
            rgba=basket["rgba"],
        )
    return {**basket, "inner_size_xy": [sx, sy], "bottom_z": surface + w, "rim_z": surface + h}


def add_object(world, asset, slot, spec, cfg, output):
    name = slot["id"]
    sx, sy, sz = spec["size_m"]
    radius = spec.get("radius_m", 0)
    z = cfg["table"]["height_m"] + sz / 2 + radius + cfg["validation"]["surface_tolerance_m"]
    common = {"name": name, "pos": [*slot["xy"], z]}
    contact = {
        "friction": cfg["physics"]["object_friction"],
        "solref": cfg["physics"]["contact_solref"],
    }
    kind = spec["kind"]
    if kind.startswith("flex_"):
        grid = spec["grid"]
        dim = 3 if kind == "flex_volume" else 2
        spacing = [s / (n - 1) if n > 1 else sz for s, n in zip(spec["size_m"], grid)]
        if dim == 2:
            # The unused third grid axis must also clear the compiler's radius check.
            spacing[2] = max(spacing[:2])
        flex = element(
            world,
            "flexcomp",
            **common,
            type="grid",
            dim=dim,
            count=grid,
            spacing=spacing,
            mass=spec["mass_kg"],
            radius=radius,
            rgba=spec["rgba"],
        )
        element(
            flex,
            "elasticity",
            young=spec["young_pa"],
            poisson=spec["poisson"],
            damping=spec["elastic_damping_s"],
            **({"thickness": sz} if dim == 2 else {}),
        )
        element(flex, "contact", selfcollide=spec["self_collision"], **contact)
    else:
        body = element(world, "body", **common)
        element(body, "freejoint", name=f"{name}_free")
        kwargs = {
            "type": kind,
            "size": [sx / 2, sy / 2, sz / 2] if kind == "box" else [sx / 2, sz / 2],
        }
        if kind == "mesh":
            meshfile = Path(spec["mesh_file"]).expanduser().resolve()
            if not meshfile.is_file():
                raise ValueError(f"object mesh missing: {meshfile}")
            element(
                asset,
                "mesh",
                name=f"{name}_mesh",
                file=os.path.relpath(meshfile, output.parent),
                scale=spec.get("mesh_scale", [1, 1, 1]),
            )
            kwargs = {"type": "mesh", "mesh": f"{name}_mesh"}
        element(
            body,
            "geom",
            name=f"{name}_geom",
            mass=spec["mass_kg"],
            rgba=spec["rgba"],
            **contact,
            **kwargs,
        )
    return {
        **slot,
        "kind": kind,
        "label": spec["label"],
        "size_m": spec["size_m"],
        "mass_kg": spec["mass_kg"],
        "flex": name if kind.startswith("flex_") else None,
        "body": None if kind.startswith("flex_") else name,
        "material_note": spec.get("note", "Rigid collision approximation."),
    }


def add_hanoi(world, asset, spec, surface):
    base_h = spec["base_height_m"]
    peg_h = spec["peg_height_m"]
    h = spec["disk_height_m"]
    for i, xy in enumerate(spec["peg_xy"]):
        element(
            world,
            "geom",
            name=f"peg_base_{i}",
            type="cylinder",
            pos=[*xy, surface + base_h / 2],
            size=[max(spec["disk_radii_m"]) + spec["peg_radius_m"], base_h / 2],
            rgba=[0.55, 0.4, 0.25, 1],
        )
        element(
            world,
            "geom",
            name=f"peg_{i}",
            type="cylinder",
            pos=[*xy, surface + base_h + peg_h / 2],
            size=[spec["peg_radius_m"], peg_h / 2],
            rgba=[0.85, 0.85, 0.8, 1],
        )
    disks = []
    count = spec["segments"]
    inner = spec["hole_radius_m"]
    if inner <= spec["peg_radius_m"] or count < 8:
        raise ValueError("disk hole must clear peg; ring needs >=8 sectors")
    for i, r in enumerate(spec["disk_radii_m"]):
        if r <= inner:
            raise ValueError("disk radius must exceed hole radius")
        name = f"disk_{i}"
        body = element(
            world,
            "body",
            name=name,
            pos=[*spec["peg_xy"][spec["source_peg"]], surface + base_h + (i + 0.5) * h],
        )
        element(body, "freejoint", name=f"{name}_free")
        for k in range(count):
            angles = [2 * math.pi * k / count, 2 * math.pi * (k + 1) / count]
            points = [
                [rad * math.cos(a), rad * math.sin(a), z]
                for z in (-h / 2, h / 2)
                for rad in (inner, r)
                for a in angles
            ]
            mesh = f"{name}_sector_{k}"
            element(asset, "mesh", name=mesh, vertex=[v for p in points for v in p])
            element(
                body,
                "geom",
                name=mesh,
                type="mesh",
                mesh=mesh,
                mass=spec["mass_kg"] / count,
                rgba=DISK_COLORS[i % len(DISK_COLORS)],
            )
        disks.append({"body": name, "radius_m": r, "height_m": h})
    return {
        **spec,
        "disks": disks,
        "base_z": surface + base_h,
        "minimum_symbolic_moves": 2 ** len(disks) - 1,
    }


def control_descriptor(cfg, catalog):
    preset_choices = []
    for preset_id, preset_spec in cfg["presets"].items():
        choice = {
            "const": preset_id,
            "title": preset_spec["label"],
            "title_locales": preset_spec.get("label_locales", {}),
            "description": preset_spec.get("description", ""),
            "description_locales": preset_spec.get("description_locales", {}),
        }
        if preset_spec.get("preview_image"):
            choice["preview_image"] = preset_spec["preview_image"]
        preset_choices.append(choice)

    object_choices = [
        {
            "const": key,
            "title": value["label"],
            "title_locales": value.get("label_locales", {}),
            "description_locales": {
                lang: f"{value['size_m']} m · {value['mass_kg']} kg. {note}"
                for lang, note in value.get("note_locales", {}).items()
            },
            "description": f"{value['kind']} · {value['size_m']} m · {value['mass_kg']} kg. "
            + value.get("note", "Rigid collision approximation."),
        }
        for key, value in catalog.items()
    ]

    table_size_choices = [
        {
            "const": size_id,
            "title": spec["label"],
            "title_locales": spec.get("label_locales", {}),
            "description": spec.get("description", ""),
            "description_locales": spec.get("description_locales", {}),
        }
        for size_id, spec in cfg["table_sizes"].items()
    ]

    properties = {
        "preset": {
            "type": "string",
            "title": "Tabletop setup",
            "title_locales": {"zh": "桌面布置"},
            "default": cfg["default_preset"],
            "oneOf": preset_choices,
            "category": "layout",
            "apply": "rebuild",
        }
    }
    for preset_id, preset_spec in cfg["presets"].items():
        for obj in preset_spec["objects"]:
            properties[obj["id"]] = {
                "type": "string",
                "title": obj.get("title", obj["id"]),
                "title_locales": obj.get("title_locales", {}),
                "default": obj["type"],
                "oneOf": object_choices,
                "category": "objects",
                "apply": "rebuild",
                "x-when": {"preset": preset_id},
            }
    properties["table_size"] = {
        "type": "string",
        "title": "Bench size",
        "title_locales": {"zh": "桌台尺寸"},
        "default": cfg.get("default_table_size", "compact"),
        "oneOf": table_size_choices,
        "category": "environment",
        "apply": "rebuild",
    }

    source_paths = [CONFIG, CATALOG]
    for robot_spec in cfg["robots"].values():
        robot_dir = (ROOT / robot_spec["model"]).parent
        source_paths.extend(sorted(robot_dir.rglob("*.xml")))
        if robot_spec.get("upstream_lock"):
            lock_path = ROOT / robot_spec["upstream_lock"]
            if lock_path.is_file():
                source_paths.append(lock_path)
    unique_sources = list(dict.fromkeys(str(p.resolve().relative_to(ROOT.resolve())) for p in source_paths))

    return {
        "schema": {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        },
        "builder": {
            "module": "nerv.world.plugins.tabletop_workbench",
            "function": "build_configured",
            "arguments": {},
            "source_files": unique_sources,
        },
    }


def build_configured(*, output, values, preset=None, body=None):
    cfg, _ = read_configuration()
    values = dict(values or {})
    selected_preset = values.pop("preset", preset or cfg["default_preset"])
    selected_table_size = values.pop("table_size", None)
    return build(
        selected_preset,
        output,
        replacements=values,
        body=body,
        table_size=selected_table_size,
    )


def world_descriptor(cfg, catalog, default_metadata):
    world_name = cfg.get("world_name", "tabletop-workbench")
    default_body, default_robot = resolve_robot(cfg)
    supports = {
        body_name: robot_spec["arena_build"]
        for body_name, robot_spec in cfg["robots"].items()
    }
    by_body = {
        body_name: {"initial_joints": robot_spec["initial_joints"]}
        for body_name, robot_spec in cfg["robots"].items()
    }
    return {
        "name": world_name,
        "kind": "sim",
        "engine": "mujoco",
        "label": "Tabletop Workbench",
        "label_zh": "桌面操作台",
        "single_node": True,
        "max_robots": 1,
        "scene_profile": world_name,
        "required_capabilities": ["sim:mujoco"],
        "cover": f"/worlds/{world_name}/cover.webp",
        "description": (
            "Configurable multi-arm tabletop manipulation arena with switchable task setups "
            "(single pick-and-place, three-item semantic sorting, five-disk Tower of Hanoi, empty bench), "
            "swappable rigid and compliant props, adjustable bench sizes, and live in-simulation prop repositioning."
        ),
        "description_zh": (
            "面向多款机械臂的统一桌面操作实验台，单场景内置四种桌面布置（单物品抓取、三物品分类分拣、五层汉诺塔、空桌面）、"
            "五种可替换刚体/柔性物品、三档桌台尺寸，并支持仿真内免重启实时微调与随机摆放小物品。"
        ),
        "highlights": [
            "Four switchable tabletop setups (pick-place, three-item sorting, five-disk Hanoi, empty bench)",
            "Five swappable rigid and native MuJoCo compliant props plus three bench footprints",
            "Live in-simulation prop pose adjustment and collision-checked randomization without restart",
            "Multi-arm ready per-robot mount and workspace profiles (SO-101 qualified; extensible to Franka/UR/YAM)",
        ],
        "highlights_zh": [
            "单地图内置四种桌面布置（单物抓取、三物分拣、五层汉诺塔、空桌面）一键切换",
            "五种刚体与原生 MuJoCo 柔性物品按槽位替换，支持紧凑/标准/大型三档桌台尺寸",
            "仿真运行中免重启实时微调小物品位姿、一键防穿模随机摆放与物理复位",
            "按机械臂独立声明安装与工作区参数（已验收 SO-101，预留 Franka/UR/YAM 扩展口）",
        ],
        "controls_summary": [
            {
                "id": "move_prop",
                "label": "Live prop pose adjustment",
                "label_zh": "实时微调小物品位姿",
                "description": "Shift or rotate any movable rigid or flexible tabletop item in real time with collision rollback.",
                "description_zh": "免重启平移、抬升或旋转任意刚体/柔性小物品，穿模自动回滚保护。",
                "scope": "live",
            },
            {
                "id": "randomize_props",
                "label": "Randomize tabletop items",
                "label_zh": "一键随机微调物品位置",
                "description": "Scatter pick-and-place / sorting objects within safe bench bounds for generalization trials.",
                "description_zh": "在桌台安全边界内防碰撞随机散落抓取/分拣物品，便于泛化测试。",
                "scope": "live",
            },
            {
                "id": "rebuild_layout",
                "label": "Switch setup, items & bench size",
                "label_zh": "切换布置、物品种类与桌台尺寸",
                "description": "Swap between pick-place, sorting, Hanoi, and empty bench, replace slot materials, or resize the bench.",
                "description_zh": "在线切换桌面布置、替换刚体/柔性测试物品或调整实验台尺寸并安全重建。",
                "scope": "rebuild",
            },
            {
                "id": "reset",
                "label": "Deterministic physics reset",
                "label_zh": "一键物理复位",
                "description": "Restore robot joints and all tabletop items to their exact starting poses.",
                "description_zh": "将机械臂与全部桌面小物品瞬间恢复至初始状态。",
                "scope": "live",
            },
        ],
        "assets_root": "nerv-assets",
        "supports": supports,
        "spawn": {
            "initial_joints": default_robot["initial_joints"],
            "by_body": by_body,
        },
        "ambient": [],
        "configuration": control_descriptor(cfg, catalog),
        "physics": {
            "dt": cfg["physics"]["timestep_s"],
            **cfg["runtime"],
            "prop_bounds": default_metadata["scene_controls"]["prop_bounds"],
            "scatterable_props": default_metadata["scene_controls"]["scatterable_props"],
        },
    }


def guidance_text(cfg):
    lines = [
        "This is a unified tabletop manipulation workbench supporting multiple switchable setups "
        "(single item pick-and-place, three-item semantic sorting, five-disk Tower of Hanoi, and empty bench).",
        "",
        "Observe the active tabletop layout and object locations solely through the robot's measured joints "
        "and top/wrist cameras with bounded joint and gripper commands. Do not assume a specific task layout "
        "without visually confirming what is currently on the bench.",
        "",
        "This is a physics scene, not a trained task policy. Do not assume the real ACT policy has a matching "
        "simulation deployment. Operator overview, object coordinates, live operator prop controls, and offline "
        "task scores are not agent observations. Deformable materials are uncalibrated approximations.",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    cfg_raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=sorted(cfg_raw["presets"]))
    parser.add_argument("--body", choices=sorted(cfg_raw["robots"]))
    parser.add_argument("--table-size", choices=sorted(cfg_raw["table_sizes"]))
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--object", action="append", default=[], metavar="SLOT=CATALOG_ID")
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.all and not args.preset:
        parser.error("choose --preset or --all")
    if args.all and (args.object or args.output):
        parser.error("--all cannot be combined with --object/--output")

    overrides = {}
    for value in args.object:
        key, sep, item = value.partition("=")
        if not sep:
            parser.error("--object requires SLOT=CATALOG_ID")
        overrides[key] = item

    cfg, catalogue = read_configuration(args.config, args.catalog)
    if args.all:
        world_name = cfg.get("world_name", "tabletop-workbench")
        default_preset = cfg["default_preset"]
        built = []
        default_meta = None
        for body_name, robot_spec in cfg["robots"].items():
            output = ROOT / robot_spec["arena_build"]
            meta = build(
                default_preset,
                output,
                body=body_name,
                table_size=robot_spec.get("default_table_size"),
                config=args.config,
                catalog=args.catalog,
            )
            if body_name == cfg["default_robot"]:
                default_meta = meta
            built.append({"robot": body_name, "preset": default_preset, "arena": str(output)})
        descriptor = world_descriptor(cfg, catalogue, default_meta)
        directory = ROOT / world_name
        directory.mkdir(exist_ok=True)
        # JSON is a YAML subset; keep the asset generator free of a YAML dependency.
        (directory / "world.yaml").write_text(json.dumps(descriptor, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (directory / "guidance.md").write_text(guidance_text(cfg), encoding="utf-8")
        print(json.dumps({"world": world_name, "built": built}))
        return 0

    body_name, robot_spec = resolve_robot(cfg, args.body)
    output = args.output or (ROOT / "build" / f"tabletop-workbench-{args.preset}.xml")
    metadata = build(
        args.preset,
        output,
        replacements=overrides,
        body=body_name,
        table_size=args.table_size,
        config=args.config,
        catalog=args.catalog,
    )
    print(json.dumps({"robot": body_name, "preset": args.preset, "table_size": metadata["table_size"], "arena": str(output), "objects": metadata["objects"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
