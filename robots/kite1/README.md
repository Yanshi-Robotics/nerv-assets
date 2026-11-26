# Kite-1（木鸢一号）Simulation Assets (`robots/kite1`)

First-party single-source MuJoCo MJCF (`mujoco/kite1/model.xml`), REP-103 ROS 2 URDF (`urdf/kite1.urdf`), and meter-scaled STL meshes imported deterministically from `S6-Kite1/01-硬件与研发/simulation/` (2.0 mm CNC 3K carbon top plate, 18 mm rolled-lip Pusher ducts, custom 4-layer `Kite1-Carrier-RevA`, `MicoAir743-AIO`, `Radxa Zero 3W`, `MTF-02`, and `IMX219`).

All imported files are SHA-256 verified by `import_kite1.py --verify` against `UPSTREAM.json` with zero symlinks and zero hardcoded local paths.
