#!/usr/bin/env bash
# Build build/lambda: the handler code plus pinned dependencies for
# Lambda python3.13 on arm64. Terraform zips this folder.
source "$(dirname "$0")/lib.sh"

OUT="$BUILD/lambda"
log "building Lambda package in ${OUT#$ROOT/}"
rm -rf "$OUT"
mkdir -p "$OUT"

# A release bundle (starter/) ships the package prebuilt: unpack it instead.
if [[ -f "$ROOT/lambda.zip" && ! -d "$ROOT/src/devops_agent_lambdas" ]]; then
  "$PY" -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' "$ROOT/lambda.zip" "$OUT"
  find "$OUT" -exec touch -t 202001010000 {} +
  log "Lambda package unpacked from the release ($(du -sh "$OUT" | cut -f1))"
  exit 0
fi

if command -v uv >/dev/null 2>&1; then
  uv pip install --quiet --target "$OUT" --python-platform aarch64-manylinux2014 \
    --python-version 3.13 --only-binary :all: -r "$ROOT/src/requirements.txt"
else
  "$PY" -m pip install --quiet --target "$OUT" --platform manylinux2014_aarch64 \
    --implementation cp --python-version 3.13 --only-binary=:all: --upgrade \
    -r "$ROOT/src/requirements.txt"
fi

cp -R "$ROOT/src/devops_agent_lambdas" "$OUT/"
# The crew room reads the skills and standing instructions it equips agents with.
cp -R "$ROOT/knowledge" "$OUT/devops_agent_lambdas/crew/knowledge"
# Help answers from both guides; the sign-in screen shows its part of them without a sign-in.
mkdir "$OUT/devops_agent_lambdas/crew/guide"
cp "$ROOT/docs/START-HERE.md" "$ROOT/docs/ONBOARDING.md" "$OUT/devops_agent_lambdas/crew/guide/"
"$PY" "$OUT/devops_agent_lambdas/crew/guides.py" > "$OUT/devops_agent_lambdas/crew/web/sign-in-help.md"
# Smaller, reproducible package: no caches, fixed timestamps.
find "$OUT" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$OUT" -exec touch -t 202001010000 {} +
log "Lambda package ready ($(du -sh "$OUT" | cut -f1))"
