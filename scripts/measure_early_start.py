"""How much sooner a spoken task has its page when Zoro's browser starts during the sentence (D197).

    python scripts/measure_early_start.py --runs 10

A small local page, Zoro's own headless browser, no model and no microphone. "Without" starts the
browser when the first step needs it; "with" starts it 1.5 s before, as the live text does. The time
runs from the end of the sentence to the finished page."""

import argparse
import asyncio
import statistics
import tempfile
import time
from pathlib import Path

from zoro.tools.browser.on_demand import OnDemandBrowser


async def page(reader, writer):
    await reader.readuntil(b"\r\n\r\n")
    body = b"<title>Town</title><h1>Opening hours</h1><p>9 to 17</p>"
    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\nContent-Length: "
    writer.write(head + str(len(body)).encode() + b"\r\n\r\n" + body)
    await writer.drain()
    writer.close()


async def one(folder, address, early):
    async with OnDemandBrowser(
        artifact_dir=folder, headless=True, trusted_destinations=(address,)
    ) as browser:
        speaking = asyncio.create_task(browser.warm()) if early else None
        await asyncio.sleep(1.5)  # The rest of the sentence.
        start = time.perf_counter()
        await browser.navigate(address)
        took = (time.perf_counter() - start) * 1000
        if speaking is not None:
            await speaking
        return took


async def main(runs):
    server = await asyncio.start_server(page, "127.0.0.1", 0)
    address = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    with tempfile.TemporaryDirectory() as folder:
        await one(Path(folder), address, False)  # The very first start fills the disk cache.
        found = {True: [], False: []}
        for _ in range(runs):
            for early in (False, True):
                found[early].append(await one(Path(folder), address, early))
    server.close()
    for early, words in ((False, "without"), (True, "with")):
        times = sorted(found[early])
        print(f"{words:8} median {statistics.median(times):6.0f} ms, slowest {times[-1]:6.0f} ms")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    asyncio.run(main(parser.parse_args().runs))
