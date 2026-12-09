"""Honest evaluation: review/error are undecided; no invented labels or scores."""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean


def speech_normalize(text):
    text = text.lower().replace('ё','е')
    return ' '.join(re.findall(r'\w+', text, re.UNICODE))


def word_errors(reference, hypothesis):
    """Use jiwer when available; equivalent edit distance fallback for offline scoring."""
    ref, hyp = speech_normalize(reference), speech_normalize(hypothesis)
    try:
        from jiwer import process_words
        result = process_words(ref, hyp)
        return result.substitutions + result.deletions + result.insertions, len(ref.split())
    except ImportError:
        a,b = ref.split(),hyp.split()
        previous = list(range(len(b)+1))
        for i, word in enumerate(a,1):
            current=[i]
            for j, predicted in enumerate(b,1):
                current.append(min(current[-1]+1,previous[j]+1,previous[j-1]+(word!=predicted)))
            previous=current
        return previous[-1],len(a)


def evaluate(records):
    groups=defaultdict(list)
    for row in records:
        dataset, split = row.get('dataset'), row.get('split')
        if dataset not in {'real','synthetic'} or split not in {'development','holdout'}:
            raise ValueError('Каждая запись требует dataset=real/synthetic и split=development/holdout.')
        groups[(dataset,split)].append(row)
    output={}
    for (dataset,split),rows in sorted(groups.items()):
        labelled=[r for r in rows if r.get('expected_status') in {'passed','violation'}]
        scored=[r for r in labelled if r.get('actual_status') in {'passed','violation','review','error'}]
        tp=sum(r['expected_status']=='violation' and r['actual_status']=='violation' for r in scored)
        fp=sum(r['expected_status']=='passed' and r['actual_status']=='violation' for r in scored)
        fn=sum(r['expected_status']=='violation' and r['actual_status']!='violation' for r in scored)
        # Missing predictions count as misses, including in recall and accuracy.
        fn += sum(r['expected_status']=='violation' and not r.get('actual_status') for r in labelled)
        precision=tp/(tp+fp) if tp+fp else None
        recall=tp/(tp+fn) if tp+fn else None
        f1=2*precision*recall/(precision+recall) if precision is not None and recall is not None and precision+recall else (0 if precision==0 or recall==0 else None)
        wer_rows=[r for r in rows if r.get('reference_transcript') is not None and r.get('hypothesis_transcript') is not None]
        wer_data=[word_errors(r['reference_transcript'],r['hypothesis_transcript']) for r in wer_rows]
        words=sum(n for _,n in wer_data)
        times=[r['elapsed_sec'] for r in rows if r.get('elapsed_sec') is not None]
        durations=[(r['elapsed_sec'],r['duration_sec']) for r in rows if r.get('elapsed_sec') is not None and r.get('duration_sec',0)>0]
        output[f'{dataset}/{split}']={
            'samples':len(rows),'labelled':len(labelled),'predicted':len(scored),
            'accuracy':sum(r['expected_status']==r.get('actual_status') for r in labelled)/len(labelled) if labelled else None,
            'precision_violation':precision,'recall_violation':recall,'f1_violation':f1,
            'true_positives':tp,'false_positives':fp,'false_negatives':fn,
            'review_rate':sum(r.get('actual_status')=='review' for r in scored)/len(scored) if scored else None,
            'error_rate':sum(r.get('actual_status')=='error' for r in scored)/len(scored) if scored else None,
            'decision_coverage':sum(r.get('actual_status') in {'passed','violation'} for r in labelled)/len(labelled) if labelled else None,
            'wer':sum(e for e,_ in wer_data)/words if words else None,'wer_samples':len(wer_rows),
            'mean_elapsed_sec':mean(times) if times else None,
            'processing_sec_per_media_min':sum(t for t,_ in durations)/(sum(d for _,d in durations)/60) if durations else None,
        }
    return output


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('records',type=Path)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    records=[json.loads(line) for line in args.records.read_text(encoding='utf-8-sig').splitlines() if line.strip()]
    result=json.dumps(evaluate(records),ensure_ascii=False,indent=2,allow_nan=False)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(result+'\n',encoding='utf-8')
    print(result)


if __name__=='__main__': main()
