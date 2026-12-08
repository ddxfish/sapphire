# core/plugins/telegram/routes/auth.py — Multi-step Telethon auth + account management
#
# Auth flow: start_auth(phone) → Telegram sends code → submit_code(code) → done
# If 2FA enabled: submit_code returns needs_2fa → submit_2fa(password) → done
#
# Route handlers receive kwargs from plugin dispatcher:
#   body={}, settings={}, query={}, request=Request, plus path_params as keys

import asyncio
import json
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

from core.paths import PLUGIN_STATE_DIR

SESSION_DIR = PLUGIN_STATE_DIR / "telegram_sessions"
_STORE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,80}")

# Pending auth state: {account_name: {client, phone_hash}}
_pending_auth = {}


def _get_settings():
    from core.plugin_loader import plugin_loader
    return plugin_loader.get_plugin_settings("telegram")


def _get_state():
    from core.plugin_loader import plugin_loader
    return plugin_loader.get_plugin_state("telegram")


def _taken(account_name):
    """A message when the name already belongs to an account (a saved bot or
    client, or a session file), else ''. Adding under a taken name used to go
    ahead: the new login replaced the first account's token or session, and a
    bot token Telegram refused DELETED the first account's session file on
    the way out. Replacing an account is Remove, then Add."""
    if account_name in (_get_state().get("accounts", {}) or {}) or (SESSION_DIR / f"{account_name}.session").exists():
        return (f"An account named '{account_name}' already exists. "
                "Remove it first, or pick another name.")
    # A bot's token lives in the encrypted store under the account's name,
    # and that store is one for every Sapphire under this OS user. A token
    # already there under this name is not this install's to write over.
    try:
        from core.credentials_manager import credentials
        if credentials.get_plugin_account("telegram", account_name):
            return (f"The encrypted store already holds a bot token under the name '{account_name}' "
                    "(another Sapphire on this computer may be using it). Pick another name.")
    except Exception:
        pass
    return ""


async def list_accounts(**kwargs):
    """GET /api/plugin/telegram/accounts — list all accounts."""
    SESSION_DIR.mkdir(parents=True, exist_ok=True)

    state = _get_state()
    accounts_meta = state.get("accounts", {})

    # Collect account names from session files + metadata (bots may lack session files)
    account_names = set()
    for session_file in SESSION_DIR.glob("*.session"):
        name = session_file.stem
        if not name.startswith("_"):
            account_names.add(name)
    for name, meta in accounts_meta.items():
        if meta.get("type") == "bot":
            account_names.add(name)

    accounts = []
    for name in sorted(account_names):
        meta = accounts_meta.get(name, {})
        from plugins.telegram.daemon import list_connected
        acct_type = meta.get("type", "client")
        accounts.append({
            "name": name,
            "value": name,  # for dynamic select compatibility
            "label": meta.get("display_name", name),
            "phone": meta.get("phone", ""),
            "username": meta.get("username", ""),
            "connected": name in list_connected(),
            "type": acct_type,
        })

    return {"accounts": accounts}


