"""
Event Bus Tests - Pub/sub system for real-time UI updates via SSE.

Tests the EventBus class for:
- Event publishing and delivery
- Subscriber management
- Thread safety basics

There is no replay ring (v3 rung 4-7): an event reaches whoever is listening
when it is published, and nobody after. No page ever asked for the replay.

Run with: pytest tests/test_event_bus.py -v
"""
import pytest
import time
import threading
from unittest.mock import patch, MagicMock


# =============================================================================
# EventBus Class Tests
# =============================================================================

class TestEventBusPublish:
    """Test event publishing."""

    def test_publish_creates_event_structure(self):
        """Published events should have type, data, timestamp."""
        from core.event_bus import EventBus

        bus = EventBus()
        heard = []
        bus.on("test_event", heard.append)
        bus.publish("test_event", {"key": "value"})

        assert len(heard) == 1
        event = heard[0]
        assert event["type"] == "test_event"
        assert event["data"] == {"key": "value"}
        assert "timestamp" in event

    def test_publish_with_no_data(self):
        """Publishing with no data should use empty dict."""
        from core.event_bus import EventBus

        bus = EventBus()
        heard = []
        bus.on("empty_event", heard.append)
        bus.publish("empty_event")

        assert heard[0]["data"] == {}

    def test_publish_delivers_to_subscribers(self):
        """Published events should be delivered to all subscribers."""
        from core.event_bus import EventBus
        import queue

        bus = EventBus()

        # Manually add a subscriber queue
        q = queue.Queue()
        with bus._lock:
            bus._subscribers["test_sub"] = q

        bus.publish("test_event", {"foo": "bar"})

        # Check queue received the event
        received = q.get_nowait()
        assert received["type"] == "test_event"
        assert received["data"]["foo"] == "bar"


class TestNothingIsKept:
    """The bus holds no event after it is delivered."""

    def test_a_late_subscriber_gets_only_what_is_published_after_it_joined(self):
        """It used to be handed the last 50 events when it asked for replay.
        Names that had just become secrets (a vault lock) sat in that ring, so
        the lock had to empty it, twice. Nothing is kept now."""
        from core.event_bus import EventBus
        import queue

        bus = EventBus()
        bus.publish("before", {"n": 1})
        q = queue.Queue()
        with bus._lock:
            bus._subscribers["late"] = q
        bus.publish("after", {"n": 2})

        assert [q.get_nowait()["type"]] == ["after"] and q.empty()
        assert not hasattr(bus, '_replay_buffer')

    def test_ephemeral_is_still_accepted_and_changes_nothing(self):
        """`ephemeral=True` meant "do not keep this in the ring". Callers
        (plugins too) still pass it; it is delivered like any other event."""
        from core.event_bus import EventBus

        bus = EventBus()
        heard = []
        bus.on(("a", "b"), heard.append)
        bus.publish("a", {"n": 1}, ephemeral=True)
        bus.publish("b", {"n": 2})
        assert [e["type"] for e in heard] == ["a", "b"]


class TestEventBusSubscribers:
    """Test subscriber management."""

    def test_subscriber_count_starts_at_zero(self):
        """New bus should have no subscribers."""
        from core.event_bus import EventBus

        bus = EventBus()
        assert bus.subscriber_count() == 0

    def test_subscriber_registered_on_iteration(self):
        """Subscriber registration happens when generator is iterated."""
        from core.event_bus import EventBus
        import threading
        import time

        bus = EventBus()

        # Generator code only runs when iterated
        gen = bus.subscribe()
        # Not registered yet (generator not started)
        assert bus.subscriber_count() == 0

        # Start iteration in a thread (will block waiting for events)
        def consume():
            try:
                next(gen)  # This triggers the registration
            except StopIteration:
                pass

        t = threading.Thread(target=consume)
        t.start()
        time.sleep(0.05)  # Give it a moment to register

        # Now should be registered
        assert bus.subscriber_count() == 1

        # Clean up - publish an event so the thread can exit
        bus.publish("done")
        t.join(timeout=1)


