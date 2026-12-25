"""Nav2 for the car, the short way: only what a go-to needs, on a map that is already made.

    ros2 launch nav.launch.py map:=/full/path/out/house.yaml [params:=/full/path/other-nav2.yaml]

Starts the map server, planner, controller, smoother, behaviours, the behaviour-tree navigator, the
velocity smoother and the collision monitor, and brings them up together. No localiser: bridge.py
--map says where the body is. Left out of the stock launch on purpose: route server, docking,
waypoint follower.
The controller's velocity goes controller -> smoother -> collision monitor -> /cmd_vel, as stock.
The nodes are launched and NOT brought up: bridge.py says "start" once the body is found on its map. Brought up
at once, Nav2 waits a minute for the body's position and then gives up for good, and a body that had to be
freed and turn round to find itself is not found within a minute (2026-12-25: every go-to was then refused).
Written here, after the shape of Nav2's own navigation_launch.py: it names the same nodes, and holds none of its text.
"""
import os
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

here = os.path.dirname(os.path.abspath(__file__))
NODES = [("nav2_map_server", "map_server", "map_server", []),
         ("nav2_planner", "planner_server", "planner_server", []),
         ("nav2_controller", "controller_server", "controller_server", [("cmd_vel", "cmd_vel_nav")]),
         ("nav2_smoother", "smoother_server", "smoother_server", []),
         ("nav2_behaviors", "behavior_server", "behavior_server", [("cmd_vel", "cmd_vel_nav")]),
         ("nav2_bt_navigator", "bt_navigator", "bt_navigator", []),
         ("nav2_velocity_smoother", "velocity_smoother", "velocity_smoother", [("cmd_vel", "cmd_vel_nav")]),
         ("nav2_collision_monitor", "collision_monitor", "collision_monitor", [])]


def generate_launch_description():
    params = LaunchConfiguration("params")
    nodes = [Node(package=pkg, executable=exe, name=name, output="screen", remappings=remap,
                  parameters=[params] + ([{"yaml_filename": LaunchConfiguration("map")}] if name == "map_server" else []))
             for pkg, exe, name, remap in NODES]
    manager = Node(package="nav2_lifecycle_manager", executable="lifecycle_manager", name="lifecycle_manager_navigation",
                   output="screen", parameters=[{"autostart": False, "node_names": [n[2] for n in NODES]}])    # bridge.py starts them: see below
    return LaunchDescription([DeclareLaunchArgument("map"), DeclareLaunchArgument("params", default_value=os.path.join(here, "nav2.yaml"))] + nodes + [manager])