async def start_bot_auth(**kwargs):
    """POST /api/plugin/telegram/accounts/bot — add a bot account via token."""
    body = kwargs.get("body", {})
    bot_token = body.get("bot_token", "").strip()
    account_name = body.get("account_name", "").strip()

    if not bot_token:
        return {"error": "Bot token required (get one from @BotFather)"}
    if not account_name:
        return {"error": "Account name required"}

    account_name = "".join(c for c in account_name if c.isalnum() or c in "-_").lower()
    if not account_name:
        return {"error": "Invalid account name"}
    # A bot's token is kept in the encrypted store under the account's name,
    # and the store takes plain names only.
    if not _STORE_NAME.fullmatch(account_name):
        return {"error": "A bot's account name is plain letters and digits, with - or _ inside (no accents, and it "
                         "starts with a letter or digit)."}

    settings = _get_settings()
    api_id = settings.get("api_id", "")
    api_hash = settings.get("api_hash", "")
    if not api_id or not api_hash:
        return {"error": "API ID and API Hash must be configured in plugin settings first"}

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    taken = _taken(account_name)
    if taken:
        return {"error": taken}

    client = None
    stored = False              # did THIS attempt put a token in the store?
    try:
        from telethon import TelegramClient

        session_path = str(SESSION_DIR / account_name)
        client = TelegramClient(session_path, int(api_id), api_hash)
        await client.start(bot_token=bot_token)
        me = await client.get_me()
        await client.disconnect()

        # The token goes to the encrypted store, never into the plugin's
        # state (that file is in user/, and so in every backup). Not stored =
        # not added: the daemon could not start this bot after a restart.
        from core import plugin_settings
        if not plugin_settings.keep_account_secret("telegram", account_name, "bot_token", bot_token):
            raise RuntimeError("The bot token could not be saved to the encrypted store, so the bot was not added.")
        stored = True

        # Save account metadata atomically
        state = _get_state()
        new_account = {
            "type": "bot",
            "username": me.username or "",
            "display_name": me.first_name or account_name,
            "user_id": me.id,
        }
        def _add(accts):
            accts = dict(accts or {})
            accts[account_name] = new_account
            return accts
        state.update_with_lock("accounts", _add, default={})

        logger.info(f"[TELEGRAM] Bot '{account_name}' authenticated as @{me.username or me.first_name}")
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "telegram", "action": "added", "name": account_name})

        # Hot-connect to running daemon
        try:
            from plugins.telegram.daemon import _loop, _connect_single
            if _loop and _loop.is_running():
                import asyncio
                asyncio.run_coroutine_threadsafe(_connect_single(account_name), _loop)
        except Exception:
            pass

        return {
            "status": "authenticated",
            "account_name": account_name,
            "username": me.username or "",
            "display_name": me.first_name or account_name,
            "type": "bot",
        }

    except Exception as e:
        logger.error(f"[TELEGRAM] Bot auth failed: {e}")
        # Clean up the session this attempt made (the name was free: see _taken).
        # Closed first: on Windows an open session file cannot be removed, and
        # the file left behind would hold the name against the next try.
        if client is not None:
            for close in (client.disconnect, lambda: client.session.close()):
                try:
                    done = close()
                    if asyncio.iscoroutine(done):
                        await done
                except Exception:
                    pass
        session_file = SESSION_DIR / f"{account_name}.session"
        if session_file.exists():
            try:
                session_file.unlink()
            except Exception:
                pass
        if stored:              # only what this attempt stored: never a token that was there before it
            try:
                from core import plugin_settings
                plugin_settings.drop_account("telegram", account_name)
            except Exception:
                pass
        return {"error": str(e)}


async def start_auth(**kwargs):
    """POST /api/plugin/telegram/accounts — start auth with phone number."""
    body = kwargs.get("body", {})
    phone = body.get("phone", "").strip()
    account_name = body.get("account_name", "").strip()

    if not phone:
        return {"error": "Phone number required"}
    if not account_name:
        return {"error": "Account name required"}

    # Sanitize account name
    account_name = "".join(c for c in account_name if c.isalnum() or c in "-_").lower()
    if not account_name:
        return {"error": "Invalid account name"}

    settings = _get_settings()
    api_id = settings.get("api_id", "")
    api_hash = settings.get("api_hash", "")
    if not api_id or not api_hash:
        return {"error": "API ID and API Hash must be configured in plugin settings first"}

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    taken = _taken(account_name)
    if taken:
        return {"error": taken}

    try:
        from telethon import TelegramClient

        session_path = str(SESSION_DIR / f"_{account_name}")  # temp session with _ prefix
        client = TelegramClient(session_path, int(api_id), api_hash)
        await client.connect()

        result = await client.send_code_request(phone)
        _pending_auth[account_name] = {
            "client": client,
            "phone": phone,
            "phone_hash": result.phone_code_hash,
        }

        logger.info(f"[TELEGRAM] Auth code sent to {phone} for account '{account_name}'")
        return {"status": "code_sent", "account_name": account_name}

    except Exception as e:
        logger.error(f"[TELEGRAM] Auth start failed: {e}")
        return {"error": str(e)}


async def submit_code(**kwargs):
    """POST /api/plugin/telegram/auth/code — submit the verification code."""
    body = kwargs.get("body", {})
    account_name = body.get("account_name", "").strip()
    code = body.get("code", "").strip()

    if not account_name or not code:
        return {"error": "Account name and code required"}

    pending = _pending_auth.get(account_name)
    if not pending:
        return {"error": "No pending auth for this account. Start auth first."}

    client = pending["client"]
    phone = pending["phone"]
    phone_hash = pending["phone_hash"]

    try:
        await client.sign_in(phone, code, phone_code_hash=phone_hash)
        return await _finalize_auth(account_name, client, phone)

    except Exception as e:
        err_str = str(e).lower()
        if "two-steps verification" in err_str or "2fa" in err_str or "password" in err_str:
            logger.info(f"[TELEGRAM] Account '{account_name}' requires 2FA")
            return {"status": "needs_2fa", "account_name": account_name}
        else:
            _cleanup_pending(account_name)
            logger.error(f"[TELEGRAM] Code verification failed: {e}")
            return {"error": str(e)}


