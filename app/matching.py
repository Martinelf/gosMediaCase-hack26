"""Conservative proposals linking media files with certificate rows."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any


def _tokens(value: str) -> set[str]:
    return {t for t in re.findall(r"[\w]+", value.casefold()) if len(t) > 1}


def _get(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)


def propose_matches(media: list[dict[str, Any]], rows: list[dict[str, Any]], *,
                    minimum_score: float = 0.20, ambiguity_margin: float = 0.08) -> dict[str, Any]:
    """Return ranked candidates without asserting a match. IDs and relative paths are mandatory."""
    candidates_by_media: dict[str, list[dict[str, Any]]] = {}
    for item in media:
        file_id = str(_get(item, "file_id", ""))
        path = str(_get(item, "relative_path", "")).replace("\\", "/")
        if not file_id or not path:
            raise ValueError("Every media item requires stable file_id and relative_path")
        path_obj = PurePosixPath(path)
        basename = path_obj.stem.casefold()
        # A leading numeric token can guide a candidate but cannot make it a confirmed match.
        m = re.match(r"\s*(\d{1,3})", path_obj.name)
        file_number = int(m.group(1)) if m else None
        file_text = _tokens(path_obj.stem + " " + str(_get(item, "description", "")) + " " +
                            str(_get(item, "transcript", "")))
        scored = []
        for row in rows:
            source_folder = str(_get(row, "source_folder", "")).replace("\\", "/").strip("/").casefold()
            if source_folder and str(path_obj.parent).strip("/").casefold() != source_folder:
                continue
            row_id = str(_get(row, "row_id", _get(row, "row_number", "")))
            row_text = _tokens(" ".join(str(_get(row, k, "") or "") for k in ("theme", "format", "title")))
            score, reasons = 0.0, []
            if file_number is not None and _get(row, "row_number") == file_number:
                score += 0.25; reasons.append("номер файла совпадает с номером строки")
            overlap = len(file_text & row_text) / max(1, len(row_text))
            if overlap:
                score += min(0.55, overlap * 0.55); reasons.append("совпадают слова в имени/содержании и теме")
            duration = _get(item, "duration_seconds")
            declared = _get(row, "duration_seconds")
            if isinstance(duration, (int, float)) and isinstance(declared, (int, float)):
                delta = abs(float(duration) - float(declared))
                if delta <= 2:
                    score += 0.20; reasons.append("длительности близки")
                elif delta <= 10:
                    score += 0.08; reasons.append("длительности частично близки")
            media_folder = str(path_obj.parent).casefold()
            row_folder = str(_get(row, "source_folder", "")).replace("\\", "/").casefold()
            if row_folder and row_folder in media_folder:
                score += 0.10; reasons.append("совпадает подпапка")
            score = min(1.0, score)
            if score >= minimum_score:
                scored.append({"row_id": row_id, "row_number": _get(row, "row_number"),
                               "score": round(score, 3), "reasons": reasons})
        scored.sort(key=lambda c: (-c["score"], str(c["row_id"])))
        gap = scored[0]["score"] - scored[1]["score"] if len(scored) > 1 else scored[0]["score"] if scored else 0
        status = "unmatched" if not scored else "ambiguous" if len(scored) > 1 and gap < ambiguity_margin else "suggested"
        candidates_by_media[file_id] = scored
    by_row: dict[str, list[str]] = {}
    for file_id, candidates in candidates_by_media.items():
        for candidate in candidates:
            by_row.setdefault(str(candidate["row_id"]), []).append(file_id)
    matches = []
    for item in media:
        file_id = str(_get(item, "file_id"))
        candidates = candidates_by_media[file_id]
        gap = candidates[0]["score"] - candidates[1]["score"] if len(candidates) > 1 else (candidates[0]["score"] if candidates else 0)
        status = "unmatched" if not candidates else "ambiguous" if len(candidates) > 1 and gap < ambiguity_margin else "suggested"
        if candidates and len(by_row.get(str(candidates[0]["row_id"]), [])) > 1:
            status = "ambiguous"
        matches.append({"file_id": file_id, "relative_path": str(_get(item, "relative_path")),
                        "candidates": candidates, "status": status, "confirmed": False,
                        "decision_source": None})
    return {"matches": matches,
            "unprovided_rows": [str(_get(row, "row_id", _get(row, "row_number", ""))) for row in rows
                                if not any(str(c["row_id"]) == str(_get(row, "row_id", _get(row, "row_number", "")))
                                           for m in matches for c in m["candidates"])],
            "unmatched_files": [m["file_id"] for m in matches if m["status"] == "unmatched"],
            "note": "Предложения не являются подтверждёнными привязками"}


def confirm_match(proposal: dict[str, Any], *, file_id: str, row_id: str | None,
                  actor: str, confirmed: bool = True, valid_row_ids: set[str] | None = None) -> dict[str, Any]:
    """Copy and record a human decision without discarding the original proposal."""
    import copy
    result = copy.deepcopy(proposal)
    match = next((m for m in result.get("matches", []) if m["file_id"] == file_id), None)
    if match is None:
        raise KeyError(file_id)
    if row_id is not None and not any(str(c["row_id"]) == str(row_id) for c in match["candidates"]):
        if valid_row_ids is None or row_id not in valid_row_ids:
            raise ValueError("The requested row must exist in the certificate")
    from datetime import datetime, timezone
    match.setdefault('decision_history', []).append({'row_id': match.get('row_id'),
        'confirmed': match.get('confirmed'), 'actor': actor, 'changed_at': datetime.now(timezone.utc).isoformat()})
    match["initial_status"] = match["status"]
    match["proposed_candidates"] = copy.deepcopy(match["candidates"])
    match["row_id"] = row_id if confirmed else None
    match["confirmed"] = bool(confirmed)
    match["status"] = "confirmed" if confirmed and row_id is not None else "unmatched"
    match["decision_source"] = {"type": "human", "actor": actor}
    return result
