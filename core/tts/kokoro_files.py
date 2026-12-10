"""Kokoro's files: the model, its config and the voices, resolved from the
Hugging Face cache by the PARENT before the worker spawns.

The worker (tts_server.py) downloads what it lacks, but it is a subprocess
with no line to the notification center, so a first boot on a slow line
looked like "Kokoro never comes up" (user report 2026-10-20). The parent
fetches first, under one progress row, then spawns; the worker finds
everything cached. The worker keeps its own download as the fallback (a
standalone run, a file renamed upstream), so a miss here costs the progress
row, never the voice. Voices picked later download inside the worker, half
a megabyte each, with no row.
"""
import logging

from core.hf_words import why

logger = logging.getLogger(__name__)

REPO_ID = 'hexgrad/Kokoro-82M'
CONFIG_FILE = 'config.json'
MODEL_FILE = 'kokoro-v1_0.pth'      # KModel.MODEL_NAMES[REPO_ID]: the worker reads the authority, this is the pre-fetch
DEFAULT_VOICE = 'af_heart'


def voice_file(name):
    return f'voices/{name}.pt'


def missing(voices=(DEFAULT_VOICE,)):
    """The repo files not in the local cache, in download order."""
    from huggingface_hub import try_to_load_from_cache
    out = []
    for f in [CONFIG_FILE, MODEL_FILE] + [voice_file(v) for v in voices]:
        try:
            cached = try_to_load_from_cache(REPO_ID, f)
        except Exception:
            cached = None
        if not isinstance(cached, str):
            out.append(f)
    return out


last_error = None       # why the last fetch() failed, in words; None when it worked


def fetch(files):
    """Download `files` through the download door (core/hf_fetch.py), under one
    progress row in the notification center. True when they all landed; False
    (logged, last_error and the row carry the cause in words) when they did
    not. The caller then leaves the worker OFF: started anyway it tried the
    same download itself with no row, and its monitor restarted it to try
    again for as long as Sapphire ran."""
    global last_error
    last_error = None
    if not files:
        return True
    from core import hf_fetch
    from core.notify import progress
    try:
        with progress("Downloading the Kokoro voice model", source='core',
                      go={'view': 'settings', 'tab': 'tts'}, key='kokoro-model',
                      done_title='Kokoro voice model ready',
                      failed_title='Kokoro voice model download failed', words=why,
                      retry='switch:TTS_PROVIDER=kokoro') as p:
            hf_fetch.fetch(REPO_ID, files=files, handle=p)
        return True
    except Exception as e:
        last_error = why(e)
        logger.warning(f"[TTS] Kokoro files not fetched ({type(e).__name__}: {last_error}); the worker stays off")
        return False


# How long to wait before trying the download again, in seconds; the last one
# repeats. A failed download at boot used to leave Kokoro off until someone
# pressed Try again or restarted: a voice-only install (a wake word and a
# speaker, no browser) sat silent with no sign (2026-12).
RETRY_WAITS = (60, 300, 900, 1800)


def fetch_until(still_wanted, on_fail=None, sleep=None):
    """Fetch what is missing; when that fails, try again on a backoff until it
    works. still_wanted(): False ends it (the provider changed, Kokoro was
    stopped, Try again started a newer attempt). on_fail(words): told each
    time a try failed. True when everything is here, False when it was
    called off. `sleep` is for tests."""
    import time
    sleep = sleep or time.sleep
    tries = 0
    while True:
        need = missing()
        if not need or fetch(need):
            return True
        if on_fail:
            on_fail(last_error)
        wait = RETRY_WAITS[min(tries, len(RETRY_WAITS) - 1)]
        tries += 1
        logger.warning(f"Kokoro's files did not download; trying again in {wait // 60} min")
        waited = 0
        while waited < wait:
            if not still_wanted():
                return False
            step = min(2, wait - waited)
            sleep(step)
            waited += step
        if not still_wanted():
            return False
