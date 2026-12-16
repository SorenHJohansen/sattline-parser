import queue
import struct
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path

import pytest
from lark.exceptions import UnexpectedToken

from fuzzing import fuzz_harness as parser_fuzz_harness
from fuzzing.fuzz_harness import _drain_worker_results, close_default_worker
from sattline_parser._json_types import JsonObject

from .._typing_support import invalid_value
from ._parser_core_test_support import _repo_path


def test_fuzz_harness_timeout_and_default_input_description(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeping_worker = "import time\nimport sys\nwhile True:\n    time.sleep(3600)\n"
    monkeypatch.setattr(parser_fuzz_harness, "_WORKER_SOURCE", sleeping_worker)
    try:
        result = parser_fuzz_harness.fuzz_parse_text("ABC", timeout=0.2)
    finally:
        close_default_worker()

    assert result.input_desc == "text(3 chars)"
    assert result.success is False
    assert isinstance(result.error, parser_fuzz_harness.FuzzTimeoutError)
    assert "timed out" in str(result.error)
    assert result.result is None
    assert 200.0 <= result.duration_ms < 5000.0


def test_fuzz_worker_survives_and_reuses_single_process() -> None:
    worker = parser_fuzz_harness._FuzzWorker()
    try:
        raw1 = worker.parse("garbage", 30.0)
        first_proc = worker._proc
        assert first_proc is not None
        first_pid = first_proc.pid
        raw2 = worker.parse("garbage", 30.0)
        assert raw1.get("ok") is False
        assert raw2.get("ok") is False
        # Same worker process is reused across inputs (no spawn per input).
        assert worker._proc is first_proc
        assert worker._proc is not None
        assert worker._proc.pid == first_pid
    finally:
        worker.close()


def test_fuzz_harness_bounds_worker_write_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeping_worker = "import time\nimport sys\nwhile True:\n    time.sleep(3600)\n"
    monkeypatch.setattr(parser_fuzz_harness, "_WORKER_SOURCE", sleeping_worker)
    try:
        result = parser_fuzz_harness.fuzz_parse_text("x" * 2_000_000, timeout=0.2)
    finally:
        close_default_worker()

    assert result.success is False
    assert isinstance(result.error, parser_fuzz_harness.FuzzTimeoutError)
    assert 200.0 <= result.duration_ms < 5000.0


@pytest.mark.skipif(sys.platform == "win32", reason="Windows spawns the worker synchronously")
def test_fuzz_harness_bounds_worker_startup_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    original_popen = invalid_value(parser_fuzz_harness.subprocess.Popen)

    def slow_popen(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        time.sleep(0.4)
        return original_popen(*args, **kwargs)

    close_default_worker()
    monkeypatch.setattr(parser_fuzz_harness.subprocess, "Popen", slow_popen)
    try:
        result = parser_fuzz_harness.fuzz_parse_text("ABC", timeout=0.05)
    finally:
        monkeypatch.undo()
        close_default_worker()
    assert result.success is False
    assert isinstance(result.error, parser_fuzz_harness.FuzzTimeoutError)
    assert "startup timed out" in str(result.error)


def test_fuzz_parse_text_reuses_the_default_worker_process() -> None:
    close_default_worker()
    try:
        first = parser_fuzz_harness.fuzz_parse_text("garbage", timeout=30.0)
        worker = parser_fuzz_harness._default_worker_handle
        assert worker is not None and worker._proc is not None
        pid = worker._proc.pid
        second = parser_fuzz_harness.fuzz_parse_text("garbage", timeout=30.0)
        assert first.success is False and second.success is False
        assert parser_fuzz_harness._default_worker_handle is worker
        assert worker._proc is not None and worker._proc.pid == pid
    finally:
        close_default_worker()


def test_fuzz_parse_bytes_runs_the_public_byte_entry_point() -> None:
    close_default_worker()
    try:
        source = (
            '"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"\n'
            '"Original file date: ---"\n'
            '"Program date: 2026-04-23-12:00:00.000, name: ByteProbe"\n'
            "BasePicture Invocation\n"
            "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
            "    ) : MODULEDEFINITION DateCode_ 1\n"
            "ModuleDef\n"
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
            "ENDDEF (*BasePicture*);\n"
        )
        result = parser_fuzz_harness.fuzz_parse_bytes(source.encode("cp1252"), input_desc="bytes-probe")
        assert result.success is True
        assert result.result is not None
        assert result.result.root_name == "BasePicture"
        assert result.result.node_count > 0
        invalid = parser_fuzz_harness.fuzz_parse_bytes(b"\x81\x81", input_desc="bad-bytes")
        assert invalid.success is False
        assert isinstance(invalid.error, UnicodeDecodeError)
    finally:
        close_default_worker()


def test_reconstruct_error_resolves_known_and_unknown_classes() -> None:
    token_error = parser_fuzz_harness._reconstruct_error("lark.exceptions.UnexpectedToken", "boom")
    assert isinstance(token_error, UnexpectedToken)
    assert str(token_error) == "boom"
    fallback = parser_fuzz_harness._reconstruct_error("no.such.Cls", "oops")
    assert isinstance(fallback, RuntimeError)
    assert str(fallback) == "oops"
    assert isinstance(parser_fuzz_harness._reconstruct_error("", "msg"), RuntimeError)
    assert isinstance(parser_fuzz_harness._reconstruct_error("OnlyClass", "msg"), RuntimeError)


def test_fuzz_worker_resumes_after_killed_process() -> None:
    worker = parser_fuzz_harness._FuzzWorker()
    try:
        assert worker.parse("garbage", 30.0).get("ok") is False
        if worker._proc is not None:
            worker._proc.kill()
            worker._proc.wait(timeout=5)
        raw = worker.parse("garbage", 30.0)
        assert raw.get("ok") is False
        assert worker._proc is not None  # restarted
    finally:
        worker.close()


def test_fuzz_worker_close_terminates_process_and_reader() -> None:
    worker = parser_fuzz_harness._FuzzWorker()
    proc = worker._proc
    reader = worker._reader
    worker.close()
    assert proc is not None and reader is not None
    assert proc.poll() is not None
    assert reader.is_alive() is False
    assert worker._reader_done.is_set()


def _protocol_error() -> dict[str, object]:
    return {
        "ok": False,
        "error_class": "fuzzing.fuzz_harness.FuzzProtocolError",
        "error_message": "__ignored__",
    }


def test_drain_worker_results_handles_eof_truncation_and_results() -> None:
    # A stream with one valid result then EOF.
    stream = BytesIO(struct.pack(">I", 2) + b"{}")
    results: queue.Queue[JsonObject] = queue.Queue()
    _drain_worker_results(stream, results)
    assert results.get() == {}

    # A stream that advertises 5 bytes but closes after 2 reports protocol failure.
    stream2 = BytesIO(b"\x00\x00\x00\x05ab")
    results2: queue.Queue[JsonObject] = queue.Queue()
    _drain_worker_results(stream2, results2)
    error2 = results2.get()
    assert error2["error_class"] == _protocol_error()["error_class"]
    assert "declared 5 bytes" in str(error2["error_message"])

    # A stream that advertises 5 bytes but writes nothing before EOF.
    stream3 = BytesIO(b"\x00\x00\x00\x05")
    results3: queue.Queue[JsonObject] = queue.Queue()
    _drain_worker_results(stream3, results3)
    error3 = results3.get()
    assert error3["error_class"] == _protocol_error()["error_class"]

    # A truncated header reports protocol failure too.
    stream_header = BytesIO(b"\x00\x00")
    results_header: queue.Queue[JsonObject] = queue.Queue()
    _drain_worker_results(stream_header, results_header)
    error_header = results_header.get()
    assert error_header["error_class"] == _protocol_error()["error_class"]

    # A corrupt payload (invalid JSON) is reported as a protocol failure.
    stream4 = BytesIO(struct.pack(">I", 2) + b"ab")
    results4: queue.Queue[JsonObject] = queue.Queue()
    _drain_worker_results(stream4, results4)
    error4 = results4.get()
    assert error4["error_class"] == _protocol_error()["error_class"]

    # A JSON value that is not an object is a protocol failure.
    stream5 = BytesIO(struct.pack(">I", 2) + b"[]")
    results5: queue.Queue[JsonObject] = queue.Queue()
    _drain_worker_results(stream5, results5)
    error5 = results5.get()
    assert error5["error_class"] == _protocol_error()["error_class"]


def test_fuzz_worker_restarts_when_process_is_gone_or_pipe_breaks() -> None:
    worker = parser_fuzz_harness._FuzzWorker()
    try:
        assert worker.parse("garbage", 30.0).get("ok") is False

        # Closed worker -> next parse respawns and succeeds.
        worker._close()
        raw = worker.parse("garbage", 30.0)
        assert raw.get("ok") is False
        assert worker._proc is not None

        # Broken pipe during write -> restart + WorkerError.
        class _BrokenPipe:
            def write(self, _data: bytes) -> int:
                raise BrokenPipeError()

            def flush(self) -> None:
                pass

        assert worker._proc is not None
        worker._proc.stdin = invalid_value(_BrokenPipe())
        raw2 = worker.parse("garbage", 30.0)
        assert raw2.get("ok") is False
        assert raw2.get("error_class") == "fuzzing.fuzz_harness.WorkerError"
        assert worker._proc is not None
    finally:
        worker.close()


def test_as_float_fallback_for_non_numeric_values() -> None:
    assert parser_fuzz_harness._as_float(3.5) == 3.5
    assert parser_fuzz_harness._as_float("nope") == 0.0


def test_as_summary_accepts_only_complete_payloads() -> None:
    summary = parser_fuzz_harness._as_summary({"root_name": "BasePicture", "node_count": 7})
    assert summary == parser_fuzz_harness.FuzzSummary(root_name="BasePicture", node_count=7)
    assert parser_fuzz_harness._as_summary(None) is None
    assert parser_fuzz_harness._as_summary({}) is None
    assert parser_fuzz_harness._as_summary({"root_name": "BasePicture"}) is None
    assert parser_fuzz_harness._as_summary({"root_name": 1, "node_count": 2}) is None
    assert parser_fuzz_harness._as_summary({"root_name": "BasePicture", "node_count": "2"}) is None


def test_reconstruct_error_non_exception_class_falls_back_to_runtime_error() -> None:
    error = parser_fuzz_harness._reconstruct_error("builtins.int", "not an exception")
    assert isinstance(error, RuntimeError)


def test_run_random_fuzz_without_explicit_seed() -> None:
    results = parser_fuzz_harness.run_random_fuzz(rounds=3, text_length=20)
    assert len(results) == 3


def test_fuzz_harness_collect_corpus_inputs_reads_bytes_and_uses_semantic_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    semantic_dir = tmp_path / "semantic"
    semantic_dir.mkdir()
    good_file = semantic_dir / "good.s"
    good_file.write_bytes(b"good\x81")
    byte_file = tmp_path / "invalid"
    byte_file.mkdir()
    (byte_file / "bad.s").write_bytes(b"bad")

    original_read_bytes = Path.read_bytes

    def fake_read_bytes(path: Path) -> bytes:
        if path == good_file:
            raise OSError("unreadable")
        return original_read_bytes(path)

    monkeypatch.setattr(parser_fuzz_harness, "CORPUS_DIR", tmp_path)
    monkeypatch.setattr(Path, "read_bytes", fake_read_bytes)
    with pytest.raises(OSError, match="unreadable"):
        parser_fuzz_harness.collect_corpus_inputs(
            None,
            include_valid=False,
            include_invalid=True,
            include_edge_cases=False,
            include_retired=False,
            include_semantic=True,
        )

    monkeypatch.setattr(Path, "read_bytes", original_read_bytes)
    inputs = parser_fuzz_harness.collect_corpus_inputs(
        None,
        include_valid=False,
        include_invalid=True,
        include_edge_cases=False,
        include_retired=False,
        include_semantic=True,
    )
    assert inputs == [(str(byte_file / "bad.s"), b"bad"), (str(good_file), b"good\x81")]


def test_default_corpus_collection_covers_retired_and_semantic_fixtures() -> None:
    inputs = parser_fuzz_harness.collect_corpus_inputs()
    paths = {Path(path) for path, _ in inputs}
    assert all(isinstance(content, bytes) for _, content in inputs)
    assert any(path.parent.name == "retired" for path in paths)
    assert any(path.parent.name == "semantic" for path in paths)
    assert any(path.parent.name == "valid" for path in paths)
    assert any(path.parent.name == "invalid" for path in paths)
    assert any(path.parent.name == "edge_cases" for path in paths)
    categories = {parser_fuzz_harness.fixture_category(path) for path in paths}
    assert categories == {"valid", "invalid", "edge_cases", "retired", "semantic"}


def test_structured_generator_is_deterministic_and_grammar_aware() -> None:
    first = parser_fuzz_harness.generate_structured_program(seed=11)
    second = parser_fuzz_harness.generate_structured_program(seed=11)
    other = parser_fuzz_harness.generate_structured_program(seed=12)
    assert first == second
    assert first != other
    assert '"Syntax version' in first
    assert "BasePicture Invocation" in first
    assert "ModuleCode" in first
    result = parser_fuzz_harness.fuzz_parse_text(first, input_desc="structured", timeout=30.0)
    assert result.error is None or parser_fuzz_harness._is_expected_parse_error(result.error)


def test_fuzz_harness_lives_outside_the_parser_package() -> None:
    package_root = _repo_path("src", "sattline_parser")

    assert not (package_root / "fuzz_harness.py").exists()
    assert not (package_root / "parser_fuzzer.py").exists()
    assert not (package_root / "decode_fuzzer.py").exists()
    assert _repo_path("fuzzing", "fuzz_harness.py").is_file()
