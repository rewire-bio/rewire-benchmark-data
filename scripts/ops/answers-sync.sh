#!/usr/bin/env bash
# Model answers are paid for once and kept in the bucket under derived/answers/llm/, one file per
# call key. Every workflow and every machine reads the same store, so a rerun costs nothing wherever
# the first run happened.
#
#   scripts/ops/answers-sync.sh pull|push [cache dir, default kb/experiments/.cache]
#
# Needs AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, R2_ACCOUNT_ID and R2_BUCKET. Files are only
# added: an answer already on the other side is left as it is.
set -euo pipefail
mode="${1:?pull or push}"
cache="${2:-kb/experiments/.cache}"
remote="s3://$R2_BUCKET/derived/answers/llm/"
endpoint="https://$R2_ACCOUNT_ID.r2.cloudflarestorage.com"
export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-auto}"
export AWS_REQUEST_CHECKSUM_CALCULATION="${AWS_REQUEST_CHECKSUM_CALCULATION:-when_required}"
export AWS_RESPONSE_CHECKSUM_VALIDATION="${AWS_RESPONSE_CHECKSUM_VALIDATION:-when_required}"
mkdir -p "$cache/llm"
case "$mode" in
  pull) aws s3 sync "$remote" "$cache/llm/" --exclude "*" --include "*.json" --size-only --endpoint-url "$endpoint" --only-show-errors ;;
  push) aws s3 sync "$cache/llm/" "$remote" --exclude "*" --include "*.json" --size-only --endpoint-url "$endpoint" --only-show-errors ;;
  *) echo "usage: $0 pull|push [cache dir]" >&2; exit 2 ;;
esac
echo "$mode: $(find "$cache/llm" -name '*.json' | wc -l | tr -d ' ') answers in $cache/llm"
