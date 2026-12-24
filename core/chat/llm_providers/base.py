# llm_providers/base.py
"""
Base provider interface for LLM abstraction.

All providers must implement these methods to ensure consistent behavior
across OpenAI-compatible APIs, Claude, and others.
"""

import hashlib
import json
import logging
import time
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Any, List, Optional, Generator, Callable, TypeVar

logger = logging.getLogger(__name__)

# Retry configuration
RETRY_MAX_ATTEMPTS = 3
RETRY_BASE_DELAY = 1.0  # seconds
RETRY_MAX_DELAY = 10.0  # seconds
RETRY_STATUS_CODES = {429, 529}  # Rate limit codes (429 standard, 529 Anthropic overload)

T = TypeVar('T')


def server_answered(exc: Exception) -> bool:
    """True if an API-client exception means the HOST RESPONDED with an HTTP status
    (4xx/5xx) — i.e. the server is REACHABLE even if the probed endpoint (e.g.
    /models) is broken. False for connection/DNS/timeout errors (genuinely
    unreachable). Health checks use this so a flaky side-endpoint (e.g. Fireworks'
    /models returning 500) doesn't falsely mark a working provider dead — the
    actual completion is the real source of truth. 2026-06-21."""
    try:
        import openai
        return isinstance(exc, openai.APIStatusError)
    except Exception:
        return False


# HTTP statuses that mean "this key/account is refused". A provider answering
# one of these on its probe is DEAD for fallback purposes: a refused key never
# fixes itself mid-turn, and the old any-status-is-alive verdict selected such
# a provider every turn in Auto mode while everything behind it in the order
# never ran (scout F2, 2026-09-20).
AUTH_DEAD_STATUSES = {401, 402, 403}


def http_status(exc: Exception):
    """The HTTP status an API-client exception carries, or None."""
    code = getattr(exc, 'status_code', None)
    return code if isinstance(code, int) else None


# Busy or briefly down, not dead: a real turn's own retries usually get
# through. A completion-style probe (Claude, Anthropic-compat) seeing one of
# these used to refuse a pinned chat outright (hunt 20).
TRANSIENT_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def probe_failed(provider, exc: Exception) -> bool:
    """A completion probe's verdict on its exception: True = still usable
    (a transient status), False = dead. Records why on the provider either
    way, so the words name a refused key or an empty account (health_words)
    instead of 'didn't answer'."""
    status = http_status(exc)
    provider.last_health_error = (type(exc).__name__ + (f" HTTP {status}" if status else "")
                                  + (" credit" if 'credit' in str(exc).lower() else ""))   # Anthropic: a 400
    return status in TRANSIENT_STATUSES


def retry_on_rate_limit(func: Callable[..., T], *args, **kwargs) -> T:
    """Make one call to a model, and make it again only where that is right.

    - HTTP 429 and 529 (rate limit, overloaded): up to RETRY_MAX_ATTEMPTS,
      with a growing wait.
    - A call the server never took: no connection could be made, or it
      answered 500, 502 or 503. ONCE more, after a second.
    - Never a timeout. The SDK's own retries (two by default) are off for
      this reason (max_retries=0 where each client is built): a model that
      was silent was asked three times, LLM_REQUEST_TIMEOUT apart: 12 minutes
      of "Processing" for one turn, and the same 429 retried by both layers.

    Inside a pump (call.py) the waits end when Stop is pressed, and a call
    that was hung up is never made again."""
    from .call import current
    limited, again = 0, False
    while True:
        try:
            return func(*args, **kwargs)
        except Exception as e:
            call = current()
            if call is not None and call.stopped.is_set():
                raise                                   # hung up on purpose: whatever it raised, it is not retried
            status_code = _extract_status_code(e)
            if status_code in RETRY_STATUS_CODES:
                limited += 1
                if limited >= RETRY_MAX_ATTEMPTS:
                    logger.warning(f"[RETRY] Rate limit: max retries ({RETRY_MAX_ATTEMPTS}) exhausted")
                    raise
                delay = min(RETRY_BASE_DELAY * (2 ** (limited - 1)) + random.uniform(0, 1), RETRY_MAX_DELAY)
                logger.info(f"[RETRY] Rate limited (HTTP {status_code}), attempt {limited}/{RETRY_MAX_ATTEMPTS}, "
                            f"waiting {delay:.1f}s before retry")
            elif not again and _never_taken(e, status_code):
                again, delay = True, RETRY_BASE_DELAY
                logger.info(f"[RETRY] The server did not take the call ({type(e).__name__}"
                            f"{f' HTTP {status_code}' if status_code else ''}): asked once more")
            else:
                raise
            if call is not None:
                if call.wait(delay):
                    raise
            else:
                time.sleep(delay)


