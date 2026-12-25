# Robotics

Sapphire's robots. A map of the house, places with names, driving by hand from a page, and "go there" with
ROS 2 and Nav2, for any robot that has an add-on plugin (the first: **HiWonder JetAuto**).

## What you get

- **Apps > Robotics:** pick a robot; a bar with how it is, its battery, its navigator's switch, STOP and Free;
  its map with the robot, what its lidar sees, its places and its planned way. Click the map and drive with
  W S A D Q E or a game controller; double-click floor to send it there; Mark here names the spot it stands on
  (and the way it faces); "It faces south now" gives the map its compass.
- **For Sapphire:** a robot is a device. `device_action(robot, "drive", ...)`: `places`, `go <place> [facing
  <north|south|east|west>]`, `where`, `stop`. `go` answers at once; an errand agent reports in the chat she
  asked from when the robot has arrived, or why it could not and where it stands.
- **Where it stands:** `face <south>`, `turn <left|right|around> [degrees]`, `gesture [name]` (a wag, a nod, a
  shake of the head, a shimmy, a spin, a look to both sides, a startle, a little dance: `nav/moves.py`) and
  `panorama` (it turns once round taking six pictures and she gets them as one, each marked with the way it
  looks). The robot plays these itself by its gyro, and refuses one where there is not the room: its circle
  and a little more must be clear on its map and in what its lidar sees. A lidar that looks ahead only does
  not see what was put down behind the robot since the map was made, so the moves are small. The page has
  the turns and the gestures under "Where it stands".
- **Its camera:** "Camera" in the bar puts what the robot sees in the corner of the map, small and light on
  the WiFi (the JetAuto: 320x240, about 20 KB a second). The robot sounds a tone when watching starts.
- **A wall that is not there:** a lidar sometimes draws a reflection as a wall. "Erase a wall", then drag a
  box over it on the map: it becomes floor, and go-to plans on the mended map at once.
- **Learning the house:** "Learn while I drive" draws what its lidar sees into the map while you drive it;
  "Explore by itself" sends it to the map's open edges one after another until none is left. Both go at half
  speed and keep a copy of the map first ("Undo the last learning"). Every stop still stops it; by itself it
  needs the doors to the outside and to stairs shut, because a lidar cannot see a drop.
- **Finding itself:** started in a room it cannot tell from another, or carried somewhere, it turns once on
  the spot to see the whole room (and slides aside for a second look if it must) before it trusts where it
  is. STOP halts that like any drive; "Find itself again" makes it forget a wrong answer and look again.
  "It is here" lets you say it yourself: press on its real spot on the map and drag the way it faces.
- **Stopping it:** STOP on the page (or B on the controller, or Space) holds every robot command until Free.
  A robot's own reflexes and its own voice orders stop it too; she cannot free a stopped robot, a person does.

## Setting up

1. Turn on Robotics. It asks to build its own environment (ROS 2 Jazzy and Nav2 from RoboStack, under two
   gigabytes, a few minutes, Linux only). Sapphire's own Python is not touched.
2. Turn on your robot's add-on and add its connection to the robot's device (the add-on's README says how).
3. Apps > Robotics > Navigator on. With no map yet, drive it through the house by hand, slowly; the map is
   drawn and saved by itself. Switch the navigator off and on once the house is mapped: go-to plans on the
   map it starts with. From then on the map is finished and is not drawn on: the robot only finds itself on
   it. "Drawing on the map" on the page turns drawing back on, to add a room or mend a part.

A robot's map and places are in `user/robotics/<device>/` (`house.npz`; `house.before.npz` is the map as the
last start found it).

## For a new robot

An add-on plugin: `"requires_plugins": ["robotics"]`, a device driver whose three functions are
`plugins.robotics.drive`'s (see the JetAuto add-on's `device_driver.py`, twenty lines), and in its manifest

    "robotics": {"bodies": [{"driver": "<its driver id>", "radius": 0.24, "lidar_ahead": 0.095, "back": 0,
                             "top": 0.25, "link_port": 8765, "battery_cells": 3, "wheel_span": 0.2}]}

`radius` (m) is the circle around the robot's own centre that covers it, `lidar_ahead` (m) how far its lidar
sits ahead of that centre, `back` its reverse as a share of its top speed (0 = never backs up), `top` the
fastest the navigator drives it, `wheel_span` (m) half of wheelbase plus track on a body whose wheels slide it
sideways (leave it out on one that cannot: it is then not offered the gestures that slide). The robot itself speaks the link (`nav/hub.py` holds
it): one TCP connection, a hello that states its own full-scale speeds, lidar turns up, `v X Y W` down, and
its reflexes on board. A body may lock its link: its hello then carries `"lock"`, a number, and the hub answers
`auth` with HMAC-SHA256 of it under the body's key, which the add-on's connection holds as a secret field
named `link_key`. The JetAuto's `car/conduit.py` is the reference.

## Third-party pieces

The plugin is part of Sapphire and under its licence (AGPL-3.0). Two files in `nav/` are Nav2's own, changed
for this plugin, and stay under Nav2's Apache 2.0: `nav2.yaml` (Nav2's example settings) and `go_to.xml`
(Nav2's "navigate to pose with replanning and recovery" tree, two recoveries taken out). Each says at its top
where it came from and what was changed. ROS 2, Nav2 and the packages of RoboStack and conda-forge are not in
this folder: they are downloaded on your computer when the environment is built, each under its maker's
licence. Read them at the source. What the plugin starts is Apache 2.0, BSD or MIT. The environment names only
the Nav2 packages it starts (not Nav2's whole bringup, which brings simulators and more with it); like any
Linux environment it also holds system libraries under the LGPL and the GPL.

ROS is a trademark of Open Source Robotics Foundation, Inc. Nav2 is Open Navigation's project. This plugin
uses both and is endorsed by neither.