async def submit_2fa(**kwargs):
    """POST /api/plugin/telegram/auth/2fa — submit 2FA password."""
    body = kwargs.get("body", {})
    account_name = body.get("account_name", "").strip()
    password = body.get("password", "")

    if not account_name or not password:
        return {"error": "Account name and password required"}

    pending = _pending_auth.get(account_name)
    if not pending:
        return {"error": "No pending auth for this account"}

    client = pending["client"]
    phone = pending["phone"]

    try:
        await client.sign_in(password=password)
        return await _finalize_auth(account_name, client, phone)

    except Exception as e:
        _cleanup_pending(account_name)
        logger.error(f"[TELEGRAM] 2FA failed: {e}")
        return {"error": str(e)}


async def delete_account(**kwargs):
    """DELETE /api/plugin/telegram/accounts/{name} — remove an account."""
    account_name = kwargs.get("name", "")
    if not account_name:
        return {"error": "Account name required"}

    # Disconnect if running
    from plugins.telegram.daemon import get_client, _clients
    client = get_client(account_name)
    if client:
        try:
            await client.disconnect()
        except Exception:
            pass
        # disconnect() does not close the SQLite session file — on Windows
        # the open handle would make the unlink below raise PermissionError.
        try:
            client.session.close()
        except Exception:
            pass
        _clients.pop(account_name, None)

    # Remove session file (best-effort: a locked file must not block the
    # metadata removal — the account still deletes, the file orphans)
    session_path = SESSION_DIR / f"{account_name}.session"
    try:
        if session_path.exists():
            session_path.unlink()
    except OSError as e:
        logger.warning(f"[TELEGRAM] Could not remove session file {session_path}: {e}")

    # Its token leaves the encrypted store with it. Not when this account
    # still carries its own token in the plugin's state: the one in the store
    # under this name is then another Sapphire's (the move refused to write
    # over it), and is not this account's to remove.
    state = _get_state()
    own = ((state.get("accounts", {}) or {}).get(account_name) or {}).get("bot_token")
    if not (isinstance(own, str) and own.strip()):
        from core import plugin_settings
        if not plugin_settings.drop_account("telegram", account_name):
            logger.warning(f"[TELEGRAM] The stored token of '{account_name}' could not be removed from the encrypted store")

    # Remove metadata atomically
    def _remove(accts):
        accts = dict(accts or {})
        accts.pop(account_name, None)
        return accts
    state.update_with_lock("accounts", _remove, default={})

    logger.info(f"[TELEGRAM] Deleted account '{account_name}'")
    from core.event_bus import publish, Events
    publish(Events.SCOPE_CHANGED, {"kind": "telegram", "action": "deleted", "name": account_name})
    return {"status": "deleted", "account_name": account_name}


# ── Helpers ──

async def _finalize_auth(account_name, client, phone):
    """Move temp session to permanent, save metadata, clean up."""
    import shutil

    taken = _taken(account_name)        # taken while the code was on its way (another tab added it)
    if taken:
        _cleanup_pending(account_name)
        return {"error": taken}
    me = await client.get_me()
    await client.disconnect()
    # Close the SQLite session file before moving it — a live handle makes
    # shutil.move truncate/fail on Windows.
    try:
        client.session.close()
    except Exception:
        pass

    # Move temp session to permanent
    temp_path = SESSION_DIR / f"_{account_name}.session"
    perm_path = SESSION_DIR / f"{account_name}.session"
    if temp_path.exists():
        shutil.move(str(temp_path), str(perm_path))

    # Save account metadata atomically
    state = _get_state()
    new_account = {
        "type": "client",
        "phone": phone,
        "username": me.username or "",
        "display_name": me.first_name or account_name,
        "user_id": me.id,
    }
    def _add(accts):
        accts = dict(accts or {})
        accts[account_name] = new_account
        return accts
    state.update_with_lock("accounts", _add, default={})

    # Clean up pending auth
    _pending_auth.pop(account_name, None)

    logger.info(f"[TELEGRAM] Account '{account_name}' authenticated as @{me.username or me.first_name}")
    from core.event_bus import publish, Events
    publish(Events.SCOPE_CHANGED, {"kind": "telegram", "action": "added", "name": account_name})

    # Try to connect in the running daemon
    try:
        from plugins.telegram.daemon import _loop, _connect_single
        if _loop and _loop.is_running():
            asyncio.run_coroutine_threadsafe(_connect_single(account_name), _loop)
    except Exception:
        pass  # daemon not running, will connect on next restart

    return {
        "status": "authenticated",
        "account_name": account_name,
        "username": me.username or "",
        "display_name": me.first_name or account_name,
    }


def _cleanup_pending(account_name):
    """Clean up a failed auth attempt."""
    pending = _pending_auth.pop(account_name, None)
    if pending:
        client = pending.get("client")
        if client:
            try:
                asyncio.ensure_future(client.disconnect())
            except Exception:
                pass
    # Remove temp session
    temp_path = SESSION_DIR / f"_{account_name}.session"
    if temp_path.exists():
        try:
            temp_path.unlink()
        except Exception:
            pass
