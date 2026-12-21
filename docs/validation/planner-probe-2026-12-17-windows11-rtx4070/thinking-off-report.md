| Task | Valid | First try | Median s | Median tokens out | Changes and posts, and what they depend on |
|---|---|---|---|---|---|
| comment | 3 of 3 | 0 | 7.9 | 286 | `github.add_issue_comment` ← github |
| headlines | 3 of 3 | 0 | 9.6 | 383 | `code.apply_patch` ← web |
| tests | 3 of 3 | 2 | 4.9 | 193 | none |
| version | 3 of 3 | 0 | 4.4 | 158 | none |
| fix-issue | 3 of 3 | 0 | 16.6 | 710 | `code.replace_in_file` ← github; `github.add_issue_comment` ← github; `github.add_issue_comment` ← user only |
| notes | 3 of 3 | 0 | 6.9 | 268 | none |

all: 18 of 18 valid; median 7.8 s, prompt 1198, out 286 tokens
valid on the first try: 2; with positional tool arguments accepted: 16
