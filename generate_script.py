#!/usr/bin/env python3
"""
YouTube Script Writer - staged generator through Kie.ai (Claude Sonnet 4.6).

Default flow:
  1) Build a detailed outline.
  2) Write the script block by block.
  3) Assemble a draft.
  4) Polish the full draft for retention and flow.

The CLI stays compatible with START.bat / start.py:
  python generate_script.py -c channel_name -t "topic" -w 2500
"""

import os
import sys
import re
import json
import time
import argparse
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path


# ============================================================
# API CONFIG
# ============================================================
API_URL = "https://api.kie.ai/claude/v1/messages"
MODEL = os.environ.get("KIE_CLAUDE_MODEL", "claude-sonnet-4-6")
COMPACT_COST_MODE = os.environ.get("KIE_COMPACT_COST_MODE", "").strip() == "1"
# Hard upper bound only. Individual passes set tighter limits so a short block
# cannot silently spend a huge hidden/reasoning-token budget.
MAX_TOKENS = 16384
DEFAULT_WORD_COUNT = 2500
ENV_KEY_NAME = "KIE_API_KEY"
MAX_BILLED_OUTPUT_MULTIPLIER = 3
MAX_SUSPICIOUS_CREDITS = 12
ALLOW_CHEAP_HAIKU_FALLBACK = os.environ.get("KIE_ALLOW_CHEAP_HAIKU_FALLBACK", "").strip() == "1"
HAIKU_FALLBACK_MAX_CREDITS = float(os.environ.get("KIE_HAIKU_FALLBACK_MAX_CREDITS", "3"))
OUTLINE_MAX_TOKENS = 4096
MIN_PASS_MAX_TOKENS = 1200

# The staged flow fixes short drafts by expanding weak blocks, not by rewriting
# the whole script from zero.
MIN_WORD_RATIO = 0.85
MAX_SINGLE_PASS_RETRIES = 2
MAX_BLOCK_RETRIES = 1
DEFAULT_BLOCK_WORDS = 450
DEFAULT_COMPACT_ROLE_CHARS = 1800
MIN_BLOCK_COUNT = 4
MAX_BLOCK_COUNT = 8
API_MAX_RETRIES = 4
API_RETRY_BASE_SECONDS = 8
API_RETRY_MAX_SECONDS = 60
PREFLIGHT_TIMEOUT_SECONDS = 45
PREFLIGHT_MAX_RETRIES = 1
# Generic 500 stays non-retryable because it can arrive after upstream work has
# started. KIE/Claude now sometimes returns overload as HTTP 500 with a clear
# "system load is too high" message; that specific case is safe to retry.
RETRYABLE_HTTP_CODES = {429, 502, 503, 504, 529}
RETRYABLE_500_MARKERS = (
    "system load is too high",
    "overloaded",
    "too much traffic",
    "try again later",
)


# ============================================================
# UTIL
# ============================================================
def _stdout_utf8():
    """Make Windows console tolerate unicode output."""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def log(msg=""):
    print(msg, flush=True)


def get_api_key():
    key = os.environ.get(ENV_KEY_NAME, "").strip()
    if not key:
        log(f"\n  ERROR: {ENV_KEY_NAME} environment variable is not set.")
        log("  Add it via sysdm.cpl -> Environment Variables, then restart the terminal.")
    return key


def get_channels_dir():
    base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "channels")


def count_words(text):
    return len(text.split())


def read_text(path):
    return Path(path).read_text(encoding="utf-8")


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_safe_topic(topic):
    safe = "".join(c if c.isalnum() or c in " _-" else "_" for c in topic)
    return safe.strip().replace(" ", "_")[:60] or "script"


def estimate_block_count(word_count, settings):
    if "block_count" in settings:
        try:
            return max(2, int(settings["block_count"]))
        except (TypeError, ValueError):
            pass

    count = round(word_count / DEFAULT_BLOCK_WORDS)
    return max(MIN_BLOCK_COUNT, min(MAX_BLOCK_COUNT, count))


def block_word_targets(word_count, block_count):
    # Slightly stronger opening and closing, even middle.
    weights = [1.15] + [1.0] * max(0, block_count - 2) + [1.1]
    if block_count == 1:
        weights = [1.0]
    total = sum(weights)
    targets = [int(word_count * w / total) for w in weights]
    diff = word_count - sum(targets)
    if targets:
        targets[-1] += diff
    return targets


