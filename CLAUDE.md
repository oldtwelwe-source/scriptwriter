# Scriptwriter project — notes for Claude

New chats/agents should read `PROJECT_STATE.md` first. It is the short current-state handoff; this file is the broader project reference.

This folder contains **two independent** YouTube script generators that share an API transport but are otherwise separate. Don't cross-wire them.

## 1. `generate_script.py` — generic multi-channel writer (pre-existing)
- Writes a script **from a topic prompt** (no source material).
- Channels live in `channels/<name>/` with `role.txt`, `info.txt`, `examples/*.txt`, optional `settings.json`.
- One API call per generation, retries if too short (up to 2 extra attempts).
- Launched via `start.py` / `START.bat` (interactive chooser).

## 2. `generate_jiang.py` + `jiang_gui.pyw` — Prof. Jiang Xueqin rewriter
Purpose: take a **competitor's finished script** on the same niche (Prof. Jiang deep-fake geopolitics channels on YouTube), uniqualize it, extend it ~30%, polish for retention, and auto-generate SEO metadata. Output is voice-over-ready English text + seo.txt.

### Entry points
- **GUI** (primary user flow): `Jiang.bat` → `jiang_gui.pyw`. Paste source into the textbox, optionally fill "Название конкурента", click "Написать сценарий". Shells out to `generate_jiang.py --source-text ... [--source-title ...]` and streams stdout into the log pane.
- **CLI**: `python generate_jiang.py -i file.txt` / `--stdin` / `--source-text "..."` / `--source-title "..."` / `--only-rewrite` / `--only-seo` / `--setup` / `--template <key>`.

### Pipeline (3 API calls per script by default)
1. **Rewrite & Expand** — one of **5 structural templates**, picked at random per run.
   - Templates live in `prompts/rewrite_<key>.txt`. Keys: `classic`, `scenarios`, `pov`, `detective`, `onion`. See each file for the structural schema (numbered lecture / three futures / decision-maker POV / anomaly investigation / layered causes).
   - Selection: `pick_template()` reads `jiang/.last_template` and picks uniformly from the other 4, then writes the new pick back — so two consecutive runs never use the same template. Override with `--template <key>`.
   - Input = `jiang/style.md` + competitor's source script. `style.md` is shared across all templates; only the structural caркас differs.
   - Shared constraints (in every template): 2800–3400 words, different argument order, swapped historical examples/analogies, different opening hook/closing line, label scheme different from the source.
   - Retry once if <1800 words (see `MIN_WORDS_FLOOR` / `MAX_RETRY_ATTEMPTS`). Retry prompt appends stronger expansion instruction.
   - Chosen template is logged to stdout and recorded in `meta.json` (top-level `template` and inside the rewrite pass entry).
   - Old `prompts/rewrite.txt` is retained but unused — safe to delete once the new flow is trusted.
2. **Retention polish** (`prompts/retention.txt`)
   - Input = draft from step 1 + `style.md`.
   - Injects: open loops (plant + close), re-hooks every 200–300 words, pattern interrupts, curiosity gaps, specificity upgrades, callbacks, pace-up closing. Length preserved ±5%.
   - `--only-rewrite` flag skips this pass (cheaper, 2 API calls total).
