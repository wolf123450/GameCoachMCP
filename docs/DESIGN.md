# Design notes

Working document; to be filled in during design discussion.

## Goals
- Let an AI see the game the user is playing, on demand and over time.
- Support two modes: **coach** (evaluate performance, give feedback) and **sidekick** (commentary).

## Open questions
- Capture source: whole monitor, a specific window, or a region? Fullscreen-exclusive games?
- Video: rolling buffer of frames vs. clips vs. a live stream? How do clients consume it?
- Push vs. pull: MCP is mostly request/response; how does a sidekick react to events?
- Game-specific knowledge: per-game profiles, HUD regions, OCR, game APIs?
- Cost/latency: frame rate, resolution, and token budget per minute of play.
