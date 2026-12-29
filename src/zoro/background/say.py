"""Shows one of Zoro's fixed sentences and ends (D180): `python -m zoro.background.say timer`."""

import asyncio
import sys

from zoro.notify import Notice, notify

WORDS = {
    "timer": Notice.TIMER,
    "done": Notice.DOWNLOADED,
    "stopped": Notice.DOWNLOAD_STOPPED,
    "waiting": Notice.WAITING,
}


def main() -> int:
    notice = WORDS.get(sys.argv[1] if len(sys.argv) == 2 else "")
    return 0 if notice is not None and asyncio.run(notify(notice)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
