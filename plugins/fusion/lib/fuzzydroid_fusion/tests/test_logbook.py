"""Tests for fuzzydroid_fusion._logbook."""
import io

from fuzzydroid_fusion import _logbook as fd_log


class TestLogger:
    def test_info_prints_plugin_prefix(self):
        buf = io.StringIO()
        log = fd_log.Logger("fusion", stream=buf)
        log.info("hello")
        output = buf.getvalue()
        assert "[fusion]" in output
        assert "hello" in output

    def test_error_includes_severity(self):
        buf = io.StringIO()
        log = fd_log.Logger("fusion", stream=buf)
        log.error("something broke")
        output = buf.getvalue()
        assert "ERROR" in output
        assert "something broke" in output

    def test_success_includes_check_mark(self):
        buf = io.StringIO()
        log = fd_log.Logger("fusion", stream=buf)
        log.success("done")
        assert "✅" in buf.getvalue()

    def test_warning_includes_warn_marker(self):
        buf = io.StringIO()
        log = fd_log.Logger("fusion", stream=buf)
        log.warning("watch out")
        assert "⚠" in buf.getvalue()

    def test_multiple_calls_each_emit_newline(self):
        buf = io.StringIO()
        log = fd_log.Logger("fusion", stream=buf)
        log.info("one")
        log.info("two")
        lines = buf.getvalue().splitlines()
        assert len(lines) == 2

    def test_plugin_prefix_uses_given_name(self):
        buf = io.StringIO()
        log = fd_log.Logger("rviz", stream=buf)
        log.info("hi")
        assert "[rviz]" in buf.getvalue()

    def test_default_stream_is_stdout(self):
        log = fd_log.Logger("fusion")
        import sys
        assert log.stream is sys.stdout


class TestUtf8Output:
    """Output piped on Windows defaults to cp1252, which has no ✅ or ❌."""

    def test_a_legacy_code_page_stream_writes_utf8(self, monkeypatch):
        import io
        import sys

        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
        fd_log.utf8_output()
        fd_log.Logger("fusion").success("ready")
        print("| state file | ❌ | missing |")
        out.flush()
        assert raw.getvalue().decode("utf-8") == "[fusion] ✅ ready\n| state file | ❌ | missing |\n"

    def test_a_utf8_stream_is_left_alone(self, monkeypatch):
        import io
        import sys

        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
        monkeypatch.setattr(sys, "stdout", out)
        fd_log.utf8_output()
        assert sys.stdout is out and out.errors == "strict"