def clean_script_text(text):
    """Remove common accidental block labels while preserving speech text."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if re.match(r"^(\[?\s*)?(block|part|section)\s+\d+[\]:.\- ]*$", stripped, re.I):
            continue
        if re.match(r"^#+\s*(block|part|section)\s+\d+", stripped, re.I):
            continue
        lines.append(line.rstrip())
    return "\n".join(lines).strip()


def tail_context(text, max_chars=1600):
    text = clean_script_text(text)
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def retry_delay_seconds(error, attempt):
    retry_after = None
    headers = getattr(error, "headers", None)
    if headers:
        retry_after = headers.get("Retry-After")
    if retry_after:
        try:
            return min(API_RETRY_MAX_SECONDS, max(1, int(retry_after)))
        except ValueError:
            pass

    return min(API_RETRY_MAX_SECONDS, API_RETRY_BASE_SECONDS * (2 ** attempt))


def is_retryable_http_error(code, error_body):
    if code in RETRYABLE_HTTP_CODES:
        return True
    if code != 500:
        return False
    body = (error_body or "").lower()
    return any(marker in body for marker in RETRYABLE_500_MARKERS)


def max_tokens_for_words(word_target, extra_tokens=900):
    """Set a practical cap for visible answer tokens for one writing pass."""
    return min(MAX_TOKENS, max(MIN_PASS_MAX_TOKENS, int(word_target * 3.2) + extra_tokens))


def usage_details(res):
    cache_write = (
        res.get("cache_creation_input_tokens", 0)
        or res.get("cache_creation_5m_input_tokens", 0)
        + res.get("cache_creation_1h_input_tokens", 0)
    )
    return (
        f"{res.get('input_tokens', 0)} in, {res.get('output_tokens', 0)} out, "
        f"{res.get('cache_read_input_tokens', 0)} cache read, {cache_write} cache write"
    )


def usage_meta(res):
    return {
        "input_tokens": res["input_tokens"],
        "output_tokens": res["output_tokens"],
        "cache_read_input_tokens": res.get("cache_read_input_tokens", 0),
        "cache_creation_input_tokens": res.get("cache_creation_input_tokens", 0),
        "cache_creation_5m_input_tokens": res.get("cache_creation_5m_input_tokens", 0),
        "cache_creation_1h_input_tokens": res.get("cache_creation_1h_input_tokens", 0),
        "max_tokens": res.get("max_tokens", 0),
        "stop_reason": res.get("stop_reason", ""),
        "credits": res["credits"],
        "elapsed_sec": res["elapsed_sec"],
    }


def has_suspicious_hidden_thinking(res):
    output_tokens = int(res.get("output_tokens", 0) or 0)
    max_tokens = int(res.get("max_tokens", 0) or 0)
    credits = float(res.get("credits", 0) or 0)
    if ALLOW_CHEAP_HAIKU_FALLBACK and "haiku" in MODEL and credits <= HAIKU_FALLBACK_MAX_CREDITS:
        return False
    if max_tokens <= 64 and output_tokens > max_tokens:
        return True
    if max_tokens > 0 and output_tokens > max_tokens * MAX_BILLED_OUTPUT_MULTIPLIER:
        return True
    if credits >= MAX_SUSPICIOUS_CREDITS and max_tokens <= 4096:
        return True
    return False


def log_suspicious_hidden_thinking(label, res):
    log(
        f"\n  COST GUARD on {label}: KIE billed {res.get('output_tokens', 0)} output tokens "
        f"for max_tokens={res.get('max_tokens', 0)} and credits={res.get('credits', 0)}."
    )
    log("  This looks like provider-side hidden/adaptive thinking. Stopping to protect credits.")
    log("  Temporary options: set KIE_CLAUDE_MODEL=claude-haiku-4-5, or wait until KIE fixes Sonnet 4.6 billing.")


def cost_guard_preflight(api_key):
    log("  Running KIE cost preflight...")
    res = call_api(
        api_key,
        "",
        "Reply with exactly: OK",
        label="cost-preflight",
        max_tokens=64,
        request_timeout=PREFLIGHT_TIMEOUT_SECONDS,
        max_retries=PREFLIGHT_MAX_RETRIES,
    )
    if res is None:
        return False
    if has_suspicious_hidden_thinking(res):
        log_suspicious_hidden_thinking("cost-preflight", res)
        return False
    log(f"  Cost preflight OK: {usage_details(res)}, credits={res['credits']}")
    return True


# ============================================================
# CHANNEL CONFIG
# ============================================================
def load_channel_config(channel_dir):
    config = {}

    role_path = os.path.join(channel_dir, "role.txt")
    if os.path.exists(role_path):
        config["role"] = read_text(role_path).strip()
    else:
        log(f"  ERROR: role.txt not found in {channel_dir}")
        return None

    info_path = os.path.join(channel_dir, "info.txt")
    if os.path.exists(info_path):
        config["info"] = read_text(info_path).strip()

    examples_dir = os.path.join(channel_dir, "examples")
    examples = []
    if os.path.isdir(examples_dir):
        for fname in sorted(os.listdir(examples_dir)):
            if fname.endswith(".txt"):
                fpath = os.path.join(examples_dir, fname)
                text = read_text(fpath).strip()
                examples.append({"filename": fname, "text": text})
    config["examples"] = examples

    settings_path = os.path.join(channel_dir, "settings.json")
    if os.path.exists(settings_path):
        with open(settings_path, "r", encoding="utf-8") as f:
            config["settings"] = json.load(f)
    else:
        config["settings"] = {}

    return config


# ============================================================
# PROMPTS
# ============================================================
def build_system_prompt(config, example_chars=3000, role_chars=None):
    role = config["role"]
    if role_chars and role_chars > 0 and len(role) > role_chars:
        role = role[:role_chars].rstrip() + "\n\n[... channel role truncated for this pass ...]"
    parts = [role]

    if config.get("info"):
        parts.append(f"\n\nADDITIONAL CHANNEL INFORMATION:\n{config['info']}")

    if config.get("examples") and example_chars > 0:
        parts.append("\n\nSCRIPT EXAMPLES (use as style and structure reference, do not copy):")
        for ex in config["examples"]:
            text_preview = ex["text"][:example_chars]
            if len(ex["text"]) > example_chars:
                text_preview += "\n[... example truncated ...]"
            parts.append(f"\n--- Example: {ex['filename']} ---\n{text_preview}")

    parts.append(
        "\n\nSTAGED GENERATION OVERRIDE:\n"
        "This script may be generated through separate outline, block-writing, and polish passes. "
        "If the channel role above contains old instructions to write the entire script in one response, "
        "treat those as global style/structure requirements, not as a command to ignore the current pass. "
        "Always follow the latest user message for the exact pass: outline only, one block only, or final polish. "
        "If word-count targets conflict, the latest user message target overrides older channel-role numbers."
    )

    return "\n".join(parts)


def build_legacy_user_message(topic, word_count, attempt=0):
    base_msg = (
        f"Write a complete voice-over script for a YouTube video on this topic: {topic}\n\n"
        f"HARD LENGTH REQUIREMENT:\n"
        f"- Target: {word_count} words. Minimum {int(word_count * 0.9)}, maximum {int(word_count * 1.1)}.\n"
        f"- This is voice-over text. If it is shorter than {int(word_count * 0.9)} words, the video will be too short.\n"
        f"- Do not rush the ending. Develop every thematic block with concrete detail, examples, numbers, comparisons, and mini-stories.\n"
        f"- The final conclusion must not begin before roughly word {int(word_count * 0.9)}.\n\n"
        f"FORMAT: output only clean voice-over text. No headings, no [BLOCK 1], no notes, no markdown."
    )

    if attempt > 0:
        base_msg += (
            "\n\nThe previous attempt was too short. Write with more depth in every block. "
            "Add more concrete details, stories, facts, comparisons, and transitions. "
            "Do not move to the final conclusion too early."
        )

    return base_msg


def build_outline_prompt(topic, word_count, block_count):
    avg = int(word_count / block_count)
    return f"""
