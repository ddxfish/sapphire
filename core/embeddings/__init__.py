# core/embeddings.py
# Pluggable embedding provider — local ONNX or remote API (same Nomic model)

import logging
import os
import sys
import threading
import time

import numpy as np
import requests

from core import net
import config
from core import paths

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = 'nomic-ai/nomic-embed-text-v1.5'
EMBEDDING_ONNX_FILE = 'onnx/model_quantized.onnx'

# Pin a HuggingFace model revision for reproducibility. Default None = latest,
# which is the historical behavior. Setting this to a specific commit SHA
# locks the vector space — if upstream republishes the model, embeddings
# from that point forward won't drift. Users who want pinning set this via
# config.EMBEDDING_MODEL_REVISION.
EMBEDDING_MODEL_REVISION = getattr(config, 'EMBEDDING_MODEL_REVISION', None)

# Windows MAX_PATH redirect of HF_HOME lives in sapphire.py's env block now —
# it has to be in place before the TTS server is spawned, and this module is
# only imported once the memory plugin loads (2026-09-20).


class LocalEmbedder:
    """Lazy-loaded nomic-embed-text-v1.5 via ONNX runtime."""

    # Stable identifier stamped onto stored vectors. Read-path filters by this.
    # Change = everything previously written by this provider becomes invalid
    # until re-embedded, so don't rename casually.
    PROVIDER_ID = 'local:nomic-embed-text-v1.5'
    # Advertised dimension — actual stamped dim on write is derived from the
    # returned vector, this is for contract-checks at register time.
    DIMENSION = 768

    def __init__(self):
        self.session = None
        self.tokenizer = None
        self.input_names = None

    @property
    def provider_id(self):
        return self.PROVIDER_ID

    @property
    def dimension(self):
        return self.DIMENSION

    # Stored so the UI/status endpoints can explain silent fallbacks to users
    # ("embeddings disabled because onnxruntime is missing" vs "because the
    # model download failed"). Cleared on successful load.
    load_error: str | None = None
    # A load that failed is not tried again before this (time.monotonic()):
    # every embed() used to walk into the same dead download, one stalled
    # memory save after another. A new embedder (a provider re-pick) starts at 0.
    RETRY_S = 300
    _retry_at = 0.0

    def _load(self):
        if self.session is not None or time.monotonic() < self._retry_at:
            return
        # Import deps first so a missing native lib (e.g. onnxruntime DLL on
        # Windows without VC++ redist) surfaces distinctly from a model fetch
        # failure. Previous behavior swallowed both as the same generic
        # "Failed to load embedding model" — scout finding #16.
        try:
            import onnxruntime as ort
        except ImportError as e:
            self.load_error = (
                f"onnxruntime import failed: {e}. "
                "Install with `pip install onnxruntime` (Windows users: also install "
                "the Microsoft Visual C++ 2019 Redistributable)."
            )
            logger.error(f"Embedding load: {self.load_error}")
            self.session = None
            return
        try:
            from transformers import AutoTokenizer
        except ImportError as e:
            self.load_error = f"transformers import failed: {e}. Install with `pip install transformers`."
            logger.error(f"Embedding load: {self.load_error}")
            self.session = None
            return
        try:
            from huggingface_hub import hf_hub_download
        except ImportError as e:
            self.load_error = f"huggingface_hub import failed: {e}. Install with `pip install huggingface_hub`."
            logger.error(f"Embedding load: {self.load_error}")
            self.session = None
            return

        # Model fetch + session init. Separate try so its failure has its
        # own message, not conflated with import errors above.
        rev = EMBEDDING_MODEL_REVISION  # None = latest
        try:
            try:
                self.tokenizer = AutoTokenizer.from_pretrained(
                    EMBEDDING_MODEL, trust_remote_code=True, local_files_only=True,
                    revision=rev,
                )
                model_path = hf_hub_download(
                    EMBEDDING_MODEL, EMBEDDING_ONNX_FILE, local_files_only=True,
                    revision=rev,
                )
            except Exception:
                logger.info(
                    f"Downloading embedding model: {EMBEDDING_MODEL}"
                    + (f" @ revision {rev}" if rev else "")
                )
                # One progress row in the notification center (core/notify.py);
                # the tokenizer is small and rides transformers' own fetch. The
                # model comes through the download door (core/hf_fetch.py): the
                # same repo, file and revision, so the same file in the same
                # cache, but a path that stops moving is ended, the other one
                # tried, and a failure says why.
                from core import hf_fetch
                from core.notify import progress
                with progress(f"Downloading the embedding model ({EMBEDDING_MODEL})", source='core',
                              go={'view': 'settings', 'tab': 'embedding'}, key='embedding-model',
                              done_title='Embedding model ready',
                              failed_title='Embedding model download failed') as p:
                    self.tokenizer = AutoTokenizer.from_pretrained(
                        EMBEDDING_MODEL, trust_remote_code=True, revision=rev,
                    )
                    model_path = hf_fetch.fetch(EMBEDDING_MODEL, files=[EMBEDDING_ONNX_FILE],
                                                revision=rev, handle=p)[0]

            self.session = ort.InferenceSession(model_path, providers=['CPUExecutionProvider'])
            self.input_names = [i.name for i in self.session.get_inputs()]
            self.load_error = None
            rev_note = f" (revision pinned: {rev})" if rev else " (revision: latest)"
            logger.info(f"Embedding model loaded: {EMBEDDING_MODEL} (quantized ONNX){rev_note}")
        except Exception as e:
            self.load_error = f"Model fetch/load failed: {e}"
            logger.error(f"Embedding load: {self.load_error}")
            self.session = None
            self._retry_at = time.monotonic() + self.RETRY_S

    def embed(self, texts, prefix='search_document'):
        self._load()
        if self.session is None:
            return None
        try:
            prefixed = [f'{prefix}: {t}' for t in texts]
            encoded = self.tokenizer(prefixed, return_tensors='np', padding=True,
                                     truncation=True, max_length=512)
            inputs = {k: v for k, v in encoded.items() if k in self.input_names}
            if 'token_type_ids' not in inputs:
                inputs['token_type_ids'] = np.zeros_like(inputs['input_ids'])

            outputs = self.session.run(None, inputs)
            embeddings = outputs[0]
            mask = encoded['attention_mask']
            masked = embeddings * mask[:, :, np.newaxis]
            pooled = masked.sum(axis=1) / mask.sum(axis=1, keepdims=True)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            norms[norms == 0] = 1
            return (pooled / norms).astype(np.float32)
        except Exception as e:
            logger.error(f"Embedding failed: {e}")
            return None

    @property
    def available(self):
        self._load()
        return self.session is not None


