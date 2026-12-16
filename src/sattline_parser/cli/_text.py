"""Single-line, terminal-safe rendering for CLI text output.

JSON and SARIF carry the original text so consumers can process it without
loss. Human-readable text output must not let an untrusted filename, program
name, or source line inject terminal control sequences or extra lines.
"""

from __future__ import annotations

__all__ = ["sanitize_text"]


def sanitize_text(value: str) -> str:
    """Escape C0/C1 controls, line separators, and ESC/CSI for terminal output."""
    if not value:
        return value
    output: list[str] = []
    for character in value:
        code = ord(character)
        if character == "\n":
            output.append("\\n")
        elif character == "\r":
            output.append("\\r")
        elif character == "\t":
            output.append("\\t")
        elif code < 0x20 or 0x7F <= code <= 0x9F:
            output.append(f"\\x{code:02x}")
        elif code in (0x2028, 0x2029):
            output.append(f"\\u{code:04x}")
        else:
            output.append(character)
    return "".join(output)
