#!/usr/bin/env bash
# Commit the live journal and push it to main, after checking that it only adds lines to
# the journal (and registry) on main. The live job runs this after it journals a batch and
# before it sends the first order, and the workflow runs it again at the end, so the
# record of every order survives the machine. It succeeds only once origin/main holds
# exactly this journal; any other outcome exits non-zero, and the live job then sends
# nothing. Two runners racing for the same session cannot both succeed: the loser's
# journal is not an extension of main's, so the append-only check refuses it.
set -euo pipefail

journal=journal/live.jsonl
git config user.name "panda-aditya"
git config user.email "221107062+panda-aditya@users.noreply.github.com"
on_main() {
  git fetch --quiet origin main
  git diff --quiet origin/main -- "$journal"
}
for attempt in 1 2 3; do
  git fetch --quiet origin main
  uv run python jobs/check_registry.py --against origin/main
  git add "$journal"
  if ! git diff --cached --quiet; then
    git commit --quiet -m "Journal: $(date -u +%FT%H:%MZ)"
  fi
  git rebase --quiet origin/main
  if on_main; then
    echo "journal is on main"
    exit 0
  fi
  if git push --quiet origin HEAD:main && on_main; then
    echo "journal pushed"
    exit 0
  fi
  echo "push refused or not visible on main (attempt $attempt), retrying" >&2
  sleep $((attempt * 5))
done
echo "could not get the journal onto main" >&2
exit 1
