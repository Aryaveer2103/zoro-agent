"""Voice model files (D29). Never in git: `zoro-voice-setup` downloads each file from its
official source into %LOCALAPPDATA%\\Zoro\\models\\ and keeps it only if its SHA-256 matches
the hash pinned here. The shell checks the same hashes before it loads anything."""

import hashlib
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import httpx

from zoro.platform import local_data
from zoro.product import DATA_FOLDER

SETUP_COMMAND = "zoro-voice-setup"
SOURCES = {"huggingface.co", "github.com"}
_CHUNK = 1 << 20


@dataclass(frozen=True)
class ModelFile:
    path: str  # Relative to the model folder, "/"-separated.
    url: str
    sha256: str
    size: int


class ModelRefused(RuntimeError):
    pass


# faster-whisper's own source for "large-v3-turbo" (mobiuslabsgmbh, renamed dropbox-dash),
# pinned to one commit. MIT licence.
WHISPER_DIR = "whisper-large-v3-turbo"
WHISPER_REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
_WHISPER = (
    f"https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo/resolve/{WHISPER_REVISION}"
)
# kokoro-onnx's model release (Kokoro-82M v1.0, Apache-2.0).
KOKORO_DIR = "kokoro"
_KOKORO = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
# D160: Systran's faster-whisper conversion of Whisper tiny.en (MIT), pinned to one commit. It only
# answers "was that Hello Zoro?"; model.bin's hash is Hugging Face's LFS SHA-256 for that commit,
# the others were hashed on 28 Dec 2026 after their git blob SHA-1 matched the commit's listing.
WAKE_DIR = "whisper-tiny.en"
WAKE_REVISION = "0d3d19a32d3338f10357c0889762bd8d64bbdeba"
_WAKE = f"https://huggingface.co/Systran/faster-whisper-tiny.en/resolve/{WAKE_REVISION}"

