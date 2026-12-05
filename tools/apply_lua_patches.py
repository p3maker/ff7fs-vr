"""Pure-Python deterministic unified diff generator and applier for Lua mods.

Zero external dependencies (does not require git.exe or patch.exe on Windows).
Strictly preserves CRLF line endings and validates exact context lines with
zero fuzz so patches fail fast if applied against an unexpected game version.
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def make_unified_patch(
    orig_bytes: bytes,
    mod_bytes: bytes,
    rel_posix: str,
    context_lines: int = 3,
) -> bytes:
    """Generate a deterministic CRLF-preserving unified diff from orig -> mod."""
    orig_text = orig_bytes.decode("utf-8")
    mod_text = mod_bytes.decode("utf-8")
    # Normalize mod_text EOLs to match orig_text so diffs stay minimal even if an editor saved LF
    if "\r\n" in orig_text:
        mod_text = mod_text.replace("\r\n", "\n").replace("\n", "\r\n")
    orig_lines = orig_text.splitlines(keepends=True)
    mod_lines = mod_text.splitlines(keepends=True)

    diff_iter = difflib.unified_diff(
        orig_lines,
        mod_lines,
        fromfile=f"a/{rel_posix}",
        tofile=f"b/{rel_posix}",
        n=context_lines,
    )
    out: list[str] = []
    for line in diff_iter:
        if line.startswith(("--- ", "+++ ", "@@ ")) and not line.endswith(("\n", "\r\n")):
            line += "\r\n"
        elif line.startswith(("--- ", "+++ ", "@@ ")) and line.endswith("\n") and not line.endswith("\r\n"):
            line = line[:-1] + "\r\n"
        out.append(line)
    # Handle files missing trailing newline explicitly
    if out and not out[-1].endswith(("\n", "\r\n")):
        out[-1] += "\r\n"
    return "".join(out).encode("utf-8")


def _strip_eol(s: str) -> str:
    if s.endswith("\r\n"):
        return s[:-2]
    if s.endswith("\n"):
        return s[:-1]
    return s


def apply_unified_patch(orig_bytes: bytes, patch_bytes: bytes, label: str = "<patch>") -> bytes:
    """Apply a unified diff strictly (0 fuzz) to orig_bytes, preserving original EOL style."""
    orig_text = orig_bytes.decode("utf-8")
    patch_text = patch_bytes.decode("utf-8")
    orig_lines = orig_text.splitlines(keepends=True)
    patch_lines = patch_text.splitlines(keepends=True)

    # Detect target file EOL convention (Lua 1.0.28 scripts use CRLF)
    default_eol = "\r\n" if "\r\n" in orig_text else "\n"
    orig_had_trailing_eol = orig_text.endswith(("\n", "\r\n"))

    # Parse hunks
    hunks: list[tuple[int, int, int, int, list[tuple[str, str]]]] = []
    i = 0
    while i < len(patch_lines):
        line = patch_lines[i]
        m = HUNK_RE.match(line)
        if not m:
            i += 1
            continue
        old_start = int(m.group(1))
        old_count = int(m.group(2)) if m.group(2) is not None else 1
        new_start = int(m.group(3))
        new_count = int(m.group(4)) if m.group(4) is not None else 1
        i += 1
        ops: list[tuple[str, str]] = []
        seen_old = 0
        seen_new = 0
        while i < len(patch_lines) and (seen_old < old_count or seen_new < new_count):
            hline = patch_lines[i]
            if hline.startswith("\\ No newline at end of file"):
                # Mark previous op as having no trailing EOL
                if ops:
                    tag, content = ops[-1]
                    ops[-1] = (tag, _strip_eol(content))
                i += 1
                continue
            tag = hline[:1]
            body = hline[1:]
            if tag == " ":
                seen_old += 1
                seen_new += 1
            elif tag == "-":
                seen_old += 1
            elif tag == "+":
                seen_new += 1
            else:
                raise ValueError(f"Unexpected hunk line prefix {tag!r} in {label} at patch line {i + 1}")
            ops.append((tag, body))
            i += 1
        # Consume trailing "\ No newline at end of file" if present right after last hunk line
        if i < len(patch_lines) and patch_lines[i].startswith("\\ No newline at end of file"):
            if ops:
                tag, content = ops[-1]
                ops[-1] = (tag, _strip_eol(content))
            i += 1
        hunks.append((old_start, old_count, new_start, new_count, ops))

    if not hunks:
        raise ValueError(f"No hunks found in patch {label}")

    result: list[str] = []
    orig_idx = 0  # 0-based index into orig_lines

    for h_idx, (old_start, old_count, _new_start, _new_count, ops) in enumerate(hunks, start=1):
        target_idx = (old_start - 1) if old_count > 0 else old_start
        if target_idx < orig_idx or target_idx > len(orig_lines):
            raise ValueError(
                f"Hunk #{h_idx} out of range in {label}: expected line {old_start}, cursor at {orig_idx + 1}"
            )
        # Copy untouched lines before hunk
        result.extend(orig_lines[orig_idx:target_idx])
        orig_idx = target_idx

        for tag, body in ops:
            if tag in (" ", "-"):
                if orig_idx >= len(orig_lines):
                    raise ValueError(f"Hunk #{h_idx} in {label}: unexpected EOF while matching context")
                actual = orig_lines[orig_idx]
                if _strip_eol(actual) != _strip_eol(body):
                    raise ValueError(
                        f"Hunk #{h_idx} context mismatch in {label} at line {orig_idx + 1}:\n"
                        f"  expected: {_strip_eol(body)!r}\n"
                        f"  actual  : {_strip_eol(actual)!r}"
                    )
                if tag == " ":
                    result.append(actual)
                orig_idx += 1
            elif tag == "+":
                # Normalize added line's EOL to match the target script's EOL style
                if body.endswith("\r\n") or body.endswith("\n"):
                    result.append(_strip_eol(body) + default_eol)
                else:
                    result.append(body)

    # Copy remaining lines after last hunk
    result.extend(orig_lines[orig_idx:])
    out_text = "".join(result)

    # If the original file lacked a trailing newline and the final hunk didn't add one at EOF,
    # keep exact fidelity; if diff already matched EOF lines accurately, out_text is exact.
    if not orig_had_trailing_eol and out_text.endswith(default_eol) and orig_idx == len(orig_lines):
        # Only strip if the last hunk didn't replace the final line with a newline-terminated line
        pass
    return out_text.encode("utf-8")


def apply_patch_file(orig_bytes: bytes, patch_path: Path) -> bytes:
    return apply_unified_patch(orig_bytes, patch_path.read_bytes(), label=patch_path.name)
