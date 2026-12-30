"""Hidden terminal entry of model keys; never accepted as command-line arguments."""

import argparse
import asyncio
import getpass
import sys

from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.intelligence.generative.registry import PROVIDERS, ModelChoice
from zoro.platform import PlatformUnavailable, System, current
from zoro.platform.secrets import store_name

_ENGINES = {p.id for p in PROVIDERS if p.auth_kind == "engine"}
_FAILED = {
    System.WINDOWS: "Credential operation failed; use a Windows terminal and Credential Manager",
    System.LINUX: "Credential operation failed; unlock the Secret Service keyring and retry",
}


async def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="zoro-models")
    parser.add_argument("command", choices=("add", "remove", "list", "purge", "sign-in"))
    parser.add_argument("provider", nargs="?", choices=[p.id for p in PROVIDERS])
    parser.add_argument(
        "--base-url", help="Required for compatible; binds the key to this endpoint"
    )
    args = parser.parse_args(argv)
    if args.command not in ("list", "purge") and args.provider is None:
        parser.error("add/remove require a provider")
    if args.command == "sign-in" or args.provider in _ENGINES:
        return await _engine(parser, args.command, args.provider)
    store = CredentialStore()
    try:
        if args.command == "purge":
            # U.3 (D81): the uninstaller's "remove stored keys"; only Zoro's own entries.
            names = list(await store.keys())
            for name in names:
                await store.remove(name)
            print(f"Removed {len(names)} Zoro keys from {store_name()}")
            return 0
        if args.command == "list":
            for spec in PROVIDERS:
                if spec.id == "compatible":
                    print("compatible: endpoint-specific; use --base-url")
                elif spec.auth_kind == "engine":
                    print(f"{spec.id}: your own program; zoro-models sign-in {spec.id}")
                elif spec.auth_kind == "none":
                    print(f"{spec.id}: local, no key")
                elif spec.auth_kind == "oauth":
                    signed_in = await store.get(spec.id) is not None
                    print(f"{spec.id}: " + ("signed in" if signed_in else "not signed in"))
                else:
                    print(f"{spec.id}: " + ("key stored" if await store.get(spec.id) else "no key"))
            return 0
        if args.provider == "chatgpt":
            return await _chatgpt(store, args.command == "add")
        choice = ModelChoice.parse(f"{args.provider}:placeholder", base_url=args.base_url)
        if choice.provider.auth_kind == "none":
            parser.error("This local provider does not use a key")
        if args.command == "add":
            # getpass refuses an insecure fallback: no echo and no key in argv/env.
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = await asyncio.to_thread(getpass.getpass, "API key (hidden): ")
            await store.set(choice.credential_id, key)
            del key
            print(f"Key stored in {store_name()}")
        else:
            await store.remove(choice.credential_id)
            print(f"Key removed from {store_name()}")
        return 0
    except PlatformUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (CredentialError, getpass.GetPassWarning, EOFError):
        print(_FAILED.get(current(), "Credential operation failed"), file=sys.stderr)
        return 1


async def _engine(parser: argparse.ArgumentParser, command: str, name: str) -> int:
    """The vendor's own sign-in, here in this terminal. Zoro does not read what is shown."""
    from zoro.engines import offered
    from zoro.engines.base import EngineError

    engine = offered().get(name)
    if command != "sign-in" or engine is None:
        parser.error(f"Use: zoro-models sign-in {name}, for a subscription program")
    try:
        start = engine.sign_in()
    except EngineError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if start:
        await (await asyncio.create_subprocess_exec(*start)).wait()
    status = await engine.status()
    print(status.next or f"{engine.name} is ready. Choose a {name}: model in Zoro.")
    return 0 if status.ready else 1


async def _chatgpt(store: CredentialStore, sign_in: bool) -> int:
    """`add chatgpt` signs in through the browser; `remove chatgpt` signs out and forgets it."""
    import webbrowser

    import httpx

    from zoro.intelligence.generative.chatgpt import MANAGE_USAGE, ChatGPT, SignInError

    async with httpx.AsyncClient(timeout=30) as client:
        session = ChatGPT(client, store)
        if not sign_in:
            confirmed = await session.sign_out(forget=True)
            print("Signed out of ChatGPT.")
            if not confirmed:
                print("OpenAI did not confirm it. Disconnect Zoro in ChatGPT Settings.")
            return 0
        print("Your browser opens. Sign in there and allow Zoro to use your ChatGPT plan.")
        try:
            await session.sign_in(lambda url: asyncio.to_thread(webbrowser.open, url))
        except SignInError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print("You are using your ChatGPT plan.")
        print(f"Manage usage: {MANAGE_USAGE}")
        return 0


def main() -> None:
    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
