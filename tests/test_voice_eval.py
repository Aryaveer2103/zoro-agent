"""Phase 4 M5: the 4.2 measurement harness `zoro-voice-eval` and its command list."""

import json
import wave
from pathlib import Path

import pytest
from voice_fakes import FakeMic

from zoro.voice import evaluate
from zoro.voice.engines import Transcript

COMMANDS = Path(__file__).parent / "fixtures" / "voice_commands.txt"


def test_the_command_list_has_20_english_and_10_hindi_english_commands():
    commands = evaluate.load_commands(COMMANDS)
    groups = [group for group, _ in commands]
    assert groups.count("en") == 20 and groups.count("hi-en") == 10 and len(commands) == 30
    texts = [text for _, text in commands]
    assert len(set(texts)) == 30 and all(2 <= len(t.split()) <= 14 for t in texts)


def test_normalisation_ignores_case_punctuation_and_spacing():
    assert evaluate.normalize("Open the  Weather-page, please!") == [
        "open",
        "the",
        "weather",
        "page",
        "please",
    ]
    assert evaluate.normalize("Delhi ka मौसम") == ["delhi", "ka", "मौसम"]


def test_word_errors_count_substitutions_insertions_and_deletions():
    assert evaluate.word_errors("open the page", "open the page") == 0
    assert evaluate.word_errors("open the page", "open a page") == 1
    assert evaluate.word_errors("open the page", "open page") == 1
    assert evaluate.word_errors("open the page", "please open the page now") == 2
    assert evaluate.word_errors("open the page", "") == 3


def result(reference, text, logprob, group="en"):
    return evaluate.Result("01.wav", group, reference, text, logprob, 100.0)


def test_summary_reports_wer_command_match_and_logprob_spread():
    results = [
        result("open the weather page", "open the weather page", -0.1),
        result("list my files", "list my files", -0.2),
        result("read the news", "red the noose", -0.9),
        result("is page ka summary batao", "is page ka summary batao", -0.4, "hi-en"),
    ]
    summary = evaluate.summarise(results)
    assert summary["wer"] == pytest.approx(2 / 15)
    assert summary["match"] == pytest.approx(3 / 4)
    assert summary["groups"]["en"]["wer"] == pytest.approx(2 / 10)
    assert summary["groups"]["hi-en"]["match"] == 1.0
    assert summary["logprob"]["matched"] == {"min": -0.4, "median": -0.2, "max": -0.1}
    assert summary["logprob"]["mismatched"]["max"] == -0.9
    assert summary["threshold"] == pytest.approx(-0.65)  # Midway between -0.9 and -0.4.
    assert summary["read_back"] == {"mismatched": 1, "matched": 0}


def test_threshold_catches_mismatches_and_spares_matches():
    assert evaluate.propose_threshold([-0.1, -0.2], [-0.8, -1.0]) == pytest.approx(-0.5)
    assert evaluate.propose_threshold([-0.1, -0.3], []) == pytest.approx(-0.35)
    # Overlap: catching the -0.25 mismatch would also flag a match; the tie keeps fewer read-backs.
    assert evaluate.propose_threshold([-0.1, -0.3], [-0.25, -0.9]) == pytest.approx(-0.6)


class FakeEngine:
    device, problem = "cuda", None

    def __init__(self):
        self.language = "en"

    def transcribe(self, pcm, *, partial):
        text = {"en": "open the weather page", "auto": "open weather page"}[self.language]
        return Transcript(text, -0.2, self.language, 10.0)


def test_record_then_score_writes_only_into_the_named_folder(tmp_path, capsys):
    folder = tmp_path / "recordings"
    mic = FakeMic()

    def read(prompt):
        if "stop" in prompt:
            mic.speak(seconds=1.0)
        return ""

    commands = [("en", "open the weather page"), ("hi-en", "is page ka summary batao")]
    paths = evaluate.record(folder, commands, evaluate.Recorder(mic, read))
    assert [p.name for p in paths] == ["01.wav", "02.wav"]
    with wave.open(str(paths[0]), "rb") as reader:
        assert (reader.getframerate(), reader.getnchannels(), reader.getnframes()) == (
            16000,
            1,
            16000,
        )
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest[1] == {"file": "02.wav", "group": "hi-en", "reference": commands[1][1]}
    reports = evaluate.score(folder, FakeEngine())
    assert set(reports) == {"en", "auto"}
    assert reports["en"]["groups"]["en"]["wer"] == 0.0
    assert reports["auto"]["groups"]["en"]["wer"] == pytest.approx(1 / 4)
    saved = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    assert saved["en"]["results"][0]["text"] == "open the weather page"
    assert sorted(p.name for p in folder.iterdir()) == [
        "01.wav",
        "02.wav",
        "manifest.json",
        "results.json",
    ]
    out = capsys.readouterr().out
    assert "language en" in out and "language auto" in out and "threshold" in out


def test_a_too_short_recording_is_asked_again(tmp_path):
    mic = FakeMic()
    lengths = iter([0.1, 1.0])

    def read(prompt):
        if "stop" in prompt:
            mic.speak(seconds=next(lengths))
        return ""

    pcm = evaluate.Recorder(mic, read).record()
    assert len(pcm) == 32000 and not mic.is_open


def test_the_eval_needs_an_owner_named_folder(capsys):
    with pytest.raises(SystemExit) as exited:
        evaluate.parse_args([])
    assert exited.value.code == 2
    args = evaluate.parse_args(["--out", "my recordings", "--score-only", "--save-threshold", "en"])
    assert (args.out, args.score_only, args.save_threshold) == (Path("my recordings"), True, "en")