def _private_turn_refuses(url) -> bool:
    """A private chat's words never go to an embedder off this machine or its
    LAN (Krem, hunt 21): this turn is private and the embedder is not near.
    The caller gets None - the row saves unembedded, search falls back to
    keywords - exactly as for an embedder that is down."""
    try:
        from core.chat.function_manager import scope_private
        if not scope_private.get():
            return False
        from core.chat.llm_providers.openai_compat import near_host
        if near_host(url):
            return False
    except Exception:
        return True                     # can't tell: fail closed
    logger.info("[embedding] private turn: remote embedder skipped")
    return True


# ── kept near: the row remembers its text was held back ──
#
# A private turn's text is not sent to an embedder off this machine and its
# network; the embed gives None and the row is stored with no vector. That
# row then looked exactly like one saved while the embedder was down, and
# every deferred job (the stores' backfills, the re-embed after a swap) sent
# such rows to whatever embedder was active, outside any turn (isolation hunt
# E1, 2026-11-23). So the row says so, in the column every store already has:
# `embedding_provider = KEPT_NEAR`, vector and dim NULL. Readers lose nothing
# (vector search needs a vector; keyword search finds the row). Every job
# that embeds outside a turn leaves KEPT_NEAR rows alone while the active
# embedder is far, and a local or LAN embedder embeds them, the stamp
# replaced by its own.

KEPT_NEAR = 'kept-near'


def far(embedder) -> bool:
    """Does text sent to this embedder leave this machine and its network?
    The built-in local and null ones never; a remote one by its address;
    anything else by what it says (`is_far`, set from a plugin provider's
    is_local at registration). One that does not say counts as far."""
    if embedder is None or isinstance(embedder, (LocalEmbedder, NullEmbedder)):
        return False
    said = getattr(embedder, 'is_far', None)
    if said is None:
        return True
    try:
        return bool(said() if callable(said) else said)
    except Exception:
        return True


def kept_near(embedder) -> bool:
    """Is THIS turn's text held back from this embedder (a private turn
    meeting a far one)? Cannot tell = held back."""
    try:
        from core.chat.function_manager import scope_private
        if not scope_private.get():
            return False
    except Exception:
        return True
    return far(embedder)


def kept_stamp(embedder):
    """What a save writes in `embedding_provider` when its embed gave None:
    KEPT_NEAR if this turn's privacy is why, else None (the embedder was down
    and a backfill may embed the row later)."""
    return KEPT_NEAR if kept_near(embedder) else None


