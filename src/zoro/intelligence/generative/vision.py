"""Which models can see, and a picture in each vendor's form (D142).

No endpoint reports this reliably, so it goes by model name and an unknown model counts as blind:
a picture sent to a text-only model is an error or, worse, silently ignored.
"""

import base64
import re
from typing import Any, Literal

from zoro.contracts import Picture

_SEES = re.compile(
    r"(^|[/:])(claude-|gemini-|gpt-4o|gpt-4\.1|gpt-[5-9]|chatgpt-|o[34]($|-(?!mini-high))|pixtral|"
    r"llama-4|gemma-?[34]|grok-4|mistral-(small|medium)-[34])"
    r"|vision|llava|moondream|minicpm-v|[-.\d]vl\b|-vl-|qwen3?\.?[678]?-?omni",
    re.IGNORECASE,
)
_BLIND = re.compile(r"gpt-oss|codex-mini|embed|whisper|audio|tts|image-gen", re.IGNORECASE)


def sees_images(model: str) -> bool:
    if model.startswith("grok-build:"):
        return False  # The program turns a tool's picture into a long text (D225).
    return bool(_SEES.search(model)) and not _BLIND.search(model)


_COMPANIES = {
    "anthropic": "Anthropic", "anthropic-messages": "Anthropic", "claude-code": "Anthropic",
    "openai": "OpenAI", "openai-responses": "OpenAI", "chatgpt": "OpenAI", "codex": "OpenAI",
    "gemini": "Google", "google": "Google", "groq": "Groq", "xai": "xAI", "mistral": "Mistral",
    "grok-build": "xAI", "antigravity": "Google",
    "openrouter": "OpenRouter and the company behind the model",
}  # fmt: skip


def picture_goes_to(choice: str, local: bool = False) -> str:
    """Who receives a picture, in words for the person: the company, or this computer."""
    provider, _, model = choice.partition(":")
    if local or provider in ("ollama", "lmstudio"):
        return f"the model {model or choice} on this computer"
    company = _COMPANIES.get(provider)
    if company is None:
        return f"the server you set up for {model or choice}"
    return f"{company} ({model or provider})"


def with_pictures(
    text: str, pictures: list[Picture], protocol: Literal["compatible", "anthropic", "responses"]
) -> str | list[dict[str, Any]]:
    """The user message: plain text as always, or text and picture parts."""
    if not pictures:
        return text
    kind = "input_text" if protocol == "responses" else "text"
    parts: list[dict[str, Any]] = [{"type": kind, "text": text}]
    for picture in pictures:
        data = base64.b64encode(picture.data).decode("ascii")
        url = f"data:{picture.media_type};base64,{data}"
        if protocol == "anthropic":
            source = {"type": "base64", "media_type": picture.media_type, "data": data}
            parts.append({"type": "image", "source": source})
        elif protocol == "responses":
            parts.append({"type": "input_image", "image_url": url})
        else:
            parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts
