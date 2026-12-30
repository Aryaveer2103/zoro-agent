"""Voice settings: %LOCALAPPDATA%\\Zoro\\voice.json, all fields optional (D28, D32, D33)."""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from zoro.storage import FormatRefused, read_document, write_document

FILE_NAME = "voice.json"
# Until zoro-voice-eval measures the owner's recordings (M5), a decode whose average
# log-probability is below this is read back and never auto-submitted (D32).
READBACK_LOGPROB = -0.5


class VoiceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    language: Literal["en", "auto"] = "en"
    readback_logprob: float | None = Field(default=None, ge=-5.0, le=0.0)  # None: the engine's.
    wake_sensitivity: float = Field(default=0.5, ge=0.05, le=0.95)
    voice: str = Field(default="af_heart", pattern=r"^[a-z]{2}_[a-z]{1,20}$")
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    # Phase 9.3 (D120): latency mechanisms, OFF until the owner measures them in Phase T.
    vad_partials: bool = False
    # D163: auto is the small English model on the CPU, when it is installed.
    cpu_model: Literal["auto", "large-v3-turbo", "small.en"] = "auto"
    first_phrase_words: int = Field(default=0, ge=0, le=12)

    @model_validator(mode="before")
    @classmethod
    def _older_file(cls, data: Any) -> Any:
        # D160: a trained model file is no longer used; a settings file that names one still loads.
        if isinstance(data, dict):
            return {key: value for key, value in data.items() if key != "wake_model"}
        return data

    @model_validator(mode="after")
    def _english_small_model(self) -> "VoiceSettings":
        if self.cpu_model == "small.en" and self.language != "en":
            raise ValueError("cpu_model small.en is English-only; set language to en")
        return self


class SettingsRefused(ValueError):
    pass


def settings_path(model_root: Path) -> Path:
    return model_root.parent / FILE_NAME


def load(path: Path) -> VoiceSettings:
    """Defaults when the file is absent; refuse a file that does not validate."""
    try:
        data = read_document(path, 16384)
    except FileNotFoundError:
        return VoiceSettings()
    except FormatRefused as exc:
        raise SettingsRefused(str(exc)) from exc
    except OSError as exc:
        raise SettingsRefused(f"{path} cannot be read ({exc.strerror})") from exc
    except (ValueError, RecursionError) as exc:
        raise SettingsRefused(
            "Voice settings could not be read; the file was left untouched"
        ) from exc
    try:
        return VoiceSettings.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "file"
        raise SettingsRefused(f"{path}: {where}: {first['msg']}") from exc


def save(path: Path, settings: VoiceSettings) -> None:
    write_document(path, settings.model_dump(mode="json"))