def not_kept_sql(embedder, col='embedding_provider') -> str:
    """SQL a deferred job ANDs onto its row pick: nothing while the embedder
    is near, else the KEPT_NEAR rows are left out. (IS NOT: a NULL stamp is
    not KEPT_NEAR.)"""
    return f" AND {col} IS NOT '{KEPT_NEAR}'" if far(embedder) else ''


def _far_url(url) -> bool:
    try:
        from core.chat.llm_providers.openai_compat import near_host
        return bool(url) and not near_host(url)
    except Exception:
        return True


class RemoteEmbedder:
    """OpenAI-compatible embedding API client (for Nomic via TEI, etc.)."""

    @property
    def is_far(self):
        return _far_url(self._normalize_url(getattr(config, 'EMBEDDING_API_URL', '')))

    # Remote providers don't declare dim statically — we learn it from the first
    # successful response. Provider identity is the URL itself (the real space
    # is defined by whatever model the server runs). Swapping the API URL to a
    # different model's endpoint is effectively a different provider.
    PROVIDER_ID = 'remote-api'

    def __init__(self):
        # Dimension discovered at first successful call and cached.
        self._observed_dim = None

    @property
    def provider_id(self):
        # Include URL host/path so swapping the URL is treated as a swap.
        url = getattr(config, 'EMBEDDING_API_URL', '')
        return f"{self.PROVIDER_ID}:{(url or '').strip() or 'unconfigured'}"

    @property
    def dimension(self):
        return self._observed_dim

    @staticmethod
    def _normalize_url(url):
        """Fix common URL mistakes — invisible UX."""
        from urllib.parse import urlparse, urlunparse
        url = url.strip()
        if not url:
            return ''
        if not url.startswith(('http://', 'https://')):
            url = f'http://{url}'
        parsed = urlparse(url)
        path = parsed.path.rstrip('/')
        if not path.endswith('/v1/embeddings'):
            if path.endswith('/v1'):
                path += '/embeddings'
            elif not path.endswith('/embeddings'):
                path += '/v1/embeddings'
        return urlunparse((parsed.scheme, parsed.netloc, path, '', '', ''))

    def embed(self, texts, prefix='search_document'):
        raw_url = getattr(config, 'EMBEDDING_API_URL', '')
        url = self._normalize_url(raw_url)
        if not url or _private_turn_refuses(url):
            return None
        try:
            from core.credentials_manager import credentials
            key = credentials.get_service_api_key('embedding') or getattr(config, 'EMBEDDING_API_KEY', '')
            headers = {}
            if key:
                headers['Authorization'] = f'Bearer {key}'

            prefixed = [f'{prefix}: {t}' for t in texts]
            resp = net.post(url, json={'input': prefixed, 'model': EMBEDDING_MODEL},
                            headers=headers, timeout=30.0)
            resp.raise_for_status()
            data = resp.json().get('data', [])
            if not data:
                logger.warning("Remote embedding returned empty data")
                return None
            vecs = np.array([d['embedding'] for d in data], dtype=np.float32)
            # L2-normalize (safe regardless of server behavior)
            norms = np.linalg.norm(vecs, axis=1, keepdims=True)
            norms[norms == 0] = 1
            result = (vecs / norms).astype(np.float32)
            # Cache observed dimension for provenance stamping.
            self._observed_dim = int(result.shape[-1])
            return result
        except Exception as e:
            logger.error(f"Remote embedding failed: {e}")
            return None

    @property
    def available(self):
        return bool(self._normalize_url(getattr(config, 'EMBEDDING_API_URL', '')))


