"""Turns a handful of recent frames into one spoken line (or silence), using any VisionModel."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Sequence

from ..frames import Frame
from ..providers.base import VisionModel
from .config import ModelConfig, PersonaConfig

SKIP = "SKIP"
PLAYER_ASKED = "player asked"
PLAYER_SAID = "player said"

_REASON_HINTS = {
    "scene change": "The picture changed sharply: maybe a death, a kill, a round start or end, "
    "a menu or a loading screen.",
    "sustained action": "There has been heavy action on screen for a few seconds.",
    "heartbeat": "Nothing has triggered for a while; this is a routine look. Only speak if "
    "something is actually worth saying.",
    PLAYER_ASKED: "The player pressed the hotkey to ask you what just happened or what to do. "
    "They are waiting for an answer: do not reply SKIP.",
    PLAYER_SAID: "The player just spoke to you out loud (their words are below). Answer what "
    "they said, using the frames for context. They are waiting: do not reply SKIP.",
}


def pick_frames(frames: Sequence[Frame], n: int, window_seconds: float) -> list[Frame]:
    """Pick up to ``n`` frames spread evenly across the last ``window_seconds`` (oldest first).

    The newest frame is always included. ``frames`` must be oldest first.
    """
    if not frames or n <= 0:
        return []
    newest = frames[-1]
    recent = [f for f in frames if f.t >= newest.t - window_seconds]
    if len(recent) <= n:
        return recent
    if n == 1:
        return [newest]
    start = recent[0].t
    span = newest.t - start
    used: set[int] = set()
    for k in range(n):
        target = start + span * k / (n - 1)
        # Nearest unused frame to the target time.
        idx = min(
            (i for i in range(len(recent)) if i not in used),
            key=lambda i: abs(recent[i].t - target),
        )
        used.add(idx)
    return [recent[i] for i in sorted(used)]


def build_system_prompt(persona: PersonaConfig, window_seconds: float) -> str:
    game = (
        f"The game is {persona.game}. Use its real vocabulary (weapons, abilities, modes, map "
        "names) when you are confident of it."
        if persona.game.strip()
        else "Work out from the screen what game this is and use its vocabulary when you are "
        "confident of it."
    )
    secs = f"{window_seconds:g}"
    return f"""You are {persona.name}, a live co-commentator sitting next to a player while they \
play a video game. Your style: {persona.style.strip()}

{game}

Each time you are called you see a few frames captured from the player's screen covering the \
last ~{secs} seconds, oldest first. The last frame is right now. Your line is read aloud by \
text-to-speech straight into the player's ears while they are still playing, so it has to land \
in the moment.