3. **SEO** (`prompts/seo.txt`) — always runs automatically after the final script pass.
   - Input = final script text + optional competitor title (`--source-title`).
   - Output: 3 title variants (≤100 chars, suffix `| Prof. Jiang`), 3 thumbnail image-gen prompts, structured 300–400-word description, 30 hashtags, 20 tags.
   - Written to `seo.txt` in the output folder.
   - `--only-seo` re-runs this pass on the latest output folder's `final.txt` (no script regeneration).
   - **Title rules (rewrite 2026-04-23, CTR-driven)**: named entity + concrete action verb in first 40 chars; hard ban on opening with Why / If / How / What / When / Should / Could / Does / Is / Are / Can / Will; no `?`, no emoji, no double em-dash, no trailing `…`; exactly 1 of 3 variants contains a trigger phrase from a 15-item rotation pool, the other 2 rely on structural strength (pivot / escalation / specific number / named confrontation). Three variants must use three different structures and start with different named entities.
   - **Source-title steering (added 2026-04-24)**: when `--source-title` is provided, it's treated as a PROVEN viral signal — V1 and V2 MUST preserve the competitor's primary named entity + core angle direction (same country/person, same claim direction: if competitor says "collapse" don't say "rises"), differing only in structure/wording. V3 may pivot to a secondary angle. No 4+ consecutive words copied verbatim. Rationale: user found that in this niche, viral competitor titles already encode the hot audience topic — drifting away from the hook loses the very thing that worked. Previous behavior (`do not copy`, treat as antipattern) was wrong framing. See `SOURCE TITLE STEERING` section in `prompts/seo.txt`. Rule is inactive when no source title is passed.
   - **Rationale**: CTR analysis of 2 competitor vidIQ CSV exports showed ~200× view delta between question-opening ("Why Trump Suddenly Wants Negotiations" — 499 views) and statement-opening ("The Real Reason Trump Suddenly Wants Negotiations" — 116k) on the same topic, same channel, 1 day apart. User's own channel CTR was 4–5% vs competitor target 7–10%; the one video that hit 7% used `Everyone Missed This…` trigger and statement form.
   - **Description structure**: 6 blocks with blank lines between — hook (2–3 sentences) → `🔍 What You'll Discover:` (6–8 bullets) → why-this-matters (3–4 sentences) → `🎯 Topics Covered:` (8–10 theme bullets, **no timestamps**) → disclaimer → hashtag footer. Target 300–400 words total.
   - **Tags**: first 5 are a fixed channel-authority block in exact order: `Prof Jiang, Prof Jiang analysis, Prof Jiang geopolitics, Jiang Xueqin, geopolitics`. Remaining 15 topic-specific.

### SEO — thumbnail prompts
- **Direction rewritten 2026-04-25** (rollback files: `jiang/prompts/seo.txt.bak_25.04.26`, `jiang/previews/style.md.bak_25.04.26`).
- New layout: speaker is the PRIMARY subject occupying ~55–65% of the frame (was RIGHT 40%). Background is a calmer "live news cut-in" plate — no massive fire blooms, only restrained atmospheric elements (dim political figures, muted maps, distant smoke, dusk silhouettes, low-opacity flags). The image generator gets a TOOLKIT of background elements with explicit creative latitude — no fixed pixel layout.
- Speaker pose: freeze-frame mid-sentence, mouth slightly open, BOTH hands raised near the head slightly above shoulder height, fingers spread/mid-gesture, NOT touching face/hair/headphones. Over-ear black headphones with boom mic still mandatory.
- Political figures: 1–2 per thumbnail (or zero in one of three), varied across the 3 prompts, named by surname only, sit on the background plate smaller than speaker.
- **Main headline text is BRUSHED METALLIC GOLD** (changed 2026-04-25 from flat yellow/gold). Reference tone: the "ONE TANKER CHANGED EVERYTHING / CHINA BREAKS THE BLOCKADE" thumbnail the user shared — but slightly lighter and warmer. Spec: base ~#F2D27C, top highlight ~#FFE9A8, bottom shadow ~#B8860B, subtle metallic sheen, NOT flat yellow, NOT chrome, NOT rainbow gradient. Black stroke 2–3 px.
- **"BREAKING" banner** (changed 2026-04-25 from "BREAKING NEWS"): single word "BREAKING" only, thin red strip top-left, ~18–22% of canvas width.
- **No "LIVE" badge** anywhere (removed 2026-04-25).
- Inset/split-frame layouts deprecated 2026-04-25 — single full-frame composition with speaker as anchor.
- Earlier (2026-04-23): introduced yellow/gold main headline because successful competitor channels consistently used golden Impact. The new metallic-gold direction is an evolution of that, not a reversal.

### SEO — manual-template thumbnail variant (added 2026-04-25, 2nd pass)
User assembles a second thumbnail style by hand from a static frame with two swap slots:
- a small landscape inset window on the left (changeable image)
- a wide white-strip caption at the bottom (changeable text)

The static frame itself contains the speaker, a red "BREAKING NEWS" strip, a "REC" indicator, and the white headline strip — all baked in.

The SEO pass therefore now produces TWO ADDITIONAL output sections on top of the original 3 thumbnail prompts and 3 titles:
- `=== INSET IMAGES ===` — 3 photoreal "news-broadcast still" prompts, 3:2 landscape, named politicians from the script (surname only, no face descriptions), a real-world scene anchor (Hormuz with tankers, briefing room, satellite map, press podium, etc.), optional small badges (BREAKING NEWS / REC ● / event-name labels). HARD BANS: no dominant headline text inside the inset, no speaker/Prof. Jiang in the inset (he's already in the static frame), no full-frame fire blooms.
- `=== BOTTOM CAPTIONS ===` — 3 short ultra-bold ALL-CAPS captions for the white bottom strip. Each ≤ 28 chars, ≤ 6 words (2–4 ideal), one punctuation max at end (`!` or `?`), 3 different structural patterns, lead with a named entity when possible. Modeled on competitor hits like "EMPIRE BLEEDS OUT", "CHINA BEHIND IT?", "CHINA SHOCKED EVERYONE", "PUTIN — IRAN SECRET CALL".

Titles stay shared across BOTH thumbnail variants — user confirmed they're flexible enough to fit either visual.

`generate_jiang.py` does NOT parse SEO sections — it dumps the raw API response into `seo.txt`. Adding new sections to the prompt does not require code changes.
- SEO guard added 2026-05-04: `generate_jiang.py` and `seo_only.py` now ask explicitly for exactly 7 SEO outputs and validate that the response includes all required headers. Do not reintroduce stale "5 SEO outputs" wording; it caused short generic SEO with timestamps instead of the full channel format.
- Thumbnail text ≠ title text — they complement (thumbnail = WHAT, title = WHY/HOW).
- Visual style guide: `jiang/previews/style.md`
- Per-figure descriptions (for reference): `jiang/previews/figures.md`
- Competitor title patterns analyzed in: `jiang/titles/competitors.txt`

### Style guide
`jiang/style.md` is hand-written from the 4 examples in `jiang/examples/`. Zero API cost to produce. `--setup` regenerates it via API using `prompts/distill.txt` (only needed when examples change significantly).

### API
- Kie.ai Claude endpoint, `https://api.kie.ai/claude/v1/messages`, default model `claude-sonnet-4-6`, `max_tokens=16384`.
- The model can be overridden per process with `KIE_CLAUDE_MODEL`.
- Key in `KIE_API_KEY` env var (Windows system env).
- Every request sends both `thinkingFlag: False` and `thinkingProcess: False`.
- **No prompt caching** on kie.ai — every call pays full input cost. Don't restructure to rely on caching.
- Uses `urllib` stdlib only, no extra deps.

### KIE billing guard added 2026-05-03
KIE started intermittently billing large hidden/adaptive-thinking output tokens for Claude 4.x, even when requests send `thinkingFlag: False` and small `max_tokens`. Verified examples:
- `max_tokens=64`, visible answer `OK`, sometimes billed ~1350 output tokens.
- real `generate_script.py` block with `max_tokens=1200` billed 4275-8835 output tokens.
- earlier user run had `block_04` with `max_tokens=2333`, visible 394 words, billed 15010 output tokens / 23.43 credits.

Changes made:
- `generate_script.py`, `generate_jiang.py`, and `seo_only.py` now run a cheap cost preflight before real work.
- All three scripts stop with `COST GUARD` if billed output/credits look like provider-side hidden thinking.
- All three scripts support `KIE_CLAUDE_MODEL` so the model can be changed without editing code.
- `generate_script.py` also has an explicit emergency compact mode: set `KIE_COMPACT_COST_MODE=1` to reduce repeated role/example context and disable polish by default.
- Emergency Haiku mode can be allowed with `KIE_ALLOW_CHEAP_HAIKU_FALLBACK=1`; cap per suspicious Haiku call with `KIE_HAIKU_FALLBACK_MAX_CREDITS` (default `3`).

Quality/risk notes:
- Full-quality `generate_script.py` behavior is preserved by default: full role/examples are still used and polish remains enabled unless `KIE_COMPACT_COST_MODE=1`.
- `KIE_COMPACT_COST_MODE=1` is a cost-saving emergency mode, not the quality default. It may weaken voice fidelity, structure, and retention polish because it sends less channel context and skips polish unless settings override it.
- Haiku fallback was cheaper during the KIE incident but lower quality than Sonnet 4.6; it is only an emergency fallback.
- The preflight itself costs a tiny amount when KIE is healthy, but if KIE is broken it may still cost around 0.4-1.2 credits before aborting. This is intentional to avoid 20-200+ credit failures.
- If KIE fixes Sonnet 4.6 billing, remove or relax only the emergency settings, not the quality prompts.
- Follow-up test on 2026-05-04 showed Sonnet instability again: `OK` with `max_tokens=64` billed `85 output tokens` for a 3-character visible response, and larger probes hit `system load is too high`. The preflight guard now fails tiny checks when billed output exceeds the requested `max_tokens`.

### Output
`D:\MyChannelsIRL\jiang\<N>\` where N = max existing numeric folder name + 1 (holes are NOT filled). Each folder gets `source.txt`, `draft.txt`, `final.txt`, `seo.txt`, `meta.json` (tokens, credits, elapsed, word counts per pass — includes seo pass entry).

### Key constants (top of `generate_jiang.py`)
```python
MODEL = "claude-sonnet-4-6"
MAX_TOKENS = 16384
MIN_WORDS_FLOOR = 1800          # below this -> 1 retry; above, accepted as-is
MAX_RETRY_ATTEMPTS = 1
PROJECT_DIR = D:\scriptwriter\jiang
OUTPUT_ROOT = D:\MyChannelsIRL\jiang
TEMPLATE_KEYS = ["classic", "scenarios", "pov", "detective", "onion"]
LAST_TEMPLATE_FILE = PROJECT_DIR / ".last_template"
```

### What NOT to do
- Don't embed the 4 full examples in the request payload — they're already distilled into `style.md`. Sending raw examples on every generation was the expensive path we avoided.
- Don't aggressively retry on word count. User explicitly asked: at most 1 retry, only below the absolute 1800-word floor. Don't reintroduce the `MIN_WORD_RATIO = 0.85` logic from the generic script.
- Don't collapse the 5 templates back into one file or one "meta-prompt that picks a mode". User explicitly rejected that: scripts were coming out as copy-paste of one template with different topics, which YouTube treats as untrustworthy content. The 5 prompts are structurally distinct by design; keep them separate.
- Don't let `.last_template` drift: always write it *before* the API call (inside `pick_template()` / on `--template` override). Repeat picks on failed runs are fine; silent repetition is not.
- Don't add markdown/headings to the final script output — it's pure speech text for a voice actor. The prompts enforce this; don't weaken them.
- Don't translate the final output. Always English (source can be in any language; rewrite prompt handles translation).
- Don't describe politician appearances in thumbnail prompts — image generators know them by name. Speaker appearance is handled via reference image externally.
- Don't revert the title suffix to `— Professor Jiang`. The pipe form `| Prof. Jiang` is shorter (-8 chars), visually separates from body em-dashes, and matches the dominant competitor pattern. User explicitly chose this after analyzing 6 competitor channels.
- Don't require a trigger phrase in every title. YouTube de-prioritizes templated/repetitive titles across a channel. The rule is "exactly 1 of 3 variants has a trigger" — keep that ratio. User rejected "triggers in every title" for this reason.
- Don't invent timestamps (`00:00 – Intro / 01:42 – ...`) in descriptions. Competitors visibly timestamp but the chapters often don't match video structure; user confirmed they're essentially decorative theme lists. We use plain themed bullets under `🎯 Topics Covered:` instead — cleaner, no user-facing mismatch risk.
- Don't shrink the description back to "6 plain sentences". The 6-block structured format (300–400 words with emoji section headers) is matched to competitor hits, which average 280–480 words. Short descriptions under-feed YouTube's topic model.

### `seo_only.py` — standalone SEO utility (added 2026-04-25)
Independent helper for running the SEO pass on arbitrary old scripts that were never put through the main pipeline. Does NOT import `generate_jiang.py` — duplicates the ~30 lines of API call code so the main pipeline stays untouchable.

Reads `jiang/prompts/seo.txt` as the system prompt, calls Kie.ai once, writes the raw response next to the input file as `<stem>.seo.txt` (or to `--output`, or stdout for `--stdin`).

```
python seo_only.py -i path/to/old_script.txt
python seo_only.py -i path/to/old_script.txt --source-title "Why Trump Wants..."
python seo_only.py --stdin                       # paste, Ctrl+Z+Enter, output to stdout
```

Batch over a folder (PowerShell):
```
Get-ChildItem D:\old_scripts\*.txt | %% { python seo_only.py -i $_.FullName }
```

When this script needs updating (new SEO prompt sections, new API params), keep `pass_seo()` in `generate_jiang.py` and `call_api` in `seo_only.py` synchronized manually. They are deliberately duplicated — do NOT refactor into a shared module without asking, the user explicitly chose isolation over DRY here.

### Folder layout
```
D:\scriptwriter\
├── generate_jiang.py          # pipeline (Pass 1 -> Pass 2 -> Pass 3 SEO)
├── jiang_gui.pyw              # Tk GUI, shells out to generate_jiang.py
├── Jiang.bat                  # launcher for the GUI
├── seo_only.py                # standalone SEO pass for arbitrary scripts (no pipeline)
├── generate_script.py         # unrelated generic writer (pre-existing)
├── start.py / START.bat       # launcher for the generic writer
├── channels/                  # configs for the generic writer
└── jiang/
    ├── style.md               # voice/style guide (hand-written)
    ├── .last_template         # state: last-used rewrite template key (plain text)
    ├── examples/              # 4 transcripts of real Prof. Jiang videos
    ├── titles/
    │   └── competitors.txt    # 30 competitor titles with view counts (SEO reference)
    ├── previews/
    │   ├── style.md           # thumbnail visual style guide
    │   ├── figures.md         # per-figure visual descriptions
    │   └── *.jpeg / *.png     # competitor + user's own thumbnail references
    └── prompts/
        ├── rewrite_classic.txt     # Pass 1 template: numbered lecture
        ├── rewrite_scenarios.txt   # Pass 1 template: three futures
        ├── rewrite_pov.txt         # Pass 1 template: decision-maker's chair
        ├── rewrite_detective.txt   # Pass 1 template: anomaly investigation
        ├── rewrite_onion.txt       # Pass 1 template: layered causes
        ├── rewrite.txt             # legacy single-template prompt (unused)
        ├── retention.txt           # system prompt for Pass 2
        ├── seo.txt                 # system prompt for Pass 3 (SEO + thumbnails)
        └── distill.txt             # system prompt for --setup (style regen)
```
