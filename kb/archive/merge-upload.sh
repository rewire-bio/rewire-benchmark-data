#!/usr/bin/env bash
# Carry out what `merge_works.py purge` wrote to a folder: upload the logs (stage1) to the staying
# objects, and only then delete the keys in delete.txt, which are the going objects' folders.
# Run by archive-build.yml, which sets R2_BUCKET and ENDPOINT.
#
#     bash kb/archive/merge-upload.sh <folder>
#
# A run that stops part of the way is finished by running the same merge again.
set -euo pipefail
out="$1"
if [ -d "$out/stage1" ]; then
  aws s3 cp "$out/stage1" "s3://$R2_BUCKET/archive" --recursive --endpoint-url "$ENDPOINT" --only-show-errors
fi
# merge_works.py lists only keys of the going objects; checked once more here: every folder is one
# object's folder, and every key is under one of them.
if grep -vqE '^archive/(papers|repositories|pages|unidentified)/[^/ ]+/[^/ ]+/$' "$out/folders.txt"; then
  echo "folders.txt names something that is not an object's folder"; exit 1
fi
while IFS= read -r key; do
  ok=0
  while IFS= read -r folder; do
    case "$key" in "$folder"*) ok=1 ;; esac
  done < "$out/folders.txt"
  case "$key" in *..*) ok=0 ;; esac
  [ "$ok" = 1 ] || { echo "delete.txt names a key outside the merged objects: $key"; exit 1; }
done < "$out/delete.txt"
while IFS= read -r key; do
  aws s3 rm "s3://$R2_BUCKET/$key" --endpoint-url "$ENDPOINT" --only-show-errors < /dev/null
done < "$out/delete.txt"
echo "deleted $(wc -l < "$out/delete.txt") objects of $(wc -l < "$out/folders.txt") merged works from the bucket"
