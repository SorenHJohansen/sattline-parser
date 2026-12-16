#!/bin/bash -eu

# Build and install the project (explicit Python 3.12; dependencies are pinned
# in the ClusterFuzzLite image and the package is installed without resolution).
/usr/local/bin/python3.12 -m pip install --no-deps .

CORPUS_SRC="$SRC/sattline-parser/tests/fixtures/corpus"

# Build fuzzers into $OUT from repo-owned source harnesses only.
for fuzzer in $(find "$SRC/sattline-parser/fuzzing" -name '*_fuzzer.py'); do
  fuzzer_basename=$(basename -s .py "$fuzzer")
  fuzzer_package=${fuzzer_basename}.pkg

  /usr/local/bin/python3.12 -m PyInstaller \
    --distpath "$OUT" \
    --onefile \
    --name "$fuzzer_package" \
    --collect-data=sattline_parser \
    --hidden-import=atheris \
    --hidden-import=sattline_parser.models._ast_model_support \
    "$fuzzer"

  echo "#!/bin/sh
# LLVMFuzzerTestOneInput for fuzzer detection.
this_dir=\$(dirname \"\$0\")
LD_PRELOAD=\$this_dir/sanitizer_with_fuzzer.so \
ASAN_OPTIONS=\$ASAN_OPTIONS:symbolize=1:external_symbolizer_path=\$this_dir/llvm-symbolizer:detect_leaks=0 \
\$this_dir/$fuzzer_package \$@" > "$OUT/$fuzzer_basename"
  chmod +x "$OUT/$fuzzer_basename"

  # Seed each fuzzer with the repository corpus so libFuzzer starts from real
  # SattLine inputs instead of an empty corpus (which yields no coverage and no
  # mutation guidance).
  seed_dir="$OUT/${fuzzer_basename}_seed_corpus"
  mkdir -p "$seed_dir"
  if [ -d "$CORPUS_SRC" ]; then
    while IFS= read -r -d '' src_file; do
      rel_path="${src_file#"$CORPUS_SRC"/}"
      seed_name="${rel_path//\//__}"
      cp "$src_file" "$seed_dir/$seed_name"
    done < <(find "$CORPUS_SRC" -name '*.s' -type f -print0 | sort -z)
    seed_count=$(find "$CORPUS_SRC" -name '*.s' -type f | wc -l)
    actual_count=$(ls -1 "$seed_dir" | wc -l)
    if [ "$seed_count" -ne "$actual_count" ]; then
      echo "ERROR: seed corpus mismatch ($seed_count sources vs $actual_count seeds)" >&2
      exit 1
    fi
  fi
  if ! zip -q -j "$OUT/${fuzzer_basename}_seed_corpus.zip" "$seed_dir"/*.s; then
    echo "ERROR: failed to zip seed corpus for $fuzzer_basename" >&2
    exit 1
  fi
  echo "Seeded $fuzzer_basename with $(ls -1 "$seed_dir" | wc -l) corpus files"
done

# Make python3 resolve to Python 3.12 for any post-build checks
rm -f /usr/local/bin/python3
ln -s /usr/local/bin/python3.12 /usr/local/bin/python3
