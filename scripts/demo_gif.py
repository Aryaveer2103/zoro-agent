"""Turn a recording from record_demo.py into the README's picture.

    .venv/bin/python scripts/demo_gif.py RECORDING OUTPUT.gif

Real time where the caption gives no other speed. Two pauses between the steps are left out."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

WINDOW = "crop=1120:740:80:30"  # The window inside the private desktop.


def main() -> None:
    folder, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    said = json.loads((folder / "marks.json").read_text())
    marks = {text: at for at, text in reversed(said)}
    spent = {
        name: json.loads(text.split(": ", 1)[1])
        for name in ("first", "second")
        for _, text in said
        if text.startswith(f"{name} spent: ")
    }
    frames = sorted((float(p.stem), p) for p in (folder / "frames").glob("*.jpg"))
    calls, seconds = spent["first"]["model_calls"], spent["first"]["seconds"]
    again = spent["second"]["seconds"]
    assert spent["second"]["model_calls"] == 0
    asked, saved = marks["first question"], marks["saved"]
    parts = [  # From, to, how much faster, what the line under the picture says.
        (frames[0][0] + 1, marks["first sent"], 2, "You say it once"),
        (marks["first sent"], asked, 1, "1. Your own subscription thinks"),
        (asked, marks["first done"], 1, "It shows the exact plan and asks"),
        (
            marks["first done"],
            marks["first done"] + 2.2,
            1,
            f"Done: {seconds:.1f} s of work, {calls} model calls",
        ),
        (marks["offer"] - 0.6, saved, 1.5, "Zoro keeps the rule, if you say yes"),
        (marks["second sent"] - 2.6, marks["second sent"], 1.5, "2. New files, the same sentence"),
        (marks["second sent"], marks["second done"], 1, "A new plan at once, and it asks again"),
        (
            marks["second done"],
            marks["take back"],
            1,
            f"Done: {again:.2f} s of work, no model call",
        ),
        (marks["take back"], frames[-1][0], 1, "3. One click takes it back"),
    ]
    with tempfile.TemporaryDirectory() as name:
        videos = []
        for number, (start, end, speed, words) in enumerate(parts):
            chosen = [(at, p) for at, p in frames if start <= at < end]
            listing = Path(name) / f"{number}.txt"
            rows = []
            for (at, path), following in zip(chosen, [*chosen[1:], (end, None)], strict=True):
                rows.append(f"file '{path}'\nduration {(following[0] - at) / speed:.4f}")
            listing.write_text("\n".join(rows) + f"\nfile '{chosen[-1][1]}'\n")
            text = words + (f"  ({speed}x faster)" if speed != 1 else "")
            text = text.replace(":", chr(92) + ":")
            caption = (
                f"{WINDOW},scale=960:-2:flags=lanczos,pad=iw:ih+34:0:0:color=0x1b1d22,"
                f"drawtext=font=Sans:text='{text}':fontsize=15:fontcolor=0xc8ccd4:"
                "x=(w-text_w)/2:y=h-25,fps=10,format=yuv444p"
            )
            video = Path(name) / f"{number}.mkv"
            command = ["ffmpeg", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing)]
            subprocess.run([*command, "-vf", caption, "-c:v", "ffv1", str(video)], check=True)
            videos.append(f"file '{video}'")
        joined = Path(name) / "all.txt"
        joined.write_text("\n".join(videos) + "\n")
        look = "split[a][b];[a]palettegen=max_colors=96:stats_mode=diff[p];"
        look += "[b][p]paletteuse=dither=none:diff_mode=rectangle"
        command = ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(joined)]
        subprocess.run([*command, "-filter_complex", look, str(output)], check=True)
    print(output, output.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
