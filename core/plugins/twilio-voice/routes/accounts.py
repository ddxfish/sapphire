"""Twilio account CRUD — feeds the daemon-task account dropdown + the settings UI.

Served at /api/plugin/twilio-voice/accounts (GET list, POST save, DELETE by scope).
Accounts live in credentials_manager.twilio_accounts (sip_pass scrambled at rest).
"""
import logging

logger = logging.getLogger(__name__)


def list_accounts(credentials=None, **_):
    """GET /api/plugin/twilio-voice/accounts -> {accounts: [...]} (no secrets)."""
    if credentials is None:
        return {"accounts": []}
    return {"accounts": credentials.list_twilio_accounts()}


def save_account(body=None, credentials=None, **_):
    """POST — create/update an account.
    Body: {scope, sip_domain, sip_user, sip_pass, number?, chat?, greeting?, transport?}.
    An empty sip_pass or auth_token on update keeps the stored one. The stored
    one is never read here to be handed back: the store keeps it as it is, so
    one that cannot be decrypted is not saved as blank."""
    body = body or {}
    scope = (body.get("scope") or "").strip()
    sip_domain = (body.get("sip_domain") or "").strip()
    sip_user = (body.get("sip_user") or "").strip()
    sip_pass = (body.get("sip_pass") or "").strip()
    if not (scope and sip_domain and sip_user):
        return {"ok": False, "error": "scope, sip_domain, sip_user are required"}
    if not sip_pass:                                        # keep the stored one: there has to be one
        row = next((a for a in credentials.list_twilio_accounts() if a.get("scope") == scope), None)
        if not (row and row.get("configured")):
            return {"ok": False, "error": "sip_pass required for a new account"}
    # REST creds (outbound calling) are optional; blank auth_token keeps stored.
    auth_token = (body.get("auth_token") or "").strip()
    # (Elevation moved to the Realtime rule 2026-07-16 — the key lives in the
    # rule's trigger_config now, one config surface. Stored account keys are inert.)
    ok = credentials.set_twilio_account(
        scope, sip_domain=sip_domain, sip_user=sip_user, sip_pass=sip_pass or None,
        number=(body.get("number") or "").strip(),
        chat=(body.get("chat") or "default").strip(),
        greeting=(body.get("greeting") or "").strip(),
        account_sid=(body.get("account_sid") or "").strip(),
        auth_token=auth_token or None,
        transport=(body.get("transport") or "tls").strip(),
        call_provider=(body.get("call_provider") or "").strip(),
        call_model=(body.get("call_model") or "").strip())
    return {"ok": bool(ok)}


def delete_account(scope=None, credentials=None, **_):
    """DELETE /api/plugin/twilio-voice/accounts/{scope}."""
    if not scope:
        return {"ok": False, "error": "no scope"}
    gone = bool(credentials.delete_twilio_account(scope))
    if gone:
        _release_users(scope)
    return {"ok": gone}


def _release_users(scope):
    """Every chat, persona and task that named this account lets go: left
    pointing at the name, they were bound to the NEXT account given it."""
    try:
        from core.chat.function_manager import SCOPE_REGISTRY
        from core.chat.scope_cleanup import sweep_orphaned_scope_ref
        sweep_orphaned_scope_ref((SCOPE_REGISTRY.get('twilio') or {}).get('setting') or 'twilio_scope', scope)
    except Exception:
        pass
