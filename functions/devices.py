# functions/devices.py - the three device tools (tmp/device-manager-plan.md)
"""
Thin doors into core/devices/engine.py.

The descriptions carry the fleet (get_tools): each device's name, where it
is, and what it can do; with ten devices or fewer the device argument is an
enum of their names. The engine asks for a rebuild (engine.retell) when a
device is added, changed or removed and when a driver registers: things a
person does. So she can go from a wish to device_action(device) in one call,
and that answer holds everything she needs for the second: status, every
action, the value each takes.

WHO IS ONLINE IS NEVER IN THIS TEXT. A tool's schema is the front of the
prompt every provider caches: one changed word there and the whole prompt,
history included, is read again at full price, in every chat that has the
tool. A pendant falling asleep did exactly that. Online and offline come
from device_list, device_status and device_action's own answers: tool
results, at the end of the prompt.

She cannot add, change, or remove a device or a premade command. Only the
Settings > Devices page can.
"""
import json
import logging

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '\U0001f39b\ufe0f'
TOOL_CATEGORY = 'devices'
AVAILABLE_FUNCTIONS = ['device_list', 'device_status', 'device_action']

TOOLS = [
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "device_list",
            "description": ("Your devices: name, online or offline, and what each can do."),
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "device_status",
            "description": "One device right now: online or offline, readings, what it can do.",
            "parameters": {
                "type": "object",
                "properties": {
                    "device": {"type": "string", "description": "From device_list"}
                },
                "required": ["device"]
            }
        }
    },
    {
        "type": "function",
        "class": "devices",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "device_action",
            "description": (
                "Use a device. device_action(device) alone shows everything it can do and the value each action "
                "takes."),
            "parameters": {
                "type": "object",
                "properties": {
                    "device": {"type": "string", "description": "From device_list"},
                    "capability": {"type": "string", "description": "e.g. ssh. On a house: the thing's own name, "
                                                                     "e.g. pole-lamp. Omit for the list."},
                    "action": {"type": "string", "description": "One word, e.g. set. Omit for the list"},
                    "value": {"type": "string", "description": "What the action takes, e.g. 40"}
                },
                "required": ["device"]
            }
        }
    },
]


FLEET_MAX = 10          # devices named in the description before "and N more"


def _fleet_line(fleet):
    """One device per clause: name, place, what it can do. Never whether it is
    online (see the note at the top)."""
    said = []
    for d in fleet[:FLEET_MAX]:
        if d.get('every'):
            said.append(f"{d['id']}: speaker say on every device that can speak, at once")
            continue
        where = f" ({d['location']})" if d['location'] else ''
        caps = ', '.join(d['caps']) or 'nothing yet'
        said.append(f"{d['id']}{where}: {caps}")
    more = f" · and {len(fleet) - FLEET_MAX} more: device_list" if len(fleet) > FLEET_MAX else ''
    return ' · '.join(said) + more


def get_tools():
    """The schemas, with the fleet in them. Falls back to the plain TOOLS on
    an install without devices, or before the engine can answer."""
    tools = json.loads(json.dumps(TOOLS))
    try:
        from core.devices import engine
        if engine.refusal():
            return tools
        fleet = engine.fleet()
    except Exception as e:
        logger.warning(f"[DEVICES] tool descriptions built without the fleet: {e}")
        return tools
    by_name = {t['function']['name']: t['function'] for t in tools}
    if fleet:
        by_name['device_action']['description'] += " Devices: " + _fleet_line(fleet) + "."
    else:
        by_name['device_action']['description'] += " No devices yet: the user adds them in Settings > Devices."
    names = [d['id'] for d in fleet]
    for tool in ('device_status', 'device_action'):
        device = by_name[tool]['parameters']['properties']['device']
        if 0 < len(names) <= engine.FLEET_ENUM:
            device['enum'] = names
            device['description'] = 'Which device'
        else:
            device['description'] = 'Device name' + (f", one of: {', '.join(names[:FLEET_MAX])}, ..." if names else '')
    return tools


def execute(function_name, arguments, config):
    a = arguments or {}
    try:
        from core.devices import engine          # on first use, never at boot
        why = engine.refusal()
        if why:
            return why, False
        if function_name == 'device_list':
            return engine.list_text()
        if function_name == 'device_status':
            if not str(a.get('device') or '').strip():
                return engine.list_text()
            return engine.status_text(a.get('device'))
        if function_name == 'device_action':
            return engine.run(a.get('device'), a.get('capability'), a.get('action'), a.get('value'))
        return f"Unknown device tool '{function_name}'.", False
    except Exception as e:
        logger.error(f"[DEVICES] {function_name} failed: {e}", exc_info=True)
        return f"{function_name} failed: {type(e).__name__}", False