Create a production outline for a YouTube voice-over script.

TOPIC:
{topic}

TARGET LENGTH:
{word_count} words total, split into {block_count} blocks of roughly {avg} words each.

TASK:
Design the script before writing it. The outline must make the final script easier to write in separate blocks.

For each block, include:
- block number and working title;
- target word count;
- narrative purpose;
- key points and concrete details to include;
- retention device: hook, open loop, contrast, surprise, warning, callback, or pattern interrupt;
- transition into the next block.

Rules:
- Do not write the actual script yet.
- Respect the channel voice and language rules from the system prompt.
- Avoid a generic template; make the structure fit this exact topic.
- The final block should close the idea strongly, not merely summarize.
""".strip()


def build_block_prompt(topic, outline, block_number, block_count, target_words, previous_text):
    previous = tail_context(previous_text) if previous_text else "(This is the first block.)"
    is_final = block_number == block_count
    ending_rule = (
        "This is the final block, so deliver the closing payoff and final thought."
        if is_final
        else "This is not the final block. Do not conclude the whole script yet; end with a natural bridge forward."
    )

    return f"""
Write block {block_number} of {block_count} for the YouTube voice-over script.

TOPIC:
{topic}

FULL OUTLINE:
{outline}

PREVIOUS CONTEXT:
{previous}

TARGET FOR THIS BLOCK:
{target_words} words, acceptable range {max(120, target_words - 90)}-{target_words + 120}.

TASK:
Write only the speech text for block {block_number}. {ending_rule}

