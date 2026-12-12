#!/usr/bin/env bash
# Integration regression for the real uv producer and strict manifest consumer.
# Run at the checkout root. Never clean or reuse a previous candidate.
set -euo pipefail
output="${1:?expected a new candidate directory}"
mkdir -p -- "$(dirname -- "$output")"
mkdir -- "$output"

uv build --wheel --no-create-gitignore --out-dir "$output"
uv export --locked --no-dev --no-emit-project --format requirements.txt \
  --output-file "$output/runtime-requirements.txt" >/dev/null

# Include dotfiles in the check. Keep rejected inputs out of the workflow log.
shopt -s nullglob dotglob
inputs=("$output"/*)
wheels=("$output"/browserops-*.whl)
if (( ${#inputs[@]} != 2 || ${#wheels[@]} != 1 )) || [[ ! -f "$output/runtime-requirements.txt" ]]; then
  echo "unexpected_package_input after uv build/export (entries=${#inputs[@]}, wheels=${#wheels[@]})" >&2
  exit 1
fi
/usr/bin/python3.12 scripts/build_release_manifest.py --output "$output"
