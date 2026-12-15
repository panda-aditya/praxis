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
publish() {
  # Rebase onto the newest main and push, up to three times. Called as ``publish || ...``,
  # where bash ignores ``set -e`` inside it, so every step that must stop it says so.
  for attempt in 1 2 3; do
    git fetch --quiet origin main || { sleep $((attempt * 5)); continue; }
    git rebase --quiet origin/main || { git rebase --abort || true; return 1; }
    uv run python jobs/check_shadow.py --against origin/main || return 1
    if git diff --quiet origin/main -- "${files[@]}"; then
      return 0
    fi
    if timeout 600 git push --quiet origin HEAD:main; then
      return 0
    fi
    echo "push refused (attempt $attempt), retrying" >&2
    sleep $((attempt * 5))
  done
  return 1
}

publish || { echo "could not get the shadow record onto main" >&2; exit 1; }
echo "shadow record is on main"

# Rule 6: once the decisions are on main, record when they were seen there. A decision
# without this row, or with one after its deadline, counts as late, so a slow or failed
# step here can only make a decision late, never early.
timeout 300 git fetch --quiet origin main
uv run python jobs/shadow.py ack --against origin/main
if ! git diff --quiet -- journal/shadow.jsonl; then
  git add journal/shadow.jsonl
  git commit --quiet -m "Shadow books: decisions seen on main $(date -u +%FT%H:%MZ)"
  publish || { echo "could not publish the acknowledgment; the next run adds it" >&2; exit 1; }
  echo "acknowledgment is on main"
fi
