"""Measure "Hello Zoro" (D160): missed wakes, false wakes per hour and CPU use.

uv run python scripts/measure_wake.py --clips FOLDER --speech FOLDER --model FOLDER

--clips: generated 16 kHz float .npy files, `pos-*` with the phrase and `near-*` without it.
--speech: any folder of recordings without the phrase (LibriSpeech dev-clean was used)."""

import argparse
import json
import time
from pathlib import Path

import numpy as np

from zoro.voice.audio import CHUNK_SAMPLES
from zoro.voice.wake import SAMPLE_RATE, HelloZoro, SmallEars


def pcm(audio):
    return (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()


def recording(path):
    import av

    resample = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    with av.open(str(path)) as source:
        frames = [f for frame in source.decode(audio=0) for f in resample.resample(frame)]
    data = np.concatenate([frame.to_ndarray().ravel() for frame in frames])
    return data.astype(np.float32) / 32768


def hits(wake, audio):
    data, step, found, rest = pcm(audio), CHUNK_SAMPLES * 2, 0, 0
    for i in range(0, len(data) - step + 1, step):
        rest -= 1
        if wake.detect(data[i : i + step]) and rest <= 0:
            found, rest = found + 1, 25  # The window listens to the command for a while.
    return found


def mixed(audio, noise, snr, rng):
    if noise is None:
        return audio
    start = rng.integers(0, len(noise) - len(audio))
    part = noise[start : start + len(audio)]
    loud = np.abs(audio) > 0.01
    power = (audio[loud] ** 2).mean() / 10 ** (snr / 10)
    return audio + part * np.sqrt(power / ((part**2).mean() + 1e-12))


def clips(args, ears, rng, part, parts):
    out, pad = {}, quiet_room(1)
    talk = [np.load(f) for f in sorted(args.clips.glob("talk-*.npy"))]
    babble = sum(np.resize(np.concatenate(talk[i::4]), SAMPLE_RATE * 60) for i in range(4))
    noises = {
        "clean": (None, 0),
        "hiss 10 dB": (rng.normal(0, 1, SAMPLE_RATE * 60).astype(np.float32), 10),
        "people talking 10 dB": (babble, 10),
        "people talking 5 dB": (babble, 5),
    }
    for kind in ("pos", "near"):
        files = sorted(args.clips.glob(f"{kind}-*.npy"))[part::parts]
        for name, (noise, snr) in noises.items():
            found = 0
            for file in files:
                wake = HelloZoro(ears, sensitivity=args.sensitivity)
                audio = np.concatenate([pad, np.load(file), pad])
                found += hits(wake, mixed(audio, noise, snr, rng)) > 0
            out[f"{kind}, {name}"] = [found, len(files)]
    return out


def quiet_room(seconds):
    return np.random.default_rng(3).normal(0, 0.001, SAMPLE_RATE * seconds).astype(np.float32)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clips", type=Path)
    parser.add_argument("--speech", type=Path)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--minutes", type=float, default=60)
    parser.add_argument("--sensitivity", type=float, default=0.5)
    parser.add_argument("--part", default="0/1", help="run one part of the speech, e.g. 1/3")
    args = parser.parse_args()
    ears, rng = SmallEars(args.model), np.random.default_rng(7)
    part, parts = map(int, args.part.split("/"))
    out = {"sensitivity": args.sensitivity}
    if args.clips:
        out |= clips(args, ears, rng, part, parts)
    if args.speech:
        files = sorted(args.speech.rglob("*.flac")) + sorted(args.speech.rglob("*.wav"))
        rng.shuffle(files)
        wake, heard, false, where = HelloZoro(ears, sensitivity=args.sensitivity), 0.0, 0, []
        cpu = 0.0
        for file in files[part::parts]:
            if heard >= args.minutes * 60:
                break
            audio = recording(file)
            began = time.process_time()
            found = hits(wake, audio)
            cpu += time.process_time() - began
            heard += len(audio) / SAMPLE_RATE
            false += found
            where += [file.name] * found
        out["speech"] = {
            "hours": round(heard / 3600, 3),
            "false wakes": false,
            "where": where,
            "CPU % of one core while people talk without pause": round(100 * cpu / heard, 1),
            "model checks per minute": round(wake.checks / heard * 60, 1),
        }
    quiet = HelloZoro(ears)
    began = time.process_time()
    hits(quiet, quiet_room(60))
    out["CPU % of one core in a quiet room"] = round(100 * (time.process_time() - began) / 60, 2)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
