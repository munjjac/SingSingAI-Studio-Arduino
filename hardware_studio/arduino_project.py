"""Arduino edition defaults, using the existing supported board profiles."""
import re

from tree_sitter import Language, Parser
import tree_sitter_cpp

from .boards import get_board
from .idf_codegen import validate_comment_language


def initial_arduino_code(language="ko"):
    validate_comment_language(language)
    setup = "전원을 켜거나 리셋할 때 한 번 실행합니다." if language == "ko" else "Runs once after power-on or reset."
    loop = "반복할 동작을 이곳에 작성합니다." if language == "ko" else "Add repeating behavior here."
    return f"void setup() {{\n  // {setup}\n\n}}\n\nvoid loop() {{\n  // {loop}\n\n}}\n"


def board_fqbn(project):
    return get_board(project)["fqbn"]


def compact_sketch_spacing(source):
    """Drop leading empty lines and keep one separator between generated code groups."""
    data = source.encode("utf-8")
    blanks = re.compile(rb"(?m)^(?:[ \t]*\r?\n)+")
    tree = None

    def compact(match):
        nonlocal tree
        run = match.group()
        if match.start() == 0:
            return b""
        if run.count(b"\n") == 1:
            return run
        # A physical blank line inside a C++ raw string or comment is content.
        if tree is None:
            tree = Parser(Language(tree_sitter_cpp.language())).parse(data)
        node = tree.root_node.descendant_for_byte_range(match.start(), match.start() + 1)
        while node:
            if node.type in ("raw_string_literal", "string_literal", "comment", "preproc_arg"):
                return run
            node = node.parent
        return run[:run.index(b"\n") + 1].lstrip(b" \t")

    return blanks.sub(compact, data).decode("utf-8")