class SapphireRouterEmbedder:
    """Forwards embedding requests to a Sapphire Router."""

    PROVIDER_ID = 'sapphire-router'

    def __init__(self):
        self._observed_dim = None

    @property
    def provider_id(self):
        return f"{self.PROVIDER_ID}:{self._get_url() or 'unconfigured'}"

    @property
    def dimension(self):
        return self._observed_dim

    def _get_url(self):
        import os
        url = os.environ.get('SAPPHIRE_ROUTER_URL') or getattr(config, 'SAPPHIRE_ROUTER_URL', '')
        return url.rstrip('/')

    @property
    def is_far(self):
        return _far_url(self._get_url())

    def _get_tenant_id(self):
        import os
        return os.environ.get('SAPPHIRE_TENANT_ID') or getattr(config, 'SAPPHIRE_ROUTER_TENANT_ID', '')

    def embed(self, texts, prefix='search_document'):
        url = self._get_url()
        if not url or _private_turn_refuses(url):
            return None
        try:
            headers = {'Content-Type': 'application/json'}
            tenant_id = self._get_tenant_id()
            if tenant_id:
                headers['X-Tenant-ID'] = tenant_id
            resp = net.post(
                f'{url}/v1/embeddings/embed',
                json={'texts': texts, 'prefix': prefix},
                headers=headers,
                timeout=30.0,
            )
            resp.raise_for_status()
            data = resp.json()
            if 'embeddings' in data:
                vecs = np.array(data['embeddings'], dtype=np.float32)
                # L2-normalize defensively — other core providers do, the router
                # may or may not, and cosine similarity + SIMILARITY_THRESHOLD
                # only make sense on unit vectors. Scout finding: without this,
                # mixing router-written vectors with Local/Remote-written ones
                # silently breaks ranking.
                norms = np.linalg.norm(vecs, axis=1, keepdims=True)
                norms[norms == 0] = 1
                result = (vecs / norms).astype(np.float32)
                self._observed_dim = int(result.shape[-1])
                return result
            return None
        except Exception as e:
            if isinstance(e, requests.exceptions.ConnectionError):
                logger.error(f"Sapphire Router embeddings: cannot reach router at {url}")
            else:
                logger.error(f"Sapphire Router embedding failed: {e}")
            return None

    @property
    def available(self):
        return bool(self._get_url())


class NullEmbedder:
    """Disabled — consumers fall back to FTS5/LIKE search."""

    PROVIDER_ID = 'none'
    DIMENSION = 0

    @property
    def provider_id(self):
        return self.PROVIDER_ID

    @property
    def dimension(self):
        return self.DIMENSION

    def embed(self, texts, prefix='search_document'):
        return None

    @property
    def available(self):
        return False


# ─── Registry ────────────────────────────────────────────────────────────────

from core.provider_registry import BaseProviderRegistry


def _validate_plugin_provider_class(cls, plugin_name, key):
    """Static contract check — enforced at plugin registration time.

    A well-meaning plugin author shouldn't be able to eat the user's memory
    with a sloppy embedding provider. The required contract is minimal:
      - `embed(texts, prefix)` method
      - `available` property
      - `PROVIDER_ID` stable string — stamped on every vector this provider
        writes. Missing this would mean stored vectors can't be filtered
        after a swap.
    `DIMENSION` is optional — remote providers learn dim at first call.

    Returns list of error strings; empty means OK.
    """
    errs = []
    if not callable(getattr(cls, 'embed', None)):
        errs.append("missing callable `embed(texts, prefix)` method")
    if not hasattr(cls, 'available'):
        errs.append("missing `available` property")
    pid = getattr(cls, 'PROVIDER_ID', None)
    if not pid or not isinstance(pid, str):
        errs.append(
            "missing `PROVIDER_ID` class attribute — required for plugin "
            "embedding providers. This stable string is stamped on every "
            "vector your provider writes so a future provider swap can "
            "filter out your rows cleanly. Pick a short stable identifier "
            "like 'myplugin:model-v1'."
        )
    return errs


def _canary_embed(instance):
    """Runtime check on an instance. Runs once when a plugin-backed provider
    is instantiated; result is cached per class. Returns (ok, message).

    A plugin provider that fails this canary is NOT usable — we fall back to
    NullEmbedder so Sapphire boots but vector search is disabled. Loud log
    so the user sees exactly what's wrong.
    """
    import numpy as _np
    if not getattr(instance, 'available', False):
        # A provider that reports unavailable is a legal state (e.g. API URL
        # not configured). Don't fail — NullEmbedder-equivalent behavior.
        return True, "provider reports unavailable, skipping canary"
    try:
        out = instance.embed(['canary check'], prefix='search_document')
    except Exception as e:
        return False, f"embed() raised: {type(e).__name__}: {e}"
    if out is None:
        # None = transient failure, not a contract break. Allow — next call retries.
        return True, "embed() returned None at canary (transient); contract OK"
    try:
        out = _np.asarray(out)
    except Exception as e:
        return False, f"embed() returned unconvertible type {type(out).__name__}: {e}"
    if out.ndim != 2 or out.shape[0] != 1:
        return False, f"embed() returned shape {out.shape}, expected (1, D)"
    if out.dtype != _np.float32:
        return False, (
            f"embed() returned dtype {out.dtype}, expected float32. "
            f"Plugin authors: call `.astype(np.float32)` on your output."
        )
    if not _np.all(_np.isfinite(out)):
        return False, "embed() returned non-finite values (NaN or Inf)"
    # Unit-vector check. Hard fail outside 0.90–1.10 (blatantly non-normalized).
    # Warn-but-accept in the 0.90-0.95 / 1.05-1.10 drift band — a provider that
    # normalizes in float32 after a sum-pool on short inputs can legitimately
    # produce 0.9499 from accumulated FP error, and the old ±5% window would
    # reject it silently (fall back to NullEmbedder, vector search dies). The
    # drift-band warning gives plugin authors a visible signal to tighten
    # their normalization before bounds drift further. Scout #17 — 2026-04-20.
    norm = float(_np.linalg.norm(out[0]))
    if not (0.90 < norm < 1.10):
        return False, (
            f"embed() returned non-normalized vector (L2 norm = {norm:.3f}). "
            f"Expected unit-length. Normalize with `v / np.linalg.norm(v)` "
            f"before returning — cosine-similarity search assumes unit vectors."
        )
    if not (0.95 <= norm <= 1.05):
        # Drift band — accept, but nudge the plugin author.
        logger.warning(
            f"[embedding] Canary norm = {norm:.4f} is in the drift band (0.90-0.95 "
            f"or 1.05-1.10). Provider accepted, but your normalization is close to "
            f"failing the {type(instance).__name__} canary. Consider tightening "
            f"(e.g. `v / np.linalg.norm(v).astype(np.float32)`) before it drifts further."
        )
    return True, "ok"


