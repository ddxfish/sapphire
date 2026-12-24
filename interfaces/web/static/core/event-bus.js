// core/event-bus.js - EventSource client for real-time server events
import { sessionId } from '../shared/fetch.js';

let eventSource = null;
let reconnectAttempts = 0;
let reconnectTimeout = null;
let knownBootVersion = null;
let toldAppVersion = null;
const MAX_RECONNECT_DELAY = 30000;
const BASE_RECONNECT_DELAY = 1000;

// Event handlers registry
const handlers = new Map();

/**
 * Connect to the event bus SSE endpoint. The stream carries what is
 * published while it is open: the server keeps nothing to replay.
 */
export function connect() {
    if (eventSource && eventSource.readyState !== EventSource.CLOSED) {
        console.log('[EventBus] Already connected');
        return;
    }
    
    const url = '/api/events';
    console.log(`[EventBus] Connecting to ${url}`);
    
    eventSource = new EventSource(url);
    armStall();
    
    eventSource.onopen = () => {
        console.log('[EventBus] Connected');
        reconnectAttempts = 0;
        armStall();
        dispatch('bus_connected', {});
    };
    
    eventSource.onmessage = (e) => {
        armStall();
        try {
            const event = JSON.parse(e.data);

            // Skip keepalives
            if (event.type === 'keepalive') return;

            // Detect server restart via boot_version change
            if (event.type === 'connected' && event.data?.boot_version) {
                const v = event.data.boot_version;
                if (knownBootVersion && knownBootVersion !== v) {
                    console.log(`[EventBus] Server restarted (boot ${knownBootVersion} → ${v})`);
                    dispatch('server_restarted', { old: knownBootVersion, new: v });
                }
                knownBootVersion = v;
            }

            // The Sapphire now running is another version than the one this
            // page was served by: the tab was left open across an update and
            // still runs the old scripts against the new routes. Said once per
            // version; main.js loads the page again when nothing is under way.
            const theirs = event.type === 'connected' ? event.data?.app_version : null;
            if (theirs && window.__appVersion && theirs !== window.__appVersion && theirs !== toldAppVersion) {
                toldAppVersion = theirs;
                console.log(`[EventBus] Sapphire is now ${theirs}, this page is ${window.__appVersion}`);
                dispatch('app_version_changed', { old: window.__appVersion, new: theirs });
            }

            // Skip events we originated (we already handled them locally)
            if (event.data?.origin && event.data.origin === sessionId) {
                console.log(`[EventBus] Skipping self-originated ${event.type}`);
                return;
            }

            // Dispatch to registered handlers
            dispatch(event.type, event.data, event.timestamp);

        } catch (err) {
            console.error('[EventBus] Parse error:', err, e.data);
        }
    };
    
    eventSource.onerror = (e) => {
        console.warn('[EventBus] Connection error, will reconnect');
        clearTimeout(stallTimer);
        eventSource.close();
        scheduleReconnect();
    };
}

// A half-open stream (phone lock, wifi handoff, a NAT that forgot it) stays
// "OPEN" and silent: every switch, delete and vault lock was missed with no
// sign (hunt 21). The server says something every 15 s, so 45 s of nothing
// means it is dead: close it and reconnect, which resyncs.
const STALL_MS = 45000;
let stallTimer = null;
function armStall() {
    clearTimeout(stallTimer);
    stallTimer = setTimeout(() => {
        if (!eventSource || eventSource.readyState === EventSource.CLOSED) return;
        console.warn('[EventBus] Silent for 45 s: reconnecting');
        eventSource.close();
        scheduleReconnect();
    }, STALL_MS);
}

/**
 * Disconnect from the event bus
 */
export function disconnect() {
    clearTimeout(stallTimer);
    if (reconnectTimeout) {
        clearTimeout(reconnectTimeout);
        reconnectTimeout = null;
    }
    
    if (eventSource) {
        eventSource.close();
        eventSource = null;
        console.log('[EventBus] Disconnected');
        dispatch('bus_disconnected', {});
    }
}

/**
 * Schedule a reconnection with exponential backoff
 */
function scheduleReconnect() {
    if (reconnectTimeout) return;
    
    const delay = Math.min(
        BASE_RECONNECT_DELAY * Math.pow(2, reconnectAttempts),
        MAX_RECONNECT_DELAY
    );
    
    console.log(`[EventBus] Reconnecting in ${delay}ms (attempt ${reconnectAttempts + 1})`);
    
    reconnectTimeout = setTimeout(() => {
        reconnectTimeout = null;
        reconnectAttempts++;
        connect();
    }, delay);
}

/**
 * Register an event handler
 * @param {string} eventType - Event type to listen for
 * @param {function} handler - Handler function(data, timestamp)
 * @returns {function} Unsubscribe function
 */
export function on(eventType, handler) {
    if (!handlers.has(eventType)) {
        handlers.set(eventType, new Set());
    }
    handlers.get(eventType).add(handler);
    
    // Return unsubscribe function
    return () => {
        const set = handlers.get(eventType);
        if (set) {
            set.delete(handler);
            if (set.size === 0) {
                handlers.delete(eventType);
            }
        }
    };
}

/**
 * Remove an event handler
 * @param {string} eventType - Event type
 * @param {function} handler - Handler to remove
 */
export function off(eventType, handler) {
    const set = handlers.get(eventType);
    if (set) {
        set.delete(handler);
    }
}

