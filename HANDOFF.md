# Cursor handoff - local worker research and patch benchmark

## Current instruction: Open-FDD-ready local helper (29 Nov 2026)

**Winner model:** `qwen38-standard-q4` (GGUF cache + Ollama tag).
**App shape for next Open-FDD cycle:** hosted supervisor orchestrates; local Q4
drafts **small doses**; multi-subagent work is **queued in JobStore** and drained
**one at a time** (`scripts/enqueue_job_packets.py` + `scripts/drain_job_queue.py`).
HTTP concurrency remains a hard single-worker lock (429 if busy).

**Patch-size ladder:** `scripts/run_patch_size_ladder.py` → telemetry → pagination
→ export on the winner. Runs `patch-size-ladder-20261129` and quiet R1 retry
both hit **504 generation timeout** (120 min) even around 14 GiB free physical —
commit/virt headroom and desktop load still matter. Prefer very quiet host.
Evidence under ignored `results/`. Prior Suite-3 quiet accept (telemetry Q4)
still stands as the R1 success case.

Paper: `docs/reports/os-paging-research.pdf`.
Ollama import: `scripts/import_winner_to_ollama.ps1`.

Repository: `C:\Users\ben\Documents\local-worker-bench` → GitHub `main`.
User wants commits/pushes to main when requested.

## Product boundaries

Single-machine CPU paging; owned `llama-server` has .66 RAM guards. Stock Ollama
is separate. Drafts are data only — no auto-merge, no generated tool authority.
At most one targeted repair, then supervisor takeover.

## Prior evidence

- Suite-3 matrix run2: 1 accept (telemetry · Qwen Q4), 5 near-miss, 12 incomplete.
- Orchestration/dose size is the open research lever, not more formats.
