# GameCoach

This repo is both the GameCoach MCP server (`src/`) and the coach's memory (`games/`).
It must work for any game: keep game-specific facts in `games/`, never in `src/`.

## When the user is playing

- The user usually talks through Claude Code Desktop's voice mode. Answer first, in one to three
  short spoken-style sentences. No tables or links unless asked.
- While the user is playing, also send each spoken answer to `show_text` (short form, before the
  final reply), so it is on screen while voice mode reads it.
- Do not use the MCP's own voice tools (`say`, push-to-talk). Reply in chat; voice mode reads it.
- Read `games/<game>/` before giving advice. If the folder is missing, create it from the layout below.
- To see the game, call `screenshot` with `window_title` set to the title in that game's `character.md`.
  Capture the game window only, not the whole monitor. For small text (tooltips, stat sheets) use
  `max_width` 2560 or more. The window must be visible and in borderless or windowed mode.
- Use `start_watching` and `wait_for_moment` only when the user asks for continuous watching.
- Only look and advise. Never send input to a game.
- Game facts change with patches. Check the web for anything uncertain, and say when it is a guess.

## Memory layout

One folder per game, `games/<kebab-case-name>/`:

- `character.md`: current state (character, gear, goals, window title). Overwrite old values and date them.
- `knowledge.md`: lasting mechanics and lessons, with a source or "observed", and the patch if known.
- `log.md`: short dated entries, newest first: progress, deaths and why, decisions.

Save new facts as they come up, without being asked. Mark values as read from the game or estimated.
`games/` is ignored by git, so the notes stay on this computer: never commit them (this GitHub repo
is public). Still write no personal data in them. Commit or push only when asked.