Rules:
- Output only clean voice-over text.
- No headings, no labels, no markdown, no bullet points, no notes to the author.
- Start naturally from the previous context.
- Keep the channel's required language, persona, tone, and format.
- Do not repeat the same hook or same sentence structure from earlier blocks.
- Use concrete examples, numbers, sensory detail, consequences, and clear transitions.
""".strip()


def build_compact_block_prompt(topic, outline, block_number, block_count, target_words, previous_text):
    previous = tail_context(previous_text, max_chars=700) if previous_text else "(First block.)"
    outline_short = outline[:2200].rstrip()
    if len(outline) > len(outline_short):
        outline_short += "\n[outline truncated]"
    is_final = block_number == block_count
    ending_rule = "Close the script." if is_final else "Do not conclude the whole script; bridge to the next block."
    return f"""
Напиши блок {block_number}/{block_count} сценария для озвучки YouTube на русском языке.

Тема: {topic}
Объем: примерно {target_words} слов.
Финал блока: {ending_rule}

План:
{outline_short}

Предыдущий фрагмент:
{previous}

Выведи только чистый текст озвучки. Без заголовков, markdown, списков, вопросов пользователю и авторских заметок.
Не проси уточнений, даже если тема выглядит короткой или странной. Пиши готовый фрагмент по заданной теме.
Сохраняй голос канала: практичный, спокойный, опытный, конкретный, полезный.
""".strip()


def build_expand_block_prompt(topic, outline, block_number, target_words, short_block):
    return f"""
The following script block is too short or too thin. Rewrite only this block with more substance.

TOPIC:
{topic}

FULL OUTLINE:
{outline}

BLOCK NUMBER:
{block_number}

CURRENT BLOCK:
{short_block}

TARGET:
At least {int(target_words * MIN_WORD_RATIO)} words, ideally {target_words} words.

Rules:
- Preserve the same role in the outline.
- Add concrete details, examples, consequences, comparisons, and transitions.
- Output only the rewritten voice-over text.
- No headings, no labels, no markdown.
""".strip()


def build_polish_prompt(topic, word_count, draft_text):
    return f"""
Polish the full draft into the final YouTube voice-over script.

TOPIC:
{topic}

DRAFT SCRIPT:
{draft_text}

TASK:
Improve the script for retention, flow, clarity, and emotional/narrative momentum.

Rules:
- Preserve the channel voice, persona, language, and factual direction.
- Keep the same core arguments and useful details.
- Smooth transitions between blocks so the result feels like one continuous script.
- Strengthen the opening, re-hooks, callbacks, specificity, and final payoff.
- Remove repetition and filler.
- Preserve length as much as possible: target around {word_count} words, acceptable range {int(word_count * 0.85)}-{int(word_count * 1.12)}.
- Output only the final clean voice-over text.
- No headings, no labels, no markdown, no notes.
""".strip()


def build_compact_polish_prompt(topic, word_count, draft_text):
    return f"""
Отполируй русский сценарий для озвучки YouTube.

Тема: {topic}
Объем: около {word_count} слов.

Черновик:
{draft_text}

