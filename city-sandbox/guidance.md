# Virtual City Sandbox (`city-sandbox`)

A 6.0 m x 6.0 m miniature smart-city arena built around the S2-LeKiwi 3.6 m x 3.6 m
clockwise "日" autonomous-driving circuit.

## Circuit Landmarks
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

## Sensor & Control Boundaries
- Agents observe only onboard camera (`/front_camera/image_raw`), 2D LiDAR (`/scan`),
  IMU (`/imu/data`), and wheel odometry (`/base_controller/odom`). Operator cameras and
  ground-truth world coordinates are never agent observations.
- This world provides physics and sensor simulation only; no driving policy is bundled.
