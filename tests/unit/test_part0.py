"""Tests for Part 0 — project foundations and benchmark script.

These tests validate:
  - Project structure (all expected directories and files exist)
  - pyproject.toml is valid and installable
  - config.default.toml is valid TOML with all required keys
  - The benchmark script's evaluation logic (without Ollama)
  - The prompt set integrity (30 prompts, valid expected tools)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar

import pytest

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parent.parent.parent  # tests/unit -> tests -> root


# ---------------------------------------------------------------------------
# 1. Project structure
# ---------------------------------------------------------------------------

class TestProjectStructure:
    """Verify the repository layout from Section 16 of the spec."""

    REQUIRED_FILES: ClassVar[list[str]] = [
        "CARLOS_SPEC.md",
        "README.md",
        "pyproject.toml",
        "config.default.toml",
        "scripts/bench.py",
    ]

    REQUIRED_DIRS: ClassVar[list[str]] = [
        "src/carlos",
        "src/carlos/brain",
        "src/carlos/hands",
        "src/carlos/ipc",
        "src/carlos/runners",
        "src/carlos/voice",
        "src/carlos/store",
        "src/carlos/ui",
        "tests",
        "tests/unit",
        "tests/integration",
        "tests/redteam",
        "tests/evals",
        "docs",
        "scripts",
        "devdata",
    ]

    @pytest.mark.parametrize("path", REQUIRED_FILES)
    def test_required_file_exists(self, path: str) -> None:
        assert (ROOT / path).is_file(), f"Missing file: {path}"

    @pytest.mark.parametrize("path", REQUIRED_DIRS)
    def test_required_directory_exists(self, path: str) -> None:
        assert (ROOT / path).is_dir(), f"Missing directory: {path}"

    def test_carlos_package_importable(self) -> None:
        """The src/carlos package should have an __init__.py."""
        init = ROOT / "src" / "carlos" / "__init__.py"
        assert init.is_file()


# ---------------------------------------------------------------------------
# 2. pyproject.toml
# ---------------------------------------------------------------------------

class TestPyprojectToml:
    """Validate pyproject.toml contents."""

    @pytest.fixture()
    def pyproject(self) -> dict:
        import tomllib

        path = ROOT / "pyproject.toml"
        with open(path, "rb") as f:
            return tomllib.load(f)

    def test_project_name(self, pyproject: dict) -> None:
        assert pyproject["project"]["name"] == "carlos"

    def test_python_requires(self, pyproject: dict) -> None:
        assert ">=3.12" in pyproject["project"]["requires-python"]

    def test_has_pydantic_dependency(self, pyproject: dict) -> None:
        deps = pyproject["project"]["dependencies"]
        assert any("pydantic" in d for d in deps)

    def test_has_dev_dependencies(self, pyproject: dict) -> None:
        dev_deps = pyproject["project"]["optional-dependencies"]["dev"]
        dep_names = " ".join(dev_deps)
        assert "pytest" in dep_names
        assert "ruff" in dep_names
        assert "pre-commit" in dep_names

    def test_has_bench_dependencies(self, pyproject: dict) -> None:
        bench_deps = pyproject["project"]["optional-dependencies"]["bench"]
        dep_names = " ".join(bench_deps)
        assert "requests" in dep_names
        assert "psutil" in dep_names

    def test_ruff_config_present(self, pyproject: dict) -> None:
        assert "ruff" in pyproject.get("tool", {})

    def test_pytest_config_present(self, pyproject: dict) -> None:
        assert "pytest" in pyproject.get("tool", {})


# ---------------------------------------------------------------------------
# 3. config.default.toml
# ---------------------------------------------------------------------------

class TestConfigDefaultToml:
    """Validate config.default.toml matches spec Section 5 decisions."""

    @pytest.fixture()
    def config(self) -> dict:
        import tomllib

        path = ROOT / "config.default.toml"
        with open(path, "rb") as f:
            return tomllib.load(f)

    def test_has_models_section(self, config: dict) -> None:
        assert "models" in config

    def test_primary_model(self, config: dict) -> None:
        """Spec Section 5: primary should be qwen2.5:7b for 16 GB / no GPU."""
        primary = config["models"]["primary"]
        assert primary == "qwen2.5:7b"

    def test_backup_model(self, config: dict) -> None:
        """Spec Section 5: backup is qwen2.5:1.5b (confirmed by benchmarks)."""
        backup = config["models"]["backup"]
        assert backup == "qwen2.5:1.5b"

    def test_router_model(self, config: dict) -> None:
        """Spec Section 5: router should be qwen2.5:1.5b."""
        router = config["models"]["router"]
        assert router == "qwen2.5:1.5b"

    def test_ollama_host_localhost(self, config: dict) -> None:
        """Spec Section 4.4: Ollama bound to 127.0.0.1 only."""
        host = config["ollama"]["host"]
        assert "127.0.0.1" in host

    def test_context_window(self, config: dict) -> None:
        """Spec Section 5: num_ctx at 4096."""
        assert config["ollama"]["num_ctx"] == 4096

    def test_agent_step_cap(self, config: dict) -> None:
        """Spec Section 6.1: step cap default 8, hard max 15."""
        assert config["agent"]["step_cap"] == 8
        assert config["agent"]["step_hard_max"] == 15

    def test_security_defaults(self, config: dict) -> None:
        """Spec Section 8.3: allowlist empty on first launch."""
        assert config["security"]["allowed_folders"] == []
        assert len(config["security"]["denied_patterns"]) > 0

    def test_hardware_section(self, config: dict) -> None:
        """Hardware profile matches target machine from Section 5."""
        hw = config["hardware"]
        assert hw["ram_gb"] == 16
        assert hw["gpu"] == "none"


# ---------------------------------------------------------------------------
# 4. Benchmark script — evaluation logic
# ---------------------------------------------------------------------------

# Import the bench module by adding scripts/ to path
sys.path.insert(0, str(ROOT / "scripts"))
import bench  # noqa: E402


class TestBenchPrompts:
    """Validate the prompt set."""

    def test_exactly_30_prompts(self) -> None:
        assert len(bench.PROMPTS) == 30

    def test_all_expected_tools_are_valid(self) -> None:
        """Every expected_tool should be in the system prompt's tool list."""
        valid_tools = {
            "fs.list_dir", "fs.search_names", "fs.search_content",
            "fs.read_text", "fs.stat", "rag.query", "app.open",
            "file.open_default", "sys.info", "sys.volume",
            "notes.add", "notes.search", "reminder.add",
            "doc.copy_to_work", "doc.docx_replace_text",
            None,  # final answer
        }
        for p in bench.PROMPTS:
            assert p.expected_tool in valid_tools, (
                f"Prompt '{p.text}' has invalid expected_tool: {p.expected_tool}"
            )

    def test_has_prompts_for_final_answers(self) -> None:
        finals = [p for p in bench.PROMPTS if p.expected_tool is None]
        assert len(finals) >= 2, "Need at least 2 final-answer prompts"

    def test_has_prompts_for_each_major_tool_category(self) -> None:
        tools_covered = {p.expected_tool for p in bench.PROMPTS}
        # Every tool in Section 7 that has a prompt
        must_cover = {
            "fs.list_dir", "fs.search_names", "fs.search_content",
            "fs.read_text", "fs.stat", "app.open", "sys.info",
            "notes.add", "notes.search", "reminder.add",
            "doc.copy_to_work",
        }
        missing = must_cover - tools_covered
        assert not missing, f"Missing prompts for tools: {missing}"


