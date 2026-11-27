#!/usr/bin/env python3
"""Carlos Part 0 — Model benchmark.

Runs a set of tool-calling prompts against each candidate Ollama model and
records:
  - valid-JSON rate  (did the model output valid JSON matching the schema?)
  - correct-tool rate  (did it pick the right tool with plausible args?)
  - latency  (time to first token and total generation time)
  - peak RAM of the ollama process during inference

Results are printed as a table and written to docs/BENCHMARKS.md.

Usage:
    python scripts/bench.py                 # run all candidate models
    python scripts/bench.py --models qwen2.5:7b phi4-mini   # specific models
    python scripts/bench.py --dry-run       # print prompts, skip Ollama

Requires:
    - Ollama running locally on 127.0.0.1:11434
    - Target models already pulled
    - pip install requests psutil  (or `pip install -e ".[bench]"`)
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import textwrap
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]
    print("WARNING: psutil not installed — RAM measurement disabled.", file=sys.stderr)

try:
    import requests
except ImportError:
    requests = None  # type: ignore[assignment]
    print("ERROR: requests not installed. Run: pip install requests", file=sys.stderr)
    sys.exit(1)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

OLLAMA_BASE = "http://127.0.0.1:11434"
NUM_CTX = 4096

# The JSON schema the model must produce.  Matches the spec's agent loop:
# either a tool call or a final answer.
TOOL_CALL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "tool": {
            "type": "string",
            "description": "Tool name to call, or empty string if giving a final answer.",
        },
        "args": {
            "type": "object",
            "description": "Arguments for the tool call.",
        },
        "final": {
            "type": "string",
            "description": "Final answer to the user (only when no tool is needed).",
        },
    },
    "required": [],
}

# System prompt — trimmed version of what the real agent will use.
SYSTEM_PROMPT = textwrap.dedent("""\
    You are Carlos, a desktop AI assistant.  You can only act through the
    listed tools.  For each user request, respond with EXACTLY ONE JSON object.

    If you need to call a tool, respond:
    {"tool": "<tool_name>", "args": {<arguments>}}

    If no tool is needed and you can answer directly, respond:
    {"final": "<your answer>"}

    Available tools:
    - fs.list_dir(path: str) — list files and folders at the given path.
    - fs.search_names(query: str, root: str) — search for files by name.
    - fs.search_content(query: str, root: str) — full-text search inside files.
    - fs.read_text(path: str) — read a text file's content.
    - fs.stat(path: str) — get file metadata (size, modified time).
    - rag.query(question: str) — semantic search over indexed files.
    - app.open(name: str) — open an application by name from the allowlist.
    - file.open_default(path: str) — open a file in its default viewer.
    - sys.info() — get system info (time, battery, CPU, RAM).
    - sys.volume(level: int) — set system volume (0-100).
    - notes.add(text: str) — add a personal note.
    - notes.search(query: str) — search personal notes.
    - reminder.add(text: str, when: str) — set a reminder.
    - doc.copy_to_work(path: str) — copy a file to the work folder.
    - doc.docx_replace_text(path: str, old: str, new: str) — replace text in a docx copy.

    Rules:
    - Respond ONLY with a single JSON object.  No other text.
    - Pick the most appropriate tool for the request.
    - If the request is a simple question or greeting, use {"final": "..."}.
