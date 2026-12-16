# Corpus Fixtures

Parser regression and fuzz-seeding corpus. All fixtures are SattLine sources
(`.s`), grouped by expected behavior.

Layout:

- `valid/` for fixtures that must parse, transform, and validate with zero
  diagnostics
- `invalid/` for sources that must fail strict validation or fail to parse
  safely (a parse error, never an internal crash)
- `edge_cases/` for high-risk semantics and parser corners that must parse and
  validate with zero diagnostics
- `retired/` for forms whose validation rule was withdrawn. They must parse
  and validate with zero diagnostics, and must never emit the retired code
  named in their header

The semantic fixture directory (`tests/fixtures/semantic/`) holds semantic-fact
sources and is included in the validation manifest and the default fuzz corpus
collection.

Fixtures are read as bytes through the public decoding path
(`parse_source_bytes`, `parse_source_file`, or `decode_source_bytes`), never
through an ad hoc UTF-8 or Latin-1 text fallback, so coded streams, compressed
markers, and Windows-1252 bytes exercise the same decoding as a real file.

The fuzz harness consumes the corpus through `collect_corpus_inputs` and
`run_corpus_regression` in `fuzzing/fuzz_harness.py`. Every fixture is
re-parsed on each regression run, the category expectation is checked, and the
corpus seeds the Atheris fuzz targets.
