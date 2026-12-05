"""Local C/C++ symbol index built from tree-sitter byte ranges, never brace regexes.

This is a syntactic index, not a C++ type checker or preprocessor. Files with
parser errors remain inspectable but cannot be patched. Cache entries are keyed
by path and exact UTF-8 SHA256; returned dictionaries do not expose cache state.
"""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
import hashlib
import json
from pathlib import PurePosixPath
import re
import threading

from tree_sitter import Language, Parser
import tree_sitter_cpp
import tree_sitter_c

from .workspace import MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, WINDOWS_RESERVED

SOURCE_SUFFIXES = {".ino", ".h", ".hpp", ".c", ".cpp"}
IDENTIFIERS = {"identifier", "field_identifier", "type_identifier", "namespace_identifier"}
DECLARATIONS = {"declaration", "field_declaration", "type_definition", "alias_declaration",
                "using_declaration", "namespace_alias_definition", "static_assert_declaration"}
CONTAINERS = {"class_specifier", "struct_specifier", "union_specifier", "namespace_definition"}


class IndexError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def sha256(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def validate_path(path, *, source_only=False):
    if not isinstance(path, str) or len(path) > 240 or "\\" in path:
        raise IndexError("invalid_path", "Use an existing relative main/ project path.")
    pieces = path.split("/")
    if len(pieces) < 2 or pieces[0] != "main":
        raise IndexError("invalid_path", "Only main/ project files can be indexed or edited.")
    for part in pieces[1:]:
        if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) or part.endswith(".") or
                part.split(".")[0].upper() in WINDOWS_RESERVED):
            raise IndexError("invalid_path", "Unsafe project path component.")
    suffix = PurePosixPath(path).suffix.lower()
    if (suffix not in SOURCE_SUFFIXES | {".txt", ".md"} and path != "main/regression.json") or (source_only and suffix not in SOURCE_SUFFIXES):
        raise IndexError("invalid_path", "Unsupported project file type.")
    if suffix == ".ino" and len(pieces) != 2:
        raise IndexError("invalid_path", "Arduino .ino tabs must be in the sketch root.")
    if suffix in SOURCE_SUFFIXES - {".ino"} and len(pieces) > 2 and pieces[1] != "src":
        raise IndexError("invalid_path", "Nested C/C++ files must be under main/src/.")
    return path


def validate_files(files):
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise IndexError("file_limit", "Expected at most 64 project files.")
    total, folded = 0, set()
    for path, text in files.items():
        validate_path(path)
        if path.casefold() in folded:
            raise IndexError("duplicate_path", "Case-insensitive duplicate project path.")
        folded.add(path.casefold())
        if not isinstance(text, str) or "\0" in text:
            raise IndexError("invalid_content", "Only UTF-8 text without NUL is supported.")
        length = len(text.encode("utf-8"))
        if length > MAX_FILE_BYTES:
            raise IndexError("file_limit", "A project file exceeds 256 KiB.")
        total += length
    if total > MAX_TOTAL_BYTES:
        raise IndexError("project_limit", "Project files exceed 2 MB.")


def normalized_signature(signature):
    return " ".join(signature.split())


