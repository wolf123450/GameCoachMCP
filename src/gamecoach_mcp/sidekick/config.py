"""Sidekick configuration, loaded from a TOML file. Every field has a default."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

from .hotkey import vk_code


@dataclass
class CaptureConfig:
    window_title: str | None = None
    """Substring of the game window's title (case-insensitive). None = primary monitor."""
    fps: float = 4.0
    max_width: int = 768
    jpeg_quality: int = 70
    buffer_seconds: float = 60.0


@dataclass
class TriggerConfig:
    scene_change_threshold: float = 0.25
    """Mean abs thumbnail difference (0..1) between consecutive frames that counts as a scene change."""
    action_threshold: float = 0.08
    """Per-frame motion (0..1) that counts as 'action'."""
    action_seconds: float = 3.0
    """How long motion must stay above action_threshold to fire."""
    heartbeat_seconds: float = 45.0
    min_gap_seconds: float = 8.0
    max_lines_per_hour: int = 180
    hotkey: str | None = "F9"
    """Key (F1..F12) that asks the sidekick to comment right now. None = disabled."""


@dataclass
class ModelConfig:
    provider: str = "anthropic"
    model: str | None = None
    """None = the provider's default (anthropic: claude-opus-5-5)."""
    effort: str | None = "low"
    max_output_tokens: int = 2000
    frames_per_comment: int = 4
    frame_window_seconds: float = 2.5
    stale_after_seconds: float = 4.0


@dataclass
class PersonaConfig:
    name: str = "Sidekick"
    game: str = ""
    style: str = (
        "An upbeat, witty co-op buddy watching over the player's shoulder. Reacts to what just "
        "happened, hypes good plays, teases bad ones gently, and drops the occasional tip."
    )
    max_words: int = 15


@dataclass
class OutputConfig:
    voice: bool = True
    tts: str = "auto"
    """kokoro (neural voice; pip install -e ".[tts]"), system (Windows voices), or auto
    (Kokoro when installed, else the system voice)."""
    voice_name: str | None = None
    """Substring of a voice name (see --list-voices). None = the engine's default
    (Kokoro: bm_fable)."""
    voice_rate: int = 190
    """Words per minute, roughly. 190 is Kokoro's natural pace."""
    kokoro_model: str = "kokoro-v1.0.onnx"
    """kokoro-v1.0.onnx (best, 310 MB) or kokoro-v1.0.int8.onnx (88 MB, a little rougher)."""
    kokoro_folder: str = "models/kokoro"
    """Where the Kokoro files are downloaded to (relative paths are under the repo root)."""
    kokoro_threads: int = 2
    """CPU threads Kokoro may use while synthesizing; low so the game keeps its cores."""
    overlay: bool = False
    overlay_seconds: float = 6.0
    log_file: str | None = None


@dataclass
class VoiceInputConfig:
    """Push-to-talk: hold a key, ask the sidekick something out loud. Transcribed locally."""

    enabled: bool = False
    push_to_talk: str = "F10"
    """Key to hold while speaking: F1..F24, a letter, Mouse4/Mouse5, ... (see hotkey.py). The
    game sees the key too, so pick one it doesn't use."""
    mic: str | None = None
    """Substring of the input device name. None = the system default microphone."""
    model: str = "base.en"
    """faster-whisper model: tiny.en, base.en, small.en, ... (larger = slower, more accurate)."""
    device: str = "cpu"
    """cpu, or cuda (needs the CUDA 12 cuBLAS and cuDNN 9 libraries)."""
    compute_type: str = "int8"
    language: str | None = "en"
    min_seconds: float = 0.3
    """Shorter presses count as a tap: "say something now", like the trigger hotkey."""
    max_seconds: float = 15.0
    preroll_seconds: float = 0.5
    """Audio kept from just before the key went down, so the first word isn't clipped."""
    answer_max_words: int = 30
    """Word budget for replies to what the player said (commentary uses persona.max_words)."""


@dataclass
class McpConfig:
    """Settings for running the sidekick through an MCP client such as Claude Code."""

    wait_timeout_seconds: float = 30.0
    """How long wait_for_moment blocks before reporting that nothing happened."""
    max_moment_age_seconds: float = 5.0
    """A moment that waited longer than this for the client is discarded (except hotkey asks)."""
    say_stale_seconds: float = 15.0
    """say() drops a line that arrives later than this after its moment."""


@dataclass
class SummaryConfig:
    """The after-game summary, built from highlight frames kept during the session."""

    max_highlights: int = 60
    """Most highlight frames kept in memory; the least interesting, oldest go first."""
    max_highlight_mb: float = 12.0
    """Memory cap for the kept frames (JPEG bytes)."""
    folder: str = "summaries"
    """Where recaps are saved as markdown (relative paths are under the repo root)."""
    on_exit: bool = True
    """Standalone program: write a recap through the model when you quit (Ctrl+C)."""
    max_frames: int = 12
    """Highlight frames sent to the model for the recap."""


POSITIONS = (
    "top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right",
)


