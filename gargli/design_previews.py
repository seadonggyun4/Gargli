"""Keep the scored screenshots available until the current repair priorities are known."""
import hashlib
import json
import os
import stat

from . import visual


# Three base64 PNGs plus their dimensions and envelope. At most 256 cases are
# admitted by the frozen checklist. Full screenshots never leave the worker.
_PACKET_LIMIT = 3 * (4 * ((visual.PREVIEW_BYTES + 2) // 3)) + 1024


def stage(directory, position, row):
    evidence = row.get("visual_evidence", {})
    images = evidence.pop("previews", None)
    if not images:
        return
    payload = {role: {k: record[k] for k in ("width", "height", "body")}
               for role, record in images.items()}
    packet = json.dumps(payload, separators=(",", ":")).encode("ascii")
    if len(packet) > _PACKET_LIMIT:
        evidence["preview_issue"] = "PREVIEW_BUDGET"
        return
    try:
        with (directory / f"preview-{position}").open("xb") as out:
            out.write(packet)
    except OSError:
        evidence["preview_issue"] = "PREVIEW_UNAVAILABLE"
        return
    # This digest is covered by the checker's stdout receipt.
    evidence["preview_packet_sha256"] = hashlib.sha256(packet).hexdigest()


def collect(directory, cases, results):
    packets = {}
    for position, case in enumerate(cases):
        evidence = results[case["id"]].get("visual_evidence", {})
        digest = evidence.get("preview_packet_sha256")
        if not digest:
            continue
        # Paths come only from the batch ordinal. Never follow paths from HTML,
        # checkers or receipts, or allow an oversized sidecar to consume memory.
        path = directory / f"preview-{position}"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _PACKET_LIMIT:
                    raise ValueError("Invalid preview packet")
                packet = stream.read(_PACKET_LIMIT + 1)
            if len(packet) != info.st_size or hashlib.sha256(packet).hexdigest() != digest:
                raise ValueError("Preview packet changed")
        except (ValueError, OSError):
            evidence["preview_issue"] = "PREVIEW_UNAVAILABLE"
            continue
        packets[case["id"]] = packet
    return packets


def retain(rows, cases, packets, comparison, previous, attempt):
    """Admit up to two current design images after all cases have been scored."""
    pages = {case["id"]: case["reference"] for case in cases}
    eligible = [row for row in rows if row.get("checker") == "gargli-design"
                and row["status"] == "FAIL" and row["case"] in packets]
    if not eligible:
        return
    prior = (previous or {}).get("result") or {}
    old_rows = prior.get("items", []) if not prior.get("issue") and prior.get("verdict") == "CHANGES_REQUIRED" else []
    lost = {row["id"] for row in old_rows if row["status"] == "PASS"}
    last_pages = {pages[row["case"]] for row in old_rows if row.get("checker") == "gargli-design"
                  and row.get("case") in pages and "previews" in row.get("visual_evidence", {})}
    targeted = set((comparison.get("design_repair") or {}).get("items", []))
    regressed = set(comparison.get("regressed_items", []))
    # Rotate only amongst equally important failures, including consecutive
    # failures when thumbnails of the same popular page would otherwise recur.
    offset = 2 * (attempt - 1) % len(eligible)
    ranked = sorted(eligible[offset:] + eligible[:offset], key=lambda r: (
        r["id"] not in targeted, r["id"] not in lost, r["id"] not in regressed,
        pages[r["case"]] in last_pages))
    budget = visual.PreviewBudget()
    chosen = set()
    seen = set()
    for prefer_distinct in (True, False):
        for row in ranked:
            case = row["case"]
            page = pages[case]
            evidence = row["visual_evidence"]
            if len(chosen) == 2:
                break
            if case in chosen or (prefer_distinct and page in seen) or "preview_issue" in evidence:
                continue
            try:
                images = visual._previews(json.loads(packets[case]), evidence["viewport"])
            except (TypeError, ValueError, KeyError, AttributeError):
                evidence["preview_issue"] = "PREVIEW_UNAVAILABLE"
                continue
            budget.attach(evidence, images)
            if "previews" in evidence:
                chosen.add(case)
                seen.add(page)
        if len(chosen) == 2:
            break
    for row in eligible:
        if row["case"] not in chosen:
            row["visual_evidence"].setdefault("preview_issue", "PREVIEW_PRIORITY")
    # Keep the original stored-byte ceiling even in a mixed checker batch.
    for row in rows:
        if row.get("checker") != "gargli-design":
            evidence = row.get("visual_evidence", {})
            images = evidence.pop("previews", None)
            if images:
                budget.attach(evidence, images)
