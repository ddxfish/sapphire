"""The plugin's daemon: the fleet's keeper (fleet.py). Stopping it stops every robot's navigator."""
import importlib

_fleet = None                                    # the fleet that was started: stop() ends THAT one, whatever an import would find by then


def start(plugin_loader, settings):
    global _fleet
    _fleet = importlib.import_module("plugins.robotics.fleet")
    _fleet.start(plugin_loader)


def stop():
    global _fleet
    fleet, _fleet = _fleet, None
    if fleet:
        fleet.shutdown()
