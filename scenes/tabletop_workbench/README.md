# Multi-arm Tabletop Manipulation Workbench (`tabletop-workbench`)

The supported workbench baseline is MuJoCo 3.12 or later. A single canonical NERV world (`tabletop-workbench`) hosts configurable tabletop setups, swappable rigid/compliant props, selectable bench sizes (`compact`, `standard`, `large`), and per-robot mount/workspace profiles (`config.json -> robots`).

## Supported Robots
- `arm-lerobot-so101` (qualified): Pinned Menagerie SO-101 with 6 position actuators, folded starting pose, fixed overhead `top` camera, aliased `wrist` camera, and operator `overview` camera.
- Additional arms (e.g. Franka FR3, UR5e, I2RT YAM) plug in by adding their unmodified robot assets plus a `robots.<body_name>` profile in [config.json](config.json) and regenerating.

## Tabletop Setups (`preset`)

| Preset | Tabletop Props | Goal / Usage |
|---|---|---|
| `pick-place` *(default)* | One configurable object (`snack`) + one open basket | Pick the object, place it inside the basket, and release |
| `sort-snacks` | Three configurable objects (`chips`, `cookies`, `drink`) + three color-matched baskets | Semantic pick-and-sort into green, orange, and blue baskets |
| `hanoi-five` | Three pegs + five annular disks (24 convex sectors with real central hole) | Long-horizon legal Tower of Hanoi stacking (≥ 31 moves) |
| `empty` | Bare workbench (no props) | Teleoperation, joint checks, and camera/workspace calibration |

## Swappable Object Catalogue (`objects.json`)

| ID | Physics | Nominal size (m) |
|---|---|---|
| `soft_snack` | Native 3D elastic flex, 60 vertices | 0.050 × 0.036 × 0.018 |
| `cloth` | Native 2D elastic flex, 42 vertices, self-contact | 0.065 × 0.055 × 0.001 |
| `cookie_box` | Free rigid box | 0.044 × 0.030 × 0.024 |
| `drink_can` | Free rigid cylinder | Ø 0.028 × 0.040 |
| `snack_rigid` | Free rigid box baseline | 0.050 × 0.036 × 0.018 |

Flexible parameters are uncalibrated reference materials, not measured snack packaging or real fabric.

## Generate & Qualify

Using NERV's managed simulation interpreter (`$NERV_PYTHON` under `$NERV_HOME`; never create `.venv` in this checkout):

```bash
PYTHONDONTWRITEBYTECODE=1 "$NERV_PYTHON" nerv-assets/tools/make_workbench.py --all
PYTHONDONTWRITEBYTECODE=1 MUJOCO_GL=disable "$NERV_PYTHON" nerv-assets/tools/check_workbench.py
PYTHONDONTWRITEBYTECODE=1 "$NERV_PYTHON" -m pytest tests/test_so101_workbench.py -q
```

Generate a custom offline XML without touching registered defaults:

```bash
PYTHONDONTWRITEBYTECODE=1 "$NERV_PYTHON" nerv-assets/tools/make_workbench.py \
  --preset sort-snacks --table-size standard --object chips=cloth --output /tmp/custom.xml
```

## Robot Source
[MuJoCo Menagerie / robotstudio_so101](https://github.com/google-deepmind/mujoco_menagerie/tree/3abca2e302625cec9429c49806121ea2855cef81/robotstudio_so101) (`3abca2e302625cec9429c49806121ea2855cef81`, Apache 2.0). [UPSTREAM.json](../../robots/so101/UPSTREAM.json) pins per-file hashes.
