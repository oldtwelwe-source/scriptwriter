#!/usr/bin/env python3
"""
SEO-only pass for arbitrary Prof. Jiang scripts.
=================================================
Standalone — does NOT import or modify generate_jiang.py.
Reads the SEO system prompt from jiang/prompts/seo.txt and runs one API call
through Kie.ai (Claude Sonnet 4.6).

Use cases:
  - Run SEO on an old script that was never put through the main pipeline.
  - Re-run SEO on an existing final.txt without regenerating the script.

Usage:
  python seo_only.py -i path/to/script.txt
  python seo_only.py -i path/to/script.txt --source-title "Why Trump Wants..."
  python seo_only.py -i path/to/script.txt -o path/to/seo.txt
  python seo_only.py --stdin           (paste script, end with Ctrl+Z + Enter on Windows)

By default the output is written next to the input as <stem>.seo.txt.
With --stdin and no -o, the result is printed to stdout.

Batch over a folder (PowerShell):
  Get-ChildItem D:/old_scripts/*.txt | %% { python seo_only.py -i $_.FullName }
"""

import os
import sys
import json
import time
import argparse
import urllib.request
import urllib.error
from pathlib import Path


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

PROMPTS_DIR = Path(r"D:\scriptwriter\jiang\prompts")
SEO_PROMPT_FILE = PROMPTS_DIR / "seo.txt"

SEO_REQUIRED_HEADERS = [
    "=== TITLES ===",
    "=== THUMBNAIL PROMPTS ===",
    "=== INSET IMAGES ===",
    "=== BOTTOM CAPTIONS ===",
    "=== DESCRIPTION ===",
    "=== HASHTAGS ===",
    "=== TAGS ===",
]


def _stdout_utf8():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def log(msg=""):
    print(msg, flush=True, file=sys.stderr)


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


def normalize_seo_text(text):
    text = text.strip()
    start = text.find("=== TITLES ===")
    if start > 0:
        text = text[start:].strip()
    return text


def has_complete_seo_output(text):
    return all(header in text for header in SEO_REQUIRED_HEADERS)


def build_seo_user_message(script, source_title="", retry=False):
    user = f"## VIDEO SCRIPT\n\n{script}"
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


def log_suspicious_hidden_thinking(res):
    log(
        f"\n  COST GUARD: KIE billed {res.get('output_tokens', 0)} output tokens "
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
        max_tokens=64,
        request_timeout=PREFLIGHT_TIMEOUT_SECONDS,
        max_retries=PREFLIGHT_MAX_RETRIES,
    )
    if res is None:
        return False
    if has_suspicious_hidden_thinking(res):
        log_suspicious_hidden_thinking(res)
        return False
    log(f"  Cost preflight OK: {res['input_tokens']} in / {res['output_tokens']} out, credits={res['credits']}")
    return True


def call_api(
    api_key,
    system_prompt,
    user_message,
    max_tokens=MAX_TOKENS,
    request_timeout=600,
    max_retries=API_MAX_RETRIES,
):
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
                    f"  API HTTP {e.code}: {body[:180]} "
                    f"Retrying in {delay}s ({attempt + 1}/{max_retries})..."
                )
                time.sleep(delay)
                continue
            log(f"  API HTTP {e.code}: {body[:400]}")
            return None
        except urllib.error.URLError as e:
            if attempt < max_retries:
                delay = retry_delay_seconds(e, attempt)
                log(
                    f"  Network error: {e.reason}. "
                    f"Retrying in {delay}s ({attempt + 1}/{max_retries})..."
                )
                time.sleep(delay)
                continue
            log(f"  Network error: {e.reason}")
            return None
        except Exception as e:
            log(f"  Unexpected error: {e}")
            return None

    if result is None:
        return None

    elapsed = time.time() - t0
    text_parts = [b.get("text", "") for b in result.get("content", []) if b.get("type") == "text"]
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


def main():
    _stdout_utf8()
    ap = argparse.ArgumentParser(description="Run the SEO pass on an arbitrary script (standalone)")
    ap.add_argument("-i", "--input", help="Path to the script .txt file")
    ap.add_argument("--stdin", action="store_true", help="Read the script from stdin")
    ap.add_argument("-o", "--output", help="Path to write the SEO output (default: <input_stem>.seo.txt)")
    ap.add_argument("--source-title", default="", help="Competitor's original video title (steers titles 1 & 2)")
    args = ap.parse_args()

    api_key = os.environ.get(ENV_KEY_NAME, "").strip()
    if not api_key:
        log(f"ERROR: {ENV_KEY_NAME} environment variable not set.")
        sys.exit(1)

    if not cost_guard_preflight(api_key):
        log("\n  Aborting before SEO because KIE billing looks unsafe right now.")
        sys.exit(3)

    if not SEO_PROMPT_FILE.exists():
        log(f"ERROR: SEO prompt not found at {SEO_PROMPT_FILE}")
        sys.exit(1)

    if args.input:
        in_path = Path(args.input)
        if not in_path.exists():
            log(f"ERROR: input file not found: {in_path}")
            sys.exit(1)
        script = in_path.read_text(encoding="utf-8").strip()
        default_out = in_path.with_suffix("").with_name(in_path.stem + ".seo.txt")
    elif args.stdin:
        script = sys.stdin.read().strip()
        in_path = None
        default_out = None
    else:
        log("ERROR: provide --input FILE or --stdin")
        sys.exit(1)

    words = len(script.split())
    if words < 100:
        log(f"ERROR: script is only {words} words — too short.")
        sys.exit(1)

    out_path = Path(args.output) if args.output else default_out

    log(f"  Script: {in_path or '(stdin)'} ({words} words)")
    if args.source_title:
        log(f"  Source title: {args.source_title}")
    log(f"  Sending SEO request to {MODEL}...")

    system = SEO_PROMPT_FILE.read_text(encoding="utf-8")
    res = None
    for attempt in range(2):
        user = build_seo_user_message(script, args.source_title, retry=attempt > 0)
        res = call_api(api_key, system, user)
        if res is None:
            log("  SEO pass failed.")
            sys.exit(2)
        res["text"] = normalize_seo_text(res["text"])
        if has_suspicious_hidden_thinking(res):
            log_suspicious_hidden_thinking(res)
            sys.exit(3)
        if has_complete_seo_output(res["text"]):
            break
        missing = [header for header in SEO_REQUIRED_HEADERS if header not in res["text"]]
        log(f"  Invalid SEO format, missing: {', '.join(missing)}")
    if False and args.source_title:
        user += (
            "\n\n## COMPETITOR'S ORIGINAL TITLE (primary topical anchor — extract named "
            "entities, hot angle, and specific nouns; preserve the hook in at least 2 of 3 "
            f"variants)\n\n{args.source_title}"
        )
    # No second request here; res already contains the validated SEO output.
    if res is None:
        log("  SEO pass failed.")
        sys.exit(2)
    if has_suspicious_hidden_thinking(res):
        log_suspicious_hidden_thinking(res)
        sys.exit(3)
    if not has_complete_seo_output(res["text"]):
        log("  SEO output failed validation after retry; not writing broken SEO output.")
        sys.exit(4)

    log(f"  Done. {res['output_tokens']} out tokens, {res['elapsed_sec']}s, credits={res['credits']}")

    if out_path is None:
        sys.stdout.write(res["text"])
        sys.stdout.write("\n")
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(res["text"], encoding="utf-8")
        log(f"  SEO written: {out_path}")


if __name__ == "__main__":
    main()
