# Posts for the project's X account

Each file in [posts/](posts) is one post or thread. It is written and reviewed in the same pull request
as the work it describes. When it is due, a workflow opens an issue with the text ready to copy and a link
that opens the first post in X's composer. You read it, press Post, and close the issue.

**Nothing posts by itself.** The [roadmap](../ROADMAP-1.0.md) leaves autonomous posting on real accounts out
of 1.0, and this keeps to it. It also means no X credentials in the repository and no API charges.

## Writing one

```bash
python .github/scripts/social.py pending                  # this release and its write-ups, if no post cites them
python .github/scripts/social.py draft 0.7.0              # start a release's post
python .github/scripts/social.py draft docs/validation/X  # start a result's post
python .github/scripts/social.py check                    # length, format, and numbers
```

For a feature, copy an existing file. The format:

```text
---
release: 0.7.0
evidence: CHANGELOG.md, docs/validation/0.7.0-windows11-rtx4070/README.md
media: what to attach
alt: the attachment's alt text
---
The first post.
---
The second post of the thread.
```

- `evidence` is required: the files in the repository that back the post up. The others are optional.
- `release` holds the post until that version is published. Without it, a post is due once merged to `main`.
- A thread's posts are separated by `---`.

## When things happen

| When | What opens |
|---|---|
| A post without `release` is merged | An issue to post it |
| A release is published, and its post is in `posts/` | An issue to post it |
| A release is published without a post | An issue to write one, listing the changelog's entries |

One issue is opened per file name, ever. Once its issue is open, edit the text there or in the composer:
changing the file doesn't change the issue. To have an issue opened again, rename the file.

Write-ups don't open issues on their own, since most aren't news. `pending` lists the ones the
newest changelog entries link to.

## What is checked

- **Length,** as X counts it: 280, with a link as 23 and an emoji as 2. The tests check this for every file.
- **Numbers.** Each number in a post has to appear in its evidence. `check` fails otherwise, and the issue
  carries a warning. This catches a wrong or stale figure, not a wrong claim about a right figure, so read it.

## What to post

- Say what is built and what is planned, and don't blur them.
- Give a result with its size: "6 of 9", not "67%". Name the test's limits when they matter.
- Ties and losses are results too.
- One or two a week is plenty.