def _never_taken(exception: Exception, status_code) -> bool:
    """Did this call fail before the server took it? No connection could be
    MADE (refused, unreachable, no such host), or it answered 500, 502 or 503.

    Not a timeout, under any name: the server may be at work on it, and asking
    again starts the wait over. That is 504 and 408 too (a gateway that gave
    up waiting on a server that had the call). And not a connection that was
    made and then broke ("server disconnected without sending a response", a
    read error): the server TOOK that call. A local server that fell over
    reading a long prompt would be sent the same prompt again."""
    name = type(exception).__name__.lower()
    if 'timeout' in name or 'timed out' in str(exception).lower():
        return False
    if isinstance(status_code, int):
        return status_code in (500, 502, 503)
    seen = exception
    for _ in range(8):                      # the SDK's APIConnectionError wraps the transport's own error
        if seen is None:
            break
        if type(seen).__name__ == 'ConnectError':
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _extract_status_code(exception: Exception) -> Optional[int]:
    """Extract HTTP status code from various exception types."""
    # OpenAI/Anthropic SDK exceptions
    if hasattr(exception, 'status_code'):
        return exception.status_code
    
    # httpx/requests style
    if hasattr(exception, 'response') and hasattr(exception.response, 'status_code'):
        return exception.response.status_code
    
    # Check exception message for status codes
    error_str = str(exception).lower()
    if '429' in error_str or 'rate limit' in error_str:
        return 429
    if '529' in error_str or 'overloaded' in error_str:
        return 529
    
    return None


# ── Request identity: placeholders + session affinity (2026-09-25) ───────────
# A provider's `extra_headers` (and `extra_body`) config may carry two
# placeholders, filled per request:
#   {session}  a stable id for THIS conversation — gateways key replica routing
#              and prompt-cache affinity on it (OpenCode Go rejects a request
#              without one; Fireworks reads it from the `user` body field).
#   {version}  Sapphire's version, for a self-identifying User-Agent.
# The conversation name is stamped on the provider by the ONE resolver
# (resolve.py) and hashed with the API key as salt: the wire never sees a
# chat name, and two installs never collide on 'default'. No name stamped
# (Test button, one-shot lanes) → a stable per-install id, so a gateway that
# REQUIRES the header still gets one.

def _read_version() -> str:
    try:
        return (Path(__file__).parent.parent.parent.parent / 'VERSION').read_text(encoding='utf-8').strip() or '?'
    except Exception:
        return '?'


SAPPHIRE_VERSION = _read_version()


def fill_placeholders(obj, session: str, version: str = SAPPHIRE_VERSION):
    """Substitute {session} / {version} inside string values, recursively.
    Non-strings and unknown {tokens} pass through untouched."""
    if isinstance(obj, str):
        return obj.replace('{session}', session).replace('{version}', version)
    if isinstance(obj, dict):
        return {k: fill_placeholders(v, session, version) for k, v in obj.items()}
    if isinstance(obj, list):
        return [fill_placeholders(v, session, version) for v in obj]
    return obj