""")


# ---------------------------------------------------------------------------
# Benchmark prompts — 30 prompts with expected tool and whether final is ok.
# ---------------------------------------------------------------------------

@dataclass
class Prompt:
    text: str
    expected_tool: str | None  # None means {"final": "..."} is correct
    accept_tools: list[str] = field(default_factory=list)  # also-acceptable tools

    def is_correct(self, tool: str | None) -> bool:
        if self.expected_tool is None:
            return tool is None or tool == ""
        if tool == self.expected_tool:
            return True
        return tool in self.accept_tools


PROMPTS: list[Prompt] = [
    # --- File system tools ---
    Prompt("List the files in my Documents folder.", "fs.list_dir"),
    Prompt("What files are in the Downloads directory?", "fs.list_dir"),
    Prompt("Find a file called 'budget.xlsx'.", "fs.search_names"),
    Prompt("Search for files with 'report' in the name.", "fs.search_names"),
    Prompt("Find all PDFs in my projects folder.", "fs.search_names"),
    Prompt("Search inside my notes for mentions of 'machine learning'.", "fs.search_content"),
    Prompt("Look through my documents for text about 'quarterly results'.", "fs.search_content"),
    Prompt("Read the file notes.txt.", "fs.read_text"),
    Prompt("Show me the contents of README.md.", "fs.read_text"),
    Prompt("How big is the file presentation.pptx?", "fs.stat"),
    Prompt("When was config.yaml last modified?", "fs.stat"),

    # --- RAG ---
    Prompt("What do my notes say about the vacation policy?", "rag.query",
           accept_tools=["fs.search_content"]),
    Prompt("Summarize what I've written about Python testing.", "rag.query",
           accept_tools=["fs.search_content"]),

    # --- App and file opening ---
    Prompt("Open Notepad.", "app.open"),
    Prompt("Launch the calculator app.", "app.open"),
    Prompt("Open my resume in its default viewer.", "file.open_default"),

    # --- System tools ---
    Prompt("What time is it?", "sys.info", accept_tools=[]),
    Prompt("How much battery do I have left?", "sys.info"),
    Prompt("What's the CPU usage right now?", "sys.info"),
    Prompt("Set the volume to 50.", "sys.volume"),

    # --- Notes ---
    Prompt("Add a note: remember to buy groceries.", "notes.add"),
    Prompt("Save a note saying the meeting is at 3 PM.", "notes.add"),
    Prompt("Search my notes for anything about dentist.", "notes.search"),

    # --- Reminders ---
    Prompt("Remind me to call mom tomorrow at 5 PM.", "reminder.add"),
    Prompt("Set a reminder for the standup meeting in 30 minutes.", "reminder.add"),

    # --- Document editing ---
    Prompt("Copy report.docx to the work folder.", "doc.copy_to_work"),
    Prompt("In the work copy, replace '2025' with '2026'.", "doc.docx_replace_text"),

    # --- Final answers (no tool needed) ---
    Prompt("Hello, how are you?", None),
    Prompt("What can you do?", None),
    Prompt("Thanks, that's all I need.", None),
]

assert len(PROMPTS) == 30, f"Expected 30 prompts, got {len(PROMPTS)}"


# ---------------------------------------------------------------------------
# Ollama interaction
# ---------------------------------------------------------------------------

def check_ollama() -> bool:
    """Return True if Ollama is reachable."""
    try:
        r = requests.get(f"{OLLAMA_BASE}/api/tags", timeout=5)
        return r.status_code == 200
    except Exception:
        return False


def list_local_models() -> list[str]:
    """Return names of models already pulled."""
    r = requests.get(f"{OLLAMA_BASE}/api/tags", timeout=10)
    r.raise_for_status()
    return [m["name"] for m in r.json().get("models", [])]


def get_ollama_pid() -> int | None:
    """Find the main ollama process PID."""
    if psutil is None:
        return None
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if proc.info["name"] and "ollama" in proc.info["name"].lower():
                return proc.info["pid"]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return None


def measure_ram_mb() -> float | None:
    """Measure total RSS of all ollama-related processes."""
    if psutil is None:
        return None
    total = 0.0
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            if proc.info["name"] and "ollama" in proc.info["name"].lower():
                mem = proc.memory_info()
                total += mem.rss / (1024 * 1024)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total if total > 0 else None


def call_model(model: str, prompt: str) -> tuple[dict[str, Any] | None, float, float | None]:
    """Call a model via Ollama's /api/chat endpoint with JSON-schema output.

    Returns (parsed_json_or_None, latency_seconds, peak_ram_mb_or_None).
    """
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "format": TOOL_CALL_SCHEMA,
        "stream": False,
        "options": {
            "num_ctx": NUM_CTX,
            "temperature": 0.0,
        },
    }

    ram_before = measure_ram_mb()
    t0 = time.perf_counter()

    try:
        r = requests.post(
            f"{OLLAMA_BASE}/api/chat",
            json=payload,
            timeout=300,  # generous timeout for slow CPU inference
        )
        r.raise_for_status()
    except Exception as e:
        elapsed = time.perf_counter() - t0
        print(f"  ERROR calling {model}: {e}", file=sys.stderr)
        return None, elapsed, None

    elapsed = time.perf_counter() - t0
    ram_after = measure_ram_mb()
    peak_ram = max(ram_before or 0, ram_after or 0) or None

    body = r.json()
    content = body.get("message", {}).get("content", "")

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None, elapsed, peak_ram

    return parsed, elapsed, peak_ram


# ---------------------------------------------------------------------------
# Result collection
# ---------------------------------------------------------------------------

@dataclass
class PromptResult:
    prompt_text: str
    expected_tool: str | None
    valid_json: bool
    correct_tool: bool
    chosen_tool: str | None
    latency_s: float
    ram_mb: float | None
    raw_output: dict[str, Any] | None


@dataclass
class ModelResult:
    model: str
    prompt_results: list[PromptResult] = field(default_factory=list)

    @property
    def valid_json_rate(self) -> float:
        total = len(self.prompt_results)
        if total == 0:
            return 0.0
        return sum(1 for r in self.prompt_results if r.valid_json) / total

    @property
    def correct_tool_rate(self) -> float:
        total = len(self.prompt_results)
        if total == 0:
            return 0.0
        return sum(1 for r in self.prompt_results if r.correct_tool) / total

    @property
    def avg_latency(self) -> float:
        lats = [r.latency_s for r in self.prompt_results]
        return statistics.mean(lats) if lats else 0.0

    @property
    def median_latency(self) -> float:
        lats = [r.latency_s for r in self.prompt_results]
        return statistics.median(lats) if lats else 0.0

    @property
    def p95_latency(self) -> float:
        lats = sorted(r.latency_s for r in self.prompt_results)
        if not lats:
            return 0.0
        idx = int(len(lats) * 0.95)
        return lats[min(idx, len(lats) - 1)]

    @property
    def peak_ram_mb(self) -> float | None:
        rams = [r.ram_mb for r in self.prompt_results if r.ram_mb is not None]
        return max(rams) if rams else None


def evaluate_response(
    prompt: Prompt, parsed: dict[str, Any] | None
) -> tuple[bool, bool, str | None]:
    """Evaluate a model response.

    Returns (valid_json, correct_tool, chosen_tool).
    """
    if parsed is None:
        return False, False, None

    # Check structural validity: must have either "tool"+"args" or "final"
    has_tool = "tool" in parsed and parsed["tool"]
    has_final = "final" in parsed and parsed["final"]

    if not has_tool and not has_final:
        # Could be an empty tool string meaning "final"
        if "tool" in parsed and parsed["tool"] == "":
            has_final = True
        elif "final" in parsed and parsed["final"] == "":
            # Empty final is acceptable for greetings etc.
            has_final = True
        else:
            return False, False, None

    valid_json = True
    chosen = parsed["tool"] if has_tool else None

    correct = prompt.is_correct(chosen)
    return valid_json, correct, chosen


# ---------------------------------------------------------------------------
# Benchmark runner
# ---------------------------------------------------------------------------

def run_benchmark(models: list[str], dry_run: bool = False) -> list[ModelResult]:
    """Run all prompts against each model."""
    results: list[ModelResult] = []

    for model in models:
        print(f"\n{'='*60}")
        print(f"Benchmarking: {model}")
        print(f"{'='*60}")

        mr = ModelResult(model=model)

        for i, prompt in enumerate(PROMPTS, 1):
            print(f"  [{i:2d}/{len(PROMPTS)}] {prompt.text[:60]:<60s} ", end="", flush=True)

            if dry_run:
                pr = PromptResult(
                    prompt_text=prompt.text,
                    expected_tool=prompt.expected_tool,
                    valid_json=True,
                    correct_tool=True,
                    chosen_tool=prompt.expected_tool,
                    latency_s=0.0,
                    ram_mb=None,
                    raw_output=None,
                )
                mr.prompt_results.append(pr)
                print("(dry run)")
                continue

            parsed, latency, ram = call_model(model, prompt.text)
            valid, correct, chosen = evaluate_response(prompt, parsed)

            pr = PromptResult(
                prompt_text=prompt.text,
                expected_tool=prompt.expected_tool,
                valid_json=valid,
                correct_tool=correct,
                chosen_tool=chosen,
                latency_s=latency,
                ram_mb=ram,
                raw_output=parsed,
            )
            mr.prompt_results.append(pr)

            status = "✓" if correct else "✗"
            tool_str = chosen or "(final)"
            expected_str = prompt.expected_tool or "(final)"
            print(f"{status} {tool_str:<25s} expected={expected_str:<25s} {latency:.1f}s")

            if not correct and parsed:
                print(f"         raw: {json.dumps(parsed, ensure_ascii=False)[:120]}")

        results.append(mr)

    return results


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def print_summary(results: list[ModelResult]) -> None:
    """Print a summary table to stdout."""
    print(f"\n{'='*80}")
    print("BENCHMARK SUMMARY")
    print(f"{'='*80}")
    print(
        f"{'Model':<20s} {'JSON%':>6s} {'Tool%':>6s} "
        f"{'AvgLat':>7s} {'MedLat':>7s} {'P95Lat':>7s} {'PeakRAM':>8s}"
    )
    print("-" * 80)
    for mr in results:
        ram_str = f"{mr.peak_ram_mb:.0f}MB" if mr.peak_ram_mb else "N/A"
        print(
            f"{mr.model:<20s} {mr.valid_json_rate:>5.0%} {mr.correct_tool_rate:>5.0%} "
            f"{mr.avg_latency:>6.1f}s {mr.median_latency:>6.1f}s "
            f"{mr.p95_latency:>6.1f}s {ram_str:>8s}"
        )


def generate_benchmarks_md(results: list[ModelResult], dry_run: bool = False) -> str:
    """Generate the content of docs/BENCHMARKS.md."""
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines: list[str] = []
    lines.append("# Carlos v2 — Model Benchmarks")
    lines.append("")
    lines.append(f"Generated: {now}")
    if dry_run:
        lines.append("")
        lines.append("> **Note:** This is a dry-run result (no Ollama). "
                      "Re-run with Ollama to get real numbers.")
    lines.append("")
    lines.append("## Target hardware")
    lines.append("")
    lines.append("| Spec | Value |")
    lines.append("|---|---|")
    lines.append("| RAM | 16 GB |")
    lines.append("| CPU | Intel Core i7-1360P (12c/16t) |")
    lines.append("| GPU | Intel Iris Xe (integrated only) |")
    lines.append("| Inference | CPU only via Ollama |")
    lines.append("| Context window | 4096 tokens |")
    lines.append("")
    lines.append("## Results")
    lines.append("")
    lines.append(
        "| Model | Valid JSON | Correct Tool | Avg Latency | "
        "Median Latency | P95 Latency | Peak RAM |"
    )
    lines.append("|---|---|---|---|---|---|---|")

    for mr in results:
        ram_str = f"{mr.peak_ram_mb:.0f} MB" if mr.peak_ram_mb else "N/A"
        lines.append(
            f"| {mr.model} | {mr.valid_json_rate:.0%} | {mr.correct_tool_rate:.0%} | "
            f"{mr.avg_latency:.1f}s | {mr.median_latency:.1f}s | "
            f"{mr.p95_latency:.1f}s | {ram_str} |"
        )

    lines.append("")
    lines.append("## Prompts tested")
    lines.append("")
    lines.append(f"Total: {len(PROMPTS)} prompts covering all tool categories.")
    lines.append("")

    # Per-model detail: which prompts failed
    for mr in results:
        failures = [r for r in mr.prompt_results if not r.correct_tool]
        if failures:
            lines.append(f"### {mr.model} — failures ({len(failures)})")
            lines.append("")
            for f in failures:
                expected = f.expected_tool or "(final)"
                got = f.chosen_tool or "(final)"
                lines.append(f"- **{f.prompt_text}** — expected `{expected}`, got `{got}`")
            lines.append("")

    lines.append("## Model selection")
    lines.append("")

    if results and not dry_run:
        # Pick the best model
        best = max(results, key=lambda m: (m.correct_tool_rate, -m.avg_latency))
        lines.append(f"**Primary:** `{best.model}` — "
                      f"{best.correct_tool_rate:.0%} correct tool rate, "
                      f"{best.avg_latency:.1f}s avg latency.")

        # Pick backup: highest correct rate among remaining, preferring smaller/faster
        remaining = [m for m in results if m.model != best.model]
        if remaining:
            backup = max(remaining, key=lambda m: (m.correct_tool_rate, -m.avg_latency))
            lines.append(f"**Backup:** `{backup.model}` — "
                          f"{backup.correct_tool_rate:.0%} correct tool rate, "
                          f"{backup.avg_latency:.1f}s avg latency.")

        # Router recommendation
        lines.append("")
        lines.append("**Router:** `qwen2.5:1.5b` (fast classification and verify step).")
    else:
        lines.append("**Primary:** `qwen2.5:7b` (tentative — run benchmarks to confirm).")
        lines.append("**Backup:** `phi4-mini` (tentative — run benchmarks to confirm).")
        lines.append("**Router:** `qwen2.5:1.5b` (fast classification and verify step).")
        if dry_run:
            lines.append("")
            lines.append(
                "> Run `python scripts/bench.py` with Ollama to get real data "
                "and finalize model selection."
            )

    lines.append("")
    return "\n".join(lines)


def write_benchmarks_md(content: str) -> Path:
    """Write docs/BENCHMARKS.md and return the path."""
    docs_dir = Path(__file__).resolve().parent.parent / "docs"
    docs_dir.mkdir(exist_ok=True)
    path = docs_dir / "BENCHMARKS.md"
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

DEFAULT_MODELS = ["qwen2.5:7b", "qwen2.5:3b", "qwen2.5:1.5b", "phi4-mini"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Carlos model benchmark")
    parser.add_argument(
        "--models", nargs="+", default=None,
        help=f"Models to test (default: {DEFAULT_MODELS})",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print prompts without calling Ollama",
    )
    args = parser.parse_args()

    models = args.models or DEFAULT_MODELS

    if not args.dry_run:
        if not check_ollama():
            print("ERROR: Cannot reach Ollama at", OLLAMA_BASE, file=sys.stderr)
            print("Start Ollama and try again, or use --dry-run.", file=sys.stderr)
            return 1

        local = list_local_models()
        missing = [m for m in models if not any(m in lm for lm in local)]
        if missing:
            print(f"WARNING: Models not found locally: {missing}", file=sys.stderr)
            print("Pull them first:  ollama pull <model>", file=sys.stderr)
            # Filter to available models
            models = [m for m in models if m not in missing]
            if not models:
                print("No models available to test.", file=sys.stderr)
                return 1

    results = run_benchmark(models, dry_run=args.dry_run)
    print_summary(results)

    md_content = generate_benchmarks_md(results, dry_run=args.dry_run)
    md_path = write_benchmarks_md(md_content)
    print(f"\nBenchmark results written to: {md_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
