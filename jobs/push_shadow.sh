#!/usr/bin/env bash
# Commit the shadow-book journal and report and push them to main. Each attempt commits,
# rebases onto the newest main (which may hold a newer live journal), and only then checks
# that the shadow journal extends main's, so a live push in between never stops it. It
# never touches the live journal or the registry.
set -euo pipefail

files=()
for f in journal/shadow.jsonl reports/shadow.md reports/shadow.json; do
  [ -f "$f" ] && files+=("$f")
done
if [ ${#files[@]} -eq 0 ]; then
  echo "nothing recorded yet"
  exit 0
fi
git config user.name "panda-aditya"
git config user.email "221107062+panda-aditya@users.noreply.github.com"
git add "${files[@]}"
if ! git diff --cached --quiet; then
  git commit --quiet -m "Shadow books: $(date -u +%FT%H:%MZ)"
fi
for attempt in 1 2 3; do
  git fetch --quiet origin main
  git rebase --quiet origin/main
  uv run python jobs/check_shadow.py --against origin/main
  if git diff --quiet origin/main -- "${files[@]}"; then
    echo "shadow record is on main"
    exit 0
  fi
  if git push --quiet origin HEAD:main; then
    echo "shadow record pushed"
    exit 0
  fi
  echo "push refused (attempt $attempt), retrying" >&2
  sleep $((attempt * 5))
done
echo "could not get the shadow record onto main" >&2
exit 1