/**
 * Dispatch an event to all registered handlers
 */
export function dispatch(eventType, data, timestamp) {
    const set = handlers.get(eventType);
    if (set) {
        for (const handler of set) {
            try {
                handler(data, timestamp);
            } catch (err) {
                console.error(`[EventBus] Handler error for ${eventType}:`, err);
            }
        }
    }
    
    // Also dispatch wildcard handlers
    const wildcardSet = handlers.get('*');
    if (wildcardSet) {
        for (const handler of wildcardSet) {
            try {
                handler({ type: eventType, data, timestamp });
            } catch (err) {
                console.error('[EventBus] Wildcard handler error:', err);
            }
        }
    }
}

/**
 * Check if connected
 * @returns {boolean}
 */
export function isConnected() {
    return eventSource && eventSource.readyState === EventSource.OPEN;
}

// Clean up on page unload to prevent stale connections
window.addEventListener('beforeunload', () => {
    if (eventSource) {
        eventSource.close();
        eventSource = null;
    }
});

// Event type constants (mirror server-side)
export const Events = {
    // AI/Chat events
    AI_TYPING_START: 'ai_typing_start',
    AI_TYPING_END: 'ai_typing_end',
    MESSAGE_ADDED: 'message_added',
    MESSAGE_REMOVED: 'message_removed',
    CHAT_SWITCHED: 'chat_switched',
    CHAT_CREATED: 'chat_created',
    CHAT_CLEARED: 'chat_cleared',
    CHAT_TRIMMED: 'chat_trimmed',
    CHAT_COMPRESSED: 'chat_compressed',
    CHAT_ARCHIVED: 'chat_archived',
    CHAT_DELETED: 'chat_deleted',
    CHAT_RENAMED: 'chat_renamed',

    // TTS events
    TTS_PLAYING: 'tts_playing',
    TTS_STOPPED: 'tts_stopped',
    TTS_SPEAK: 'tts_speak',
    
    // STT events
    STT_RECORDING_START: 'stt_recording_start',
    STT_RECORDING_END: 'stt_recording_end',
    STT_PROCESSING: 'stt_processing',
    
    // Wakeword events
    WAKEWORD_DETECTED: 'wakeword_detected',
    
    // Tool events
    TOOL_EXECUTING: 'tool_executing',
    TOOL_COMPLETE: 'tool_complete',
    
    // System events
    PROMPT_CHANGED: 'prompt_changed',
    PROMPT_DELETED: 'prompt_deleted',
    COMPONENTS_CHANGED: 'components_changed',
    TOOLSET_CHANGED: 'toolset_changed',
    SPICE_CHANGED: 'spice_changed',
    SETTINGS_CHANGED: 'settings_changed',
    CHAT_SETTINGS_CHANGED: 'chat_settings_changed',
    
    // Context threshold events
    CONTEXT_WARNING: 'context_warning',
    CONTEXT_CRITICAL: 'context_critical',
    
    // Error events
    LLM_ERROR: 'llm_error',
    TTS_ERROR: 'tts_error',
    STT_ERROR: 'stt_error',
    
    // Continuity events
    CONTINUITY_TASK_STARTING: 'continuity_task_starting',
    CONTINUITY_TASK_COMPLETE: 'continuity_task_complete',
    CONTINUITY_TASK_PROGRESS: 'continuity_task_progress',
    CONTINUITY_TASK_ERROR: 'continuity_task_error',

    // Plugin events
    PLUGIN_RELOADED: 'plugin_reloaded',
    PLUGIN_LOAD_ERROR: 'plugin_load_error',
    PLUGIN_NOTICE: 'plugin_notice',   // generic plugin->UI toast: {plugin, message, severity}

    // Mind data changed — tool or UI wrote to memory/goal/knowledge/people.
    // Payload: {domain, scope, action}. Mind view uses it to live-refresh.
    MIND_CHANGED: 'mind_changed',

    // Re-embed pipeline progress. Payload = full status snapshot from the
    // worker (running, total, done, current_table, errors, last_error).
    REEMBED_PROGRESS: 'reembed_progress',

    // Agent events
    AGENT_SPAWNED: 'agent_spawned',
    AGENT_COMPLETED: 'agent_completed',
    AGENT_DISMISSED: 'agent_dismissed',

    // User interaction events (avatar state triggers + overlay)
    USER_TYPING: 'user_typing',       // User is typing in chat input
    USER_SENT: 'user_sent',           // User sent a message — data: {text}
    CHAT_CHUNK: 'chat_chunk',         // AI streaming text chunk — data: {text}

    // Notification center (shared/notify.js owns these; listed for discovery)
    NOTIFICATION: 'notification',             // a row born or changed state
    NOTIFICATION_PROGRESS: 'notification_progress',
    NOTIFICATION_FLASH: 'notification_flash', // a toast with no row
    NOTIFICATIONS_READ: 'notifications_read',

    // Connection events
    CONNECTED: 'connected',           // Server confirms SSE subscription
    BUS_CONNECTED: 'bus_connected',   // Client-side: EventSource opened
    BUS_DISCONNECTED: 'bus_disconnected',
    SERVER_RESTARTED: 'server_restarted',  // Boot version changed — caches stale
    APP_VERSION_CHANGED: 'app_version_changed'  // the server is another version than this page: {old, new}
};