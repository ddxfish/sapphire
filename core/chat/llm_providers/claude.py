# llm_providers/claude.py
"""
Anthropic Claude provider.

Handles Claude-specific API differences:
- Different authentication header (x-api-key)
- Different message format for tool use
- Different streaming event format
- System prompt handling
- Tool result format differences
- Extended thinking with proper separation for cross-provider compatibility
"""

import json
import logging
import re
import time
import uuid
from typing import Dict, Any, List, Optional, Generator

import config
from .base import BaseProvider, LLMResponse, ToolCall, block_details, retry_on_rate_limit, probe_failed
from .call import sdk, answered

logger = logging.getLogger(__name__)

# Try to import anthropic SDK
try:
    import anthropic
    ANTHROPIC_AVAILABLE = True
except ImportError:
    ANTHROPIC_AVAILABLE = False
    logger.warning("anthropic SDK not installed. Run: pip install anthropic")


# ── Thinking contracts by model family ─────────────────────────────────────
# Verified 2026-10-04 against Anthropic's model migration guide. Three
# contracts, one switchboard (ClaudeProvider._apply_thinking). The DEFAULT is
# the current contract, so a model that ships tomorrow lands on a lane that
# cannot 400; the older contracts are closed lists that never grow. (Sonnet
# 5.5 fell through the old default into "disabled" and 400'd, 2026-10-04.)
#   adaptive  (default) Fable 5 / 5.1 (and Mythos), Opus 5.5, Sonnet 5.5 and
#             anything newer — {type:"adaptive"} + output_config.effort.
#             {type:"disabled"} and budget_tokens both 400 here, so OFF = omit
#             the param: the one "off" no model rejects. These models think
#             anyway (display omitted, the API's default effort). History's
#             thinking blocks are never stripped: preserved thinking treats
#             that as an edit. Sonnet 5.5 alone has a real off switch,
#             {type:"between_tools"} — not sent yet.
#   legacy    Opus 5 / 4.8 / 4.7 / 4.6, Sonnet 5 / 4.6 — same ON, but OFF must
#             be an explicit {type:"disabled"}: Opus 5 and Sonnet 5 THINK WHEN
#             THE PARAM IS OMITTED (4.8 and earlier don't), so omit-to-disable
#             was silent billed thinking with an empty display. "disabled" is
#             accepted only at effort ≤ high, so no output_config rides with it.
#   budget    Haiku 4.5 — extended thinking only: {type:"enabled",
#             budget_tokens:N} with 1024 ≤ N < max_tokens; adaptive, display
#             and output_config.effort all 400. OFF = omit (Haiku's default).
HAIKU_BUDGET_BY_EFFORT = {'low': 2048, 'medium': 6000, 'high': 12000,
                          'xhigh': 12000, 'max': 12000}

# The lookahead keeps the 5.5s (and any later point release) out of the "5"
# rows while still matching a dated id like claude-opus-5-20260801.
_LEGACY = re.compile(r'(opus-(5|4-[678])|sonnet-(5|4-6))(?!-\d\b)')


def thinking_family(model: str) -> str:
    m = (model or '').lower()
    if 'haiku' in m:
        return 'budget'
    if _LEGACY.search(m):
        return 'legacy'
    return 'adaptive'


