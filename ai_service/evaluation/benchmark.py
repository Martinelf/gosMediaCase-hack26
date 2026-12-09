"""Inventory real files, probe durations and create an unlabelled holdout manifest."""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import perf_counter
from ..app.config import load_settings
from ..app.transcription.media import probe
from ..app.utils.files import ProcessingError


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--manifest',type=Path)
    args=parser.parse_args()
    settings=load_settings()
    rows=[]
    for path in sorted(args.root.rglob('*')):
        if path.suffix.lower() not in {'.mp4','.mp3','.wav','.m4a','.avi','.mov','.mkv'}: continue
        start=perf_counter()
        row={'file_path':path.relative_to(args.root).as_posix(),'dataset':'real'}
        try:
            info=probe(path,settings)
            row.update(duration_sec=info.duration_sec,sha256=info.sha256,streams=info.streams,probe_status='ok')
        except ProcessingError as exc:
            row.update(probe_status='error',reason=str(exc))
        row['probe_elapsed_sec']=perf_counter()-start
        print(row['file_path'],row['probe_status'],flush=True)
        rows.append(row)
    counts=Counter(r.get('sha256') for r in rows if r.get('sha256'))
    output={'kind':'real_technical_inventory','files':len(rows),'probed':sum(r['probe_status']=='ok' for r in rows),
        'duplicate_groups':[{'sha256':h,'count':n} for h,n in counts.items() if n>1],
        'asr_evaluated':False,'semantic_evaluated':False,'records':rows}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(output,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if args.manifest:
        manifest=[]
        # A hash fixes the split independent of file order, and duplicates share a split.
        for r in rows:
            split='holdout' if int(r.get('sha256','00')[:2],16)%4==0 else 'development'
            manifest.append({'file_path':r['file_path'],'sha256':r.get('sha256'),'dataset':'real','split':split,
                'expected_status':None,'expected_topic':None,'declared_type':None,'reason':None,
                'reference_transcript':None,'labelled_by':None})
        args.manifest.parent.mkdir(parents=True,exist_ok=True)
        args.manifest.write_text('\n'.join(json.dumps(r,ensure_ascii=False) for r in manifest)+'\n',encoding='utf-8')


if __name__=='__main__': main()
