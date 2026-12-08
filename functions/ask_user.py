# functions/ask_user.py - a question card with clickable options (core/ask_card.py)
"""
The AI's AskUserQuestion. The result carries the ASK marker; the browser draws
the card in her bubble and the user's picks come back as THEIR next message, so
the answer is an ordinary turn (inbox, history, voice all unchanged). The tool
never waits: her turn ends, the user's starts.
"""
import logging

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '❓'
TOOL_CATEGORY = 'agents'
AVAILABLE_FUNCTIONS = ['ask_user']

TOOLS = [
    {
        "type": "function",
        "class": "chat",
        "is_local": True,
        "function": {
            "name": "ask_user",
            "description": (
                "Show the user a question card: clickable options plus a type-your-own box. For a choice that is "
                "genuinely theirs. Up to 4 questions (tabs), 2-6 options each. Their picks arrive as their next "
                "message, so ask, call this, then end your turn - do not wait or re-ask. They may dismiss it or just "
                "type. On voice, say the options aloud."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 4,
                        "description": "The questions, in order",
                        "items": {
                            "type": "object",
                            "properties": {
                                "question": {"type": "string", "description": "Full sentence"},
                                "header": {"type": "string", "description": "Tab label, 1-2 words"},
                                "options": {
                                    "type": "array",
                                    "minItems": 2,
                                    "maxItems": 6,
                                    "description": "2-6 choices; a type-your-own box is always added",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "label": {"type": "string", "description": "1-5 words"},
                                            "description": {"type": "string", "description": "What picking it means (optional)."}
                                        },
                                        "required": ["label"]
                                    }
                                },
                                "multi_select": {"type": "boolean", "description": "Several may be picked (default false)"}
                            },
                            "required": ["question", "options"]
                        }
                    }
                },
                "required": ["questions"]
            }
        }
    }
]


def _screen_note():
    """A hint when no browser seems to be on this chat right now - the card
    waits in history either way, but she should say the options aloud."""
    try:
        from core.api_fastapi import get_system
        from core.event_bus import get_event_bus
        sm = get_system().llm_chat.session_manager
        here = sm._effective_chat_name() or ''
        from core import acting
        # a browser of THIS person's: another person's open tab is not the one the card is for
        on_screen = (get_event_bus().subscriber_count(acting.person() or acting.ONE) > 0
                     and here == (sm.get_active_chat_name() or ''))
    except Exception:
        return ''
    if on_screen:
        return ''
    return " No browser seems to be on this chat right now - the card is there when they look; say the options aloud too."


def _no_surface():
    from core.ui_markers import no_surface
    return no_surface()


def execute(function_name, arguments, config):
    if function_name != 'ask_user':
        return f"Unknown function: {function_name}", False
    from core import ask_card
    why = _no_surface()
    if why:
        return f"ask_user: no one can see a card here ({why}). Ask the question in your text instead.", False
    try:
        payload = ask_card.normalize((arguments or {}).get('questions'))
    except ValueError as e:
        return f"ask_user: {e}", False
    n = len(payload['questions'])
    text = (f"Card shown with {n} question{'s' if n != 1 else ''}. Their answers arrive as their next "
            f"message - end your turn now.{_screen_note()}")
    return text + "\n" + ask_card.marker(payload['questions'], payload['id']), True