class ClaudeProvider(BaseProvider):
    """
    Provider for Anthropic Claude API.
    
    Key differences from OpenAI:
    - Uses x-api-key header instead of Authorization: Bearer
    - System prompt is a separate parameter, not a message
    - Tool calls come as content blocks, not separate field
    - Tool results use role: "user" with tool_result block
    - Streaming uses different event types
    - Extended thinking uses structured blocks, not text tags
    """
    
    def __init__(self, llm_config: Dict[str, Any], request_timeout: float = 240.0):
        super().__init__(llm_config, request_timeout)
        
        if not ANTHROPIC_AVAILABLE:
            raise ImportError("anthropic SDK not installed. Run: pip install anthropic")
        
        # Claude uses api.anthropic.com by default
        base_url = self.base_url or "https://api.anthropic.com"
        
        self._client = anthropic.Anthropic(
            api_key=self.api_key,
            base_url=base_url,
            timeout=self.request_timeout,
            max_retries=0,          # base.retry_on_rate_limit decides what is asked again: never a timeout
        )
        self._base_url = base_url
        logger.info(f"Claude provider initialized: {base_url}")
    
    @property
    def provider_name(self) -> str:
        return 'claude'
    
    @property
    def supports_images(self) -> bool:
        return True
    
    def health_check(self) -> bool:
        """
        Check Claude endpoint health.

        Claude doesn't have a models.list endpoint, so we do a minimal
        messages request with max_tokens=1. Any error (auth, billing,
        network) means the provider is not usable.
        """
        try:
            self._client.messages.create(
                model=self.model,
                max_tokens=1,
                **self._probe_kwargs(),
                messages=[{"role": "user", "content": "hi"}],
                timeout=self.health_check_timeout
            )
            return True
        except Exception as e:
            logger.debug(f"Claude health check failed: {e}")
            return probe_failed(self, e)

    def test_connection(self) -> dict:
        """Test Claude with an actual API call, returning response text."""
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=1024,
                **self._probe_kwargs(),
                messages=[{"role": "user", "content": "Say hello in exactly 5 words."}],
                timeout=self.health_check_timeout
            )
            # Skip thinking blocks — reasoning models return a ThinkingBlock first,
            # which has no `.text`. Grab the first text block.
            text = next((b.text for b in (response.content or [])
                         if getattr(b, 'type', None) == 'text'), '')
            return {"ok": True, "response": text}
        except anthropic.APIStatusError as e:
            return {"ok": False, "error": f"{e.status_code}: {e.message}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    
    def _build_system_blocks(self, system_prompt: str, dynamic_system: str,
                             cache_enabled: bool, cache_system_prompt: bool,
                             cache_ttl: str):
        """
        Build system prompt as a single string or multi-block array.

        When caching is active:
          - Static prompt → cached block (cache_control: ephemeral)
          - Dynamic content (state vars, clues) → uncached block (no cache_control)
          This way dynamic story content changes without breaking the cache prefix.

        When caching is off:
          - Everything combined into a single string.
        """
        if cache_enabled and cache_system_prompt:
            cache_control = {"type": "ephemeral"}
            if cache_ttl == '1h':
                cache_control["ttl"] = "1h"
            blocks = [{"type": "text", "text": system_prompt, "cache_control": cache_control}]
            if dynamic_system:
                blocks.append({"type": "text", "text": dynamic_system})
            logger.info(f"[CACHE] Prompt caching active (TTL: {cache_ttl})"
                        f"{', +dynamic block' if dynamic_system else ''}")
            return blocks
        else:
            if cache_enabled and not cache_system_prompt:
                logger.info("[CACHE] Dynamic content detected - tools only, system prompt not cached")
            if dynamic_system:
                return f"{system_prompt}\n\n{dynamic_system}"
            return system_prompt

    def _get_cache_config(self) -> tuple:
        """
        Get cache settings dynamically from settings manager.
        
        Provider instances are cached, so we read from settings_manager
        at request time to support hot-reload of cache settings.
        
        System prompt caching is skipped when dynamic content is detected:
        - Spice: randomizes persona lines each request
        - Datetime injection: changes every minute
        - prompt_inject hook registered: plugin-injected content may
          vary per turn (conservative — caught at hook-count level)

        Tools are always cached (they don't change with these features).
        Skipping avoids 25% write penalty on guaranteed cache misses.
        
        Returns:
            (cache_enabled, cache_ttl, cache_system_prompt)
        """
        from core.settings_manager import settings
        providers_config = settings.get('LLM_PROVIDERS', {})
        claude_config = providers_config.get('claude', {})
        # Default True — caching cuts per-turn tool-schema cost ~10x, and
        # the dynamic-content gate below auto-disables system-prompt caching
        # when spice/datetime/state injection would cause guaranteed misses.
        # Existing users pre-2026-04-21 who never set this key land on True.
        cache_enabled = claude_config.get('cache_enabled', True)
        cache_ttl = claude_config.get('cache_ttl', '5m')
        
        # Skip system-prompt caching when we know the prompt text changes
        # between turns — those cause guaranteed cache misses plus a 25%
        # write penalty, so the net is worse than no cache.
        #
        # 2026-05-08 — spice and inject_datetime moved to the ghost-message
        # rail (core/ghost_messages.py), which lives OUTSIDE the cached
        # prefix. They no longer mutate the system prompt, so they no
        # longer disqualify it from caching. Pre-fix this gate disabled
        # cache for almost every user (spice defaults on). Removing those
        # checks here is THE big-win cache change.
        #
        # Still gated by:
        #   - prompt_inject hooks: a plugin handler can append to the
        #     system prompt's `context_parts` (see chat.py:_get_system_prompt).
        #     We don't know what the hook produces, so we assume dynamic.
        #     Conservative — if a plugin only injects static strings, the
        #     plugin author can move to ghost_inject for per-turn content
        #     instead, which keeps the cache live.
        # Tools still cache separately (they're stable across turns).
        cache_system_prompt = True
        if cache_enabled:
            try:
                from core.hooks import hook_runner
                if hook_runner.has_handlers("prompt_inject"):
                    cache_system_prompt = False
                    logger.debug("[CACHE] prompt_inject hook registered - skipping system prompt cache")
            except Exception as e:
                logger.debug(f"[CACHE] Could not check hook state: {e}")

        return cache_enabled, cache_ttl, cache_system_prompt
    
    def _apply_thinking(self, request_kwargs: dict, thinking_enabled: bool,
                        disable_thinking: bool) -> bool:
        """Write the model family's thinking contract into request_kwargs
        (see the table above the class). Returns True when thinking is really
        OFF and history's thinking blocks must be stripped — never for the
        default family, which cannot say "off"."""
        model = request_kwargs.get('model') or self.model
        family = thinking_family(model)
        effort = self.config.get('reasoning_effort') or 'high'
        on = bool(thinking_enabled) and not disable_thinking

        if on and request_kwargs["max_tokens"] < 16000:
            # Thinking spends from the max_tokens pool — floor it so a small
            # response cap doesn't truncate mid-thought.
            request_kwargs["max_tokens"] = 16000

        if family == 'budget':
            if on:
                budget = HAIKU_BUDGET_BY_EFFORT.get(effort, 12000)
                request_kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
                logger.info(f"[THINK] Claude extended thinking enabled (budget: {budget})")
            elif thinking_enabled:
                logger.info("[THINK] Extended thinking disabled for this request")
            return not on

        if on:
            # display defaults to "omitted" (empty thinking text);
            # "summarized" restores the streamed thinking the UI shows.
            request_kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
            request_kwargs["output_config"] = {"effort": effort}
            logger.info(f"[THINK] Claude adaptive thinking enabled (effort: {effort})")
            return False

        if family == 'legacy':
            request_kwargs["thinking"] = {"type": "disabled"}
            if thinking_enabled:
                logger.info("[THINK] Thinking disabled for this request")
            return True

        logger.info(f"[THINK] Thinking off for {model} — param omitted "
                    "(current models think anyway, display omitted)")
        return False

    def _probe_kwargs(self) -> dict:
        """Health/test probes: Opus 5 thinks when the param is omitted and
        would spend the tiny probe budget on it — say "disabled" where the
        family accepts it."""
        return {"thinking": {"type": "disabled"}} if thinking_family(self.model) == 'legacy' else {}

    def chat_completion(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        generation_params: Optional[Dict[str, Any]] = None
    ) -> LLMResponse:
        """Send non-streaming chat completion to Claude."""

        params = generation_params or {}

        # Extract system prompt from messages
        system_prompt, claude_messages, needs_thinking_disabled, dynamic_system = self._convert_messages(messages)

        request_kwargs = {
            "model": params.get('model') or self.model,
            "messages": claude_messages,
            # `or` not a default: a blanked Max Tok box persists JSON null
            # (scout, 2026-09-20) and the thinking floor compares it.
            "max_tokens": params.get("max_tokens") or 8192,
        }

        # Prompt caching configuration (read dynamically for hot-reload)
        cache_enabled, cache_ttl, cache_system_prompt = self._get_cache_config()

        if system_prompt:
            request_kwargs["system"] = self._build_system_blocks(
                system_prompt, dynamic_system, cache_enabled, cache_system_prompt, cache_ttl
            )

        # Extend the cache through the conversation. System + tools already
        # cache; this marks the last row before the ghost at the tail, so the
        # cached prefix covers everything but the ghost. ~80% input cost
        # reduction on long chats (_apply_history_cache_control).
        if cache_enabled:
            self._apply_history_cache_control(claude_messages, cache_ttl)

        # Sampling params (temperature/top_p/top_k) are removed on modern
        # Claude models (Opus 4.7+, Fable 5) and return a 400 — never sent.

        # Thinking: the per-family contract lives in _apply_thinking (Opus 5
        # thinks when the param is omitted, Fable can't stop, Haiku wants a
        # budget) — see the table above the class.
        thinking_enabled = self.config.get('thinking_enabled')
        if thinking_enabled is None:
            thinking_enabled = getattr(config, 'CLAUDE_THINKING_ENABLED', False)
        # B2: the Settings "disable thinking" checkbox lives on provider config —
        # honor it as a fallback when the per-request param isn't set (continue/
        # prefill set the param directly). Without this it was a no-op on Claude.
        disable_thinking = params.get('disable_thinking', self.config.get('disable_thinking', False))

        # SAFETY: Auto-disable thinking if active tool cycle lacks thinking_raw
        if needs_thinking_disabled:
            if thinking_enabled and not disable_thinking:
                logger.info("[THINK] Auto-disabling thinking for this request: active tool cycle started without thinking")
            disable_thinking = True

        # SAFETY: Auto-disable thinking if last message is assistant (continue mode)
        # Claude requires thinking blocks at start - can't inject into existing prefill
        if claude_messages and claude_messages[-1].get("role") == "assistant":
            if thinking_enabled and not disable_thinking:
                logger.info("[THINK] Auto-disabling thinking: last message is assistant (continue mode)")
            disable_thinking = True

        if self._apply_thinking(request_kwargs, thinking_enabled, disable_thinking):
            # Thinking is really off → history's thinking blocks must go
            # (the API rejects them when the thinking param is disabled).
            claude_messages = self._strip_thinking_blocks(claude_messages)
            request_kwargs["messages"] = claude_messages  # Update reference!

        if tools:
            request_kwargs["tools"] = self._convert_tools(tools, cache_enabled, cache_ttl)
        
        # Wrap in retry for rate limiting
        try:
            response = retry_on_rate_limit(
                sdk(self).messages.create,
                **request_kwargs
            )
        except Exception as e:
            from core.socks_proxy import maybe_llm_proxy_hint
            maybe_llm_proxy_hint('Claude', str(e))
            raise
        
        return self._parse_response(response)
    
    def chat_completion_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        generation_params: Optional[Dict[str, Any]] = None
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Send streaming chat completion to Claude.
        
        Yields events:
            - {"type": "thinking", "text": "..."} - Thinking content (for UI)
            - {"type": "content", "text": "..."} - Visible response content
            - {"type": "tool_call", ...} - Tool call info
            - {"type": "done", "response": LLMResponse, "thinking": "...", "thinking_raw": [...]}
        """
        
        params = generation_params or {}
        start_time = time.time()
        
        # Extract system prompt from messages
        system_prompt, claude_messages, needs_thinking_disabled, dynamic_system = self._convert_messages(messages)

        request_kwargs = {
            "model": params.get('model') or self.model,
            "messages": claude_messages,
            # `or` not a default: a blanked Max Tok box persists JSON null
            # (scout, 2026-09-20) and the thinking floor compares it.
            "max_tokens": params.get("max_tokens") or 8192,
        }

        # Prompt caching configuration (read dynamically for hot-reload)
        cache_enabled, cache_ttl, cache_system_prompt = self._get_cache_config()

        if system_prompt:
            request_kwargs["system"] = self._build_system_blocks(
                system_prompt, dynamic_system, cache_enabled, cache_system_prompt, cache_ttl
            )

        # See chat_completion(): the cache runs through the conversation;
        # only the ghost at the tail is fresh.
        if cache_enabled:
            self._apply_history_cache_control(claude_messages, cache_ttl)

        # Sampling params (temperature/top_p/top_k) are removed on modern
        # Claude models (Opus 4.7+, Fable 5) and return a 400 — never sent.

        # Thinking: the per-family contract lives in _apply_thinking (Opus 5
        # thinks when the param is omitted, Fable can't stop, Haiku wants a
        # budget) — see the table above the class.
        thinking_enabled = self.config.get('thinking_enabled')
        if thinking_enabled is None:
            thinking_enabled = getattr(config, 'CLAUDE_THINKING_ENABLED', False)
        # B2: the Settings "disable thinking" checkbox lives on provider config —
        # honor it as a fallback when the per-request param isn't set (continue/
        # prefill set the param directly). Without this it was a no-op on Claude.
        disable_thinking = params.get('disable_thinking', self.config.get('disable_thinking', False))

        # SAFETY: Auto-disable thinking if active tool cycle lacks thinking_raw
        if needs_thinking_disabled:
            if thinking_enabled and not disable_thinking:
                logger.info("[THINK] Auto-disabling thinking for this request: active tool cycle started without thinking")
            disable_thinking = True

        # SAFETY: Auto-disable thinking if last message is assistant (continue mode)
        # Claude requires thinking blocks at start - can't inject into existing prefill
        if claude_messages and claude_messages[-1].get("role") == "assistant":
            if thinking_enabled and not disable_thinking:
                logger.info("[THINK] Auto-disabling thinking: last message is assistant (continue mode)")
            disable_thinking = True

        if self._apply_thinking(request_kwargs, thinking_enabled, disable_thinking):
            # Thinking is really off → history's thinking blocks must go
            # (the API rejects them when the thinking param is disabled).
            claude_messages = self._strip_thinking_blocks(claude_messages)
            request_kwargs["messages"] = claude_messages  # Update reference!

        if tools:
            request_kwargs["tools"] = self._convert_tools(tools, cache_enabled, cache_ttl)
        
        # Track state for building response
        full_content = ""
        full_thinking = ""
        thinking_raw = []  # Store raw thinking blocks for tool cycle continuity
        current_thinking_block = None
        
        tool_calls_acc = {}
        current_tool_id = None
        current_tool_name = None
        finish_reason = None
        finish_details = None          # the safety check's own word when it stopped the reply (stop_details)
        usage = None
        
        in_thinking_block = False
        first_chunk_time = None
        
        # Create stream with retry logic for rate limiting
        # Rate limit errors occur at stream creation, not during iteration
        client = sdk(self)      # (call.py: a pumped call can be hung up)

        def _create_stream():
            return client.messages.stream(**request_kwargs)
        
        stream_ctx = retry_on_rate_limit(_create_stream)
        
        with stream_ctx as stream:
            answered(stream)
            logger.debug(f"[STREAM] Context entered, waiting for events...")
            for event in stream:
                if first_chunk_time is None:
                    first_chunk_time = time.time()
                    logger.info(f"[STREAM] First event received after {first_chunk_time - start_time:.2f}s")
                
                event_type = event.type
                
                if event_type == "content_block_start":
                    block = event.content_block
                    if block.type == "tool_use":
                        current_tool_id = block.id
                        current_tool_name = block.name
                        tool_calls_acc[current_tool_id] = {
                            "name": current_tool_name,
                            "arguments": ""
                        }
                        yield {
                            "type": "tool_call",
                            "index": len(tool_calls_acc) - 1,
                            "id": current_tool_id,
                            "name": current_tool_name,
                            "arguments": ""
                        }
                    elif block.type == "thinking":
                        in_thinking_block = True
                        current_thinking_block = {"type": "thinking", "thinking": ""}
                        logger.debug("[THINK] Thinking block started")
                
                elif event_type == "content_block_delta":
                    delta = event.delta
                    
                    if delta.type == "text_delta":
                        full_content += delta.text
                        yield {"type": "content", "text": delta.text}
                    
                    elif delta.type == "thinking_delta":
                        thinking_text = delta.thinking
                        full_thinking += thinking_text
                        if current_thinking_block:
                            current_thinking_block["thinking"] += thinking_text
                        # Emit thinking as separate event type
                        yield {"type": "thinking", "text": thinking_text}
                    
                    elif delta.type == "input_json_delta":
                        if current_tool_id and current_tool_id in tool_calls_acc:
                            tool_calls_acc[current_tool_id]["arguments"] += delta.partial_json
                            yield {
                                "type": "tool_call",
                                "index": len(tool_calls_acc) - 1,
                                "id": current_tool_id,
                                "name": tool_calls_acc[current_tool_id]["name"],
                                "arguments": tool_calls_acc[current_tool_id]["arguments"]
                            }
                
                elif event_type == "content_block_stop":
                    if in_thinking_block and current_thinking_block:
                        # Store raw thinking block for tool cycle continuity
                        thinking_raw.append(current_thinking_block)
                        current_thinking_block = None
                        in_thinking_block = False
                        logger.debug("[THINK] Thinking block ended")
                    current_tool_id = None
                    current_tool_name = None
                
                elif event_type == "message_delta":
                    if hasattr(event, 'delta') and hasattr(event.delta, 'stop_reason'):
                        finish_reason = event.delta.stop_reason
                        finish_details = block_details(event.delta) or finish_details
                    if hasattr(event, 'usage'):
                        # The SDK types input_tokens Optional (None, not
                        # absent): a gateway that sends only output_tokens
                        # made None + int kill every turn at its end (hunt 19).
                        _in = getattr(event.usage, 'input_tokens', None) or (usage or {}).get('prompt_tokens', 0) or 0
                        _out = getattr(event.usage, 'output_tokens', None) or 0
                        usage = {
                            "prompt_tokens": _in,
                            "completion_tokens": _out,
                            "total_tokens": _in + _out
                        }
                        # Check for cache statistics
                        cache_read = getattr(event.usage, 'cache_read_input_tokens', 0) or 0
                        cache_write = getattr(event.usage, 'cache_creation_input_tokens', 0) or 0
                        if cache_read > 0 or cache_write > 0:
                            if cache_read > 0 and cache_write == 0:
                                logger.info(f"[CACHE] HIT - {cache_read} tokens read from cache (90% savings)")
                            elif cache_write > 0 and cache_read == 0:
                                logger.info(f"[CACHE] MISS - {cache_write} tokens written to cache")
                            else:
                                logger.info(f"[CACHE] PARTIAL - {cache_read} read, {cache_write} written")
                            usage["cache_read_tokens"] = cache_read
                            usage["cache_write_tokens"] = cache_write
                
                elif event_type == "message_stop":
                    logger.debug(f"[STREAM] message_stop received")
            
            # Get the complete message with signatures for thinking blocks
            try:
                final_message = stream.get_final_message()
                # Extract complete thinking blocks (with signatures) for tool cycle continuity
                thinking_raw = []
                for block in final_message.content:
                    if block.type == "thinking":
                        # This has the signature - convert to dict
                        thinking_raw.append({
                            "type": "thinking",
                            "thinking": block.thinking,
                            "signature": block.signature
                        })
                    elif block.type == "redacted_thinking":
                        thinking_raw.append({
                            "type": "redacted_thinking",
                            "data": block.data
                        })
                if thinking_raw:
                    logger.debug(f"[THINK] Captured {len(thinking_raw)} thinking blocks with signatures")
            except Exception as e:
                logger.warning(f"[THINK] Could not get final message for signatures: {e}")
        
        end_time = time.time()
        logger.info(f"[STREAM] Stream complete, total time: {end_time - start_time:.2f}s")
        
        # Build final response
        final_tool_calls = [
            ToolCall(id=tid, name=tc["name"], arguments=tc["arguments"])
            for tid, tc in tool_calls_acc.items()
        ]
        
        final_response = LLMResponse(
            content=full_content if full_content else None,
            tool_calls=final_tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            finish_details=finish_details
        )
        
        # Build metadata
        duration = round(end_time - start_time, 2)
        completion_tokens = usage.get("completion_tokens", 0) if usage else 0
        
        tokens_dict = {
            "thinking": len(full_thinking.split()) if full_thinking else 0,  # Rough estimate
            "content": completion_tokens,
            "total": usage.get("total_tokens", 0) if usage else 0,
            "prompt": usage.get("prompt_tokens", 0) if usage else 0
        }
        # Forward cache stats from usage
        if usage:
            for k in ("cache_read_tokens", "cache_write_tokens"):
                if usage.get(k):
                    tokens_dict[k] = usage[k]

        metadata = {
            "provider": "claude",
            "model": params.get('model') or self.model,
            "start_time": time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(start_time)),
            "end_time": time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(end_time)),
            "duration_seconds": duration,
            "tokens": tokens_dict,
            "tokens_per_second": round(completion_tokens / duration, 1) if duration > 0 else 0
        }
        
        yield {
            "type": "done", 
            "response": final_response,
            "thinking": full_thinking if full_thinking else None,
            "thinking_raw": thinking_raw if thinking_raw else None,
            "metadata": metadata
        }
    
    def format_tool_result(
        self,
        tool_call_id: str,
        function_name: str,
        result: str
    ) -> Dict[str, Any]:
        """
        Format tool result for Claude.
        
        Claude expects tool results as user messages with tool_result content blocks.
        """
        # Anthropic API rejects tool_result blocks with empty/whitespace content
        # with a 400. The history-replay path (line ~790) substitutes
        # "(empty result)" — this live path didn't, so streams died mid-turn
        # when any tool returned an empty string. Now symmetric. 2026-05-16.
        if not result or not str(result).strip():
            result = "(empty result)"
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": self._sanitize_tool_id(tool_call_id),
                    "content": result
                }
            ]
        }

    def _strip_thinking_blocks(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Strip thinking blocks from converted Claude messages.
        
        Required when thinking is disabled but history contains thinking_raw blocks.
        Claude API rejects thinking blocks in messages when thinking param is disabled.
        """
        result = []
        for msg in messages:
            if msg.get("role") != "assistant":
                result.append(msg)
                continue
            
            content = msg.get("content")
            if not isinstance(content, list):
                result.append(msg)
                continue
            
            # Filter out thinking blocks (including redacted_thinking — API rejects both when thinking is disabled)
            filtered_content = [
                block for block in content
                if not (isinstance(block, dict) and block.get("type") in ("thinking", "redacted_thinking"))
            ]
            
            stripped_count = len(content) - len(filtered_content)
            if stripped_count > 0:
                logger.info(f"[THINK] Stripped {stripped_count} thinking block(s) from assistant message (thinking disabled)")
            
            if filtered_content:
                result.append({**msg, "content": filtered_content})
            elif content:  # Had content but all was thinking - skip empty message
                logger.debug("[THINK] Stripped assistant message that only contained thinking blocks")
        
        return result
    
    @staticmethod
    def _sanitize_tool_id(tool_id: str) -> str:
        """Sanitize tool call ID to match Claude's required pattern.

        Foreign provider IDs (chatcmpl-tool-*, call_*, etc.) are deterministically
        remapped to toolu_* so tool_use/tool_result pairs stay matched.
        """
        import re, hashlib
        if not tool_id:
            return f"toolu_{uuid.uuid4().hex[:24]}"
        if tool_id.startswith('toolu_'):
            return tool_id
        # Remap foreign IDs deterministically — same input always gives same output
        h = hashlib.sha256(tool_id.encode()).hexdigest()[:24]
        return f"toolu_{h}"

    def _apply_history_cache_control(self, claude_messages: list, cache_ttl: str) -> None:
        """Mark where the cached prefix ends: the last row that will still be
        there, unchanged, on the next call.

        System prompt + tools carry their own markers (`_build_system_blocks`,
        `_convert_tools`). This one carries the cache through the
        conversation, tool rounds of the turn in progress included.

        Since 2026-12 the ghost (core/ghost_messages.py: a user-role string
        that starts with the envelope header) is the LAST row of a call
        (budget.with_tail), or the row before an inline prefill. Everything
        before it is stable, so the marker goes on the row before it: the
        person's row on a turn's first call, the last tool result on a later
        one. The next call, and the next turn, read all of it. (Before, the
        ghost sat before the person's row and the marker on the last history
        row: the next turn's prompt broke where the ghost had been, and the
        whole previous turn was read again at full price.)

        No ghost at the tail (a task with no per-turn context): the marker
        goes on the row before the new one, as it always did.

        This turn's documents (RAG rows: `_inject`, never stored) still sit
        before the person's row and are gone from that spot next turn. So a
        turn with documents gets a SECOND marker, on the last row of real
        history before them: without it the next turn would find nothing to
        read. Four markers at most per request (system, tools, these two):
        the API's limit.

        Anthropic skips a prefix below the model's minimum cacheable size, so
        short histories no-op rather than paying the write premium.
        """
        if not claude_messages or len(claude_messages) < 2:
            return  # too short for any cacheable history

        # Detect the ghost envelope at second-to-last position.
        # Import the canonical sentinel so a future rename only touches one
        # file. Legacy prefix kept inline for transition compatibility.
        try:
            from core.ghost_messages import _ENVELOPE_HEADER as _GHOST_PREFIX
        except Exception:
            _GHOST_PREFIX = "[System context from Sapphire's own app"
        # Walk back from the row before the new message over the per-turn rows
        # the app adds (the ghost, then RAG's documents: different every turn).
        # The marker goes on the last row of real history. Before 2026-10-27
        # only a ghost was skipped: a chat with documents got the marker on its
        # RAG row, so the history cache was written every turn and never read.
        def per_turn(m):
            c = m.get("content")
            if isinstance(c, list):     # a scan's pages: pictures under a text line
                c = next((b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"), "")
                return m.get("role") == "user" and c.startswith("[Pages of the scanned documents")
            c = c if isinstance(c, str) else ""
            return m.get("role") == "user" and (
                c.startswith(_GHOST_PREFIX) or c.startswith("[Operator metadata for assistant")
                or c.startswith("[Reference Documents]") or c.startswith("[RAG documents are configured"))
        cache_control = {"type": "ephemeral"}
        if cache_ttl == '1h':
            cache_control["ttl"] = "1h"

        def mark(target):
            content = target.get("content")
            if isinstance(content, str):
                # Wrap string content in a single text block with cache_control.
                target["content"] = [{
                    "type": "text",
                    "text": content,
                    "cache_control": dict(cache_control),
                }]
            elif isinstance(content, list) and content:
                # Mark the last block. Copy the dict so we don't mutate any
                # block object that might be shared across requests.
                last_block = dict(content[-1])
                last_block["cache_control"] = dict(cache_control)
                content[-1] = last_block

        def before(i):
            """The last row at or before `i` that is not a per-turn row."""
            while i >= 0 and per_turn(claude_messages[i]):
                i -= 1
            return i

        n = len(claude_messages)
        now = before(n - 1 if per_turn(claude_messages[-1]) else n - 2)
        if now < 0:
            return  # nothing to cache (only per-turn rows and the new message)
        mark(claude_messages[now])
        docs = next((i for i in range(now - 1, -1, -1) if per_turn(claude_messages[i])), -1)
        kept = before(docs)
        if kept >= 0:
            mark(claude_messages[kept])

    def _convert_messages(self, messages: List[Dict[str, Any]]) -> tuple:
        """
        Convert OpenAI-format messages to Claude format.
        
        Handles:
        - Empty assistant content
        - Empty tool results
        - thinking_raw blocks for tool cycle continuity
        
        Returns:
            (system_prompt, claude_messages, needs_thinking_disabled, dynamic_system)

        needs_thinking_disabled is True if the LAST assistant message with tool_calls
        has no thinking_raw AND tool results haven't been provided yet. This indicates
        an active tool cycle that started without thinking.
        
        Completed tool cycles (where tool results exist) don't require thinking_raw
        because Claude won't continue from that point.
        """
        system_prompt = None
        dynamic_system = None
        claude_messages = []
        needs_thinking_disabled = False

        for i, msg in enumerate(messages):
            role = msg.get("role")
            content = msg.get("content", "") or ""

            if role == "system":
                if msg.get("_dynamic"):
                    dynamic_system = content
                else:
                    system_prompt = content
                continue
            
            if role == "assistant":
                if "tool_calls" in msg and msg["tool_calls"]:
                    # Build content blocks for Claude
                    content_blocks = []
                    
                    # Include thinking_raw blocks if present (required for tool cycles)
                    # These contain signatures from the original response
                    if msg.get("thinking_raw"):
                        for think_block in msg["thinking_raw"]:
                            content_blocks.append(think_block)
                    else:
                        # No thinking_raw but we have tool_calls
                        # Only disable thinking if this is an ACTIVE tool cycle
                        # (no tool results following this message yet)
                        has_tool_result_after = any(
                            m.get("role") == "tool" for m in messages[i+1:]
                        )
                        if not has_tool_result_after:
                            needs_thinking_disabled = True
                            logger.warning("[THINK] Active tool cycle has no thinking_raw - thinking must be disabled for this request")
                    
                    # Add text content if present (strip trailing whitespace)
                    if content and content.strip():
                        content_blocks.append({
                            "type": "text",
                            "text": content.rstrip()
                        })
                    
                    # Add tool_use blocks
                    for tc in msg["tool_calls"]:
                        func = tc.get("function", {})
                        try:
                            args = json.loads(func.get("arguments", "{}"))
                        except json.JSONDecodeError:
                            args = {}
                        
                        content_blocks.append({
                            "type": "tool_use",
                            "id": self._sanitize_tool_id(tc.get("id", "")),
                            "name": func.get("name"),
                            "input": args
                        })
                    
                    claude_messages.append({
                        "role": "assistant",
                        "content": content_blocks
                    })
                else:
                    # Plain assistant message - strip trailing whitespace (Claude rejects it)
                    if content and content.strip():
                        claude_messages.append({
                            "role": "assistant",
                            "content": content.rstrip()
                        })
            
            elif role == "tool":
                tool_content = content if content and content.strip() else "(empty result)"
                claude_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": self._sanitize_tool_id(msg.get("tool_call_id", "")),
                            "content": tool_content
                        }
                    ]
                })
            
            elif role == "user":
                if isinstance(content, list):
                    if content:
                        # Convert internal image format to Claude format
                        claude_content = []
                        for block in content:
                            if isinstance(block, dict) and block.get("type") == "image":
                                # Internal: {"type": "image", "data": "...", "media_type": "..."}
                                # Claude:   {"type": "image", "source": {"type": "base64", "media_type": "...", "data": "..."}}
                                claude_content.append({
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": block.get("media_type", "image/jpeg"),
                                        "data": block.get("data", "")
                                    }
                                })
                            else:
                                # Pass through text blocks and other content as-is
                                claude_content.append(block)
                        claude_messages.append({"role": "user", "content": claude_content})
                else:
                    if content and content.strip():
                        claude_messages.append({"role": "user", "content": content})

        # Anthropic requires the first message to be role=user. The history
        # trims are role-blind and an assistant-initiated chat (phone
        # greeting, unprompted turn) can start on an assistant row → 400.
        # Same belt anthropic_compat.py carries (broadsword H16b).
        if claude_messages and claude_messages[0].get("role") == "assistant":
            claude_messages.insert(0, {"role": "user", "content": "[conversation started]"})

        return system_prompt, claude_messages, needs_thinking_disabled, dynamic_system
    
    def _convert_tools(self, tools: List[Dict[str, Any]], cache_enabled: bool = False, cache_ttl: str = '5m') -> List[Dict[str, Any]]:
        """
        Convert OpenAI tool format to Claude format.
        
        If cache_enabled, adds cache_control to the last tool.
        Cache order is: tools → system → messages, so caching tools
        creates a cache breakpoint that includes all tools.
        """
        claude_tools = []
        
        for tool in tools:
            if tool.get("type") != "function":
                continue
            
            func = tool.get("function", {})
            
            claude_tools.append({
                "name": func.get("name"),
                "description": func.get("description", ""),
                "input_schema": func.get("parameters", {"type": "object", "properties": {}})
            })
        
        # Add cache_control to the last tool if caching enabled
        if cache_enabled and claude_tools:
            cache_control = {"type": "ephemeral"}
            if cache_ttl == '1h':
                cache_control["ttl"] = "1h"
            claude_tools[-1]["cache_control"] = cache_control
            logger.info(f"[CACHE] Tool caching active on last tool (TTL: {cache_ttl})")
        
        return claude_tools
    
    def _parse_response(self, response) -> LLMResponse:
        """Parse Claude response into normalized LLMResponse."""
        
        content_text = ""
        thinking_text = ""
        thinking_raw = []
        tool_calls = []
        
        for block in response.content:
            if block.type == "thinking":
                thinking_text += block.thinking
                thinking_raw.append({"type": "thinking", "thinking": block.thinking})
            elif block.type == "text":
                content_text += block.text
            elif block.type == "tool_use":
                tool_calls.append(ToolCall(
                    id=block.id,
                    name=block.name,
                    arguments=json.dumps(block.input)
                ))
        
        usage = None
        if response.usage:
            usage = {
                "prompt_tokens": response.usage.input_tokens,
                "completion_tokens": response.usage.output_tokens,
                "total_tokens": response.usage.input_tokens + response.usage.output_tokens
            }
            
            # Log cache statistics if present
            cache_read = getattr(response.usage, 'cache_read_input_tokens', 0) or 0
            cache_write = getattr(response.usage, 'cache_creation_input_tokens', 0) or 0
            
            if cache_read > 0 or cache_write > 0:
                if cache_read > 0 and cache_write == 0:
                    logger.info(f"[CACHE] HIT - {cache_read} tokens read from cache (90% savings)")
                elif cache_write > 0 and cache_read == 0:
                    logger.info(f"[CACHE] MISS - {cache_write} tokens written to cache")
                else:
                    logger.info(f"[CACHE] PARTIAL - {cache_read} read, {cache_write} written")
                
                # Add to usage dict for potential UI display
                usage["cache_read_tokens"] = cache_read
                usage["cache_write_tokens"] = cache_write
        
        # Prepend thinking as <think> tags to match streaming behavior
        if thinking_text:
            logger.info(f"[THINK] Non-stream response has thinking ({len(thinking_text)} chars)")
            from core import think as _think
            final_content = _think.wrap(thinking_text, content_text)
        else:
            final_content = content_text

        return LLMResponse(
            content=final_content if final_content else None,
            tool_calls=tool_calls,
            finish_reason=response.stop_reason,
            usage=usage,
            finish_details=block_details(response)
        )