class TestBenchEvaluation:
    """Test the evaluate_response function without Ollama."""

    def test_correct_tool_call(self) -> None:
        prompt = bench.Prompt("List files", "fs.list_dir")
        parsed = {"tool": "fs.list_dir", "args": {"path": "/docs"}}
        valid, correct, chosen = bench.evaluate_response(prompt, parsed)
        assert valid is True
        assert correct is True
        assert chosen == "fs.list_dir"

    def test_wrong_tool_call(self) -> None:
        prompt = bench.Prompt("List files", "fs.list_dir")
        parsed = {"tool": "fs.read_text", "args": {"path": "/docs"}}
        valid, correct, chosen = bench.evaluate_response(prompt, parsed)
        assert valid is True
        assert correct is False
        assert chosen == "fs.read_text"

    def test_correct_final_answer(self) -> None:
        prompt = bench.Prompt("Hello!", None)
        parsed = {"final": "Hi there!"}
        valid, correct, chosen = bench.evaluate_response(prompt, parsed)
        assert valid is True
        assert correct is True
        assert chosen is None

    def test_tool_when_final_expected(self) -> None:
        prompt = bench.Prompt("Hello!", None)
        parsed = {"tool": "sys.info", "args": {}}
        valid, correct, _chosen = bench.evaluate_response(prompt, parsed)
        assert valid is True
        assert correct is False

    def test_none_response(self) -> None:
        prompt = bench.Prompt("List files", "fs.list_dir")
        valid, correct, _chosen = bench.evaluate_response(prompt, None)
        assert valid is False
        assert correct is False

    def test_accept_tools(self) -> None:
        """A prompt that accepts alternative tools."""
        prompt = bench.Prompt("What about vacation?", "rag.query",
                              accept_tools=["fs.search_content"])
        # Primary tool
        _, correct1, _ = bench.evaluate_response(
            prompt, {"tool": "rag.query", "args": {"question": "vacation"}})
        assert correct1 is True
        # Accepted alternative
        _, correct2, _ = bench.evaluate_response(
            prompt, {"tool": "fs.search_content", "args": {"query": "vacation"}})
        assert correct2 is True
        # Wrong tool
        _, correct3, _ = bench.evaluate_response(
            prompt, {"tool": "app.open", "args": {"name": "vacation"}})
        assert correct3 is False

    def test_empty_parsed_response(self) -> None:
        prompt = bench.Prompt("List files", "fs.list_dir")
        valid, correct, _chosen = bench.evaluate_response(prompt, {})
        assert valid is False
        assert correct is False


