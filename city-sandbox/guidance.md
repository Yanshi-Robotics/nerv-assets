# Virtual City Sandbox (`city-sandbox`)

A 6.0 m x 6.0 m miniature smart-city arena built around the S2-LeKiwi 3.6 m x 3.6 m
clockwise "日" autonomous-driving circuit and dual elevated rooftop helipads for
S6-Kite1 (`drone-kite1`).

## Ground Circuit Landmarks (S2-LeKiwi)
- **South Straight (Start & Dynamic Traffic Light)**: Stop before the 48 mm red stop line
  when the signal is red or yellow; proceed on green.
- **West T-Junction**: Stop before the red line and read the blue circular regulatory
  road sign (white upward arrow = continue straight along the outer yellow line;
  white right-turn arrow = turn right onto the Central Cross-Street following the inner
  white line).
- **North Construction Zone**: Amber-yellow Roadwork warning triangle plus three striped
  safety cones and an A-frame barricade (`h >= 0.26 m`) block the main lane; a flat,
  obstruction-free `>= 0.60 m` inner lane permits holonomic lateral bypass (`-Y` right,
  forward, `+Y` left).
- **Central Cross-Street & Parking Bay**: Read the blue `P` parking sign and strafe
  right (`-Y`) into the open-entry `0.60 m x 0.60 m` white-bordered parking bay.

## Rooftop Helipads & 3D Airspace (S6-Kite1)
- **Primary Helipad H1 (`b_s_tech` rooftop)**: 0.56 m circular landing deck flush at
  `z = 0.960 m` (+6 mm above parapet coping), centered at `[0.88, -2.52]`, overlooking
  the South straight and central plaza.
- **Secondary Helipad H2 (`b_n_lofts` rooftop)**: 0.56 m circular landing deck flush at
  `z = 0.760 m`, centered at `[-1.22, 2.54]`, forming a 5.48 m cross-city flight corridor
  with 0.20 m elevation change over the central clock tower.
- **Full 3D Airspace Colliders**: Parapets, stepped penthouses, pitched roofs, rooftop
  HVAC units, and tree canopies (`z_bot >= 0.175 m`) are solid group-4 colliders.

## Sensor & Control Boundaries
- Ground robots observe only onboard camera (`/front_camera/image_raw`), 2D LiDAR
  (`/scan`), IMU (`/imu/data`), and wheel odometry (`/base_controller/odom`).
- `drone-kite1` observes only onboard front camera (`/front_camera/image_raw`),
  downward 2.5 m ToF rangefinder (`/range/down`), IMU (`/imu/data`), and 3D odometry
  (`/base_controller/odom`). Operator cameras and ground-truth coordinates are never
  agent observations.
- This world provides physics and sensor simulation only; no policy is bundled.
