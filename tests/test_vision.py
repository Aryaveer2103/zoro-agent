"""D142: one picture goes into one model call, from memory, for models that can see."""

import base64
import json

import httpx
import pytest

from zoro.agent.context import input_bytes
from zoro.agent.decisions import NextAction
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Picture
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.intelligence.generative.native import AnthropicProvider, ResponsesProvider
from zoro.intelligence.generative.vision import sees_images
from zoro.policy.risk import ActionRisk
from zoro.tools.browser.playwright_backend import PlaywrightBackend
from zoro.tools.browser.tools import register_browser_tools, register_look
from zoro.tools.registry import ToolRegistry

PNG = b"\x89PNG-not-really"


class Browser:
    async def look(self):
        return Picture(data=PNG, media_type="image/png"), 800, 600


class Model:
    def __init__(self, *script):
        self.script, self.requests = list(script), []

    async def generate(self, request):
        self.requests.append(request)
        return Generation(data=self.script.pop(0))


def tool(name, **arguments):
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


async def run(can_see=True):
    registry = ToolRegistry()
    register_look(registry, Browser(), lambda: can_see)
    model = Model(tool("browser.look"), tool("browser.look"), {"kind": "fail", "reason": "a"})
    model.script[1] = {"kind": "finish", "result": "seen", "evidence_call_ids": []}
    state = AgentState(goal="What is on the chart?")
    await AgentRuntime(model, registry, config=RuntimeConfig(max_iterations=4)).run(state)
    return model, state, registry


async def test_a_picture_goes_into_the_next_call_only_and_into_no_file():
    model, state, registry = await run()
    assert state.status == Status.COMPLETED
    assert registry.specs()[0].risk == ActionRisk.READ
    first, second = model.requests
    assert first.pictures == [] and [p.data for p in second.pictures] == [PNG]
    saved = state.model_dump_json()
    assert base64.b64encode(PNG).decode() not in saved and "not-really" not in saved
    assert state.observations[0].data["width"] == 800
    assert "pictures" not in second.model_dump_json()
    # A budget counts what a picture costs.
    bare = second.model_copy(update={"pictures": []})
    assert input_bytes(second) >= input_bytes(bare) + 4_000


async def test_a_model_that_cannot_see_gets_a_clear_refusal():
    model, state, _ = await run(can_see=False)
    assert state.observations[0].error.code == "vision_unsupported"
    assert model.requests[1].pictures == []


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("openai/gpt-oss-120b", False),
        ("gpt-5.6", True),
        ("claude-opus-5-6", True),
        ("google/gemini-3.5-flash", True),
        ("llama3.2-vision:11b", True),
        ("qwen2.5-vl:7b", True),
        ("llama-3.3-70b-versatile", False),
        ("something-new", False),
        # With the provider before it, as a choice is saved.
        ("chatgpt:gpt-5.6", True),
        ("google:gemini-3.8-flash", True),
        ("xai:grok-4.6", True),
        ("openrouter:google/gemini-3.5-flash", True),
        ("claude-code:claude-opus-5-6", True),
        ("antigravity:gemini-4-argon", True),
        ("grok-build:grok-4.6", False),  # Its program turns pictures into text.
        ("ollama:llama3.3:70b", False),
    ],
)
def test_only_models_known_to_see_are_shown_pictures(model, expected):
    assert sees_images(model) is expected


async def sent(provider_class, reply, **options):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=reply)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = provider_class(
            client, base_url="https://x.test/v1", model="m", api_key="k" * 20, **options
        )
        request = GenerationRequest(
            instructions="i",
            context={"goal": "g", "tools": []},
            output_schema=NextAction.json_schema(),
            pictures=[Picture(data=PNG, media_type="image/png")],
        )
        try:
            await provider.generate(request)
        except ProviderError:
            pass  # Only the request matters here.
    return seen[0]


async def test_every_protocol_carries_the_picture_in_its_own_form():
    encoded = base64.b64encode(PNG).decode()
    for action_format in ("tools", "json_object"):
        body = await sent(CompatibleProvider, {}, action_format=action_format)
        text, image = body["messages"][-1]["content"]
        assert text["type"] == "text"
        assert image["image_url"]["url"] == f"data:image/png;base64,{encoded}"
    body = await sent(AnthropicProvider, {})
    assert body["messages"][0]["content"][1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": encoded},
    }
    body = await sent(ResponsesProvider, {})
    assert body["input"][0]["content"][1] == {
        "type": "input_image",
        "image_url": f"data:image/png;base64,{encoded}",
    }


@pytest.mark.browser
async def test_the_picture_hides_secret_fields_and_stays_small(tmp_path):
    page = (
        "<body style='margin:0'><input type=password value=hunter2 id=p "
        "style='display:block;width:300px;height:60px;background:#0f0'>"
        "<canvas id=c width=200 height=100></canvas>"
    )
    async with PlaywrightBackend(artifact_dir=tmp_path) as browser:
        await browser._current_page().set_content(page)
        picture, width, height = await browser.look()
        assert picture.media_type == "image/jpeg" and picture.data[:2] == b"\xff\xd8"
        assert 0 < width <= 1280 and 0 < height <= 1280 and len(picture.data) < 400_000
        colour = await browser._current_page().evaluate(
            """async data => { const i = new Image(); i.src = 'data:image/jpeg;base64,' + data;
            await i.decode(); const c = document.createElement('canvas'); c.width = i.width;
            c.height = i.height; const x = c.getContext('2d'); x.drawImage(i, 0, 0);
            return Array.from(x.getImageData(150, 30, 1, 1).data) }""",
            base64.b64encode(picture.data).decode(),
        )
        assert colour[1] < 100  # The green field is painted over.
    assert not list(tmp_path.rglob("*.jp*g")) and not list(tmp_path.rglob("*.png"))


def test_the_look_tool_is_not_in_the_catalog_by_default():
    registry = ToolRegistry()
    register_browser_tools(registry, Browser())
    assert "browser.look" not in {s.name for s in registry.specs()}


async def test_the_front_window_can_be_seen_only_if_it_is_allowed():
    from test_desktop import desktop

    from zoro.desktop.tools import register_desktop_look
    from zoro.tools.base import ToolCall, ToolError

    async with desktop() as (controller, registry, fake):
        register_desktop_look(registry, controller, lambda: True)
        prepared = registry.prepare(ToolCall(name="desktop.look", arguments={}))
        result = await prepared.execute()
        assert result.picture.data.startswith(b"\xff\xd8")
        assert "picture" not in result.model_dump()
        fake.foreground_hwnd = 11  # Mail is not in the allowlist.
        with pytest.raises(ToolError) as caught:
            await registry.prepare(ToolCall(name="desktop.look", arguments={})).execute()
        assert caught.value.code == "desktop_app_not_allowed"
