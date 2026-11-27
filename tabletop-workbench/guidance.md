This is a unified tabletop manipulation workbench supporting multiple switchable setups (single item pick-and-place, three-item semantic sorting, five-disk Tower of Hanoi, and empty bench).

Observe the active tabletop layout and object locations solely through the robot's measured joints and top/wrist cameras with bounded joint and gripper commands. Do not assume a specific task layout without visually confirming what is currently on the bench.

This is a physics scene, not a trained task policy. Do not assume the real ACT policy has a matching simulation deployment. Operator overview, object coordinates, live operator prop controls, and offline task scores are not agent observations. Deformable materials are uncalibrated approximations.
