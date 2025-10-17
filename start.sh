#!/usr/bin/env bash
set -euo pipefail

# Ensure a writable HOME directory (use /tmp/home as default).
# If HOME is not set or not writable (e.g. '/'), force it to /tmp/home.
if [ -z "${HOME:-}" ] || [ ! -w "${HOME:-}" ]; then
	export HOME=/tmp/home
fi
mkdir -p "$HOME"

# Git identity (override via env vars in Spaces UI)
: "${GIT_USER_NAME:=Auto Commit Bot}"
: "${GIT_USER_EMAIL:=noreply@example.com}"

git config --global user.name "$GIT_USER_NAME"
git config --global user.email "$GIT_USER_EMAIL"

# Also export GIT_AUTHOR/COMMITTER env vars for safety
export GIT_AUTHOR_NAME="$GIT_USER_NAME"
export GIT_AUTHOR_EMAIL="$GIT_USER_EMAIL"
export GIT_COMMITTER_NAME="$GIT_USER_NAME"
export GIT_COMMITTER_EMAIL="$GIT_USER_EMAIL"

# Debug output to help troubleshoot permission/config issues
echo "[startup] HOME=$HOME" 1>&2
echo "[startup] git --version: $(git --version)" 1>&2
echo "[startup] global git config file: $(git config --list --show-origin | head -n 5)" 1>&2

# Start the application
exec uvicorn main:app --host 0.0.0.0 --port 7860
