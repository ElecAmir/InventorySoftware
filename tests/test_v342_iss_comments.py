# -*- coding: utf-8 -*-
"""v3.4.2 -- InventoryProject.iss [Code]: nested-brace comment bug.

Third live bug in 3.4.2, found when ISCC 7.1.1 compiled the .iss:
"Compiling [Code] section" aborted with: Error on line 377,
Column 38: 'BEGIN' expected.

Root cause: the Program Files guard comment (old lines 369-381) was a
Pascal { ... } block comment that CONTAINED Inno constants in braces
-- {pf}, {pf64}, {commonpf64} etc. Pascal { } comments do NOT nest,
so the } of {pf} on line 377 closed the comment early and the rest
of the comment text was parsed as code. Fix: the whole block is now
// line comments, same text.

What these tests pin down (mini-parser over the [Code] section,
tracking strings, { } comments, (* *) comments and // comments):
  - no { } comment in [Code] contains a nested { (any { inside a
    brace-comment body means the comment is cut short at the next }
    or leaves a stray } behind -- either way ISCC chokes);
  - no stray } appears in code state, no unterminated string or
    comment, and the parser ends in code state;
  - begin/end are balanced (15/15, as measured on the fixed file);
  - the guard comment itself is // lines, not a { } block;
  - the same parser run against the ORIGINAL { } guard comment
    (rebuilt from the current // text) flags it -- proof it catches
    the bug.
"""

import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
ISS = os.path.join(ROOT, "tools", "build", "InventoryProject.iss")


def code_section():
    lines = open(ISS, encoding="utf-8").read().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == "[Code]")
    end = next((i for i in range(start + 1, len(lines))
                if re.match(r"^\[.*\]", lines[i].strip())), len(lines))
    return lines, start, end


def parse_code_section(text):
    """Mini-parser for the Inno Pascal Script [Code] section.

    Returns (problems, begin_count, end_count, final_state).
    problems: [(kind, snippet)] where kind is one of:
      'nested-brace'      -- a { inside a { } comment body;
      'stray-close-brace' -- a } in code state (no comment open);
      'unterminated'      -- EOF inside a string or a comment.
    begin/end count whole-word begin/end keywords in code state only.
    """
    problems = []
    begin = endc = 0
    state = "code"
    comment_start = None
    i, n = 0, len(text)
    while i < n:
        if state == "code":
            if text.startswith("//", i):
                state = "slash"
                i += 2
                continue
            if text[i] == "{":
                state = "brace"
                comment_start = i
                i += 1
                continue
            if text.startswith("(*", i):
                state = "paren"
                comment_start = i
                i += 2
                continue
            if text[i] == "'":
                state = "string"
                i += 1
                continue
            if text[i] == "}":
                problems.append(("stray-close-brace",
                                 text[max(0, i - 40):i + 40]))
                i += 1
                continue
            m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", text[i:])
            if m:
                word = m.group(0).lower()
                if word == "begin":
                    begin += 1
                elif word == "end":
                    endc += 1
                i += len(m.group(0))
                continue
            i += 1
        elif state == "string":
            # '' is an escaped quote inside a Pascal string.
            if text.startswith("''", i):
                i += 2
                continue
            if text[i] == "'":
                state = "code"
            i += 1
        elif state == "slash":
            if text[i] == "\n":
                state = "code"
            i += 1
        elif state == "brace":
            if text[i] == "{":
                # A { inside a { } comment body: the comment does not
                # nest, so the next } ends it early (or a stray } is
                # left behind) -- exactly the 3.4.2 guard-comment bug.
                problems.append(("nested-brace",
                                 text[comment_start:i + 1][:80]))
            elif text[i] == "}":
                state = "code"
            i += 1
        elif state == "paren":
            if text.startswith("*)", i):
                state = "code"
                i += 2
                continue
            i += 1
    if state != "code":
        problems.append(("unterminated",
                         "EOF in state %r at %.60r" % (state, text[-60:])))
    return problems, begin, endc, state


def _code_text():
    lines, start, end = code_section()
    return "\n".join(lines[start + 1:end])


# ---------------------------------------------------------------------------
# The fixed file
# ---------------------------------------------------------------------------

def test_code_section_has_no_nested_brace_comments():
    problems, _begin, _end, state = parse_code_section(_code_text())
    assert problems == [], problems
    assert state == "code", state


def test_code_section_begin_end_balanced():
    _problems, begin, endc, _state = parse_code_section(_code_text())
    # The exact count changes with every function; balance is the point.
    assert begin == endc, (begin, endc)


def test_guard_comment_uses_slash_slash_lines():
    lines, _start, _end = code_section()
    guard = [i for i, ln in enumerate(lines)
             if "Program Files guard" in ln]
    assert len(guard) == 1, guard
    first = guard[0]
    # The whole guard block is // lines: the header line plus the 12
    # continuation lines, all starting with //.
    block = lines[first:first + 13]
    assert len(block) == 13, block
    for ln in block:
        assert ln.lstrip().startswith("//"), ln
    # ... and the brace constants inside it are plain // text now.
    joined = "\n".join(block)
    for const in ("{pf}", "{pf64}", "{commonpf64}",
                  "{commonpf}", "{commonpf32}"):
        assert const in joined, const


def test_no_brace_comment_in_code_section_mentions_program_files_guard():
    # The guard text must not live inside any { } comment anywhere.
    problems, _b, _e, _s = parse_code_section(_code_text())
    assert problems == []
    assert "{ Program Files guard" not in _code_text()
    assert "{Program Files guard" not in _code_text()


# ---------------------------------------------------------------------------
# Proof the parser catches the original bug
# ---------------------------------------------------------------------------

def test_parser_catches_the_original_brace_comment():
    # Rebuild the ORIGINAL { } guard comment from the current //
    # text (same words, only the comment style differs) and put it
    # back where the // block is: the parser must flag it.
    lines, start, end = code_section()
    guard = next(i for i, ln in enumerate(lines)
                 if "Program Files guard" in ln)
    stripped = [ln.lstrip()[3:] for ln in lines[guard:guard + 13]]
    original_comment = "{ " + "\n  ".join(stripped) + " }"
    assert "{pf}" in original_comment  # the bug trigger is in there
    rebuilt = lines[:]
    rebuilt[guard:guard + 13] = original_comment.splitlines()
    problems, _b, _e, _s = parse_code_section(
        "\n".join(rebuilt[start + 1:end]))
    kinds = [kind for kind, _ in problems]
    assert "nested-brace" in kinds, problems
    assert len(problems) >= 1, problems
