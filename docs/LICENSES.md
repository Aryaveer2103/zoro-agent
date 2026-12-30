# Licences

Zoro is **GPL-3.0-or-later** ([LICENSE](../LICENSE)). It has to be a GPL-compatible licence, because
Zoro's voice uses phonemizer and eSpeak NG, and both are GPL-3.0-or-later. This list is an
engineering inventory, not legal advice. Checked on 28 December 2026.

Zoro's repository contains only Zoro's own work and two fonts. Everything else is downloaded to your
computer from its own publisher when you install Zoro or its voice.

## In this repository

| What | Licence |
| --- | --- |
| Code, documentation, the Z mark and the icon | GPL-3.0-or-later |
| Hanken Grotesk, Newsreader, Geist, Geist Mono and Figtree (parts of the fonts), `ui/fonts/*.woff2` | SIL OFL 1.1, texts beside the fonts |

## Ideas and small parts from other projects

For desktop control in 1.0.0-alpha.5 six projects were read (none of their code runs in Zoro as a dependency).

| Project | Licence | What Zoro took |
| --- | --- | --- |
| [hypruse](https://github.com/IlyasKhallouki/hypruse) | MIT, Copyright (c) 2026 Ilyas Khallouki | Adapted: names of password windows and lock screens (`desktop/guard.py`), how Hyprland's commands are written (`desktop/compositor.py`) |
| [freefall](https://github.com/walidboulanouar/freefall), [softfall](https://github.com/avifenesh/softfall), [computer-use-linux](https://github.com/agent-sh/computer-use-linux), [hermes-agent](https://github.com/NousResearch/hermes-agent) | MIT | Ideas only |
| [agent-desktop](https://github.com/vercel-labs/agent-desktop) | Apache-2.0 | Ideas only |

The MIT licence of hypruse: Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons
to whom the Software is furnished to do so, subject to the following conditions: The above copyright notice and this
permission notice shall be included in all copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS",
WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR
A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## Downloaded when you ask for it

| What | When | Licence |
| --- | --- | --- |
| Chromium, by Playwright | install | BSD-3-Clause and others |
| Parakeet Ultra by Moondream, from NVIDIA's Parakeet TDT 0.6B v3 (8-bit ONNX form by Olicorne) | `zoro-voice-setup` | CC-BY-4.0 |
| Whisper tiny.en; small.en with `--cpu-small`, large-v3-turbo with `--large` (CTranslate2 form) | `zoro-voice-setup` | MIT |
| Kokoro-82M v1.0 and its voices | `zoro-voice-setup` | Apache-2.0 |
| Silero VAD (inside faster-whisper) | install | MIT |
| uv | install | MIT or Apache-2.0 |
| CPython 3.12 | install | PSF-2.0 |
| Tools that build Zoro and three packages during the installation | install | in the table below |
| NVIDIA cuBLAS and cuDNN | only with the extra `nvidia` | NVIDIA's own licence |

GTK, WebKitGTK, AT-SPI, PortAudio and Bubblewrap come from your Linux distribution and are not part of
Zoro.

## Is anything in the way of the GPL?

- MIT, BSD, Apache-2.0, PSF-2.0, MPL-2.0 and LGPL packages can be used with GPL-3.0-or-later.
- The NVIDIA libraries are not free software. They are never installed by default, are not part of
  Zoro's repository or release, and everything works without them.
- Models are data that Zoro loads. Their licences allow commercial use too.
- The name "Zoro" is not a registered trademark of this project, and nobody has done a trademark
  search. The mark and the design are original and refer to no fictional character.

## Python packages

Every package that Zoro can install on any system, with all extras. The table is made by
`scripts/licences.py`, and a test fails when a package is missing.

<!-- packages: scripts/licences.py -->
| Package | Version | Licence |
| --- | --- | --- |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.15.1 | MIT |
| attrs | 26.1.0 | MIT |
| av | 19.1.0 | BSD-3-Clause |
| bottle | 0.13.4 | MIT |
| certifi | 2026.7.22 | MPL-2.0 |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.0 | BSD-3-Clause |
| cloudpickle | 3.1.2 | BSD-3-Clause |
| clr-loader | 0.3.1 | MIT |
| colorama | 0.4.6 | BSD-3-Clause |
| comtypes | 1.4.17 | MIT |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| ctranslate2 | 4.8.3 | MIT |
| dlinfo | 2.0.0 | MIT |
| espeakng-loader | 0.2.4 | MIT; contains eSpeak NG, GPL-3.0-or-later |
| et-xmlfile | 2.0.0 | MIT |
| faster-whisper | 1.2.1 | MIT |
| filelock | 4.1.1 | MIT |
| flatbuffers | 25.12.19 | Apache-2.0 |
| fsspec | 2026.9.0 | BSD-3-Clause |
| greenlet | 3.5.6 | MIT AND PSF-2.0 |
| h11 | 0.16.0 | MIT |
| hatchling | 1.27.0 | MIT |
| hf-xet | 1.7.0 | Apache-2.0 |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpcore2 | 2.13.0 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| httpx2 | 2.13.0 | BSD-3-Clause |
| httpx2-jsfetch | 1.0 | BSD-3-Clause |
| huggingface-hub | 2.2.0 | Apache-2.0 |
| idna | 3.20 | BSD-3-Clause |
| jaraco-classes | 3.4.0 | MIT |
| jaraco-context | 6.1.2 | MIT |
| jaraco-functools | 4.6.0 | MIT |
| jeepney | 0.9.0 | MIT |
| joblib | 1.6.0 | BSD-3-Clause |
| keyring | 25.7.0 | MIT |
| kokoro-onnx | 0.6.1 | MIT |
| lxml | 6.2.1 | BSD-3-Clause |
| meson | 1.13.1 | Apache-2.0 |
| meson-python | 0.22.1 | MIT |
| more-itertools | 11.1.0 | MIT |
| ninja | 1.13.2 | Apache-2.0 |
| numpy | 2.5.4 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| nvidia-cublas-cu12 | 12.9.2.10 | NVIDIA's own licence (extra `nvidia` only) |
| nvidia-cuda-nvrtc-cu12 | 12.9.86 | NVIDIA's own licence (extra `nvidia` only) |
| nvidia-cudnn-cu12 | 9.27.0.42 | NVIDIA's own licence (extra `nvidia` only) |
| onnx-asr | 0.13.0 | MIT |
| onnxruntime | 1.31.0 | MIT |
| openpyxl | 3.1.5 | MIT |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |
| pathspec | 1.1.1 | MPL-2.0 |
| phonemizer | 3.4.0 | GPL-3.0-or-later |
| playwright | 1.63.0 | Apache-2.0 |
| pluggy | 1.6.0 | MIT |
| protobuf | 7.36.2 | BSD-3-Clause |
| proxy-tools | 0.1.0 | MIT |
| pycairo | 1.29.2 | LGPL-2.1-only OR MPL-1.1 |
| pycparser | 3.11 | BSD-3-Clause |
| pydantic | 2.13.5 | MIT |
| pydantic-core | 2.46.5 | MIT |
| pyee | 13.0.1 | MIT |
| pygobject | 3.54.5 | LGPL-2.1-or-later |
| pypdf | 6.21.4 | BSD-3-Clause |
| pyproject-metadata | 0.12.1 | MIT |
| python-docx | 1.2.0 | MIT |
| pythonnet | 3.2.1 | MIT |
| pywebview | 6.2.1 | BSD-3-Clause |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause |
| pyyaml | 6.0.3 | MIT |
| secretstorage | 3.5.0 | BSD-3-Clause |
| setuptools | 84.2.1 | MIT |
| sounddevice | 0.5.6 | MIT |
| tenacity | 9.1.4 | Apache-2.0 |
| tokenizers | 0.23.3 | Apache-2.0 |
| tqdm | 4.70.1 | MPL-2.0 AND MIT |
| trove-classifiers | 2026.9.21.13 | Apache-2.0 |
| truststore | 0.10.4 | MIT |
| typesafe-sdk | 0.7.1 | MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
<!-- end of packages -->
