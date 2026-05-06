#!/usr/bin/env python3
"""
Prof. Jiang YouTube Script Writer
==================================
Two-pass pipeline via Kie.ai (Claude Sonnet 4.6):
  1) Rewrite & expand a competitor's script in Prof. Jiang's voice (uniqualize + extend).
  2) Retention polish: inject open loops, pattern interrupts, curiosity gaps, callbacks.

Output: D:\\MyChannelsIRL\\jiang\\<N>\\{source,draft,final}.txt + meta.json
        where <N> = max existing numeric folder + 1.

Usage:
  python generate_jiang.py -i path/to/source.txt
  python generate_jiang.py --stdin              (paste source, end with Ctrl+Z + Enter on Windows)
  python generate_jiang.py --source-text "..."  (pass directly, for GUI)
  python generate_jiang.py --setup              (regenerate style.md via API from examples/)
"""

import os
import sys
import io
import json
import time
import random
import argparse
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path


# ============================================================
# CONFIG
# ============================================================
API_URL = "https://api.kie.ai/claude/v1/messages"
MODEL = os.environ.get("KIE_CLAUDE_MODEL", "claude-sonnet-4-6")
MAX_TOKENS = 16384
ENV_KEY_NAME = "KIE_API_KEY"
MAX_BILLED_OUTPUT_MULTIPLIER = 3
MAX_SUSPICIOUS_CREDITS = 20
ALLOW_CHEAP_HAIKU_FALLBACK = os.environ.get("KIE_ALLOW_CHEAP_HAIKU_FALLBACK", "").strip() == "1"
HAIKU_FALLBACK_MAX_CREDITS = float(os.environ.get("KIE_HAIKU_FALLBACK_MAX_CREDITS", "3"))
API_MAX_RETRIES = 4
API_RETRY_BASE_SECONDS = 8
API_RETRY_MAX_SECONDS = 60
PREFLIGHT_TIMEOUT_SECONDS = 45
PREFLIGHT_MAX_RETRIES = 1
RETRYABLE_HTTP_CODES = {429, 502, 503, 504, 529}
RETRYABLE_500_MARKERS = (
    "system load is too high",
    "overloaded",
    "too much traffic",
    "try again later",
)

PROJECT_DIR = Path(r"D:\scriptwriter\jiang")
OUTPUT_ROOT = Path(r"D:\MyChannelsIRL\jiang")

STYLE_FILE = PROJECT_DIR / "style.md"
EXAMPLES_DIR = PROJECT_DIR / "examples"
PROMPTS_DIR = PROJECT_DIR / "prompts"
LAST_TEMPLATE_FILE = PROJECT_DIR / ".last_template"

# Structural templates for the rewrite pass. One is picked at random per run,
# avoiding whatever was used last time (tracked in LAST_TEMPLATE_FILE).
# Each key maps to prompts/rewrite_<key>.txt.
TEMPLATE_KEYS = ["classic", "scenarios", "pov", "detective", "onion"]

MIN_WORDS_FLOOR = 1800      # below this, retry once
MAX_RETRY_ATTEMPTS = 1      # at most one extra attempt on each pass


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
        log(f"\n  ERROR: {ENV_KEY_NAME} environment variable not set.")
        log(f"  Add it via sysdm.cpl -> Environment Variables, then restart the terminal.")
    return key


def count_words(text):
    return len(text.split())


def read_text(path):
    return Path(path).read_text(encoding="utf-8")


def pick_template():
    """Pick a rewrite template, avoiding the one used last run.

    Reads LAST_TEMPLATE_FILE to find the previous pick, chooses uniformly at
    random from the other 4, then writes the new pick back so the next run
    excludes it. If the file is missing or contains garbage, picks from all 5.
    """
    last = None
    if LAST_TEMPLATE_FILE.exists():
        last = LAST_TEMPLATE_FILE.read_text(encoding="utf-8").strip()
    candidates = [k for k in TEMPLATE_KEYS if k != last]
    if not candidates:
        candidates = list(TEMPLATE_KEYS)
    choice = random.choice(candidates)
    LAST_TEMPLATE_FILE.write_text(choice, encoding="utf-8")
    return choice


