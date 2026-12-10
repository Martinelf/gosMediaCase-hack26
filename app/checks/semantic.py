"""Evidence-bounded semantic comparison for a media item and certificate row."""

from __future__ import annotations

import re
import math
from typing import Any, Callable


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _valid_quote(quote: str, source: str) -> bool:
    return bool(quote.strip()) and _normalize(quote) in _normalize(source)


def validate_semantic_evidence(*, model_result: dict[str, Any], transcript: str = "",
                               segments: list[dict[str, Any]] | None = None,
                               sampled_frames: list[dict[str, Any]] | None = None,
                               duration_seconds: float | None = None,
                               file_id: str | None = None) -> dict[str, Any]:
    """Validate quotes, frame IDs and timestamps before allowing a semantic conclusion."""
    evidence_errors = []
    valid_evidence = []
    segment_by_id = {str(s.get("segment_id", s.get("id", ""))): s for s in segments or []}
    frames_by_id = {str(f.get("frame_id", f.get("id", ""))): f for f in sampled_frames or []}
    for evidence in model_result.get("evidence", []):
        if file_id is not None and evidence.get('file_id') != file_id:
            evidence_errors.append('Доказательство относится к другому материалу'); continue
        kind = evidence.get("kind")
        if kind == "transcript_quote":
            quote = str(evidence.get("quote", ""))
            segment_id = str(evidence.get("segment_id", ""))
            source = transcript
            if segment_id:
                segment = segment_by_id.get(segment_id)
                if segment is None:
                    evidence_errors.append(f"Неизвестный сегмент транскрипта: {segment_id}"); continue
                source = str(segment.get("text", ""))
                start, end = segment.get("start_seconds"), segment.get("end_seconds")
                if start is not None and end is not None and (float(start) < 0 or float(end) < float(start) or
                                                               (duration_seconds is not None and float(end) > duration_seconds)):
                    evidence_errors.append(f"Некорректный временной интервал сегмента {segment_id}"); continue
            if not _valid_quote(quote, source):
                evidence_errors.append("Цитата отсутствует в исходном транскрипте")
            else:
                if file_id is not None and not segment_id:
                    evidence_errors.append('Для цитаты отсутствует временной сегмент'); continue
                valid_evidence.append(evidence)
        elif kind == "video_frame":
            frame_id = str(evidence.get("frame_id", ""))
            frame = frames_by_id.get(frame_id)
            if frame is None:
                evidence_errors.append(f"Кадр не найден среди выбранных кадров: {frame_id}"); continue
            timestamp = evidence.get("timestamp_seconds", frame.get("timestamp_seconds"))
            try:
                timestamp = float(timestamp)
            except (TypeError, ValueError):
                evidence_errors.append("Для кадра отсутствует корректный таймкод"); continue
            if not math.isfinite(timestamp) or timestamp < 0 or (duration_seconds is not None and timestamp > duration_seconds):
                evidence_errors.append("Таймкод кадра находится за границами материала"); continue
            actual_time = frame.get('timestamp_seconds')
            if actual_time is not None and abs(timestamp - float(actual_time)) > 0.001:
                evidence_errors.append('Таймкод не совпадает с выбранным кадром'); continue
            valid_evidence.append({**evidence, "timestamp_seconds": timestamp})
        else:
            evidence_errors.append("Неизвестный тип доказательства")
    if evidence_errors:
        status = "needs_review"
    elif model_result.get("status") not in {"passed", "failed", "needs_review", "not_run", "error"}:
        status = "needs_review"
        evidence_errors.append("Модель вернула неизвестный статус")
    elif model_result.get("status") in {"passed", "failed"} and not valid_evidence:
        status = "needs_review"
        evidence_errors.append("Для итогового вывода нет проверяемого доказательства")
    else:
        status = model_result["status"]
    return {"status": status, "claim": str(model_result.get("claim", "")),
            "reason": str(model_result.get("reason", "")), "evidence": valid_evidence,
            "evidence_errors": evidence_errors,
            "coverage": {"transcript_available": bool(transcript or segments),
                         "sampled_frames": len(sampled_frames or []),
                         "limitations": ["Выборка кадров не доказывает отсутствие события во всём ролике"]}}


