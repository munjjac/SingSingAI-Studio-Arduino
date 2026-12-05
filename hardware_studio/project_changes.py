"""Line-level comparison with the preceding durable code version."""
import difflib


def baseline(s, project):
    head = s.REVISIONS.state()["current_revision_id"]
    if not head:
        return {}, "아직 이전 버전 없음"
    record, snapshot = s.REVISIONS.load(head)
    if record["kind"] in ("generation", "legacy_code_only") and record.get("parent_id"):
        parent, snapshot = s.REVISIONS.load(record["parent_id"])
        return snapshot["files"], f"이전 버전 {parent['sequence']}과 비교"
    return snapshot["files"], f"기준 버전 {record['sequence']}과 비교"


def line_changes(before, after, path):
    old, new = before.splitlines(), after.splitlines()
    lines, counts = [], {"added": 0, "modified": 0, "deleted": 0}
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            counts["added"] += d-c
            lines.extend({"line": n+1, "kind": "added"} for n in range(c, d))
        elif tag == "replace":
            common = min(b-a, d-c)
            counts["modified"] += common
            counts["added"] += max(0, d-c-common)
            counts["deleted"] += max(0, b-a-common)
            lines.extend({"line": n+1, "kind": "modified" if n < c+common else "added"} for n in range(c, d))
            if b-a > common:
                lines.append({"line": min(d+1, max(1,len(new))), "kind": "deleted", "count": b-a-common})
        else:
            counts["deleted"] += b-a
            lines.append({"line": min(c+1, max(1,len(new))), "kind": "deleted", "count": b-a})
    return {"path": path, "lines": lines, "counts": counts,
            "diff": "".join(difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile="a/"+path, tofile="b/"+path))}
