# core/routes/decisions.py - the Decisions tab's routes (core/decisions).
#
#   GET  /api/decision/providers   the cards: core, plugin, dormant, and LLM providers with the tick
#   GET  /api/decision/status      the active engine, its stats, the cloud rate
#   POST /api/decision/test        one canned decision (and an image one) through the door
#   POST /api/decision/detect      what a server offers: the manual address or an LLM provider's
import asyncio
import struct
import time
import zlib

from fastapi import APIRouter, Depends, HTTPException, Request

from core.auth import require_browser, require_login

router = APIRouter()

TEST_STATE = "Ana is at the Tavern at one in the afternoon. She is starving. She is well rested and has plenty of gold."
TEST_Q = {'type': 'choice', 'instructions': 'Which option best meets the most urgent need of the person described?',
          'options': {'eat': 'eat a hot meal (for someone hungry)', 'drink': 'buy a drink (to unwind)',
                      'sleep': 'go home to bed (when tired)', 'work': 'work a shift (when she needs money)'}}
TEST_TIMEOUT = 60.0                # a first call may load the model


def _swatch(rgb=(30, 90, 230), n=32) -> bytes:
    """A plain PNG of one colour: the image test needs no file and no Pillow."""
    raw = b''.join(b'\x00' + bytes(rgb) * n for _ in range(n))

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', n, n, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


@router.get("/api/decision/providers")
async def decision_providers(request: Request, _=Depends(require_login)):
    from core.decisions import decision_registry
    from core.routes.settings import _providers_payload
    return _providers_payload(decision_registry, 'decision')


@router.get("/api/decision/status")
async def decision_status(request: Request, _=Depends(require_login)):
    from core.decisions import status
    return await asyncio.to_thread(status)


@router.post("/api/decision/test")
async def decision_test(request: Request, _=Depends(require_login)):
    """{provider?: key (default the active one), image?: bool}. The answer, every
    probability and the time, or the honest reason there was none."""
    from core.decisions import ask, DecisionError
    try:
        data = await request.json()
    except Exception:
        data = {}
    provider = (data or {}).get('provider') or None
    image = bool((data or {}).get('image'))

    def run():
        t0 = time.monotonic()
        if image:
            a = ask('A picture.', {'q': {'type': 'choice', 'instructions': 'What colour is the image?',
                                         'options': {'red': '', 'green': '', 'blue': ''}}},
                    images=[_swatch()], timeout=TEST_TIMEOUT, caller='settings-test', provider=provider,
                    private=False)                  # canned words, nobody's chat
            want = 'blue'
        else:
            a = ask(TEST_STATE, {'q': TEST_Q}, timeout=TEST_TIMEOUT, caller='settings-test', provider=provider,
                    private=False)
            want = 'eat'
        return a['q'], want, round((time.monotonic() - t0) * 1000)
    try:
        ans, want, ms = await asyncio.to_thread(run)
    except (DecisionError, ValueError) as e:
        return {'success': False, 'error': str(e)}
    return {'success': True, 'answer': ans, 'expected': want, 'right': ans['pick'] == want, 'ms': ms}


@router.post("/api/decision/detect")
async def decision_detect(request: Request, _=Depends(require_browser)):
    """{provider_key: an LLM provider's key} or {} for the Decisions tab's own
    address. Never a URL from the request: only addresses already saved."""
    from core.decisions.detect import detect
    try:
        data = await request.json()
    except Exception:
        data = {}
    pk = (data or {}).get('provider_key') or ''
    if pk:
        from core.chat.llm_providers.resolve import providers_config
        from core.chat.llm_providers import provider_registry
        conf = providers_config().get(pk)
        if not isinstance(conf, dict):
            raise HTTPException(status_code=404, detail=f"No LLM provider '{pk}'")
        base = conf.get('base_url') or ''
        kind = (conf.get('template') or conf.get('provider') or '').lower()
        if kind == 'gemini' and not base:
            from core.decisions.wire import GEMINI_HOST
            base = GEMINI_HOST
        key = provider_registry.get_api_key(pk, conf)
    else:
        import config
        from core.decisions import wire
        base = getattr(config, 'DECISION_API_URL', '') or ''
        key = wire.manual_key(base)[0]          # the saved key goes only to the server it was saved for
    return await asyncio.to_thread(detect, base, key)
