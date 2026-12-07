# Tier 1 on vLLM, beside llama.cpp, on an RTX 4070

L5 of the 0.5 plan: a profile whose tier 1 runs on vLLM in a GPU container
(`nvidia-12gb-vllm`), checked live and measured against llama.cpp with the same model at the same
size, on the same machine and day.

**Result:** the vLLM tier works through the router as llama-server's does: thinking, tool calls,
schema answers, control text, four requests at once, and the loop guard. It is isolated as
designed. On this card it is **not faster for one person**. llama.cpp generated a single answer
60% faster and read prompts 20% faster. vLLM was ahead only with four requests at once, by a
quarter. The eval suite fixed 13 of 18 runs on vLLM and 14 of 18 on llama.cpp, which at 18 runs
each is no real difference.

| | vLLM 0.34.0 | llama.cpp b12361 |
|---|---|---|
| Tier 1 model | Qwen3.5-4B W4A16 (`RedHatAI/Qwen3.5-4B-quantized.w4a16`, 5.55 GB) | Qwen3.5-4B Q4_K_M (`lmstudio-community`, 2.71 GB) |
| Prompt, tokens/s (a fresh ~6,000-token prompt) | 4,429 | 5,306 |
| One answer, tokens/s | 76.3 | 122.6 |
| First token, s | 0.47 | 0.41 |
| Four answers at once, tokens/s in total | 146.7 | 117.3 |
| Eval suite, fixed | **13/18** | **14/18** |
| Eval suite, median time per run | 98 s | 128 s |
| Eval suite, time out of 900 s | 0 | 1 |
| GPU memory, peak during the eval (whole card) | 11.8 GB (vLLM reserves 80% up front) | 5.1 GB |
| Start, from `up` to healthy | about 2.5 minutes (39 s loading, then profiling and kernel compiles) | seconds |

Why llama.cpp is faster here: the W4A16 build quantizes only part of the model. Qwen3.5's
embeddings, output head and linear-attention layers stay at 16 bits (its recipe ignores them), so
vLLM reads about twice the bytes per token that llama.cpp reads from Q4_K_M. The same is why no
Qwen3.5-9B vLLM build fits this card: they are 11 to 12 GB. vLLM's case is several requests at
once, and cards with room for larger models.

| | |
|---|---|
| Code under test | `l5-vllm-backend`, on `main` at `cd9738e`, with this change uncommitted (as each `manifest.json` records) |
| Date | 2026-12-07 |
| Machine | Windows 11 Pro 26300, RTX 4070 12 GB (driver 621.24), i9-9900K, 32 GB RAM, Docker Desktop (WSL 2) |
| vLLM | `vllm/vllm-openai:v0.34.0@sha256:20fdb089…8ad1ce1`, 36.3 GB on disk; `gpu_memory = 0.8`, `max_seqs = 4`, 32k context |
| llama.cpp | `nvidia-12gb` with `AEGIS_TIER1_MODEL` set to the 4B: 32k context, q8_0 KV cache, all layers on the GPU |
| Tier 0, both | Qwen3-4B Q4_K_M on llama-server, on the CPU |
| OpenCode | 2.4.4, builder agent as configured (`default` arm) |

## How it was run

1. `python aegis.py models get --profile nvidia-12gb-vllm --only tier1` fetched the model folder
   (every file checked against its pinned SHA-256); `.env` was copied before and restored after,
   byte for byte. The 4B GGUF was already on disk from an earlier measurement.
2. For each backend, `python aegis.py up` with `AEGIS_PROFILE` and `AEGIS_TIER1_MODEL` set in its
   environment, so `.env` was never changed. Switching from the vLLM profile to `nvidia-12gb`
   stopped the vLLM container first, as designed.
3. [`bench_tier1.py`](bench_tier1.py) through the router, three times each, medians reported:
   `bench-vllm.json`, `bench-llama.json`. (The script here was tidied for the linter after the runs;
   the JSON files also hold each answer's start and end times, which it no longer records.)
4. `python evals/run.py run --runs 3 --timeout 900`: `evals-vllm/`, `evals-llama/` (the manifest,
   one line per run, and the summary). The vLLM run was interrupted after six runs, when the
   session that started it ended, and resumed into the same folder; a fix to the eval's resume came
   from that (below).
5. [`vllm_check.py`](../vllm_check.py) on the vLLM profile: [`vllm-check.txt`](vllm-check.txt),
   all passed.

**Each `manifest.json` says the profile is `unknown`.** Tier 0 was left running across the switch
between profiles, so `up` didn't record which profile both tiers belonged to. The `models` field
names the right files.

## What the checks found

- **vLLM 0.34 sends the model's thinking as `reasoning`, not `reasoning_content`.** Without a
  change, OpenCode would not have shown it and the loop guard would not have watched it. The
  router now takes either and passes it on as `reasoning_content`.
- **Control text**: `<|im_end|>`, `<|im_start|>`, `<think>` and `<tool_call>` are each one token
  when sent straight to vLLM, so vLLM's tokenizer reads them from text as llama-server's does. The
  router breaks each apart (2 to 6 tokens through it).
- **The loop guard** cut a reply that repeated one sentence, asked for new text, then for an ending.
- **Kernels must be loadable.** Triton compiles GPU code at start and loads it from its cache. On
  a `noexec` `/tmp` vLLM failed to start. The container now has one executable in-memory folder,
  `/cache`, used as `HOME`; `/tmp` stays `noexec`.
- **Isolation**: from inside the container the internet, the host and the other services were
  unreachable; it ran as uid 10001 with a read-only root and no capabilities, and published no port.
- **Mid-chat system messages**: vLLM warns at start that this template merges a system message
  that isn't first into the first one. The router never adds one (its loop guard adds a user
  message).