def check_semantic(*, requirement: str, certificate_theme: str, transcript: str = "",
                   segments: list[dict[str, Any]] | None = None,
                   sampled_frames: list[dict[str, Any]] | None = None,
                   duration_seconds: float | None = None,
                   evaluator: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """Run an injected structured evaluator; absent integration is honestly not_run."""
    if evaluator is None:
        return {"status": "not_run", "reason": "Смысловая модель не подключена",
                "requirement": requirement, "certificate_theme": certificate_theme, "evidence": []}
    prompt_inputs = {"requirement": requirement, "certificate_theme": certificate_theme,
                     "transcript": transcript, "segments": segments or [],
                     "sampled_frames": sampled_frames or [], "duration_seconds": duration_seconds}
    try:
        result = evaluator(**prompt_inputs)
    except Exception as exc:
        return {"status": "error", "reason": f"Ошибка смыслового анализатора: {type(exc).__name__}",
                "requirement": requirement, "certificate_theme": certificate_theme, "evidence": []}
    try:
        validated = validate_semantic_evidence(model_result=result, transcript=transcript, segments=segments,
                                               sampled_frames=sampled_frames, duration_seconds=duration_seconds)
    except (AttributeError, TypeError, ValueError, KeyError):
        return {"status": "error", "reason": "Некорректный структурированный ответ смыслового анализатора",
                "evidence": []}
    return {**validated, "requirement": requirement, "certificate_theme": certificate_theme}


async def check_semantic_with_provider(*, provider, budget, file_id: str, requirement: str,
                                       certificate_theme: str, transcript: str = '',
                                       segments: list[dict] | None = None,
                                       sampled_frames: list[dict] | None = None,
                                       duration_seconds: float | None = None,
                                       requirement_source: dict | None = None) -> dict:
    """Use the existing provider transport, budget, retries and logs."""
    import json
    from pydantic import BaseModel, Field, PrivateAttr
    from typing import Literal
    from .semantic_prompt import SYSTEM_PROMPT
    class Evidence(BaseModel):
        kind: Literal['transcript_quote', 'video_frame']
        quote: str = ''
        segment_id: str = ''
        frame_id: str = ''
        timestamp_seconds: float | None = None
        file_id: str = ''
    class SemanticResponse(BaseModel):
        _raw_response: str = PrivateAttr(default='')
        status: Literal['passed', 'failed', 'needs_review', 'not_run', 'error']
        claim: str
        reason: str
        evidence: list[Evidence] = Field(default_factory=list)
    payload = dict(file_id=file_id, requirement=requirement, certificate_theme=certificate_theme,
                   transcript=transcript, segments=segments or [], sampled_frames=sampled_frames or [])
    try:
        Evidence.model_rebuild(_types_namespace=locals())
        SemanticResponse.model_rebuild(_types_namespace=locals())
        response = await provider.response(provider.settings.vision_model, SYSTEM_PROMPT,
                    [{'type': 'input_text', 'text': json.dumps(payload, ensure_ascii=False)}],
                    SemanticResponse, budget, stage='semantic_check', max_output_tokens=4096,
                    reasoning_effort=provider.settings.vision_reasoning_effort, api=provider.settings.vision_api)
        result = validate_semantic_evidence(model_result=response.model_dump(), transcript=transcript,
                    segments=segments, sampled_frames=sampled_frames, duration_seconds=duration_seconds,
                    file_id=file_id)
        result.update(check_id='semantic_content', object_ids=[file_id],
                      evidence_refs=[requirement_source] if requirement_source else [])
        if not requirement_source and result['status'] in {'passed', 'failed'}:
            result['status'] = 'needs_review'
            result['evidence_errors'].append('Отсутствует источник требования')
        return result
    except Exception as exc:
        return {'check_id': 'semantic_content', 'status': 'error', 'object_ids': [file_id],
                'reason': 'Ошибка смыслового анализатора', 'error_code': getattr(exc, 'code', type(exc).__name__),
                'evidence': []}
