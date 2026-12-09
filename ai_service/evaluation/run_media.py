"""Run labelled media through the same pipeline as API, retaining timing and errors."""
import argparse
import json
from pathlib import Path
from time import perf_counter
from ..app.config import load_settings
from ..app.service import AnalysisService
from ..app.schemas.contract import AnalyzeRequest, Criteria


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    parser.add_argument('--criteria',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--split',choices=['development','holdout'],required=True)
    args=parser.parse_args()
    criteria=Criteria.model_validate_json(args.criteria.read_text(encoding='utf-8-sig'))
    service=AnalysisService(load_settings()); service.asr.load()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with args.output.open('w',encoding='utf-8') as out:
        for line in args.manifest.read_text(encoding='utf-8-sig').splitlines():
            if not line.strip(): continue
            row=json.loads(line)
            if row['split']!=args.split: continue
            start=perf_counter()
            try:
                result=service.analyze(AnalyzeRequest(file_path=row['file_path'],declared_type=row.get('declared_type') or 'other',
                    declared_title=row.get('declared_title') or '',criteria=criteria))
                row.update(actual_status=result.status,actual_topic=result.topic,duration_sec=result.duration_sec,
                    hypothesis_transcript=None if any(c.name=='transcription' and c.status=='error' for c in result.checks) else ' '.join(s.text for s in result.transcript),result=result.model_dump())
            except Exception as exc:
                row.update(actual_status='error',error=type(exc).__name__)
            row['elapsed_sec']=perf_counter()-start
            out.write(json.dumps(row,ensure_ascii=False)+'\n'); out.flush()
            print(row['file_path'],row['actual_status'],flush=True)


if __name__=='__main__': main()
