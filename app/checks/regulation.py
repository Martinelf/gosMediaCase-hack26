"""Honest placeholder for a future regulation checker; no RAG is implemented here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RegulationReference:
    document_id: str | None = None
    version_id: str | None = None
    clause_id: str | None = None


class RegulationChecker:
    def __init__(self, *, document_id: str | None = None, version_id: str | None = None):
        self.document_id = document_id
        self.version_id = version_id

    def check(self, *, object_ids: list[str] | None = None, requirement_id: str | None = None,
              references: list[RegulationReference] | None = None) -> dict[str, Any]:
        return {"check_id": "regulation_placeholder", "status": "not_run",
                "reason": "Проверка по постановлению не реализована",
                "document_id": self.document_id, "version_id": self.version_id,
                "requirement_id": requirement_id, "object_ids": object_ids or [],
                "norm_refs": [{"document_id": r.document_id or self.document_id,
                               "version_id": r.version_id or self.version_id,
                               "clause_id": r.clause_id} for r in references or []],
                "expected": None, "observed": None}