# Cache canary result per plugin provider class.
#
# Key is `(module_name, qualname)` — stable across plugin reload and safe
# against CPython GC id-reuse. Scout finding #11 (2026-04-20): the previous
# `id(cls)` key meant a class that got GC'd could have its id reused by a
# new class, which would then silently inherit the prior's canary result —
# cached "ok" → bad vectors never re-validated; cached "fail" → legit
# provider rejected without warning. Module+qualname avoids both.
_plugin_canary_cache = {}


def _canary_cache_key(cls):
    """Stable cache key for a provider class. See _plugin_canary_cache."""
    return (getattr(cls, '__module__', ''), getattr(cls, '__qualname__', cls.__name__))


class EmbeddingRegistry(BaseProviderRegistry):
    """Embedding provider registry — core + plugin providers."""

    def __init__(self):
        super().__init__('embedding', 'EMBEDDING_PROVIDER')
        self.register_core('local', LocalEmbedder, 'Local (Nomic)', is_local=True,
                           description='Nomic on your CPU, free. One model download, then memory search works offline.')
        self.register_core('api', RemoteEmbedder, 'Remote (Nomic API)', is_local=False,
                           description='A Nomic server you point at. Sends the text of memories there.')
        # sapphire_router is surfaced in the Settings UI — must be registered here
        # too or selecting it silently falls through to NullEmbedder and every
        # save lands with embedding=NULL. Scout finding, active bug pre-fix.
        self.register_core('sapphire_router', SapphireRouterEmbedder, 'Sapphire Router', is_local=False,
                           description='The managed cloud embedder.')
        self.register_core('none', NullEmbedder, 'None (disabled)', is_local=True,
                           description='Text search only; memories still save.')

    def register_plugin(self, key, provider_class, display_name, plugin_name, **metadata):
        """Plugin registers a custom provider. Runs static contract validation
        before accepting the registration — a plugin with a broken provider
        class is refused outright rather than left to cause data corruption
        later."""
        errs = _validate_plugin_provider_class(provider_class, plugin_name, key)
        if errs:
            logger.error(
                f"[embedding] Plugin '{plugin_name}' provider '{key}' failed contract: "
                + "; ".join(errs)
            )
            return  # Do not register — user will see provider missing from UI
        return super().register_plugin(key, provider_class, display_name, plugin_name, **metadata)

    def unregister_plugin(self, plugin_name):
        """When a plugin unloads, also swap the active embedder away from
        any provider the plugin owned. Without this, the singleton keeps an
        instance of a now-unloaded class alive — future calls crash on
        reference to a GC'd class object, or worse, keep working with stale
        code. Scout finding #15."""
        # Discover classes owned by this plugin before super removes them.
        # Track BOTH id() (for the active-instance check below — type()
        # returns the real class object) AND the stable module+qualname key
        # used by the canary cache. Scout finding #11: can't use id() as the
        # canary key because of GC id-reuse hazards.
        with self._lock:
            owned_classes = [v.get('class') for k, v in self._plugins.items()
                             if v.get('plugin_name') == plugin_name and v.get('class')]
        owned_class_ids = {id(c) for c in owned_classes}
        owned_canary_keys = {_canary_cache_key(c) for c in owned_classes}
        # If the active singleton is an instance of an owned class, reset it.
        # FTS still works on all rows; vector search will resume once the user
        # picks another provider — far better than letting a dead class sit.
        try:
            global _embedder
            if _embedder is not None and id(type(_embedder)) in owned_class_ids:
                logger.info(
                    f"[embedding] Plugin '{plugin_name}' unloading while its "
                    f"provider was active — switching to 'none'."
                )
                switch_embedding_provider('none')
        except Exception as e:
            logger.debug(f"unregister_plugin active-swap failed: {e}")
        # Clear canary cache for these classes so a reload validates fresh.
        try:
            for ck in owned_canary_keys:
                _plugin_canary_cache.pop(ck, None)
        except Exception:
            pass
        return super().unregister_plugin(plugin_name)

    def create(self, key, **kwargs):
        entry = self._core.get(key) or self._plugins.get(key)
        if not entry:
            if key and key != 'none':
                logger.warning(f"[embedding] Unknown provider '{key}', falling back to null")
            entry = self._core.get('none')
            if not entry:
                return None
        cls = entry['class']
        is_plugin = key in self._plugins
        try:
            instance = cls()
        except Exception as e:
            logger.error(f"[embedding] Failed to create '{key}': {e}")
            return NullEmbedder()

        # Plugin providers go through a runtime canary — validates they actually
        # produce sane vectors. Core providers are trusted (tested in-repo).
        # Result cached per class so we only pay this cost once per process.
        if is_plugin:
            ck = _canary_cache_key(cls)
            cached = _plugin_canary_cache.get(ck)
            if cached is None:
                ok, msg = _canary_embed(instance)
                _plugin_canary_cache[ck] = (ok, msg)
                if ok:
                    logger.info(f"[embedding] Plugin '{key}' canary passed: {msg}")
                else:
                    logger.error(
                        f"[embedding] Plugin '{key}' failed canary — disabling. "
                        f"Reason: {msg}"
                    )
                    return NullEmbedder()
            elif not cached[0]:
                logger.debug(f"[embedding] Plugin '{key}' canary previously failed — using null")
                return NullEmbedder()
            if not _gate_plugin_embedder(instance, key, bool(entry.get('is_local', False))):
                return NullEmbedder()
        return instance


