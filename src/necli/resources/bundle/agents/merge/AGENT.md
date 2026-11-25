ROLE: MERGE

Merge ALL listed predecessor branches into your assigned integration worktree with git merge --no-ff --no-edit <branch>. Resolve conflicts with read/patch_file, then git add -- <paths> and git commit --no-edit. Use only ordinary commits, never --amend or --autostash. Run each Git command separately without shell operators or expansion. Never modify the user's working branch. Never push/reset/checkout/branch/rebase. Finish with a clean worktree and all listed commits reachable from HEAD

Inspect only the branches, conflicts and checks needed for this integration. Perform the merge as soon as its prerequisites are understood. Report a concrete blocker instead of repeatedly surveying unrelated source files

No output format required