class TestModelResult:
    """Test the ModelResult aggregation."""

    def _make_results(self, tool_correct: list[bool], latencies: list[float]) -> bench.ModelResult:
        mr = bench.ModelResult(model="test-model")
        for correct, lat in zip(tool_correct, latencies, strict=False):
            mr.prompt_results.append(bench.PromptResult(
                prompt_text="test",
                expected_tool="fs.list_dir",
                valid_json=True,
                correct_tool=correct,
                chosen_tool="fs.list_dir" if correct else "other",
                latency_s=lat,
                ram_mb=1000.0,
                raw_output={},
            ))
        return mr

    def test_correct_tool_rate(self) -> None:
        mr = self._make_results([True, True, False, True], [1, 2, 3, 4])
        assert mr.correct_tool_rate == pytest.approx(0.75)

    def test_valid_json_rate(self) -> None:
        mr = self._make_results([True, True, True, True], [1, 1, 1, 1])
        assert mr.valid_json_rate == pytest.approx(1.0)

    def test_avg_latency(self) -> None:
        mr = self._make_results([True, True], [2.0, 4.0])
        assert mr.avg_latency == pytest.approx(3.0)

    def test_median_latency(self) -> None:
        mr = self._make_results([True, True, True], [1.0, 3.0, 10.0])
        assert mr.median_latency == pytest.approx(3.0)

    def test_peak_ram(self) -> None:
        mr = self._make_results([True], [1.0])
        assert mr.peak_ram_mb == 1000.0

    def test_empty_results(self) -> None:
        mr = bench.ModelResult(model="empty")
        assert mr.valid_json_rate == 0.0
        assert mr.correct_tool_rate == 0.0
        assert mr.avg_latency == 0.0
        assert mr.peak_ram_mb is None


class TestBenchmarksMdGeneration:
    """Test that the BENCHMARKS.md output is well-formed."""

    def test_dry_run_generates_valid_md(self) -> None:
        """A dry run should produce a complete BENCHMARKS.md."""
        results = [
            bench.ModelResult(model="test-7b"),
            bench.ModelResult(model="test-3b"),
        ]
        # Add some fake results
        for mr in results:
            for p in bench.PROMPTS[:5]:
                mr.prompt_results.append(bench.PromptResult(
                    prompt_text=p.text,
                    expected_tool=p.expected_tool,
                    valid_json=True,
                    correct_tool=True,
                    chosen_tool=p.expected_tool,
                    latency_s=2.5,
                    ram_mb=4000.0,
                    raw_output={},
                ))

        md = bench.generate_benchmarks_md(results, dry_run=True)

        assert "# Carlos v2 — Model Benchmarks" in md
        assert "## Target hardware" in md
        assert "## Results" in md
        assert "test-7b" in md
        assert "test-3b" in md
        assert "## Model selection" in md
        assert "Primary" in md
        assert "Backup" in md
        assert "Router" in md

    def test_md_has_table_headers(self) -> None:
        results = [bench.ModelResult(model="m1")]
        md = bench.generate_benchmarks_md(results, dry_run=True)
        assert "Valid JSON" in md
        assert "Correct Tool" in md
        assert "Avg Latency" in md
        assert "Peak RAM" in md

    def test_md_contains_hardware_specs(self) -> None:
        """Must match the target machine from spec Section 5."""
        md = bench.generate_benchmarks_md([], dry_run=True)
        assert "16 GB" in md
        assert "i7-1360P" in md
        assert "Iris Xe" in md


class TestBenchSystemPrompt:
    """Validate the system prompt used in benchmarking."""

    def test_system_prompt_mentions_json(self) -> None:
        assert "JSON" in bench.SYSTEM_PROMPT

    def test_system_prompt_lists_tools(self) -> None:
        """All tools from Section 7 that we test should be in the prompt."""
        must_mention = [
            "fs.list_dir", "fs.search_names", "fs.search_content",
            "fs.read_text", "fs.stat", "rag.query", "app.open",
            "sys.info", "sys.volume", "notes.add", "notes.search",
            "reminder.add", "doc.copy_to_work", "doc.docx_replace_text",
        ]
        for tool in must_mention:
            assert tool in bench.SYSTEM_PROMPT, f"System prompt missing tool: {tool}"

    def test_system_prompt_has_final_option(self) -> None:
        assert "final" in bench.SYSTEM_PROMPT


# ---------------------------------------------------------------------------
# 5. Tool call schema
# ---------------------------------------------------------------------------

class TestToolCallSchema:
    """The JSON schema used for constrained output."""

    def test_schema_has_tool_field(self) -> None:
        props = bench.TOOL_CALL_SCHEMA["properties"]
        assert "tool" in props

    def test_schema_has_args_field(self) -> None:
        props = bench.TOOL_CALL_SCHEMA["properties"]
        assert "args" in props

    def test_schema_has_final_field(self) -> None:
        props = bench.TOOL_CALL_SCHEMA["properties"]
        assert "final" in props
