# S2-LeKiwi Robot Simulation Assets

Imported deterministically via `import_lekiwi.py` without modifying model or mesh bytes.

- **Variants**: `mujoco/lekiwi_base/model.xml` (mobile base, 60 passive omni rollers,
  LD19 LiDAR site, IMU, front camera) and `mujoco/lekiwi_full/model.xml` (base + SO-101 arm +
  wrist camera), plus matching ROS 2 REP-103/REP-105 URDFs under `urdf/`.
- **Coordinate frame**: `+X` forward, `+Y` left, `+Z` up, wheel contact flush at `z = 0`.
- **Kinematics**: `wheel_radius = 0.050797 m`, `robot_radius = 0.132700 m`,
  wheel angles `+60° / 180° / -60°`.
- **Upstream licenses**: Apache-2.0 (see `LICENSE` and `UPSTREAM.json`).
- **Mass baseline**: CAD volume + vendor datasheet estimate (`1.946 kg` base /
  `2.613 kg` full), pending physical prototype weighing.