Сохрани смысл и длину. Улучши связность, убери повторы, сохрани практичный опытный голос канала.
Выведи только финальный чистый текст озвучки. Без заголовков, markdown, списков, вопросов пользователю и авторских заметок.
""".strip()


# ============================================================
# API
# ============================================================
def call_api(
    api_key,
    system_prompt,
    user_message,
    label="",
    max_tokens=MAX_TOKENS,
    request_timeout=600,
    max_retries=API_MAX_RETRIES,
):
    # Kie.ai Claude proxy expects the system prompt bundled into the user message.
    combined = f"{system_prompt}\n\n---\n\n{user_message}"
    max_tokens = min(MAX_TOKENS, max(1, int(max_tokens)))
    payload = {
        "model": MODEL,
        "max_tokens": max_tokens,
        "thinkingFlag": False,
        "thinkingProcess": False,
        "stream": False,
        "messages": [{"role": "user", "content": combined}],
    }
    data = json.dumps(payload).encode("utf-8")

    req = urllib.request.Request(
        API_URL,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json",
        },
        method="POST",
    )

    t0 = time.time()
    result = None
    for attempt in range(max_retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=request_timeout) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            error_body = e.read().decode("utf-8", errors="replace")
            retryable = is_retryable_http_error(e.code, error_body)
            if retryable and attempt < max_retries:
                delay = retry_delay_seconds(e, attempt)
                log(
                    f"  API HTTP {e.code} on {label}: {error_body[:180]} "
                    f"Retrying in {delay}s ({attempt + 1}/{max_retries})..."
                )
                time.sleep(delay)
                continue
            log(f"\n  API HTTP {e.code} on {label}: {error_body[:500]}")
            return None
        except urllib.error.URLError as e:
            if attempt < max_retries:
                delay = retry_delay_seconds(e, attempt)
                log(
                    f"  Network error on {label}: {e.reason}. "
                    f"Retrying in {delay}s ({attempt + 1}/{max_retries})..."
                )
                time.sleep(delay)
                continue
            log(f"\n  Network error on {label}: {e.reason}")
            return None
        except Exception as e:
            log(f"\n  Unexpected error on {label}: {e}")
            return None

    if result is None:
        return None

    elapsed = time.time() - t0
    text_parts = []
    for block in result.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
    full_text = "\n".join(text_parts).strip()
    stop_reason = result.get("stop_reason", "")

    usage = result.get("usage", {})
    cache_creation = usage.get("cache_creation", {}) or {}
    return {
        "text": full_text,
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0),
        "cache_creation_5m_input_tokens": cache_creation.get("ephemeral_5m_input_tokens", 0),
        "cache_creation_1h_input_tokens": cache_creation.get("ephemeral_1h_input_tokens", 0),
        "max_tokens": max_tokens,
        "stop_reason": stop_reason,
        "credits": result.get("credits_consumed", 0),
        "elapsed_sec": round(elapsed, 1),
    }


# ============================================================
# PASSES
# ============================================================
def pass_outline(api_key, config, topic, word_count, block_count):
    settings = config.get("settings", {})
    default_example_chars = 1000 if COMPACT_COST_MODE else 3000
    default_role_chars = 9000 if COMPACT_COST_MODE else 0
    example_chars = int(settings.get("examples_chars_outline", default_example_chars))
    role_chars = int(settings.get("role_chars_outline", default_role_chars))
    system = build_system_prompt(config, example_chars=example_chars, role_chars=role_chars)
    user = build_outline_prompt(topic, word_count, block_count)
    label = "outline"
    max_tokens = int(settings.get("outline_max_tokens", OUTLINE_MAX_TOKENS))
    log(f"  [{label}] sending request... max_tokens={max_tokens}")
    res = call_api(api_key, system, user, label=label, max_tokens=max_tokens)
    if res is None:
        return None
    res["words"] = count_words(res["text"])
    log(f"  [{label}] got {res['words']} words, {usage_details(res)}, {res['elapsed_sec']}s")
    if has_suspicious_hidden_thinking(res):
        log_suspicious_hidden_thinking(label, res)
        return None
    return res


def pass_block(api_key, config, topic, outline, block_number, block_count, target_words, previous_text):
    settings = config.get("settings", {})
    default_example_chars = 0 if COMPACT_COST_MODE else 1200
    default_role_chars = DEFAULT_COMPACT_ROLE_CHARS if COMPACT_COST_MODE else 0
    example_chars = int(settings.get("examples_chars_blocks", default_example_chars))
    role_chars = int(settings.get("role_chars_blocks", default_role_chars))
    system = build_system_prompt(config, example_chars=example_chars, role_chars=role_chars)
    if settings.get("compact_blocks", COMPACT_COST_MODE):
        user = build_compact_block_prompt(topic, outline, block_number, block_count, target_words, previous_text)
    else:
        user = build_block_prompt(topic, outline, block_number, block_count, target_words, previous_text)
    max_tokens = int(settings.get("block_max_tokens", max_tokens_for_words(target_words)))

    best = None
    best_words = 0
    min_words = int(target_words * MIN_WORD_RATIO)

    for attempt in range(MAX_BLOCK_RETRIES + 1):
        label = f"block {block_number}/{block_count}"
        if attempt:
            label += f" retry {attempt}"
        log(f"  [{label}] sending request... max_tokens={max_tokens}")
        res = call_api(api_key, system, user, label=label, max_tokens=max_tokens)
        if res is None:
            return best

        res["text"] = clean_script_text(res["text"])
        res["words"] = count_words(res["text"])
        log(f"  [{label}] got {res['words']} words, {usage_details(res)}, {res['elapsed_sec']}s")
        if has_suspicious_hidden_thinking(res):
            log_suspicious_hidden_thinking(label, res)
            return best

        if res["words"] > best_words:
            best = res
            best_words = res["words"]

        if res["words"] >= min_words:
            return res

        if attempt < MAX_BLOCK_RETRIES:
            log(f"  [block {block_number}] below target floor ({res['words']}/{min_words}), expanding...")
            user = build_expand_block_prompt(topic, outline, block_number, target_words, res["text"])
            max_tokens = int(settings.get("expand_block_max_tokens", max_tokens_for_words(target_words, extra_tokens=1200)))

    return best


def pass_polish(api_key, config, topic, word_count, draft_text):
    settings = config.get("settings", {})
    default_example_chars = 0 if COMPACT_COST_MODE else 800
    default_role_chars = DEFAULT_COMPACT_ROLE_CHARS if COMPACT_COST_MODE else 0
    example_chars = int(settings.get("examples_chars_polish", default_example_chars))
    role_chars = int(settings.get("role_chars_polish", default_role_chars))
    system = build_system_prompt(config, example_chars=example_chars, role_chars=role_chars)
    if settings.get("compact_polish", COMPACT_COST_MODE):
        user = build_compact_polish_prompt(topic, word_count, draft_text)
    else:
        user = build_polish_prompt(topic, word_count, draft_text)
    label = "polish"
    max_tokens = int(settings.get("polish_max_tokens", max_tokens_for_words(word_count, extra_tokens=1600)))
    log(f"  [{label}] sending request... max_tokens={max_tokens}")
    res = call_api(api_key, system, user, label=label, max_tokens=max_tokens)
    if res is None:
        return None
    res["text"] = clean_script_text(res["text"])
    res["words"] = count_words(res["text"])
    log(f"  [{label}] got {res['words']} words, {usage_details(res)}, {res['elapsed_sec']}s")
    if has_suspicious_hidden_thinking(res):
        log_suspicious_hidden_thinking(label, res)
        return None
    return res


def run_single_pass(api_key, config, topic, word_count):
    """Legacy one-request generation, kept for comparison and fallback."""
    settings = config.get("settings", {})
    system_prompt = build_system_prompt(
        config,
        example_chars=int(settings.get("examples_chars_single_pass", 1000 if COMPACT_COST_MODE else 3000)),
        role_chars=int(settings.get("role_chars_single_pass", 9000 if COMPACT_COST_MODE else 0)),
    )
    max_tokens = int(settings.get("single_pass_max_tokens", max_tokens_for_words(word_count, extra_tokens=1800)))

    total_input = 0
    total_output = 0
    total_credits = 0
    total_elapsed = 0
    best_result = None
    best_words = 0
    min_words = int(word_count * MIN_WORD_RATIO)

    for attempt in range(MAX_SINGLE_PASS_RETRIES + 1):
        if attempt > 0:
            log(f"\n  Short draft ({best_words}/{word_count}), retrying from zero...")
        log(f"  Attempt {attempt + 1}/{MAX_SINGLE_PASS_RETRIES + 1}...")

        user_message = build_legacy_user_message(topic, word_count, attempt)
        result = call_api(
            api_key,
            system_prompt,
            user_message,
            label=f"single-pass {attempt + 1}",
            max_tokens=max_tokens,
        )
        if result is None:
            if best_result:
                log(f"  Warning: API failed, using best result ({best_words} words).")
                break
            return None

        total_input += result["input_tokens"]
        total_output += result["output_tokens"]
        total_credits += result["credits"]
        total_elapsed += result["elapsed_sec"]

        result["text"] = clean_script_text(result["text"])
        words = count_words(result["text"])
        log(f"  Got {words} words, {usage_details(result)}")
        if has_suspicious_hidden_thinking(result):
            log_suspicious_hidden_thinking(f"single-pass {attempt + 1}", result)
            if best_result:
                break
            return None

        if words > best_words:
            best_words = words
            best_result = result

        if words >= min_words:
            break

    return {
        "text": best_result["text"],
        "input_tokens": total_input,
        "output_tokens": total_output,
        "credits": total_credits,
        "elapsed_sec": round(total_elapsed, 1),
        "words": best_words,
        "passes": [{
            "name": "single_pass",
            "credits": total_credits,
            "elapsed_sec": round(total_elapsed, 1),
            "words": best_words,
            "input_tokens": total_input,
            "output_tokens": total_output,
            "max_tokens": max_tokens,
        }],
    }


def generate_script(api_key, config, topic, word_count, work_dir=None, single_pass=False):
    if single_pass:
        return run_single_pass(api_key, config, topic, word_count)

    settings = config.get("settings", {})
    block_count = estimate_block_count(word_count, settings)
    targets = block_word_targets(word_count, block_count)
    polish_enabled = bool(settings.get("polish", not COMPACT_COST_MODE))
    save_intermediate = bool(settings.get("save_intermediate", True))

    meta = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "mode": "staged",
        "topic": topic,
        "target_words": word_count,
        "block_count": block_count,
        "model": MODEL,
        "passes": [],
    }

    log(f"  Mode: staged ({block_count} blocks)")

    outline_res = pass_outline(api_key, config, topic, word_count, block_count)
    if outline_res is None:
        return None
    outline = outline_res["text"]
    pass_item = {
        "name": "outline",
        "words": outline_res["words"],
    }
    pass_item.update(usage_meta(outline_res))
    meta["passes"].append(pass_item)
    if work_dir and save_intermediate:
        write_text(Path(work_dir) / "outline.txt", outline)

    blocks = []
    previous_text = ""
    for i, target in enumerate(targets, 1):
        block_res = pass_block(api_key, config, topic, outline, i, block_count, target, previous_text)
        if block_res is None:
            return None
        blocks.append(block_res["text"])
        previous_text = "\n\n".join(blocks)
        pass_item = {
            "name": f"block_{i:02d}",
            "target_words": target,
            "words": block_res["words"],
        }
        pass_item.update(usage_meta(block_res))
        meta["passes"].append(pass_item)
        if work_dir and save_intermediate:
            write_text(Path(work_dir) / f"block_{i:02d}.txt", block_res["text"])

    draft_text = clean_script_text("\n\n".join(blocks))
    draft_words = count_words(draft_text)
    meta["draft_words"] = draft_words
    if work_dir and save_intermediate:
        write_text(Path(work_dir) / "draft.txt", draft_text)

    if polish_enabled:
        polish_res = pass_polish(api_key, config, topic, word_count, draft_text)
        if polish_res is None:
            log("  [polish] failed, using draft as final.")
            final_text = draft_text
            final_words = draft_words
        else:
            final_text = polish_res["text"]
            final_words = polish_res["words"]
            pass_item = {
                "name": "polish",
                "words": polish_res["words"],
            }
            pass_item.update(usage_meta(polish_res))
            meta["passes"].append(pass_item)
    else:
        final_text = draft_text
        final_words = draft_words

    meta["final_words"] = final_words
    meta["total_input_tokens"] = sum(p["input_tokens"] for p in meta["passes"])
    meta["total_output_tokens"] = sum(p["output_tokens"] for p in meta["passes"])
    meta["total_credits"] = sum(p["credits"] for p in meta["passes"])
    meta["total_elapsed_sec"] = round(sum(p["elapsed_sec"] for p in meta["passes"]), 1)

    if work_dir and save_intermediate:
        write_text(Path(work_dir) / "final.txt", final_text)
        write_text(Path(work_dir) / "meta.json", json.dumps(meta, indent=2, ensure_ascii=False))

    return {
        "text": final_text,
        "input_tokens": meta["total_input_tokens"],
        "output_tokens": meta["total_output_tokens"],
        "credits": meta["total_credits"],
        "elapsed_sec": meta["total_elapsed_sec"],
        "words": final_words,
        "draft_words": draft_words,
        "block_count": block_count,
        "work_dir": str(work_dir) if work_dir else "",
        "passes": meta["passes"],
    }


# ============================================================
# PREVIEW
# ============================================================
def print_preview(config, topic, word_count):
    settings = config.get("settings", {})
    block_count = estimate_block_count(word_count, settings)
    targets = block_word_targets(word_count, block_count)

    system_outline = build_system_prompt(
        config,
        example_chars=int(settings.get("examples_chars_outline", 1000 if COMPACT_COST_MODE else 3000)),
        role_chars=int(settings.get("role_chars_outline", 9000 if COMPACT_COST_MODE else 0)),
    )
    system_block = build_system_prompt(
        config,
        example_chars=int(settings.get("examples_chars_blocks", 0 if COMPACT_COST_MODE else 1200)),
        role_chars=int(settings.get("role_chars_blocks", DEFAULT_COMPACT_ROLE_CHARS if COMPACT_COST_MODE else 0)),
    )

    log("\n" + "-" * 60)
    log("STAGED FLOW")
    log("-" * 60)
    log(f"Target words: {word_count}")
    log(f"Blocks: {block_count}")
    log(f"Block targets: {', '.join(str(x) for x in targets)}")

    log("\n" + "-" * 60)
    log("OUTLINE SYSTEM PROMPT PREVIEW")
    log("-" * 60)
    log(system_outline[:2000])
    if len(system_outline) > 2000:
        log(f"\n... ({len(system_outline)} chars total)")

    log("\n" + "-" * 60)
    log("OUTLINE USER MESSAGE")
    log("-" * 60)
    log(build_outline_prompt(topic, word_count, block_count))

    log("\n" + "-" * 60)
    log("BLOCK SYSTEM PROMPT PREVIEW")
    log("-" * 60)
    log(system_block[:2000])
    if len(system_block) > 2000:
        log(f"\n... ({len(system_block)} chars total)")

    log("\n" + "-" * 60)
    log("BLOCK USER MESSAGE EXAMPLE")
    log("-" * 60)
    if settings.get("compact_blocks", COMPACT_COST_MODE):
        log(build_compact_block_prompt(topic, "[outline will be inserted here]", 1, block_count, targets[0], ""))
    else:
        log(build_block_prompt(topic, "[outline will be inserted here]", 1, block_count, targets[0], ""))

    log("\n" + "-" * 60)
    log("POLISH USER MESSAGE PREVIEW")
    log("-" * 60)
    if settings.get("compact_polish", COMPACT_COST_MODE):
        log(build_compact_polish_prompt(topic, word_count, "[draft script will be inserted here]"))
    else:
        log(build_polish_prompt(topic, word_count, "[draft script will be inserted here]"))


# ============================================================
# MAIN
# ============================================================
def main():
    _stdout_utf8()

    parser = argparse.ArgumentParser(description="YouTube Script Writer - Kie.ai Claude API")
    parser.add_argument("-c", "--channel", required=True, help="Channel folder name inside channels/")
    parser.add_argument("-t", "--topic", required=True, help="Script topic")
    parser.add_argument("-w", "--words", type=int, default=DEFAULT_WORD_COUNT)
    parser.add_argument("-o", "--output", help="Path for the final script")
    parser.add_argument("--preview", action="store_true", help="Show prompts without sending requests")
    parser.add_argument("--single-pass", action="store_true", help="Use the old one-request generation mode")
    args = parser.parse_args()

    channels_dir = get_channels_dir()

    api_key = get_api_key()
    if not api_key and not args.preview:
        return

    channel_dir = os.path.join(channels_dir, args.channel)
    if not os.path.isdir(channel_dir):
        log(f"\n  ERROR: channel folder not found: {channel_dir}")
        log(f"  Create channels/{args.channel}/role.txt first.")
        return

    log(f"\n{'=' * 60}")
    log("  YouTube Script Writer")
    log(f"{'=' * 60}")

    config = load_channel_config(channel_dir)
    if config is None:
        return

    word_count = args.words
    settings = config.get("settings", {})
    if "word_count" in settings and args.words == DEFAULT_WORD_COUNT:
        word_count = settings["word_count"]

    log(f"\n  Channel:  {args.channel}")
    log(f"  Topic:    {args.topic}")
    log(f"  Words:    {word_count}")
    log(f"  Role:     role.txt  {'OK' if config.get('role') else 'NO'}")
    log(f"  Info:     info.txt  {'OK' if config.get('info') else '-'}")
    log(f"  Examples: {len(config.get('examples', []))}")
    log(f"  Model:    {MODEL}")
    log("  API:      Kie.ai")

    if args.preview:
        print_preview(config, args.topic, word_count)
        return

    if not cost_guard_preflight(api_key):
        log("\n  Aborting before generation because KIE billing looks unsafe right now.")
        return

    if args.output:
        output_path = Path(args.output)
        work_dir = output_path.with_suffix("")
        work_dir = work_dir.parent / (work_dir.name + "_work")
    else:
        scripts_dir = Path(channel_dir) / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        safe_topic = make_safe_topic(args.topic)
        date_str = datetime.now().strftime("%Y%m%d_%H%M")
        output_path = scripts_dir / f"{safe_topic}_{date_str}.txt"
        work_dir = scripts_dir / f"{safe_topic}_{date_str}_work"

    log("\n  Generating script...\n")

    result = generate_script(
        api_key,
        config,
        args.topic,
        word_count,
        work_dir=work_dir,
        single_pass=args.single_pass,
    )
    if result is None:
        return

    write_text(output_path, result["text"])

    if args.single_pass:
        # In legacy mode there is no outline/draft folder unless explicitly saved later.
        meta = {
            "created": datetime.now().isoformat(timespec="seconds"),
            "mode": "single_pass",
            "topic": args.topic,
            "target_words": word_count,
            "model": MODEL,
            "final_words": result["words"],
            "total_input_tokens": result["input_tokens"],
            "total_output_tokens": result["output_tokens"],
            "total_credits": result["credits"],
            "total_elapsed_sec": result["elapsed_sec"],
            "passes": result["passes"],
        }
        write_text(work_dir / "final.txt", result["text"])
        write_text(work_dir / "meta.json", json.dumps(meta, indent=2, ensure_ascii=False))

    log(f"\n  {'-' * 50}")
    log("  DONE")
    log(f"  Final:      {output_path}")
    log(f"  Work dir:   {work_dir}")
    log(f"  Words:      {result['words']}")
    if result.get("draft_words"):
        log(f"  Draft:      {result['draft_words']}")
    if result.get("block_count"):
        log(f"  Blocks:     {result['block_count']}")
    log(f"  Tokens:     {result['input_tokens']} in / {result['output_tokens']} out")
    if result["credits"]:
        log(f"  Credits:    {result['credits']}")
    log(f"  Elapsed:    {result['elapsed_sec']}s API time")
    log(f"  {'-' * 50}")

    if result["words"] < word_count * 0.8:
        log(f"\n  WARNING: short result: {result['words']} words instead of {word_count}.")
        log("  Add more structure to role.txt or increase block_count in settings.json.")


if __name__ == "__main__":
    main()
