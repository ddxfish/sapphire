# core/contacts.py — Contacts provider registry.
#
# A memory engine registers a get_people-shaped provider at load; consumers
# (email, twilio-voice) call get_people() and never care which engine is
# active. With no provider registered, or a provider error, the answer is
# nobody: core holds no people of its own and opens no engine's files
# (the classic engine left core in v3 rung 3I; a plugin that still runs it
# registers here like any other).
#
# Contract: list of dicts with id, name, relationship, phone, email, address,
# notes, email_whitelisted, call_whitelisted.

import logging
import threading

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_providers = {}  # plugin_name -> callable(scope) -> list[dict]


def register_provider(plugin_name: str, fn):
    with _lock:
        _providers[plugin_name] = fn
    logger.info(f"[CONTACTS] Provider registered: {plugin_name}")


def unregister_provider(plugin_name: str):
    with _lock:
        if _providers.pop(plugin_name, None):
            logger.info(f"[CONTACTS] Provider unregistered: {plugin_name}")


def get_people(scope: str = 'default') -> list:
    """People list from the active memory engine; nobody when there is none."""
    with _lock:
        providers = list(_providers.items())
    for name, fn in providers:
        try:
            return fn(scope)
        except Exception as e:
            # Fail closed: a whitelist answered from anywhere else let a stale
            # name through (migration hunt 2026-11-01, D2).
            logger.warning(f"[CONTACTS] Provider '{name}' failed ({e}); no people this call")
            return []
    return []
