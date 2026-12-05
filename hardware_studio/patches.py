"""Apply explicitly scoped AST block edits in memory, preserving other bytes.

The model supplies block IDs and replacements. The server owns the source/index
snapshot, allowlists and optional expected hashes. No model-generated offsets,
filesystem writes, fuzzy matching, signature changes or deletions are accepted.
"""
from __future__ import annotations

from collections import defaultdict
import re

from .arduino_project import compact_sketch_spacing
from .code_index import CodeIndex, IndexError, normalized_signature, sha256, validate_files, validate_path

MAX_OPERATIONS = 16
MAX_EDIT_BYTES = 64 * 1024
MAX_TOTAL_EDIT_BYTES = 128 * 1024
_VALIDATOR = CodeIndex()


class PatchError(ValueError):
    def __init__(self, code, message, *, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _fail(code, message, **details):
    raise PatchError(code, message, details=details)


def _content(text):
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        _fail("deletion_not_allowed", "A replacement or addition must contain nonempty UTF-8 source code.")
    data = text.encode("utf-8")
    if len(data) > MAX_EDIT_BYTES:
        _fail("edit_too_large", "One source edit exceeds 64 KiB.")
    return data


def _space_sketch_addition(content, left, right, newline):
    """Use the surrounding line endings when inserting a standalone .ino fragment."""
    prefix = newline if left and not left.endswith(b"\n") else b""
    following_breaks = re.match(rb"(?:[ \t]*\r?\n){0,2}", right)[0].count(b"\n")
    content = re.sub(rb"(?:\r?\n[ \t]*)+\Z", b"", content)
    breaks = 2 if right or content.rstrip().endswith(b"\\") else 1
    return prefix + content + newline * (breaks - following_breaks)


def apply_patch(files, index, patch, *, allowed_block_ids, allowed_addition_paths=(),
                expected_file_hashes=None, allow_signature_changes=False):
    """Return {files, report}; reject the entire patch when any operation is unsafe.

``allowed_block_ids`` is a server-generated selection, never the model's list.
Additions target existing allowlisted files, after a selected block or FILE_START.
Every untouched byte range is checked against the result and included in report.
"""
    try:
        validate_files(files)
    except IndexError as exc:
        _fail(exc.code, str(exc))
    if not isinstance(index, dict) or not isinstance(index.get("files"), dict):
        _fail("invalid_index", "A server-owned source index is required.")
    hashes = {path: sha256(text) for path, text in files.items()}
    if set(index["files"]) != set(files) or any(index["files"][path].get("sha256") != value for path, value in hashes.items()):
        _fail("stale_source", "Project source changed after indexing; create a new index before editing.")
    if expected_file_hashes is not None and expected_file_hashes != hashes:
        _fail("stale_source", "Expected file hashes do not match the entire project snapshot.")
    if not isinstance(patch, dict) or set(patch) - {"edits", "additions"}:
        _fail("invalid_patch", "Patch must contain only edits and additions arrays.")
    edits, additions = patch.get("edits", []), patch.get("additions", [])
    if not isinstance(edits, list) or not isinstance(additions, list) or not 1 <= len(edits) + len(additions) <= MAX_OPERATIONS:
        _fail("operation_limit", "A patch needs between 1 and 16 explicit operations.")

    # Independently validate the supplied ranges against the same parser. A stale
    # or altered index can never expand an approved function's editable range.
    verified = _VALIDATOR.build(files)
    actual_blocks = {block["id"]: block for block in verified["blocks"]}
    supplied_blocks = {block["id"]: block for block in index.get("blocks", [])}
    if not isinstance(allowed_block_ids, (list, tuple, set, frozenset)) or any(not isinstance(item, str) for item in allowed_block_ids):
        _fail("invalid_selection", "The server must supply an explicit list of block IDs.")
    allowed = set(allowed_block_ids)
    for block_id in allowed:
        actual, supplied = actual_blocks.get(block_id), supplied_blocks.get(block_id)
        if not actual or not supplied:
            _fail("unknown_block", "Selected block does not exist in the indexed project.", block_id=block_id)
        if not actual["editable"]:
            _fail("block_not_editable", "Containers and files with parse errors are not editable blocks.", block_id=block_id)
        if any(supplied.get(key) != actual[key] for key in ("path", "start_byte", "end_byte", "sha256", "kind", "signature", "qualified_name")):
            _fail("invalid_index", "Selected block metadata does not match the source syntax tree.", block_id=block_id)
    permitted_paths = set(allowed_addition_paths)
    for path in permitted_paths:
        try:
            validate_path(path, source_only=True)
        except IndexError as exc:
            _fail(exc.code, str(exc))
        if path not in files:
            _fail("unknown_path", "Create new files explicitly before generating edits for them.", path=path)

    operations, seen_blocks = defaultdict(list), set()
    total_bytes = 0
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) - {"block_id", "replacement", "before_sha256"}:
            _fail("invalid_edit", "Edit requires block_id and replacement only; before_sha256 is optional.")
        block_id = edit.get("block_id")
        if not isinstance(block_id, str):
            _fail("invalid_edit", "block_id must be a string.")
        if block_id not in actual_blocks:
            _fail("unknown_block", "Unknown block ID; names and guessed IDs are not accepted.", block_id=block_id)
        if block_id not in allowed:
            _fail("outside_selection", "The model attempted to edit a block outside the selected scope.", block_id=block_id)
        if block_id in seen_blocks:
            _fail("duplicate_edit", "A block can be replaced only once per patch.", block_id=block_id)
        seen_blocks.add(block_id)
        block = actual_blocks[block_id]
        if "before_sha256" in edit and edit["before_sha256"] != block["sha256"]:
            _fail("stale_block", "The provided block hash does not match the source.", block_id=block_id)
        content = _content(edit.get("replacement"))
        if block["path"].lower().endswith(".ino"):
            content = compact_sketch_spacing(content.decode()).encode()
            if not block["text"].endswith("\n"):
                content = content.rstrip(b"\r\n")
        total_bytes += len(content)
        operations[block["path"]].append({"start": block["start_byte"], "end": block["end_byte"],
                                           "bytes": content, "block": block, "kind": "edit"})
    for addition in additions:
        if not isinstance(addition, dict) or set(addition) - {"path", "after_block_id", "code"}:
            _fail("invalid_addition", "Addition requires path, after_block_id, and code.")
        path, anchor = addition.get("path"), addition.get("after_block_id")
        if not isinstance(anchor, str):
            _fail("invalid_addition", "after_block_id must be a string.")
        if not isinstance(path, str) or path not in files:
            _fail("unknown_path", "Addition targets an unknown existing project path.", path=path)
        if path not in permitted_paths:
            _fail("outside_selection", "Addition path was not explicitly allowed by the server.", path=path)
        if anchor == "FILE_START":
            offset = 0
        elif anchor in allowed and actual_blocks[anchor]["path"] == path:
            offset = actual_blocks[anchor]["end_byte"]
        else:
            _fail("unknown_anchor", "Addition must follow a selected block in the same file, or FILE_START.")
        raw = _content(addition.get("code"))
        # An independently valid fragment cannot close an existing namespace or
        # class and move untouched code into a different syntactic scope.
        fragment_path = "main/main.c" if verified.get("parser") == "tree-sitter-c" else "main/patch_fragment.cpp"
        # Validate the same newline-terminated fragment we actually insert.
        # C preprocessor lines require that terminator; JSON strings often omit it.
        fragment = _VALIDATOR.build({fragment_path: "\n" + raw.decode("utf-8") + "\n"})
        if not fragment["valid"] or not fragment["blocks"]:
            _fail("invalid_addition_syntax", "Addition is not a complete C/C++ declaration, include, or function.")
        newline = b"\r\n" if "\r\n" in files[path] else b"\n"
        if path.lower().endswith(".ino"):
            content = compact_sketch_spacing(raw.decode()).encode()
        else:
            content = newline + raw + newline
        total_bytes += len(content)
        operations[path].append({"start": offset, "end": offset, "bytes": content,
                                 "kind": "addition", "anchor": anchor})
    if total_bytes > MAX_TOTAL_EDIT_BYTES:
        _fail("patch_too_large", "Patch replacements and additions exceed 128 KiB.")

    result = dict(files)
    preserved, changed = [], []
    for path, file_operations in sorted(operations.items()):
        if not verified["files"][path]["parse_valid"]:
            _fail("original_parse_error", "Fix existing parser errors before automatic edits.", path=path)
        data = files[path].encode("utf-8")
        # Multiple complete additions at one anchor are valid. Stable sorting
        # retains model order (including server-added headers), while each
        # fragment still passes scope, syntax and size checks independently.
        file_operations.sort(key=lambda operation: (operation["start"], operation["end"]))
        chunks, cursor, written = [], 0, 0
        for position, operation in enumerate(file_operations):
            start, end = operation["start"], operation["end"]
            if start < cursor:
                _fail("overlapping_edits", "Selected edits or additions overlap.", path=path)
            untouched = data[cursor:start]
            if operation["kind"] == "addition" and path.lower().endswith(".ino"):
                left = untouched or (chunks[-1] if chunks else b"")
                following = data[end:]
                if position + 1 < len(file_operations) and file_operations[position + 1]["start"] == end:
                    following = file_operations[position + 1]["bytes"]
                newline = b"\r\n" if b"\r\n" in data else b"\n"
                spaced = _space_sketch_addition(operation["bytes"], left, following, newline)
                total_bytes += len(spaced) - len(operation["bytes"])
                if total_bytes > MAX_TOTAL_EDIT_BYTES:
                    _fail("patch_too_large", "Patch replacements and additions exceed 128 KiB.")
                operation["bytes"] = spaced
            if untouched:
                preserved.append({"path": path, "old_start_byte": cursor, "old_end_byte": start,
                                  "new_start_byte": written, "new_end_byte": written + len(untouched),
                                  "sha256": sha256(untouched)})
            chunks.append(untouched)
            written += len(untouched)
            operation["new_start"] = written
            operation["new_end"] = written + len(operation["bytes"])
            chunks.append(operation["bytes"])
            written = operation["new_end"]
            cursor = end
            changed.append({"path": path, "kind": operation["kind"],
                            "block_id": operation.get("block", {}).get("id"),
                            "after_block_id": operation.get("anchor"),
                            "old_start_byte": start, "old_end_byte": end,
                            "new_start_byte": operation["new_start"], "new_end_byte": operation["new_end"]})
        remainder = data[cursor:]
        if remainder:
            preserved.append({"path": path, "old_start_byte": cursor, "old_end_byte": len(data),
                              "new_start_byte": written, "new_end_byte": written + len(remainder),
                              "sha256": sha256(remainder)})
        chunks.append(remainder)
        result[path] = b"".join(chunks).decode("utf-8")
    try:
        validate_files(result)
    except IndexError as exc:
        _fail(exc.code, str(exc))
    candidate = _VALIDATOR.build(result)
    for path, file_operations in operations.items():
        if not candidate["files"][path]["parse_valid"]:
            _fail("result_parse_error", "Patch creates C/C++ parser errors; no changes were applied.",
                  path=path, errors=candidate["files"][path]["errors"])
        for operation in file_operations:
            if operation["kind"] != "edit":
                continue
            old = operation["block"]
            enclosed = [block for block in candidate["blocks"] if block["path"] == path and block["editable"] and
                        operation["new_start"] <= block["start_byte"] and block["end_byte"] <= operation["new_end"]]
            if len(enclosed) != 1 or enclosed[0]["kind"] != old["kind"]:
                instruction = (f" Return the ENTIRE function beginning with `{old['signature'][:300]}` plus its opening brace, COMPLETE body including unchanged statements, and closing brace. A changed statement alone is INVALID."
                               if old["kind"] == "function" else "")
                _fail("block_identity_changed", "A replacement must retain exactly one block of its original kind." + instruction + " Use additions for new helpers/includes.",
                      block_id=old["id"], expected_kind=old["kind"], expected_signature=old["signature"][:300],
                      received_kinds=[block["kind"] for block in enclosed[:8]])
            new = enclosed[0]
            if old["kind"] != "include" and (new["qualified_name"] != old["qualified_name"] or set(new["names"]) != set(old["names"])):
                _fail("symbol_removed", f"Existing symbols cannot be removed or renamed by this patch. Keep {old['qualified_name']} with exact signature `{old['signature'][:300]}`; return that original block with the requested change, not a differently named helper.", block_id=old["id"])
            if (old["kind"] == "function" or old.get("function_declaration")) and not allow_signature_changes and normalized_signature(new["signature"]) != normalized_signature(old["signature"]):
                _fail("signature_changed", "Function signatures are preserved unless the server explicitly authorizes a change.", block_id=old["id"])
    for segment in preserved:
        old = files[segment["path"]].encode("utf-8")[segment["old_start_byte"]:segment["old_end_byte"]]
        new = result[segment["path"]].encode("utf-8")[segment["new_start_byte"]:segment["new_end_byte"]]
        if old != new:
            _fail("preservation_failure", "An untouched byte range changed; the entire patch was rejected.")
    unchanged_files = sorted(set(files) - set(operations))
    for path in unchanged_files:
        if files[path].encode("utf-8") != result[path].encode("utf-8"):
            _fail("preservation_failure", "An unselected file changed.", path=path)
    return {"files": result, "report": {"untouched_bytes_verified": True,
            "modified_files": sorted(operations), "unchanged_files": unchanged_files,
            "operations": changed, "preserved_segments": preserved,
            "before_file_sha256": hashes, "after_file_sha256": {path: sha256(text) for path, text in result.items()},
            "parse_valid": True, "scope": "Syntactic patch and byte preservation only; compilation and behavior checks are still required."}}
