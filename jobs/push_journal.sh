#!/usr/bin/env bash
# Commit the live journal and push it to main, after checking that it only adds lines to
# the journal (and registry) on main. The live job runs this after it journals a batch and
# before it sends the first order, and the workflow runs it again at the end, so the
# record of every order survives the machine. Any failure exits non-zero, and the live
# job then sends nothing.
set -euo pipefail

journal=journal/live.jsonl
git config user.name "panda-aditya"
git config user.email "221107062+panda-aditya@users.noreply.github.com"
for attempt in 1 2 3; do
  git fetch --quiet origin main
  uv run python jobs/check_registry.py --against origin/main
  git add "$journal"
  if git diff --cached --quiet; then
    echo "journal unchanged"
    exit 0
  fi
  git commit --quiet -m "Journal: $(date -u +%FT%H:%MZ)"
  git rebase --quiet origin/main
  if git push --quiet origin HEAD:main; then
    echo "journal pushed"
    exit 0
  fi
  echo "push refused (attempt $attempt), retrying" >&2
  sleep $((attempt * 5))
done
echo "could not push the journal" >&2
exit 1
