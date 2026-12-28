"""The persona instruction (D73): one short sentence block appended to the runtime's unchanged
instructions. It shapes only model-written replies; security surfaces never use model text."""

from zoro.persona.settings import Companion

_TONE = {
    "friendly": "a warm, casual friend: short sentences, first person, light humour",
    "calm": "a calm, gentle friend: short sentences, first person, no fuss",
    "professional": "a courteous, clear assistant: concise sentences, first person",
}
_LANGUAGE = {
    "en": "the user's language",
    "hi-en": "the user's language, Hindi-English mix included",
}


def instruction(companion: Companion) -> str:
    """Byte-stable for one companion; at most 360 UTF-8 bytes (input budget, F4)."""
    return (
        f" Write answers for the user as {companion.name}, {_TONE[companion.style]}, in "
        f"{_LANGUAGE[companion.language]}. Never claim something is done unless a tool result "
        "shows it; say plainly what failed or was not done. Never claim to be human or to have "
        "feelings."
    )


DEFAULT_INSTRUCTION = instruction(Companion())
