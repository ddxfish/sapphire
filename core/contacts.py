# core/contacts.py — Contacts provider registry.
#
# Memory plugins register a get_people-shaped provider at load; consumers
# (email, twilio-voice) call get_people() and never care which memory system
# is active. With no provider registered (or a provider error), falls back to
# the classic knowledge store read, and only where classic memory IS the
# engine (plugin_loader.classic_memory_on, v3 rung 3): an install on another
# engine, or on none, answers nobody. It used to read the classic book
# whatever the engine, which opened the classic files on every install.
#
# Contract (classic get_people shape): list of dicts with id, name,
# relationship, phone, email, address, notes, email_whitelisted,
# call_whitelisted.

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
    """People list from the active memory system, classic fallback."""
    with _lock:
        providers = list(_providers.items())
    for name, fn in providers:
        try:
            return fn(scope)
        except Exception as e:
            # Fail closed: once an engine holds the people, the classic book
            # is history, and a whitelist answered from it let a stale name
            # through (migration hunt 2026-11-01, D2).
            logger.warning(f"[CONTACTS] Provider '{name}' failed ({e}); no people this call")
            return []
    # No engine has registered: the classic book, when classic memory IS this
    # install's engine. With no engine at all there are no people to answer
    # from (the same fail-closed rule as above), and the classic file is not
    # opened by an install that does not run it.
    from core.plugin_loader import plugin_loader
    if not plugin_loader.classic_memory_on():
        return []
    from plugins.memory.tools.knowledge_tools import get_people as classic_get_people
    return classic_get_people(scope)
