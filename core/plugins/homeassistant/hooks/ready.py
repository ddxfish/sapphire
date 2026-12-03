# core/plugins/homeassistant/hooks/ready.py - the proxy bypass, and the one-time carry from 1.x
#
# plugins_ready fires after the boot scan and after any reload or toggle-on.
# Both jobs are safe to repeat.
import fnmatch
import json
import logging
import threading
from urllib.parse import urlsplit
from core import paths
from core import acting

logger = logging.getLogger(__name__)

NAME = 'homeassistant'
OLD_URL = 'http://homeassistant.local:8123'       # what 1.x used when no address was saved
_busy = threading.Lock()


def _hosts():
    """The host of every Home Assistant device: these never ride the proxy."""
    from core.devices import engine
    urls = [str((p.get('config') or {}).get('url') or '') for row in engine.rows().values()
            for p in row.get('parts', []) if p.get('driver') == NAME]
    return {h for h in (urlsplit(u).hostname for u in urls) if h}


def plugins_ready(event):
    try:
        from core.socks_proxy import register_direct_hosts
        register_direct_hosts(_hosts, owner=NAME)
    except Exception as e:
        logger.warning(f"[HA] proxy bypass not registered: {e}")
    acting.house(target=carry, name='ha-carry', daemon=True).start()     # it asks Home Assistant: never on the boot path


def _old():
    """What 1.x was set up with: {'url', 'blacklist', 'notify_service'}."""
    try:
        with open(paths.user('webui', 'plugins', 'homeassistant.json'), encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    return saved if isinstance(saved, dict) else {}


def _token():
    from core.credentials_manager import credentials
    return credentials.get_ha_token()


def _state():
    from core.plugin_loader import plugin_loader
    return plugin_loader.get_plugin_state(NAME)


def _blocked(thing, patterns):
    """The 1.x blacklist: an entity id pattern, or area:<room>."""
    for p in patterns if isinstance(patterns, list) else ():
        p = str(p).strip()
        if p.lower().startswith('area:'):
            if thing['room'].lower() == _room(p[5:]).lower():
                return True
        elif fnmatch.fnmatch(thing['id'], p):
            return True
    return False


def _room(text):
    """A room's name as core keeps it on a thing (engine._learn_things)."""
    return ' '.join(str(text or '').split())[:40]


def _new_reach(thing):
    """A thing 1.x had no tool for: a fan, a media player, a helper switch
    (input_boolean, which a house often uses to gate its automations)."""
    return thing['kind'] in ('fan', 'media') or thing['id'].startswith('input_boolean.')


def carry():
    """Once: the Home Assistant that 1.x was set up with becomes a device
    named homeassistant. What the old blacklist blocked is unticked on it, and the
    phone it notified is ticked. A thing 1.x could not reach at all starts
    unticked too: after the carry she can use what she could before, and the
    person ticks the rest. Nothing old is deleted. When Home Assistant does
    not answer, or does not list its things (or its rooms, when the blacklist
    names rooms), nothing is kept and the next start tries again: the
    blacklist cannot be carried without the list of things it blocked."""
    if not _busy.acquire(blocking=False):
        return
    try:
        from core.devices import engine
        state = _state()
        if state.get('carried') or engine.refusal():
            return
        table = engine.rows()
        half = state.get('carrying')
        if half and half in table:      # a carry that died between adding the device and its ticks: start over
            engine.remove(half)
            table = engine.rows()
        if any(p.get('driver') == NAME for row in table.values() for p in row.get('parts', [])):
            state.save('carried', True)
            return
        old, token = _old(), _token()
        if not token:
            return                      # never set up: nothing to carry
        name = next(n for n in (NAME, NAME + '-2', NAME + '-3', NAME + '-4') if n not in table)   # the name Add Device gives one too
        state.save('carrying', name)        # only a start that dies mid-carry leaves this set
        try:
            engine.add(name, 'Home Assistant', NAME, {'url': old.get('url') or OLD_URL, 'token': token})
        except Exception:
            state.delete('carrying')
            raise
        try:
            if not engine.status(name, fresh=True)['online']:
                raise engine.DeviceError('Home Assistant did not answer')
            every = engine.things(engine.get(name))
            if not every:
                raise engine.DeviceError('Home Assistant answered but did not list its things')
            blacklist = old.get('blacklist') if isinstance(old.get('blacklist'), list) else []
            if any(str(p).strip().lower().startswith('area:') for p in blacklist) and not any(t['room'] for t in every):
                raise engine.DeviceError('Home Assistant did not say which room its things are in, '
                                         'and the old blacklist names rooms')
            phone = 'notify.' + str(old.get('notify_service') or '').strip().removeprefix('notify.')
            ticks, new = {}, 0
            for t in every:
                if _blocked(t, blacklist):
                    ticks[t['id']] = False
                elif t['id'] == phone:
                    ticks[t['id']] = True
                elif _new_reach(t):
                    ticks[t['id']] = False
                    new += 1
            engine.update(name, allow=ticks)
        except Exception:
            engine.remove(name)
            state.delete('carrying')
            raise
        state.save('carried', True)
        state.delete('carrying')
        logger.info(f"[HA] the Home Assistant from before is now the device '{name}' (Settings > Devices)"
                    + (f". {new} thing(s) the old tools could not reach (fans, media players, helper switches) "
                       f"start unticked on its Things tab" if new else ''))
    except Exception as e:
        logger.warning(f"[HA] the Home Assistant from before was not carried over ({e}). Tried again at the next start.")
    finally:
        _busy.release()