# The model.bin hash equals Hugging Face's LFS SHA-256 for that commit; the other hashes were
# taken from the first HTTPS download on 13 Oct 2026.
WHISPER_FILES = (
    ModelFile(
        f"{WHISPER_DIR}/config.json",
        f"{_WHISPER}/config.json",
        "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e",
        2263,
    ),
    ModelFile(
        f"{WHISPER_DIR}/model.bin",
        f"{_WHISPER}/model.bin",
        "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da",
        1617884929,
    ),
    ModelFile(
        f"{WHISPER_DIR}/preprocessor_config.json",
        f"{_WHISPER}/preprocessor_config.json",
        "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711",
        340,
    ),
    ModelFile(
        f"{WHISPER_DIR}/tokenizer.json",
        f"{_WHISPER}/tokenizer.json",
        "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd",
        2710337,
    ),
    ModelFile(
        f"{WHISPER_DIR}/vocabulary.json",
        f"{_WHISPER}/vocabulary.json",
        "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1",
        1068114,
    ),
)
# int8 rather than fp32: about 15 % faster on this CPU and 92 MB instead of 326 MB (M4).
KOKORO_MODEL = f"{KOKORO_DIR}/kokoro-v1.0.int8.onnx"
KOKORO_VOICES = f"{KOKORO_DIR}/voices-v1.0.bin"
KOKORO_FILES = (
    ModelFile(
        KOKORO_MODEL,
        f"{_KOKORO}/kokoro-v1.0.int8.onnx",
        "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
        92361271,
    ),
    ModelFile(
        KOKORO_VOICES,
        f"{_KOKORO}/voices-v1.0.bin",
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
        28214398,
    ),
)
WAKE_FILES = (
    ModelFile(
        f"{WAKE_DIR}/config.json",
        f"{_WAKE}/config.json",
        "14b1b421a90349bc551b881461426b561a874049cb9e4c4864f2ca384f6a7cc5",
        2317,
    ),
    ModelFile(
        f"{WAKE_DIR}/model.bin",
        f"{_WAKE}/model.bin",
        "1a5afae06a4db91c975c9a9d78be5cc110ee4ea022ad57d55492e4550e936b2a",
        75537502,
    ),
    ModelFile(
        f"{WAKE_DIR}/tokenizer.json",
        f"{_WAKE}/tokenizer.json",
        "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
        2128466,
    ),
    ModelFile(
        f"{WAKE_DIR}/vocabulary.txt",
        f"{_WAKE}/vocabulary.txt",
        "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
        422309,
    ),
)
# D229: moondream/parakeet-ultra (CC BY 4.0; NVIDIA's parakeet-tdt-0.6b-v3, trained further), in the
# ONNX form of Olicorne, pinned to one commit. The hashes of the three .onnx files are Hugging
# Face's LFS SHA-256 for that commit; the two texts were hashed on 30 Dec 2026.
PARAKEET_DIR = "parakeet-ultra"
PARAKEET_REVISION = "1024c48eabd5238be40858ec784ddd2c67ab0a5a"
_PARAKEET = (
    "https://huggingface.co/Olicorne/parakeet-tdt-0.6b-v3-ultra-onnx/resolve/" + PARAKEET_REVISION
)
PARAKEET_FILES = (
    ModelFile(
        f"{PARAKEET_DIR}/config.json",
        f"{_PARAKEET}/config.json",
        "666903c76b9798caf2c210afd4f6cd60b08a8dbf9800ec8d7a3bc0d2148ac466",
        97,
    ),
    ModelFile(
        f"{PARAKEET_DIR}/vocab.txt",
        f"{_PARAKEET}/vocab.txt",
        "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d",
        93939,
    ),
    ModelFile(
        f"{PARAKEET_DIR}/nemo128.onnx",
        f"{_PARAKEET}/nemo128.onnx",
        "a9fde1486ebfcc08f328d75ad4610c67835fea58c73ba57e3209a6f6cf019e9f",
        139764,
    ),
    ModelFile(
        f"{PARAKEET_DIR}/decoder_joint-model.int8.onnx",
        f"{_PARAKEET}/int8/decoder_joint-model.int8.onnx",
        "667ffde2242a560923cba6bc7f69ef03d736f8a36ca9588f2e6f9fa818cf2fc1",
        18203490,
    ),
    ModelFile(
        f"{PARAKEET_DIR}/encoder-model.int8.onnx",
        f"{_PARAKEET}/int8/encoder-model.int8.onnx",
        "714047d70be4b612dce02e0ab2f9e0d6552f78adc421f408d154070796bc2dcf",
        649431593,
    ),
)
FILES: tuple[ModelFile, ...] = PARAKEET_FILES + KOKORO_FILES + WAKE_FILES

# D120.2, D163: the smaller English model, for the CPU; installed when there is no NVIDIA card.
# Systran's faster-whisper conversion of Whisper small.en (MIT), pinned to one commit. model.bin's
# hash is Hugging Face's LFS SHA-256 for that commit; the other three were hashed on 16 Oct 2026
# after an HTTPS download whose git blob SHA-1 matched the commit's tree listing.
SMALL_EN_DIR = "whisper-small.en"
SMALL_EN_REVISION = "d1d751a5f8271d482d14ca55d9e2deeebbae577f"
_SMALL_EN = f"https://huggingface.co/Systran/faster-whisper-small.en/resolve/{SMALL_EN_REVISION}"
SMALL_EN_FILES = (
    ModelFile(
        f"{SMALL_EN_DIR}/config.json",
        f"{_SMALL_EN}/config.json",
        "666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae",
        2657,
    ),
    ModelFile(
        f"{SMALL_EN_DIR}/model.bin",
        f"{_SMALL_EN}/model.bin",
        "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a",
        483545366,
    ),
    ModelFile(
        f"{SMALL_EN_DIR}/tokenizer.json",
        f"{_SMALL_EN}/tokenizer.json",
        "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df",
        2128466,
    ),
    ModelFile(
        f"{SMALL_EN_DIR}/vocabulary.txt",
        f"{_SMALL_EN}/vocabulary.txt",
        "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf",
        422309,
    ),
)
CPU_SMALL_OPTION = "--cpu-small"
LARGE_OPTION = "--large"


