"""Manual Windows Credential Manager proof; synthetic key, no network, no key output."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.hub import ModelHub
from zoro.intelligence.generative.registry import ModelChoice
from zoro.intelligence.generative.secret_scan import scan
from zoro.session import Session, run_goal
from zoro.tools.registry import ToolRegistry


async def run():
    store = CredentialStore()
    name = "proof-" + uuid4().hex
    key = uuid4().hex
    root = Path("artifacts/phase-m/credential-proof")
    report = {}
    try:
        await store.set(name, key)
        report["readback"] = await store.get(name) == key
        report["enumerated"] = (await store.keys()).get(name) == key
        body = {
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "finish",
                                    "arguments": json.dumps({"result": key}),
                                }
                            }
                        ]
                    }
                }
            ]
        }
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body))
        ) as client:
            hub = ModelHub(client, store=store, verified_path=root / "verified.json")
            await hub.initialize(ModelChoice.parse("ollama:proof"))

            async def refuse(pending):
                raise AssertionError("No approval expected")

            await run_goal(
                Session(RuntimeConfig(), root, hub, ToolRegistry(), None),
                AgentState(goal="credential redaction proof"),
                refuse,
            )
            await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(
                (root / "window.json").write_text, json.dumps(hub.view()), encoding="utf-8"
            )
        report["artifacts"] = await asyncio.to_thread(
            scan, [root], list((await store.keys()).values())
        )
    finally:
        await store.remove(name)
        report["deleted"] = await store.get(name) is None and name not in await store.keys()
    await asyncio.to_thread(
        (root / "proof.json").write_text, json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))
    return int(
        not report["readback"]
        or not report["enumerated"]
        or not report["deleted"]
        or report["artifacts"]["matches"] != 0
    )


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(run()))
    except Exception:
        print("Credential Manager proof failed; no credential details retained")
        raise SystemExit(1) from None