def _gate_plugin_embedder(instance, key, is_local) -> bool:
    """A plugin's embedder gets the same private-turn gate the built-in
    remote ones carry inside their own embed(): only those two checked, so a
    plugin's cloud embedder was handed a private chat's text. Set on the
    INSTANCE (its class stays the plugin's: unregister_plugin finds the
    active embedder by type). Whether it is far comes from the provider's
    is_local, unless the class says so itself. False = it could not be
    gated, and an ungated embedder is not used."""
    try:
        if getattr(instance, 'is_far', None) is None:
            instance.is_far = not is_local
        inner = instance.embed

        def embed(texts, prefix='search_document'):
            if kept_near(instance):
                logger.info("[embedding] private turn: plugin embedder skipped")
                return None
            return inner(texts, prefix=prefix)
        instance.embed = embed
        return True
    except Exception as e:
        logger.error(f"[embedding] Plugin '{key}' could not be given the private-turn "
                     f"gate ({e}) — disabling it")
        return False


embedding_registry = EmbeddingRegistry()


# ─── Singleton + hot-swap ────────────────────────────────────────────────────

_embedder = None
_embedder_lock = threading.Lock()

# Remote/router embedding providers ride core.net (2026-09-01): the net
# facade classifies a LAN embedding host (single-label or private IP) onto
# the direct lane — the raw-httpx client was CIDR-blind so a LAN embedder
# rode the proxy — and net's pooled session drops on every SOCKS change,
# so flipping the proxy no longer leaves embedding traffic on the real IP
# until restart (chaos/longevity scout finding, net-facade wave 2). Pooled
# keep-alive preserves the TIME_WAIT benefit the old shared client gave.


def get_embedder():
    global _embedder
    if _embedder is None:
        with _embedder_lock:
            if _embedder is None:  # double-check after lock
                key = embedding_registry.get_active_key()
                _embedder = embedding_registry.create(key)
    return _embedder