def normalize_position(value: object) -> str:
    """"Top Left", "top_left", "top-centre", "bottom" and the like to a preset name."""
    if isinstance(value, str):
        name = "-".join(value.lower().replace("_", " ").replace("-", " ").split())
        name = name.replace("centre", "center").replace("middle", "center")
        if name in ("top", "bottom"):
            name = f"{name}-center"
        if name in POSITIONS:
            return name
    raise ValueError(f"unknown position {value!r}; use one of: {', '.join(POSITIONS)}")


MAX_OFFSET_PERCENT = 40


def check_offset(value: object) -> float:
    """Validate a distance from the edge, in percent of the captured height."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not ok or not 0 <= value <= MAX_OFFSET_PERCENT:
        raise ValueError(
            f"offset_percent must be a number from 0 to {MAX_OFFSET_PERCENT}, not {value!r}"
        )
    return float(value)


TEXT_SIZE_MIN, TEXT_SIZE_MAX = 8, 72


@dataclass
class IndicatorConfig:
    """How the player can tell the coach is looking at the screen. Independent of [output]."""

    sound: bool = True
    """Shutter sound when the screenshot tool captures."""
    flash: bool = True
    """Short on-screen toast when the screenshot tool captures."""
    badge: bool = True
    """The bar that says what the coach is doing, with a button for the chat."""
    position: str = "top-center"
    """One of POSITIONS, relative to the captured monitor or game window."""
    offset_percent: float = 0.0
    """Extra distance from the top or bottom edge, in percent of the captured height."""
    volume: float = 0.3
    """Shutter volume, 0 (silent) to 1."""
    text: bool = True
    """On-screen text pop-up for the show_text tool."""
    drawing: bool = True
    """Boxes, circles and paths over the game, for the draw_on_screen tool."""
    text_size: float = 20
    """Font size of the text pop-up, in points on a 1080-line screen; it grows with the captured
    height, so it stays readable at 4K."""
    text_position: str = "bottom-center"
    """Where the text pop-up starts out; one of POSITIONS."""
    text_offset_percent: float = 18.0
    """Its extra distance from the edge, in percent of the height (clears a game HUD)."""
    chat_key: str = "F7"
    """Key that opens and closes the chat history while the game is in front; "" = none. The game
    sees it too (see hotkey.py for the names)."""
    clear_key: str = "F8"
    """Key that takes the drawing off the screen, likewise."""

    def __post_init__(self) -> None:
        codes = []
        for name in ("chat_key", "clear_key"):
            key = getattr(self, name)
            if not isinstance(key, str):
                raise ValueError(f"[indicator] {name} must be a key name or \"\"")  # noqa: TRY004
            try:
                codes += [vk_code(key)] if key.strip() else []
            except ValueError as e:
                raise ValueError(f"[indicator] {name}: {e}") from None
        if len(codes) != len(set(codes)):
            raise ValueError("[indicator] chat_key and clear_key must be different keys")
        for name in ("sound", "flash", "badge", "text", "drawing"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"[indicator] {name} must be true or false")  # noqa: TRY004
        volume = self.volume
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not 0 <= volume <= 1:
            raise ValueError(f"[indicator] volume must be a number from 0 to 1, not {volume!r}")
        size = self.text_size
        if isinstance(size, bool) or not isinstance(size, (int, float)) or not TEXT_SIZE_MIN <= size <= TEXT_SIZE_MAX:
            raise ValueError(f"[indicator] text_size must be a number from 8 to 72, not {size!r}")
        for prefix in ("", "text_"):
            try:
                position = normalize_position(getattr(self, f"{prefix}position"))
                offset = check_offset(getattr(self, f"{prefix}offset_percent"))
            except ValueError as e:
                message = str(e)
                if prefix:  # name the setting that is wrong
                    bad_name = message.startswith("unknown position")
                    message = f"{prefix}position: {message}" if bad_name else f"{prefix}{message}"
                raise ValueError(f"[indicator] {message}") from None
            setattr(self, f"{prefix}position", position)
            setattr(self, f"{prefix}offset_percent", offset)


@dataclass
class SidekickConfig:
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    model: ModelConfig = field(default_factory=ModelConfig)
    persona: PersonaConfig = field(default_factory=PersonaConfig)
    output: OutputConfig = field(default_factory=OutputConfig)
    voice_input: VoiceInputConfig = field(default_factory=VoiceInputConfig)
    mcp: McpConfig = field(default_factory=McpConfig)
    summary: SummaryConfig = field(default_factory=SummaryConfig)
    indicator: IndicatorConfig = field(default_factory=IndicatorConfig)


def _build(cls: type, data: dict[str, Any]) -> Any:
    known = {f.name: f for f in fields(cls)}
    unknown = set(data) - set(known)
    if unknown:
        raise ValueError(f"unknown {cls.__name__} keys: {sorted(unknown)}")
    kwargs = {}
    for name, value in data.items():
        default = known[name].default_factory() if callable(known[name].default_factory) else None
        kwargs[name] = _build(type(default), value) if is_dataclass(default) else value
    return cls(**kwargs)


def load_config(path: str | Path | None) -> SidekickConfig:
    if path is None:
        return SidekickConfig()
    with open(path, "rb") as f:
        return _build(SidekickConfig, tomllib.load(f))
