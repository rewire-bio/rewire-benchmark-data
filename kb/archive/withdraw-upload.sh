#!/usr/bin/env bash
# Carry out what `withdraw.py purge` or `resume` wrote to a folder: upload the logs (stage1), the
# version inventories (stage2) and the root inventories (stage3), in that order, and only then delete
# the keys in delete.txt. Run by archive-build.yml, which sets R2_BUCKET and ENDPOINT.
#
#     bash kb/archive/withdraw-upload.sh <folder>
#
# A run that stops part of the way is finished by `withdraw.py resume` in the next build.
set -euo pipefail
out="$1"
for stage in 1 2 3; do
  [ -d "$out/stage$stage" ] || continue
  aws s3 cp "$out/stage$stage" "s3://$R2_BUCKET/archive" --recursive --endpoint-url "$ENDPOINT" --only-show-errors
done
# withdraw.py refuses any key that is not content of a version under archive/; checked once more here.
if grep -vqE '^archive/[^ ]+/v[1-9][0-9]*/content/[^ ].*$' "$out/delete.txt" || grep -qE '(inventory\.json|ro-crate-metadata\.json)$' "$out/delete.txt"; then
  echo "delete.txt names a key a withdrawal may not delete"; exit 1
fi
while IFS= read -r key; do
  aws s3 rm "s3://$R2_BUCKET/$key" --endpoint-url "$ENDPOINT" --only-show-errors < /dev/null
done < "$out/delete.txt"
echo "deleted $(wc -l < "$out/delete.txt") objects from the bucket"