def wanted(options: Iterable[str]) -> tuple[ModelFile, ...]:
    """What setup downloads (D229): 870 MB, the same on every computer. `--large` adds Whisper for
    languages outside Parakeet's 25, `--cpu-small` its small English model."""
    return (
        FILES
        + (WHISPER_FILES if LARGE_OPTION in options else ())
        + (SMALL_EN_FILES if CPU_SMALL_OPTION in options else ())
    )


def model_root() -> Path:
    base = local_data("")  # D127: LOCALAPPDATA on Windows; XDG data dir on Linux
    if not base:
        raise ModelRefused("LOCALAPPDATA is not set; the voice model folder is unknown")
    return Path(base) / DATA_FOLDER / "models"


def target(root: Path, file: ModelFile) -> Path:
    return root.joinpath(*file.path.split("/"))


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def problems(root: Path, files: Iterable[ModelFile] = FILES, *, deep: bool = True) -> list[str]:
    """What stops voice from loading: missing files and, with deep, wrong sizes or hashes."""
    found = []
    for file in files:
        path = target(root, file)
        if not path.is_file():
            found.append(f"{file.path}: missing")
        elif path.stat().st_size != file.size or (deep and sha256_of(path) != file.sha256):
            found.append(f"{file.path}: wrong size or SHA-256")
    return found


def missing_message(found: list[str]) -> str:
    shown = "; ".join(found[:3]) + ("; ..." if len(found) > 3 else "")
    return f"Voice is off: model files are missing or changed ({shown}). Run {SETUP_COMMAND}."


def download(file: ModelFile, root: Path, client: httpx.Client) -> None:
    """Stream one file to a temporary name, then keep it only if size and SHA-256 match."""
    path = target(root, file)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    digest, size = hashlib.sha256(), 0
    try:
        with client.stream("GET", file.url) as response, partial.open("wb") as out:
            response.raise_for_status()
            if response.url.scheme != "https":
                raise ModelRefused(f"{file.path}: redirected to a non-HTTPS URL")
            for chunk in response.iter_bytes(_CHUNK):
                size += len(chunk)
                if size > file.size:
                    raise ModelRefused(f"{file.path}: more than the pinned {file.size:,} bytes")
                digest.update(chunk)
                out.write(chunk)
        if size != file.size:
            raise ModelRefused(f"{file.path}: {size:,} bytes, pinned {file.size:,} bytes")
        if digest.hexdigest() != file.sha256:
            raise ModelRefused(f"{file.path}: SHA-256 {digest.hexdigest()} is not the pinned hash")
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def setup(root: Path, files: Iterable[ModelFile], client: httpx.Client) -> int:
    for file in files:
        if not problems(root, (file,)):
            print(f"ok        {file.path}", file=sys.stderr)
            continue
        print(f"download  {file.path} ({file.size / 1e6:,.1f} MB)", file=sys.stderr)
        try:
            download(file, root, client)
        except (ModelRefused, httpx.HTTPError, OSError) as exc:
            print(f"refused   {exc}", file=sys.stderr)
            return 1
    print(f"Voice models ready in {root}", file=sys.stderr)
    return 0


def main() -> None:
    """`zoro-voice-setup`: download and verify the voice model files this computer needs.
    `--cpu-small` and `--large` add the other speech model."""
    from zoro import platform
    from zoro.platform import Feature

    platform.exit_unless_available(Feature.VOICE)  # D127: before any download.
    options = sys.argv[1:]
    if set(options) - {CPU_SMALL_OPTION, LARGE_OPTION}:
        print(f"usage: {SETUP_COMMAND} [{CPU_SMALL_OPTION}] [{LARGE_OPTION}]", file=sys.stderr)
        raise SystemExit(2)
    try:
        root, files = model_root(), wanted(options)
    except ModelRefused as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    timeout = httpx.Timeout(30.0, read=120.0)
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        raise SystemExit(setup(root, files, client))