class TestEventConstants:
    """Test event type constants."""

    def test_events_class_has_required_types(self):
        """Events class should define all required event types."""
        from core.event_bus import Events

        # Core events
        assert hasattr(Events, 'AI_TYPING_START')
        assert hasattr(Events, 'AI_TYPING_END')
        assert hasattr(Events, 'MESSAGE_ADDED')
        assert hasattr(Events, 'CHAT_SWITCHED')
        assert hasattr(Events, 'CHAT_CLEARED')

        # Prompt events
        assert hasattr(Events, 'PROMPT_CHANGED')
        assert hasattr(Events, 'PROMPT_DELETED')
        assert hasattr(Events, 'COMPONENTS_CHANGED')

        # Context events
        assert hasattr(Events, 'CONTEXT_WARNING')
        assert hasattr(Events, 'CONTEXT_CRITICAL')

    def test_event_type_values_are_strings(self):
        """Event type values should be string identifiers."""
        from core.event_bus import Events

        assert isinstance(Events.AI_TYPING_START, str)
        assert isinstance(Events.PROMPT_CHANGED, str)
        assert isinstance(Events.CHAT_CLEARED, str)


class TestGlobalEventBus:
    """Test singleton and convenience functions."""

    def test_get_event_bus_returns_singleton(self):
        """get_event_bus should return same instance."""
        from core.event_bus import get_event_bus

        bus1 = get_event_bus()
        bus2 = get_event_bus()

        assert bus1 is bus2

    def test_publish_convenience_function(self):
        """publish() should publish to global bus."""
        from core.event_bus import publish, get_event_bus

        bus = get_event_bus()
        heard = []
        hear = heard.append
        bus.on("test_convenience", hear)
        try:
            publish("test_convenience", {"value": 123})
        finally:
            bus.off("test_convenience", hear)

        assert [e["data"] for e in heard] == [{"value": 123}]


class TestEventBusThreadSafety:
    """Basic thread safety tests."""

    def test_concurrent_publishes(self):
        """Multiple threads publishing should not crash."""
        from core.event_bus import EventBus

        bus = EventBus()
        errors = []
        heard = []
        for i in range(5):
            bus.on(f"thread_{i}", heard.append)

        def publisher(thread_id):
            try:
                for i in range(20):
                    bus.publish(f"thread_{thread_id}", {"i": i})
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=publisher, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        # Should have 100 events (5 threads * 20 each)
        assert len(heard) == 100


# --- the hello: which Sapphire is running (old browser tabs, 2026-12-24) -----------------------------

class TestTheHello:
    """A tab left open across an update kept the old page: nothing told it the version had changed."""

    def test_both_doors_say_the_boot_and_the_version(self):
        import asyncio
        import core.api_fastapi as api
        from core.event_bus import EventBus
        bus = EventBus()
        first = next(bus.subscribe())
        assert first['type'] == 'connected'
        assert first['data']['boot_version'] == api.BOOT_VERSION and first['data']['app_version'] == api.APP_VERSION

        async def one():
            gen = bus.async_subscribe()
            try:
                return await gen.__anext__()
            finally:
                await gen.aclose()
        second = asyncio.run(one())
        assert second['type'] == 'connected' and second['data']['app_version'] == api.APP_VERSION
        assert second['data']['sub_id'] != first['data']['sub_id']

    def test_the_page_loads_itself_again_once_and_only_when_it_takes_nothing(self):
        from pathlib import Path
        static = Path(__file__).resolve().parent.parent / 'interfaces' / 'web' / 'static'
        bus_js = (static / 'core' / 'event-bus.js').read_text(encoding='utf-8')
        main_js = (static / 'main.js').read_text(encoding='utf-8')
        page = (static.parent / 'templates' / 'index.html').read_text(encoding='utf-8')
        assert "window.__appVersion = '{{ app_version }}'" in page                  # what the tab was served
        assert "theirs !== window.__appVersion && theirs !== toldAppVersion" in bus_js   # said once per version
        assert "dispatch('app_version_changed'" in bus_js and "APP_VERSION_CHANGED: 'app_version_changed'" in bus_js
        handler = main_js[main_js.index('eventBus.Events.APP_VERSION_CHANGED'):][:1600]
        assert "sessionStorage.getItem(KEY)" in handler and "if (tried === now)" in handler   # never a reload loop
        assert "!getIsProc()" in handler and "editableFocused()" in handler and "input?.value" in handler
        # the note with the button is notify's, not ui's: `ui.showActionToast` does not exist, and the first
        # build threw there with a draft in the composer (found by the live click test, not by this file)
        notify_js = (static / 'shared' / 'notify.js').read_text(encoding='utf-8')
        assert "notify.showActionToast(" in handler and "ui.showActionToast" not in main_js
        assert "export function showActionToast(" in notify_js and "import * as notify from './shared/notify.js'" in main_js