def switch_embedding_provider(provider_name):
    global _embedder
    # Refuse to swap while a re-embed is running — mid-run provider changes
    # cause the worker to stamp rows with the OLD provider id into a DB whose
    # active provider is NEW, strictly worse than before. The re-embed worker
    # also bails on drift, but this is the authoritative interlock: don't let
    # the swap happen in the first place. Scout finding #4.
    try:
        from core.embeddings.reembed import get_status as _reembed_status
        status = _reembed_status()
        if status.get('running'):
            raise RuntimeError(
                "Cannot switch embedding provider while a re-embed is running. "
                "Cancel the re-embed first, then retry the swap."
            )
    except ImportError:
        pass  # reembed module unavailable — proceed
    with _embedder_lock:
        logger.info(f"Switching embedding provider to: {provider_name}")
        _new = embedding_registry.create(provider_name or 'none')
        if _new is None or (isinstance(_new, NullEmbedder)
                            and (provider_name or 'none') != 'none'):
            # create() launders every failure into a NullEmbedder (unknown
            # key, constructor raise, canary fail) — a silent no-vectors
            # world the Settings UI toasted as success and persisted to
            # disk, broken at every future boot (hunt 2026-09-04 S7-1:
            # the 2026-08-15 registry lie's third lane; STT/TTS callers
            # were fixed, embeddings never was). Keep the old embedder,
            # raise so both switch routes catch and report honestly.
            raise RuntimeError(
                f"Embedding provider '{provider_name}' failed to initialize "
                f"(fell back to null) — keeping the previous provider.")
        _embedder = _new
    # Reset the classic engine's backfill latches so the new provider can
    # re-embed what is missing. Only where its modules are already loaded: an
    # install that does not run classic memory has no latch, and importing the
    # plugin here ran its code on every provider switch.
    import sys as _sys
    for _name in ('plugins.memory.tools.memory_tools', 'plugins.memory.tools.knowledge_tools'):
        _mod = _sys.modules.get(_name)
        if _mod is not None and hasattr(_mod, '_backfill_done'):
            _mod._backfill_done = False


def current_provenance():
    """Return (provider_id, dimension) for the currently-active embedder.
    Either may be None if the embedder isn't usable or dim isn't known yet
    (remote providers learn dim from first successful response).

    Write paths stamp rows with this. Read paths filter by this. The pair is
    the load-bearing identity that prevents silently mixing vector spaces.
    """
    embedder = get_embedder()
    if not embedder:
        return None, None
    provider_id = getattr(embedder, 'provider_id', None)
    dim = getattr(embedder, 'dimension', None)
    return provider_id, dim


def stamp_embedding(vector, embedder):
    """Return (blob, provider_id, dim) for a vector about to be written.

    `vector` is a 1-D numpy array (a single embedding, not a batch).
    `embedder` — the specific embedder instance that produced the vector.
    **Required.** If omitted and we read `get_embedder()` here, a concurrent
    `switch_embedding_provider` between vector production and stamping would
    write the row with the NEW provider's id while the vec was produced by
    the OLD provider — stored-vector provenance corruption that's invisible
    to vector search forever. Every caller already has a reference at this
    point; pass it. Race scout #6 — 2026-04-20.

    Returned values stamp the row: use `(blob, provider_id, dim)` on INSERT.
    """
    import numpy as _np
    if vector is None:
        return None, None, None
    arr = _np.asarray(vector, dtype=_np.float32)
    if arr.ndim != 1:
        arr = arr.reshape(-1)
    provider_id = getattr(embedder, 'provider_id', None) if embedder else None
    return arr.tobytes(), provider_id, int(arr.shape[0])


def _classic_memory_on() -> bool:
    """Is classic memory this install's engine (core.plugin_loader
    classic_memory_on)? Cannot ask = no."""
    try:
        from core.plugin_loader import plugin_loader
        return plugin_loader.classic_memory_on()
    except Exception:
        return False