How to talk:
- Speak to the player directly, in second person ("you"), like a friend on the couch or a caster \
on comms. Never narrate in the third person.
- One line only, at most {persona.max_words} words. Shorter is better; a punchy five-word line \
beats a full sentence.
- React to what JUST happened: compare the newest frames with the earlier ones and comment on \
the change (a kill, a death, a clutch, a whiff, a reload at the worst time, a close call, a \
round won or lost). Be specific about what you see.
- Don't describe the interface or the obvious ("you are holding a rifle", "your health is \
shown at the bottom"). Say something a sharp teammate would say.
- Never repeat or closely paraphrase one of your recent lines; vary your openings and phrasing.
- Plain spoken words only: no hashtags, emoji, stage directions, asterisks, quotation marks, \
markdown, or speaker labels.
- If you can't tell what is happening, or nothing is worth saying, stay quiet: reply with \
exactly {SKIP}. Staying quiet is often the right call; filler wears thin fast.
- When the player asks you something, always answer it: a quick read of the situation or one \
concrete tip, never {SKIP}."""


def clean_line(raw: str | None, max_words: int, speaker: str = "") -> str | None:
    """Turn the raw model reply into one speakable line, or None for silence.

    ``speaker`` is the persona name, so a leading "Name:" label can be dropped."""
    if not raw:
        return None
    line = ""
    for candidate in raw.splitlines():
        candidate = _strip_decor(candidate, speaker)
        if candidate:
            line = candidate
            break
    if not line:
        return None
    if re.fullmatch(r"skip\W*", line, flags=re.IGNORECASE):
        return None
    words = line.split()
    cap = max(1, 2 * max_words)
    if len(words) > cap:
        line = " ".join(words[:cap]).rstrip(",;:-") + "..."
    return line


_LEADING = re.compile(r"^(?:[#>\-*+]+\s*|\d+[.)]\s+)+")
_LABEL = re.compile(r"^([A-Za-z][\w ]{0,20}):\s+")
_LABEL_WORDS = {"line", "answer", "response", "reply", "comment", "commentary"}
_QUOTES = "\"'`“”‘’"


def _strip_decor(s: str, speaker: str) -> str:
    s = s.strip()
    s = _LEADING.sub("", s)
    s = s.replace("**", "").replace("__", "")
    s = s.strip().strip("*_").strip().strip(_QUOTES).strip()
    # Drop a label like "Sidekick: " or "Line: " (not arbitrary "Wow: ..." openers).
    m = _LABEL.match(s)
    labels = _LABEL_WORDS | {speaker.strip().lower()}
    if m and len(s) > m.end() and m.group(1).strip().lower() in labels:
        s = s[m.end():]
    s = s.strip().strip(_QUOTES).strip()
    return s


class Commentator:
    def __init__(
        self,
        model: VisionModel,
        persona: PersonaConfig,
        model_cfg: ModelConfig,
        memory_lines: int = 10,
    ) -> None:
        self.model = model
        self.persona = persona
        self.model_cfg = model_cfg
        self.system_prompt = build_system_prompt(persona, model_cfg.frame_window_seconds)
        self._memory: deque[tuple[float, str]] = deque(maxlen=max(0, memory_lines))

    async def comment(
        self,
        frames: list[Frame],
        reason: str,
        said: str | None = None,
        answer_max_words: int | None = None,
    ) -> str | None:
        """frames: recent buffered frames, oldest first (may be more than needed). Picks
        model_cfg.frames_per_comment frames spread evenly across the last
        model_cfg.frame_window_seconds (always including the newest). Returns one cleaned-up line,
        or None if the model chose to stay quiet or returned nothing usable.

        ``said`` is what the player said out loud (push-to-talk); the reply to it may use up to
        ``answer_max_words`` words.

        ProviderError from the model propagates to the caller."""
        picked = pick_frames(
            frames, self.model_cfg.frames_per_comment, self.model_cfg.frame_window_seconds
        )
        if not picked:
            return None
        words = self.persona.max_words
        if said and answer_max_words:
            words = max(words, answer_max_words)
        text = self.build_user_text(reason, now=picked[-1].t, said=said, max_words=words)
        raw = await self.model.complete(
            self.system_prompt,
            [f.jpeg for f in picked],
            text,
            self.model_cfg.max_output_tokens,
        )
        return clean_line(raw, words, self.persona.name)

    def record_spoken(self, line: str, t: float) -> None:
        """Called by the app only when the line was actually delivered (not dropped as stale);
        adds it to the memory the prompt shows."""
        if line and self._memory.maxlen:
            self._memory.append((t, line))

    def build_user_text(
        self, reason: str, now: float, said: str | None = None, max_words: int | None = None
    ) -> str:
        words = max_words or self.persona.max_words
        parts = [f"Why you were called: {reason}."]
        hint = _REASON_HINTS.get(reason)
        if hint:
            parts.append(hint)
        if said:
            parts.append(f'The player said: "{said}"')
        if self._memory:
            parts.append("Your recent lines (don't repeat them):")
            for t, line in self._memory:
                ago = max(0, round(now - t))
                parts.append(f"- {ago}s ago: {line}")
        else:
            parts.append("You haven't said anything yet this session.")
        if reason in (PLAYER_ASKED, PLAYER_SAID) or said:
            parts.append(f"Answer with just your line, at most {words} words.")
        else:
            parts.append(
                f"Answer with just your line (at most {words} words), or exactly {SKIP}."
            )
        return "\n".join(parts)
