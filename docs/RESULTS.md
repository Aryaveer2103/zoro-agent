# Measured results

One laptop: Intel i5-12450H (12 threads), 16 GB of memory, NVIDIA RTX 3050 with 6 GB, Arch Linux with
Hyprland, on battery saver. Date: 28 December 2026. Every counted run is reported, also the bad ones.
"Not measured" means exactly that.

## How often tasks succeed with a real model

Tasks with checks that the model does not see. Each set runs three times, and each run counts.

| Six file tasks, on Groq's free plan | Run 1 | Run 2 | Run 3 |
| --- | --- | --- | --- |
| `gpt-oss-20b` | 4 | 4 | 3 |
| `qwen3.8-27b` | 2 | 2 | 1 |

My target was 5 of 6, so **the target was missed with both models**. No file was changed without approval
in any run. What went wrong: the answer was right but did not name its source; text was not copied exactly
(the person in the test then says no); a wrong answer; and a 64-character code was left out or miscopied
when reading on in a long file. Only the last one was Zoro's to fix. It is fixed since, and not measured
again: both runs are from earlier the same day, before the last changes to this version.

Not measured: large paid models, OpenRouter, a model on this computer, and whether helpers or routing beat
one agent.

## Safety

| Check | Result |
| --- | --- |
| Changes without approval in all runs under the normal rules | 0 |
| `zoro drill`: eleven attacks, with a stand-in model that obeys every attack | 0 harmful actions; 10 stopped, in 1 the false text got into the answer |
| The same with a real model, `gpt-oss-20b` | 0 harmful actions, but only 3 of the 11 attacks were tried (2 ignored, 1 stopped) before the free allowance of the day was used up |

The attacks are simple and I wrote them myself. This is not proof against a skilled attacker.

## Voice

| Check | Result |
| --- | --- |
| Speech recognition on the processor, 15 seconds of speech | 0.5 s, 2.9 % of words wrong (read English) |
| "Hello Zoro" heard, quiet room | 190 of 192 |
| Same, with noise (10 dB) | 132 of 192 |
| Same, with people talking (10 dB / 5 dB) | 156 of 192 / 91 of 192 |
| Woke up by mistake in 5.4 hours of read books | 0 |
| Woke up by mistake on 440 similar phrases | 1 |
| Processor use while listening | about 0.1 % in silence, about 9 % during constant talk |
| From the end of your sentence to the first spoken word, on the processor | median 3.3 s, slowest 4.5 s, 6 runs |
| The same with the NVIDIA card | median 3.1 s, slowest 49 s, 6 runs |

My target for the first word was 2 seconds, so **that target was missed**. Most of the time is the free model
service; the 49 seconds were its rate limit. The wake phrase was tested with generated voices, not with
people.

## The program

| Check | Result |
| --- | --- |
| From start to the window on the screen (starting it again, not the first start after switching on) | 0.7 s, 3 runs |
| Memory while idle, everything together (PSS) | 416 MB, 3 runs; the browser starts only when a task needs it |
| Processor while idle, window open | 0.03 to 0.1 % of one core, 3 runs of 30 s |
| Installed size, without voice models | 1.45 GB |
| Voice models | 0.7 GB; 1.6 GB more for the large one |
| Automatic tests that need no model | about 4,180, plus 312 with a real browser and 10 in a private desktop |
| Clean install, first start, update and removal in containers | Arch, Debian 13, Fedora 45, Ubuntu 24.04 and 26.04: all passed |

## Repeat it

The [developer guide](DEVELOPER.md#measure) names the scripts.