def next_output_folder():
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    max_n = 0
    for p in OUTPUT_ROOT.iterdir():
        if p.is_dir() and p.name.isdigit():
            n = int(p.name)
            if n > max_n:
                max_n = n
    new = OUTPUT_ROOT / str(max_n + 1)
    new.mkdir(parents=True, exist_ok=False)
    return new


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


def has_suspicious_hidden_thinking(res):
    output_tokens = int(res.get("output_tokens", 0) or 0)
    max_tokens = int(res.get("max_tokens", MAX_TOKENS) or MAX_TOKENS)
    credits = float(res.get("credits", 0) or 0)
    if ALLOW_CHEAP_HAIKU_FALLBACK and "haiku" in MODEL and credits <= HAIKU_FALLBACK_MAX_CREDITS:
        return False
    if max_tokens <= 64 and output_tokens > max_tokens:
        return True
    if max_tokens > 0 and output_tokens > max_tokens * MAX_BILLED_OUTPUT_MULTIPLIER:
        return True
    if credits >= MAX_SUSPICIOUS_CREDITS:
        return True
    return False


def log_suspicious_hidden_thinking(label, res):
    log(
        f"\n  COST GUARD on {label}: KIE billed {res.get('output_tokens', 0)} output tokens "
        f"for max_tokens={res.get('max_tokens', MAX_TOKENS)} and credits={res.get('credits', 0)}."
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
    log(f"  Cost preflight OK: {res['input_tokens']} in / {res['output_tokens']} out, credits={res['credits']}")
    return True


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
    # Kie.ai Claude proxy expects system prompt bundled into the user message
    # (separate "system" field doesn't work through this gateway).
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
            body = e.read().decode("utf-8", errors="replace")
            if is_retryable_http_error(e.code, body) and attempt < max_retries:
                delay = retry_delay_seconds(e, attempt)
                log(
                    f"  API HTTP {e.code} on {label}: {body[:180]} "
                    f"Retrying in {delay}s ({attempt + 1}/{max_retries})..."
                )
                time.sleep(delay)
                continue
            log(f"  API HTTP {e.code} on {label}: {body[:400]}")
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
            log(f"  Network error on {label}: {e.reason}")
            return None
        except Exception as e:
            log(f"  Unexpected error on {label}: {e}")
            return None

    if result is None:
        return None

    elapsed = time.time() - t0

    text_parts = []
    for block in result.get("content", []):
        if block.get("type") == "text":
            text_parts.append(block.get("text", ""))
    full_text = "\n".join(text_parts).strip()

    usage = result.get("usage", {})
    return {
        "text": full_text,
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "max_tokens": max_tokens,
        "credits": result.get("credits_consumed", 0),
        "elapsed_sec": round(elapsed, 1),
    }


# ============================================================
# PIPELINE
# ============================================================
def pass_rewrite(api_key, style_md, source_text, template):
    system = read_text(PROMPTS_DIR / f"rewrite_{template}.txt")
    user = (
        f"## STYLE GUIDE\n\n{style_md}\n\n"
        f"## SOURCE SCRIPT (competitor — use only as topic/argument briefing, do not copy)\n\n{source_text}\n\n"
        f"## TASK\n\nWrite the new script now in Prof. Jiang's voice, 2800–3400 words. Output only the speech text."
    )

    for attempt in range(MAX_RETRY_ATTEMPTS + 1):
        label = f"rewrite[{attempt+1}/{MAX_RETRY_ATTEMPTS+1}]"
        log(f"  [{label}] sending request...")
        res = call_api(api_key, system, user, label=label)
        if res is None:
            return None
        words = count_words(res["text"])
        log(f"  [{label}] got {words} words, {res['output_tokens']} out tokens, {res['elapsed_sec']}s")
        if has_suspicious_hidden_thinking(res):
            log_suspicious_hidden_thinking(label, res)
            return None
        if words >= MIN_WORDS_FLOOR or attempt == MAX_RETRY_ATTEMPTS:
            res["words"] = words
            return res
        log(f"  [{label}] below floor ({MIN_WORDS_FLOOR}), retrying with stronger instruction...")
        user += (
            "\n\nPREVIOUS ATTEMPT WAS TOO SHORT. Expand every argument with more historical "
            "examples, more specific numbers, more scenarios. Do NOT finalize the script before "
            "you have at least 2800 words of actual speech text."
        )


def pass_retention(api_key, style_md, draft_text):
    system = read_text(PROMPTS_DIR / "retention.txt")
    user = (
        f"## STYLE GUIDE (preserve this voice)\n\n{style_md}\n\n"
        f"## DRAFT SCRIPT TO POLISH\n\n{draft_text}\n\n"
        f"## TASK\n\nPolish for maximum retention. Return the full final script — same length (±5%), same arguments, same voice."
    )
    label = "retention"
    log(f"  [{label}] sending request...")
    res = call_api(api_key, system, user, label=label)
    if res is None:
        return None
    res["words"] = count_words(res["text"])
    log(f"  [{label}] got {res['words']} words, {res['output_tokens']} out tokens, {res['elapsed_sec']}s")
    if has_suspicious_hidden_thinking(res):
        log_suspicious_hidden_thinking(label, res)
        return None
    return res


SEO_REQUIRED_HEADERS = [
    "=== TITLES ===",
    "=== THUMBNAIL PROMPTS ===",
    "=== INSET IMAGES ===",
    "=== BOTTOM CAPTIONS ===",
    "=== DESCRIPTION ===",
    "=== HASHTAGS ===",
    "=== TAGS ===",
]


def normalize_seo_text(text):
    text = text.strip()
    start = text.find("=== TITLES ===")
    if start > 0:
        text = text[start:].strip()
    return text


def has_complete_seo_output(text):
    return all(header in text for header in SEO_REQUIRED_HEADERS)


def build_seo_user_message(final_text, source_title="", retry=False):
    user = f"## VIDEO SCRIPT\n\n{final_text}"
    if source_title:
        user += (
            "\n\n## COMPETITOR'S ORIGINAL TITLE (primary topical anchor — extract named "
            "entities, hot angle, and specific nouns; preserve the hook in at least 2 of 3 "
            f"variants)\n\n{source_title}"
        )
    task = (
        "Generate exactly 7 SEO outputs now, using the exact section headers from the system prompt. "
        "Start the response with `=== TITLES ===`. Do not include analysis, self-check notes, "
        "markdown headings, explanations, or any preamble. Do not generate chapters/timestamps. "
        "The required sections are: TITLES, THUMBNAIL PROMPTS, INSET IMAGES, BOTTOM CAPTIONS, "
        "DESCRIPTION, HASHTAGS, TAGS."
    )
    if retry:
        task = (
            "Your previous SEO output was invalid or incomplete. Regenerate from scratch. "
            "You MUST output all 7 required sections and begin exactly with `=== TITLES ===`. "
            + task
        )
    return f"{user}\n\n## TASK\n\n{task}"


def pass_seo(api_key, final_text, source_title=""):
    system = read_text(PROMPTS_DIR / "seo.txt")
    for attempt in range(2):
        label = "seo" if attempt == 0 else "seo retry"
        user = build_seo_user_message(final_text, source_title, retry=attempt > 0)
        log(f"  [{label}] sending request...")
        res = call_api(api_key, system, user, label=label)
        if res is None:
            return None
        res["text"] = normalize_seo_text(res["text"])
        log(f"  [{label}] got {res['output_tokens']} out tokens, {res['elapsed_sec']}s")
        if has_suspicious_hidden_thinking(res):
            log_suspicious_hidden_thinking(label, res)
            return None
        if has_complete_seo_output(res["text"]):
            return res
        missing = [header for header in SEO_REQUIRED_HEADERS if header not in res["text"]]
        log(f"  [{label}] invalid SEO format, missing: {', '.join(missing)}")
    log("  [seo] failed validation after retry; not writing broken SEO output.")
    return None



def latest_output_folder():
    max_n, folder = 0, None
    for p in OUTPUT_ROOT.iterdir():
        if p.is_dir() and p.name.isdigit():
            n = int(p.name)
            if n > max_n:
                max_n, folder = n, p
    return folder


def run_setup(api_key):
    """Regenerate style.md from all examples via API."""
    system = read_text(PROMPTS_DIR / "distill.txt")
    blocks = []
    for p in sorted(EXAMPLES_DIR.glob("*.txt")):
        text = p.read_text(encoding="utf-8").strip()
        if text:
            blocks.append(f"### {p.name}\n\n{text}")
    if not blocks:
        log("  No example files found in " + str(EXAMPLES_DIR))
        return
    user = "\n\n---\n\n".join(blocks)
    log(f"  Sending {len(blocks)} examples to API for style distillation...")
    res = call_api(api_key, system, user, label="setup")
    if res is None:
        return
    STYLE_FILE.write_text(res["text"], encoding="utf-8")
    log(f"  Wrote {STYLE_FILE} ({count_words(res['text'])} words)")
    log(f"  Tokens in/out: {res['input_tokens']}/{res['output_tokens']}  credits: {res['credits']}")


# ============================================================
# MAIN
# ============================================================
def main():
    _stdout_utf8()
    ap = argparse.ArgumentParser(description="Prof. Jiang script writer (Kie.ai / Claude Sonnet 4.6)")
    ap.add_argument("-i", "--input", help="Path to source .txt file (competitor script)")
    ap.add_argument("--stdin", action="store_true", help="Read source from stdin (end with Ctrl+Z + Enter on Windows)")
    ap.add_argument("--source-text", help="Pass source text directly (used by the GUI)")
    ap.add_argument("--source-title", default="", help="Competitor's original video title (used only in SEO pass)")
    ap.add_argument("--only-rewrite", action="store_true", help="Skip retention pass (1 API call, cheaper)")
    ap.add_argument("--only-seo", action="store_true", help="Re-run SEO pass on latest output folder's final.txt")
    ap.add_argument("--setup", action="store_true", help="Regenerate style.md from examples/ via API")
    ap.add_argument("--template", choices=TEMPLATE_KEYS, help="Force a specific rewrite template (default: random, avoiding last used)")
    args = ap.parse_args()

    api_key = get_api_key()
    if not api_key:
        sys.exit(1)

    if not cost_guard_preflight(api_key):
        log("\n  Aborting before generation because KIE billing looks unsafe right now.")
        sys.exit(3)

    if args.setup:
        run_setup(api_key)
        return

    if args.only_seo:
        out_dir = latest_output_folder()
        if out_dir is None:
            log("ERROR: no output folders found in " + str(OUTPUT_ROOT))
            sys.exit(1)
        final_path = out_dir / "final.txt"
        if not final_path.exists():
            log(f"ERROR: {final_path} not found.")
            sys.exit(1)
        log(f"\n  --only-seo on: {out_dir}")
        final_text = read_text(final_path)
        seo_res = pass_seo(api_key, final_text, args.source_title)
        if seo_res is None:
            log("  SEO pass failed.")
            sys.exit(2)
        (out_dir / "seo.txt").write_text(seo_res["text"], encoding="utf-8")
        log(f"  SEO written: {out_dir / 'seo.txt'}")
        return

    # Gather source text
    if args.source_text:
        source_text = args.source_text
    elif args.input:
        source_text = read_text(args.input)
    elif args.stdin:
        source_text = sys.stdin.read()
    else:
        log("ERROR: provide source via -i FILE, --stdin, or --source-text.")
        sys.exit(1)

    source_text = source_text.strip()
    src_words = count_words(source_text)
    if src_words < 200:
        log(f"ERROR: source is only {src_words} words — too short.")
        sys.exit(1)

    if not STYLE_FILE.exists():
        log(f"ERROR: {STYLE_FILE} not found. Run --setup or create it manually.")
        sys.exit(1)
    style_md = read_text(STYLE_FILE)

    if args.template:
        template = args.template
        LAST_TEMPLATE_FILE.write_text(template, encoding="utf-8")
    else:
        template = pick_template()

    log(f"\n{'='*60}")
    log(f"  Prof. Jiang Script Writer")
    log(f"{'='*60}")
    log(f"  Source words: {src_words}")
    log(f"  Mode: {'rewrite only' if args.only_rewrite else 'rewrite + retention'}")
    log(f"  Template: {template}")

    out_dir = next_output_folder()
    log(f"  Output dir:   {out_dir}")
    (out_dir / "source.txt").write_text(source_text, encoding="utf-8")

    meta = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "source_words": src_words,
        "mode": "only_rewrite" if args.only_rewrite else "full",
        "template": template,
        "passes": [],
        "model": MODEL,
    }

    # Pass 1: rewrite
    log(f"\n  --- Pass 1: Rewrite & Expand ({template}) ---")
    r1 = pass_rewrite(api_key, style_md, source_text, template)
    if r1 is None:
        (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        log("  FAILED on rewrite pass.")
        sys.exit(2)
    (out_dir / "draft.txt").write_text(r1["text"], encoding="utf-8")
    meta["passes"].append({
        "name": "rewrite",
        "template": template,
        "input_tokens": r1["input_tokens"],
        "output_tokens": r1["output_tokens"],
        "credits": r1["credits"],
        "elapsed_sec": r1["elapsed_sec"],
        "words": r1["words"],
    })

    if args.only_rewrite:
        final_text = r1["text"]
        final_words = r1["words"]
    else:
        log(f"\n  --- Pass 2: Retention Polish ---")
        r2 = pass_retention(api_key, style_md, r1["text"])
        if r2 is None:
            log("  Retention pass failed — using draft as final.")
            final_text = r1["text"]
            final_words = r1["words"]
        else:
            final_text = r2["text"]
            final_words = r2["words"]
            meta["passes"].append({
                "name": "retention",
                "input_tokens": r2["input_tokens"],
                "output_tokens": r2["output_tokens"],
                "credits": r2["credits"],
                "elapsed_sec": r2["elapsed_sec"],
                "words": r2["words"],
            })

    (out_dir / "final.txt").write_text(final_text, encoding="utf-8")

    # Pass 3: SEO (always runs)
    log(f"\n  --- Pass 3: SEO ---")
    seo_res = pass_seo(api_key, final_text, args.source_title)
    if seo_res is not None:
        (out_dir / "seo.txt").write_text(seo_res["text"], encoding="utf-8")
        meta["passes"].append({
            "name": "seo",
            "input_tokens": seo_res["input_tokens"],
            "output_tokens": seo_res["output_tokens"],
            "credits": seo_res["credits"],
            "elapsed_sec": seo_res["elapsed_sec"],
        })
    else:
        log("  SEO pass failed — skipping.")

    meta["final_words"] = final_words
    meta["total_input_tokens"] = sum(p["input_tokens"] for p in meta["passes"])
    meta["total_output_tokens"] = sum(p["output_tokens"] for p in meta["passes"])
    meta["total_credits"] = sum(p["credits"] for p in meta["passes"])
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

    log(f"\n  {'-'*50}")
    log(f"  DONE")
    log(f"  Final: {out_dir / 'final.txt'}")
    log(f"  Words: {final_words}")
    log(f"  Tokens: {meta['total_input_tokens']} in / {meta['total_output_tokens']} out")
    if meta["total_credits"]:
        log(f"  Credits: {meta['total_credits']}")
    log(f"  {'-'*50}")

    if final_words < MIN_WORDS_FLOOR:
        log(f"  WARNING: final is only {final_words} words (floor {MIN_WORDS_FLOOR}).")


if __name__ == "__main__":
    main()
