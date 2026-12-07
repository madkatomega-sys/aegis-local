# Git branching

Create a branch for each change and keep it short-lived. Rebase onto main before opening a pull request so the history stays linear.

## Undoing

git revert makes a new commit that undoes an old one, which is safe on shared branches. git reset rewrites history and belongs only on your own branch.