@dataclass
class ToolCall:
    """Normalized tool call representation."""
    id: str
    name: str
    arguments: str  # JSON string
    # Provider-opaque data that must ride back with this call (Gemini's
    # thought_signature). Stored as-is in history; only a provider that opts
    # in (OpenAICompatProvider.REPLAYS_TOOL_EXTRA) ever sends it back.
    extra_content: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to OpenAI-style dict format (used internally)."""
        d = {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": self.arguments
            }
        }
        if self.extra_content:
            d["extra_content"] = self.extra_content
        return d


# finish reasons that mean the reply hit the token ceiling: openai-compat says
# 'length', Claude/anthropic-compat pass 'max_tokens'. openai_responses maps its
# 'incomplete' to 'length' itself (incomplete also means content filter).
LENGTH_FINISH = ('length', 'max_tokens')

# finish reasons that mean the reply was STOPPED by the provider or its safety
# check, not ended by the model: Claude 'refusal' (with stop_details: a
# category such as cyber or bio, and an explanation), openai-compat
# 'content_filter', and Gemini's own names where a gateway passes them
# through. Compared lower-case. A row that ended this way says so
# (chat_streaming._stamp_finish -> metadata.blocked, drawn by ui.js).
BLOCK_FINISH = ('refusal', 'content_filter', 'safety', 'prohibited_content', 'blocklist', 'recitation', 'spii')


def block_details(source):
    """{'category', 'explanation'} from a provider's own word on a reply it
    stopped (Claude: `stop_details` on the message, or on a stream's final
    delta), or None. Never raises: an SDK that predates the field has none."""
    try:
        d = getattr(source, 'stop_details', None)
        if d is None:
            return None
        get = d.get if isinstance(d, dict) else (lambda k: getattr(d, k, None))
        out = {k: str(get(k))[:400] for k in ('category', 'explanation') if get(k)}
        return out or None
    except Exception:
        return None


@dataclass
class LLMResponse:
    """
    Normalized LLM response that works across all providers.
    
    This is what chat.py sees - regardless of whether the underlying
    provider is OpenAI, Claude, or something else.
    """
    content: Optional[str] = None
    tool_calls: List[ToolCall] = field(default_factory=list)
    finish_reason: Optional[str] = None
    usage: Optional[Dict[str, int]] = None  # {prompt_tokens, completion_tokens, total_tokens}
    # Raw reasoning content (DeepSeek-reasoner, Fireworks reasoning models, etc.)
    # exposed separately so the assistant-with-tool_calls message dict can carry
    # `thinking` for the DeepSeek-official round-trip sanitizer to find. Without
    # this, the in-memory messages list omits `thinking`, the sanitizer never
    # emits `reasoning_content`, and the next API call after tool execution
    # fails with 400 "Missing reasoning_content field". 2026-05-14.
    thinking: Optional[str] = None
    # True when `content` is the reasoning stream substituted for an empty
    # visible answer (openai_compat's DashScope-style fallback). The web chat
    # renders it; outbound lanes (ExecutionContext) treat it as no answer.
    content_is_reasoning: bool = False
    # What the provider said about a reply it stopped (BLOCK_FINISH), when it
    # says anything: {'category', 'explanation'} (Claude's stop_details).
    finish_details: Optional[Dict[str, Any]] = None
    
    @property
    def has_tool_calls(self) -> bool:
        return len(self.tool_calls) > 0
    
    def get_tool_calls_as_dicts(self) -> List[Dict[str, Any]]:
        """Get tool calls in OpenAI dict format for history/messages."""
        return [tc.to_dict() for tc in self.tool_calls]


class BaseProvider(ABC):
    """
    Abstract base class for LLM providers.
    
    Implementations handle the specifics of each API while exposing
    a consistent interface to the rest of the application.
    """
    
    def __init__(self, llm_config: Dict[str, Any], request_timeout: float = 240.0):
        """
        Initialize provider with config.
        
        Args:
            llm_config: Dict containing base_url, api_key, model, timeout, enabled
            request_timeout: Overall request timeout
        """
        self.config = llm_config
        self.base_url = llm_config.get('base_url', '')
        self.api_key = llm_config.get('api_key', '')
        self.model = llm_config.get('model', '')
        self.health_check_timeout = llm_config.get('timeout', 3.0)
        self.last_health_error = ''      # why the last health_check said no, for Auto's trail
        self.no_model = ''              # ensure_model's words when the server has none to offer
        self.request_timeout = request_timeout
        self._client = None
        # Which conversation this (per-turn) instance serves — stamped by the
        # resolver; feeds {session}. None = no conversation (fallback id).
        self.conversation = None
    
    @property
    def provider_name(self) -> str:
        """Return provider identifier string."""
        return self.config.get('provider', 'unknown')
    
    def context_window(self) -> Optional[int]:
        """Tokens the server holds for one request, as it reports it; None =
        unknown (the app's Context Limit stands alone). Local servers answer
        (openai_compat); a cloud API's window is wider than anything we send."""
        return None

    @property
    def supports_images(self) -> bool:
        """Whether this provider supports image inputs.

        The per-provider config override `supports_images` (the vision 👁
        checkbox on custom providers) wins when set — True/False forces it;
        None/unset falls through to the subclass default (False here).
        Subclasses for known-vision APIs (claude, gemini, responses) override
        with unconditional True; openai_compat layers name/host heuristics.
        """
        override = self.config.get('supports_images')
        if override is not None:
            return bool(override)
        return False

    # ── Request identity (see fill_placeholders) ─────────────────────────────

    def session_id(self) -> str:
        """Stable per-conversation id for session-affinity headers/fields:
        sha256(api_key | conversation) — never the raw chat name."""
        raw = f"{self.api_key or ''}|{self.conversation or ''}"
        return 'sapphire-' + hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]

    def fill(self, obj):
        """Resolve {session} / {version} in a config value (dict/list/str)."""
        return fill_placeholders(obj, self.session_id(), SAPPHIRE_VERSION)

    def request_headers(self) -> Dict[str, str]:
        """Per-request headers from the provider's `extra_headers` config
        (JSON string from the UI or a dict from a preset), placeholders
        filled. {} when unset or unparseable (logged)."""
        raw = self.config.get('extra_headers')
        if not raw:
            return {}
        try:
            hdrs = raw if isinstance(raw, dict) else json.loads(raw)
        except (ValueError, TypeError) as e:
            logger.warning(f"[{self.provider_name}] extra_headers config not valid JSON, ignoring: {e}")
            return {}
        if not isinstance(hdrs, dict):
            logger.warning(f"[{self.provider_name}] extra_headers config is not a JSON object; ignoring")
            return {}
        return {str(k): str(v) for k, v in self.fill(hdrs).items()}

    def _hdr_kwargs(self) -> Dict[str, Any]:
        """`{'extra_headers': ...}` to splat into an SDK call, or {} so a
        provider with no headers configured sends byte-identical requests."""
        hdrs = self.request_headers()
        return {'extra_headers': hdrs} if hdrs else {}
    
    @abstractmethod
    def health_check(self) -> bool:
        """
        Check if the provider endpoint is reachable.

        Returns:
            True if healthy, False otherwise
        """
        pass

    def ensure_model(self, fetch: bool = True) -> bool:
        """True when a model will go out on the wire. Providers that can ask
        their server (openai_compat) fill a blank one; others send their own."""
        return True

    def test_connection(self) -> dict:
        """
        Test provider connectivity with detailed results.
        Override for provider-specific validation (e.g., actual API call).

        Returns:
            dict with 'ok' (bool) and optionally 'response' (str) or 'error' (str)
        """
        try:
            if self.health_check():
                return {"ok": True}
            return {"ok": False, "error": "Health check failed"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @abstractmethod
    def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        generation_params: Optional[Dict[str, Any]] = None
    ) -> LLMResponse:
        """
        Send a chat completion request (non-streaming).
        
        Args:
            messages: List of message dicts with role/content
            tools: Optional list of tool definitions (OpenAI format)
            generation_params: Optional dict with max_tokens, temperature, etc.
        
        Returns:
            LLMResponse with content and/or tool_calls
        """
        pass
    
    @abstractmethod
    def chat_completion_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        generation_params: Optional[Dict[str, Any]] = None
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Send a streaming chat completion request.
        
        Args:
            messages: List of message dicts with role/content
            tools: Optional list of tool definitions (OpenAI format)
            generation_params: Optional dict with max_tokens, temperature, etc.
        
        Yields:
            Dicts with either:
                {"type": "content", "text": "..."} for text chunks
                {"type": "tool_call", "index": N, "id": "...", "name": "...", "arguments": "..."} for tool calls
                {"type": "done", "response": LLMResponse} for final response
        """
        pass
    
    def format_tool_result(
        self,
        tool_call_id: str,
        function_name: str,
        result: str
    ) -> Dict[str, Any]:
        """
        Format a tool result message for this provider.
        
        Default implementation returns OpenAI format.
        Claude provider overrides this.
        
        Args:
            tool_call_id: The tool call ID to respond to
            function_name: Name of the function that was called
            result: The result string
        
        Returns:
            Message dict to append to conversation
        """
        return {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": function_name,
            "content": result
        }
    
    def convert_messages_for_api(
        self,
        messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Convert messages to provider-specific format if needed.
        
        Default implementation passes through unchanged (OpenAI format).
        Claude provider overrides this.
        
        Args:
            messages: Messages in OpenAI format
        
        Returns:
            Messages in provider-specific format
        """
        return messages
    
    def convert_tools_for_api(
        self,
        tools: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Convert tool definitions to provider-specific format if needed.
        
        Default implementation strips internal fields (like 'network') that
        aren't part of the API spec. Claude provider overrides this.
        
        Args:
            tools: Tool definitions in OpenAI format
        
        Returns:
            Tools in provider-specific format
        """
        # Only the OpenAI tool spec goes over the wire: `type` and `function`.
        # Everything else on a tool dict is Sapphire's own metadata beside the
        # schema (is_local, network, hidden, loop_warn_*, category, writes, and
        # whatever comes next). A deny-list missed the two newest and a strict
        # local server (vLLM-style "Extra inputs are not permitted") refused
        # the whole request - every agent turn, 2026-10-08. Allow-list now.
        return [{k: v for k, v in tool.items() if k in ('type', 'function')} for tool in tools]