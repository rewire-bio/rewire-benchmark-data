#!/bin/sh
# Build the prepared SQLite file with both builders, put the one that ships in public/serving,
# and compare the two (docs/serving-contract.md, "Which file ships").
#
#   scripts/serving/ship.sh build <release> <kb.sqlite> [<discrepancies.json>] [-- <npm run serving arguments>]
#       kb/serving.py writes $SERVING_WORK/kb/catalogue-<release>.sqlite and its receipt, then
#       scripts/serving/sqlite.ts writes public/serving and its file and receipt are moved to
#       $SERVING_WORK/typescript.
#   scripts/serving/ship.sh select <kb|typescript> <release>
#       links that builder's file and receipt into public/serving, where serving:parity,
#       serving:publish and the release checks read them, and checks the receipt matches the file.
#   scripts/serving/ship.sh compare <release>
#       compares the two files on content, ignoring only meta.generator_sha256, and exits non-zero
#       on any difference. Adds the output to the GitHub job summary when there is one.
#
# SERVING_WORK defaults to $RUNNER_TEMP/serving, or kb/build/serving outside GitHub Actions.
set -eu

work=${SERVING_WORK:-${RUNNER_TEMP:-kb/build}/serving}
command=${1:-}
[ $# -gt 0 ] && shift

case "$command" in
  build)
    [ $# -ge 2 ] || { echo "Usage: $0 build <release> <kb.sqlite> [<discrepancies.json>] [-- <npm run serving arguments>]" >&2; exit 2; }
    release=$1 db=$2
    shift 2
    discrepancies=
    if [ $# -gt 0 ] && [ "$1" != -- ]; then discrepancies=$1; shift; fi
    [ $# -gt 0 ] && [ "$1" = -- ] && shift
    mkdir -p "$work/kb" "$work/typescript"
    # The new core first: it is the file that ships by default, and it fails faster.
    if [ -n "$discrepancies" ]; then
      python3 kb/serving.py --db "$db" --release-dir "public/omics/releases/$release" --discrepancies "$discrepancies" --out "$work/kb/catalogue-$release.sqlite"
    else
      python3 kb/serving.py --db "$db" --release-dir "public/omics/releases/$release" --out "$work/kb/catalogue-$release.sqlite"
    fi
    npm run serving -- "$@"
    mv "public/serving/catalogue-$release.sqlite" "public/serving/catalogue-$release.json" "$work/typescript/"
    ;;
  select)
    [ $# -eq 2 ] || { echo "Usage: $0 select <kb|typescript> <release>" >&2; exit 2; }
    builder=$1 release=$2
    case "$builder" in
      kb|typescript) ;;
      *) echo "SERVING_BUILDER must be kb or typescript, not '$builder'" >&2; exit 2 ;;
    esac
    mkdir -p public/serving
    for ext in sqlite json; do
      rm -f "public/serving/catalogue-$release.$ext"
      ln "$work/$builder/catalogue-$release.$ext" "public/serving/catalogue-$release.$ext" 2>/dev/null \
        || cp "$work/$builder/catalogue-$release.$ext" "public/serving/catalogue-$release.$ext"
    done
    python3 - "public/serving/catalogue-$release" "$builder" <<'EOF'
import hashlib, json, sys
stem, builder = sys.argv[1], sys.argv[2]
receipt = json.load(open(stem + ".json", encoding="utf-8"))
digest = hashlib.sha256()
with open(stem + ".sqlite", "rb") as handle:
    for block in iter(lambda: handle.read(1 << 20), b""):
        digest.update(block)
name = stem.rsplit("/", 1)[-1] + ".sqlite"
if receipt["file"] != name or receipt["sha256"] != digest.hexdigest():
    sys.exit(f"{stem}.json does not describe {name} ({receipt['file']}, {receipt['sha256']} against {digest.hexdigest()})")
print(f"Shipping the {builder} builder's {name}, sha256 {receipt['sha256']}")
EOF
    ;;
  compare)
    [ $# -eq 1 ] || { echo "Usage: $0 compare <release>" >&2; exit 2; }
    release=$1
    set +e
    output=$(python3 kb/tools/compare_serving.py --ignore-meta-key generator_sha256 \
      "$work/typescript/catalogue-$release.sqlite" "$work/kb/catalogue-$release.sqlite" 2>&1)
    status=$?
    set -e
    printf '%s\n' "$output"
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
      {
        echo "### Serving comparison ($release)"
        echo ""
        echo '```'
        printf '%s\n' "$output"
        echo '```'
      } >> "$GITHUB_STEP_SUMMARY"
    fi
    if [ "$status" -ne 0 ]; then
      echo "::error::kb/serving.py and scripts/serving/sqlite.ts wrote different files for $release (exit $status); see the job summary."
    fi
    exit "$status"
    ;;
  *)
    echo "Usage: $0 build|select|compare ..." >&2
    exit 2
    ;;
esac
