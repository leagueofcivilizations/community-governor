#!/bin/sh
set -eu
cd "$(git rev-parse --show-toplevel)"
hook=$(git rev-parse --git-path hooks/pre-push)
if [ -e "$hook" ] && ! cmp -s tools/pre-push "$hook"; then
    echo 'Existing pre-push hook: add python3 tools/check_public.py to it instead.' >&2
    exit 1
fi
mkdir -p "$(dirname "$hook")"
install -m 755 tools/pre-push "$hook"
