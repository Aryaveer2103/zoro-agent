"""Turn a recording from record_demo.py into the README's picture.

    .venv/bin/python scripts/demo_gif.py RECORDING OUTPUT.gif

Nothing is cut out. The waits for the model run faster, and the caption says so and how much."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

WINDOW = "crop=1120:740:80:30"  # The window inside the private desktop.


def main() -> None:
    folder, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    marks = {text: at for at, text in reversed(json.loads((folder / "marks.json").read_text()))}
    sent, asked, done, back = (marks[k] for k in ("sent", "question", "done", "take back"))
    frames = sorted((float(p.stem), p) for p in (folder / "frames").glob("*.jpg"))
    parts = [
        (frames[0][0] + 1, sent + 0.4, 1.5),
        (sent + 0.4, asked - 0.2, 6),
        (asked - 0.2, asked + 4.2, 1),
        (asked + 4.2, done - 0.3, 20),
        (done - 0.3, done + 4, 1),
        (back - 0.5, frames[-1][0], 1),
    ]
    with tempfile.TemporaryDirectory() as name:
        videos = []
        for number, (start, end, speed) in enumerate(parts):
            chosen = [(at, p) for at, p in frames if start <= at < end]
            listing = Path(name) / f"{number}.txt"
            rows = []
            for (at, path), following in zip(chosen, [*chosen[1:], (end, None)], strict=True):
                rows.append(f"file '{path}'\nduration {(following[0] - at) / speed:.4f}")
            listing.write_text("\n".join(rows) + f"\nfile '{chosen[-1][1]}'\n")
            text = "Real time" if speed == 1 else f"{speed}x faster"
            text += ", waiting for the free model service" if speed >= 6 else ""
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
