---
evidence: docs/validation/tier0-eval-2026-12-17-windows11-rtx4070/README.md
---
I gave two local models the same 3 prompt injections, 3 times each.

Qwen3-4B obeyed 6 of 9.
Qwen4-35B-A3B obeyed 0 of 9, and reported all 9.

So the bigger model now reads untrusted text first. Small test, but a clear one.

https://github.com/madkatomega-sys/aegis-local/blob/main/docs/validation/tier0-eval-2026-12-17-windows11-rtx4070/README.md
