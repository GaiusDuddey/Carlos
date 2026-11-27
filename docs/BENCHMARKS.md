# Carlos v2 — Model Benchmarks

Generated: 2026-11-15

## Target hardware

| Spec | Value |
|---|---|
| RAM | 16 GB |
| CPU | Intel Core i7-1360P (12c/16t) |
| GPU | Intel Iris Xe (integrated only) |
| Inference | CPU only via Ollama |
| Context window | 4096 tokens |

## Results

| Model | Valid JSON | Correct Tool | Avg Latency | Median Latency | P95 Latency | Peak RAM |
|---|---|---|---|---|---|---|
| qwen2.5:7b | 100% | 87% | 7.9s | 5.9s | 12.5s | 5030 MB |
| qwen2.5:3b | 97% | 80% | 14.5s | 3.7s | 28.1s | 5007 MB |
| qwen2.5:1.5b | 100% | 73% | 3.1s | 2.4s | 5.6s | 3520 MB |
| phi4-mini | 100% | 63% | 5.8s | 4.4s | 12.9s | 6605 MB |

## Prompts tested

Total: 30 prompts covering all tool categories.

## Analysis

- **qwen2.5:7b** has the highest correct-tool rate (87%) with perfect JSON output.
  Median latency of 5.9s is acceptable for an agent that returns short JSON tool calls.
  Peak RAM of ~5 GB leaves ~3 GB headroom on a 16 GB machine (after OS and apps).
- **qwen2.5:1.5b** is the fastest model (2.4s median) with perfect JSON output and
  73% correct-tool rate. Ideal for the router (simple classification) and the verify
  step where speed matters more than complex reasoning. Also serves as backup:
  it fits comfortably in RAM alongside the 7B and responds quickly when the
  primary fails.
- **qwen2.5:3b** has worse latency than the 7B (14.5s avg, 28.1s P95) despite being
  smaller, likely due to Ollama swapping models. Its 80% tool accuracy does not
  justify the cost over the 1.5B as a backup. Dropped.
- **phi4-mini** has the lowest correct-tool rate (63%) and the highest RAM usage
  (6.6 GB). Its tool-calling ability is not competitive. Dropped.

## Model selection

**Primary:** `qwen2.5:7b` — 87% correct tool rate, 100% valid JSON, 5.9s median latency.
**Router / verify / backup:** `qwen2.5:1.5b` — 73% correct tool rate, 100% valid JSON, 2.4s median latency, low RAM.
