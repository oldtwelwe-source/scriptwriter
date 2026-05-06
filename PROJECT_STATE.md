# Project State

Last updated: 2026-05-04

This file is the short handoff note for new Codex chats. Read it before making changes, then update it after meaningful project changes.

## Current Focus

- The three production scripts are back on KIE Claude Sonnet 4.6 by default after the Gemini quality/SEO regression.
- KIE Claude 4.6 still looks unstable under live testing; cost guards remain in place and were tightened.
- Every Claude request sends both `thinkingFlag: False` and `thinkingProcess: False`.
- Normal quality mode is still the default. Full prompts, role/examples context, staged generation, and polish remain enabled unless the user explicitly opts into compact mode.

## Recent Changes

- `generate_script.py`, `generate_jiang.py`, and `seo_only.py`
  - Reverted default endpoint to `https://api.kie.ai/claude/v1/messages`.
  - Reverted default model to `claude-sonnet-4-6`.
  - Reverted request/response handling from Gemini chat completions to Claude `/messages`.
  - Restored `KIE_CLAUDE_MODEL` override.
  - Added explicit `thinkingProcess: False` alongside `thinkingFlag: False`.
  - Kept the existing KIE cost preflight and `COST GUARD`.
  - Live tiny KIE Claude test after rollback returned `OK`, `12 input / 4 output`, `0.01 credits`, `stop_reason=end_turn`.
  - Later live tests showed instability again: `OK` with `max_tokens=64` returned `60 input / 85 output`, `0.08 credits`; `OK` with `max_tokens=1200` also returned `85 output`, `0.08 credits`; `max_tokens=4096` and a mini generation hit KIE `system load is too high`.
  - Tightened the guard so a tiny preflight with `max_tokens <= 64` fails if billed output exceeds `max_tokens`.

- `generate_jiang.py` and `seo_only.py`
  - Kept the SEO regression fix: SEO requests explicitly ask for exactly 7 outputs and exact section headers, starting with `=== TITLES ===`.
  - SEO responses are normalized to strip any preamble before `=== TITLES ===`.
  - SEO responses are validated for all required sections: TITLES, THUMBNAIL PROMPTS, INSET IMAGES, BOTTOM CAPTIONS, DESCRIPTION, HASHTAGS, TAGS.
  - If the model still returns incomplete SEO after one retry, the scripts do not write broken SEO output.
  - Regenerated the affected file from `D:\MyChannelsIRL\jiang\1\Новая папка\draft.txt` because that folder has no `final.txt`.

- `README.md`, `CLAUDE.md`, and `channels/mechanic_secrets/system_prompt_scriptwriter.md`
  - Updated model/API references back to Claude Sonnet 4.6.

## Important Findings

- Tiny Claude Sonnet 4.6 test on 2026-05-04 with `thinkingFlag: False` and `thinkingProcess: False` looked healthy: `12 input / 4 output`, `0.01 credits`.
- Follow-up tests contradicted the healthy result: tiny `OK` later billed `85 output tokens` for a 3-character visible response. Treat Sonnet as unstable until a fresh preflight passes cleanly.
- The Gemini switch worked technically but lowered SEO quality/format reliability.
- A stale `Generate all 5 SEO outputs` instruction overrode the 7-section SEO prompt and produced a short generic SEO file with chapters/timestamps; this is now guarded.
- The old Claude billing issue was observed on KIE Claude 4.x. The guard is retained because provider-side accounting can drift again.

## Risks / Do Not Break

- Do not make compact mode the default.
- Do not disable polish by default in normal mode.
- Do not remove full channel role/examples from normal `generate_script.py` prompts.
- Do not remove `thinkingFlag: False` or `thinkingProcess: False` from Claude requests.
- Do not reintroduce stale "5 SEO outputs" wording.
- Do not paste API keys into chat or docs.

## Likely Next Step

Do not run full Sonnet generations while preflight reports output tokens above `max_tokens=64` or KIE returns `system load is too high`. Re-test later; if clean, continue with Sonnet 4.6 as the quality default.