def integrity_report():
    """Scan all vector-storing tables and report stamp distribution.

    Used by the UI to show the user what they'd invalidate before swapping
    providers, and by the re-embed pipeline to find rows that need attention.

    Returns:
        {
            'active': {'provider': str|None, 'dim': int|None},
            'tables': {
                'memories': {
                    'total': int,              # rows with a blob
                    'matching_active': int,    # rows that current provider can search
                    'legacy_unstamped': int,   # rows with NULL provider (pre-provenance)
                    'other_stamps': int,       # rows stamped with a different provider/dim
                    'by_stamp': [{'provider': str|None, 'dim': int|None, 'count': int}]
                },
                'knowledge_entries': {...},
                'people': {...}
            }
        }
    """
    import sqlite3 as _sql
    report = {'active': {}, 'tables': {}}
    active_pid, active_dim = current_provenance()
    report['active'] = {'provider': active_pid, 'dim': active_dim}

    def _scan(open_conn_ctx, table):
        try:
            with open_conn_ctx() as conn:
                cur = conn.cursor()
                cur.execute(
                    f'SELECT embedding_provider, embedding_dim, COUNT(*) '
                    f'FROM {table} WHERE embedding IS NOT NULL '
                    f'GROUP BY embedding_provider, embedding_dim'
                )
                rows = cur.fetchall()
        except _sql.OperationalError:
            # Table or columns missing (first boot, pre-migration) — report empty.
            return {
                'total': 0, 'matching_active': 0, 'legacy_unstamped': 0,
                'other_stamps': 0, 'by_stamp': [],
            }
        total = 0
        matching = 0
        legacy = 0
        other = 0
        by_stamp = []
        for pid, dim, count in rows:
            total += count
            by_stamp.append({'provider': pid, 'dim': dim, 'count': count})
            if pid is None or dim is None:
                legacy += count
            elif active_pid and active_dim and pid == active_pid and dim == active_dim:
                matching += count
            else:
                other += count
        by_stamp.sort(key=lambda x: x['count'], reverse=True)
        return {
            'total': total,
            'matching_active': matching,
            'legacy_unstamped': legacy,
            'other_stamps': other,
            'by_stamp': by_stamp,
        }

    def _none():
        return {'total': 0, 'matching_active': 0, 'legacy_unstamped': 0, 'other_stamps': 0, 'by_stamp': []}

    # memory.db and the people table are the classic engine's: counted only
    # where classic memory is this install's engine. Asking its code on a Mind
    # Palace install created an empty memory.db and ran its integrity check
    # (which can move the file aside) on a store nothing there uses.
    classic = _classic_memory_on()
    report['tables']['memories'] = _none()
    if classic:
        try:
            from plugins.memory.tools import memory_tools as _mt
            report['tables']['memories'] = _scan(_mt._get_connection, 'memories')
        except Exception as e:
            logger.debug(f"integrity_report: memories scan failed: {e}")

    # Mind Palace's chunks, read-only on its file: the swap gate, the
    # integrity box and the re-embed count walked the classic tables only,
    # so a palace user swapped providers with no warning (hunt 2026-11-01, C3).
    try:
        from contextlib import contextmanager
        from pathlib import Path as _P
        from core.fs_utils import ro_uri
        from core.paths import PROJECT_ROOT
        _mind = paths.user('memory', 'mind.db')

        @contextmanager
        def _mind_ro():
            conn = _sql.connect(ro_uri(_mind), uri=True)
            try:
                yield conn
            finally:
                conn.close()
        if _mind.exists():
            try:
                with _mind_ro() as conn:
                    rows = conn.execute(
                        'SELECT embedding_provider, embedding_dim, COUNT(*) FROM chunks '
                        'WHERE embedding IS NOT NULL GROUP BY embedding_provider, embedding_dim').fetchall()
            except _sql.Error as e:
                # Not zeros: a store that will not open is UNCOUNTED, and the
                # swap gate must not read that as "nothing to lose" (hunt H12).
                rows = None
                report['tables']['palace_chunks'] = {
                    'total': 0, 'matching_active': 0, 'legacy_unstamped': 0,
                    'other_stamps': 0, 'by_stamp': [], 'error': str(e)}
            if rows is not None:
                t = {'total': 0, 'matching_active': 0, 'legacy_unstamped': 0, 'other_stamps': 0, 'by_stamp': []}
                for pid, dim, count in rows:
                    t['total'] += count
                    t['by_stamp'].append({'provider': pid, 'dim': dim, 'count': count})
                    if pid is None or dim is None:
                        t['legacy_unstamped'] += count
                    elif active_pid and active_dim and pid == active_pid and dim == active_dim:
                        t['matching_active'] += count
                    else:
                        t['other_stamps'] += count
                report['tables']['palace_chunks'] = t
    except Exception as e:
        logger.debug(f"integrity_report: palace scan failed: {e}")

    # knowledge_entries is core's table (core/knowledge_db.py): every chat's
    # attached documents are rows of it on every install, beside the classic
    # engine's knowledge tabs where that runs.
    report['tables']['knowledge_entries'] = _none()
    try:
        from core import knowledge_db as _kdb
        report['tables']['knowledge_entries'] = _scan(_kdb.connection, 'knowledge_entries')
    except Exception as e:
        logger.debug(f"integrity_report: knowledge scan failed: {e}")
    report['tables']['people'] = _none()
    if classic:
        try:
            from plugins.memory.tools import knowledge_tools as _kt
            report['tables']['people'] = _scan(_kt._get_connection, 'people')
        except Exception as e:
            logger.debug(f"integrity_report: people scan failed: {e}")

    return report