class CodeIndex:
    def __init__(self, *, max_cache_bytes=8 * 1024 * 1024, max_cache_entries=128):
        self.language = Language(tree_sitter_cpp.language())
        self.parser = Parser(self.language)
        self.c_parser = Parser(Language(tree_sitter_c.language()))
        self.lock = threading.RLock()
        self.cache = OrderedDict()
        self.max_cache_bytes = max_cache_bytes
        self.max_cache_entries = max_cache_entries
        self.cache_bytes = 0
        self.parse_count = 0

    def _parse_file(self, path, text, *, c_language=False):
        data = text.encode("utf-8")
        tree = (self.c_parser if c_language else self.parser).parse(data)
        self.parse_count += 1
        errors, blocks, identities = [], [], {}

        def value(node):
            return data[node.start_byte:node.end_byte].decode("utf-8") if node else ""

        def declaration_name(node):
            if node is None:
                return ""
            if node.type in IDENTIFIERS | {"qualified_identifier", "destructor_name", "operator_name", "template_function", "template_method"}:
                return value(node)
            child = node.child_by_field_name("declarator") or node.child_by_field_name("name")
            return declaration_name(child) if child else ""

        def leading_comment(node):
            found, start = [], node.start_byte
            previous = node.prev_named_sibling
            while previous and previous.type == "comment" and len(found) < 3:
                gap = data[previous.end_byte:start]
                if gap.strip() or gap.count(b"\n") > 2:
                    break
                found.append(value(previous))
                start, previous = previous.start_byte, previous.prev_named_sibling
            return "\n".join(reversed(found))[-1200:]

        def emit(node, kind, scope, *, span=None, editable=True, name=None):
            span = span or node
            body = node.child_by_field_name("body")
            signature_end = body.start_byte if body else node.end_byte
            signature = data[span.start_byte:signature_end].decode("utf-8").strip()
            declarators = node.children_by_field_name("declarator")
            names = [declaration_name(child) for child in declarators]
            if name is None:
                name = next((item for item in names if item), "") or value(node.child_by_field_name("name"))
            if not name:
                name = value(node.child_by_field_name("path")) or signature.split("\n", 1)[0][:120]
            names = sorted(set(item for item in names if item) | {name, name.split("::")[-1]})
            scope_name = "::".join(scope)
            qualified = (name.removeprefix("::") if name.startswith("::") else
                         name if not scope_name or name.startswith(scope_name + "::") else scope_name + "::" + name)
            # Function overloads need their signature; variable/macro IDs remain
            # stable when only an initializer or macro value changes.
            declarator_stack = list(declarators)
            has_function_declarator = False
            while declarator_stack:
                declarator_node = declarator_stack.pop()
                has_function_declarator |= declarator_node.type == "function_declarator"
                declarator_stack.extend(declarator_node.named_children)
            identity_signature = normalized_signature(signature) if kind == "function" or has_function_declarator else ""
            identity = "|".join((path, kind, qualified, identity_signature))
            occurrence = identities.get(identity, 0)
            identities[identity] = occurrence + 1
            block_id = "b_" + sha256(identity + "|" + str(occurrence))[:20]
            references, stack = set(), [node]
            while stack:
                current = stack.pop()
                if current.type in IDENTIFIERS:
                    references.add(value(current))
                stack.extend(current.named_children)
            block_text = data[span.start_byte:span.end_byte].decode("utf-8")
            blocks.append({"id": block_id, "block_id": block_id, "path": path, "kind": kind,
                           "name": name, "names": names, "qualified_name": qualified,
                           "signature": signature, "scope": "::".join(scope),
                           "start_byte": span.start_byte, "end_byte": span.end_byte,
                           "start_line": span.start_point.row + 1, "end_line": span.end_point.row + 1,
                           "text": block_text, "sha256": sha256(block_text),
                           "identifiers": sorted(references), "comment": leading_comment(span),
                           "function_declaration": kind == "declaration" and has_function_declarator,
                           "editable": editable and not tree.root_node.has_error and not span.has_error,
                           "has_error": span.has_error})

        def walk(node, scope=(), template_span=None):
            if node.type == "function_definition":
                emit(node, "function", scope, span=template_span)
                return  # Function-local declarations belong to this exact block.
            if node.type == "template_declaration":
                children = [child for child in node.named_children if child.type != "template_parameter_list"]
                for child in children:
                    walk(child, scope, template_span or node)
                return
            if node.type in CONTAINERS:
                name = value(node.child_by_field_name("name")) or "<anonymous>"
                emit(node, "namespace" if node.type == "namespace_definition" else "type", scope,
                     span=template_span, editable=False, name=name)
                body = node.child_by_field_name("body")
                if body:
                    for child in body.named_children:
                        walk(child, (*scope, name))
                return
            if node.type in DECLARATIONS:
                # A named class/struct container must not overlap its method edits.
                containers = [child for child in node.named_children if child.type in CONTAINERS]
                if containers:
                    for child in containers:
                        walk(child, scope, template_span)
                else:
                    emit(node, "declaration", scope, span=template_span)
                return
            if node.type in {"preproc_include", "preproc_def", "preproc_function_def", "enum_specifier"}:
                emit(node, "include" if node.type == "preproc_include" else "macro" if node.type.startswith("preproc_") else "enum",
                     scope, span=template_span)
                return
            # Walk namespace/preprocessor/linkage wrappers, never arbitrary bodies.
            if node.type in {"translation_unit", "declaration_list", "field_declaration_list", "linkage_specification"} or node.type.startswith("preproc_"):
                for child in node.named_children:
                    walk(child, scope)

        pending = [tree.root_node]
        while pending and len(errors) < 12:
            node = pending.pop()
            if node.type == "ERROR" or node.is_missing:
                errors.append({"type": node.type, "missing": node.is_missing,
                               "start_byte": node.start_byte, "end_byte": node.end_byte,
                               "line": node.start_point.row + 1})
            if node.has_error:
                pending.extend(reversed(node.children))
        walk(tree.root_node)
        return {"sha256": sha256(data), "bytes": len(data), "parse_valid": not tree.root_node.has_error,
                "errors": errors, "source": True}, blocks

    def build(self, files):
        validate_files(files)
        c_language = "main/main.c" in files
        result = {"files": {}, "blocks": [], "valid": True, "parser": "tree-sitter-c" if c_language else "tree-sitter-cpp"}
        with self.lock:
            for path, text in sorted(files.items()):
                file_hash = sha256(text)
                if PurePosixPath(path).suffix.lower() not in SOURCE_SUFFIXES:
                    result["files"][path] = {"sha256": file_hash, "bytes": len(text.encode("utf-8")),
                                             "source": False, "parse_valid": True, "errors": []}
                    continue
                key = (path, file_hash, c_language)
                if key not in self.cache:
                    parsed = self._parse_file(path, text, c_language=c_language)
                    # Account for symbol metadata/text copies, not only input bytes.
                    size = len(json.dumps(parsed, ensure_ascii=False).encode("utf-8"))
                    self.cache[key] = (size, parsed)
                    self.cache_bytes += size
                    while self.cache and (self.cache_bytes > self.max_cache_bytes or len(self.cache) > self.max_cache_entries):
                        _, (removed_size, _) = self.cache.popitem(last=False)
                        self.cache_bytes -= removed_size
                else:
                    _, parsed = self.cache[key]
                    self.cache.move_to_end(key)
                metadata, blocks = deepcopy(parsed)
                result["files"][path] = metadata
                result["blocks"].extend(blocks)
                result["valid"] = result["valid"] and metadata["parse_valid"]
        return result

    @staticmethod
    def compact_catalog(blocks, *, max_chars=5000):
        lines, size = [], 0
        for block in blocks:
            line = f"{block['id']} | {block['path']}:{block['start_line']} | {block['kind']} | {block['qualified_name']} | {normalized_signature(block['signature'])[:200]}"
            if size + len(line) + 1 > max_chars:
                break
            lines.append(line)
            size += len(line) + 1
        return "\n".join(lines)

    def retrieve(self, index, prompt, *, max_chars=9000, max_blocks=8, block_ids=None, paths=None):
        if not isinstance(prompt, str) or max_chars < 1 or max_blocks < 1:
            raise IndexError("invalid_query", "A text query and positive retrieval limits are required.")
        all_blocks = index["blocks"]
        by_id = {block["id"]: block for block in all_blocks}
        diagnostics, ambiguous = [], False
        paths = set(paths or [])
        if paths - set(index["files"]):
            raise IndexError("unknown_path", "Requested retrieval path does not exist in the index.")
        candidates = [block for block in all_blocks if block["editable"] and (not paths or block["path"] in paths)]
        if block_ids is not None:
            requested = list(block_ids)
            if any(block_id not in by_id or not by_id[block_id]["editable"] for block_id in requested):
                raise IndexError("unknown_block", "Requested editable block does not exist or cannot be parsed safely.")
            ranked = [by_id[block_id] for block_id in dict.fromkeys(requested)]
            if paths and any(block["path"] not in paths for block in ranked):
                raise IndexError("scope_conflict", "Explicit block is outside requested paths.")
        else:
            def mentioned(name):
                return bool(name and re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", prompt))
            qualified = [block for block in candidates if "::" in block["qualified_name"] and mentioned(block["qualified_name"])]
            named = qualified or [block for block in candidates if any(mentioned(name) for name in block["names"])]
            named_functions = [block for block in named if block["kind"] == "function"]
            groups = {}
            for block in named_functions:
                groups.setdefault(block["name"].split("::")[-1], []).append(block)
            for name, group in groups.items():
                if len(group) > 1 and (len({block["qualified_name"] for block in group}) < len(group) or
                                      not all(mentioned(block["qualified_name"]) and "::" in block["qualified_name"] for block in group)):
                    ambiguous = True
                    diagnostics.append(f"Ambiguous function '{name}'; select a full block ID or qualified name and file.")
            tokens = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[가-힣]+", prompt.lower()))
            def score(block):
                source = (block["qualified_name"] + " " + block["comment"] + " " + block["text"]).lower()
                return (1000 if block in named else 0) + (100 if block["path"] in prompt else 0) + sum(min(source.count(token), 3) for token in tokens if len(token) > 1)
            ranked = sorted(candidates, key=lambda block: (-score(block), block["path"], block["start_byte"]))
            ranked = [block for block in ranked if score(block) > 0]
            explicit_calls = re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)*)\s*\(\s*\)", prompt)
            if not named and explicit_calls:
                ranked = []
                diagnostics.append("No indexed function matches the explicitly named target: " + ", ".join(explicit_calls))
            if not ranked:
                diagnostics.append("No editable target selected. Specify an indexed function name or block ID.")
            if ambiguous:
                ranked = []
            elif named:
                ranked = named

        editable, references, chunks, used = [], [], [], 0
        def add_context(block, mode):
            nonlocal used
            text = f"{mode} BLOCK {block['id']} | {block['path']} | {block['qualified_name']}\n"
            if block["comment"]:
                text += "COMMENT: " + block["comment"] + "\n"
            text += block["text"] + "\n"
            if used + len(text) > max_chars:
                return False
            chunks.append(text)
            used += len(text)
            return True
        if len(ranked) > max_blocks:
            diagnostics.append("The target count exceeds max_blocks; select a smaller explicit editing scope.")
        missing_explicit = len(ranked) > max_blocks
        for block in ranked[:max_blocks]:
            if add_context(block, "EDITABLE"):
                editable.append(block)
            else:
                diagnostics.append(f"Target {block['id']} is too large for the retrieval budget; it was not partially exposed for editing.")
                missing_explicit = True
        if missing_explicit and (block_ids is not None or named):
            editable, chunks, used = [], [], 0
            diagnostics.append("The explicit editing scope does not fit. No partial subset was authorized.")
        reference_names = {name for block in editable for name in block["identifiers"]}
        selected_ids = {block["id"] for block in editable}
        selected_paths = {block["path"] for block in editable}
        dependencies = [block for block in all_blocks if block["id"] not in selected_ids and block["kind"] != "namespace" and
                        not block["has_error"] and index["files"][block["path"]]["parse_valid"] and
                        (reference_names.intersection(block["names"]) or
                         (block["kind"] == "include" and block["path"] in selected_paths))]
        for block in sorted(dependencies, key=lambda item: (item["path"] not in selected_paths, item["kind"] == "function", item["path"], item["start_byte"])):
            if add_context(block, "READ-ONLY REFERENCE"):
                references.append(block)
        return {"editable_blocks": editable, "reference_blocks": references,
                "allowed_block_ids": [block["id"] for block in editable],
                "catalog": self.compact_catalog([*editable, *references]), "context": "\n".join(chunks),
                "ambiguous": ambiguous, "diagnostics": diagnostics}
