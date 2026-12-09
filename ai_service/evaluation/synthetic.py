"""Deterministic negative controls; explicitly not an ASR/semantic quality estimate."""
import argparse
import json
from pathlib import Path
from ..app.rules.numeric import duration_check, financial_checks, FinancialInput, FinancialRow, GroupRequest, MaterialFact, group_checks
from .metrics import evaluate


def scenarios():
    rows=[]
    def add(name,expected,check):
        rows.append({'id':name,'dataset':'synthetic','split':'development',
                     'expected_status':expected,'actual_status':check.status,'reason':check.reason})
    for name,actual,minimum,expected in [
        ('fractional-short',69.64,70,'violation'),('exact-news',70,70,'passed'),
        ('short-extended',139,140,'violation'),('long-extended',141,140,'passed'),
        ('short-thematic',659.99,660,'violation'),('exact-thematic',660,660,'passed'),
        ('unknown-duration-criterion',70,None,'review')]:
        add(name,expected,duration_check(actual,minimum))
    for name,amount,total,expected in [('correct-finance','30','30','passed'),('wrong-row','29','30','violation'),('wrong-total','30','29','violation')]:
        data=FinancialInput(rows=[FinancialRow(label='A',quantity='3',unit_price='10',amount=amount)],declared_total=total,complete=True)
        for check in financial_checks(data):
            if check.name=='financial_row': add(name+'-row','violation' if amount=='29' else 'passed',check)
            if check.name=='financial_total': add(name+'-total','violation' if amount!=total else 'passed',check)
    for name,prior,requested,expected in [('over-limit','90','11','violation'),('at-limit','90','10','passed'),('prior-unknown',None,'11','review')]:
        checks=financial_checks(FinancialInput(subsidy_limit='100',previously_paid=prior,requested_amount=requested))
        add(name,expected,next(c for c in checks if c.name=='subsidy_balance'))
    for duplicate in [False,True]:
        materials=[MaterialFact(file_path='a',sha256='a'*64,duration_sec=70,status='passed'),
                   MaterialFact(file_path='b',sha256=('a' if duplicate else 'b')*64,duration_sec=70,status='passed')]
        checks=group_checks(GroupRequest(materials=materials,planned_count=2,planned_duration_sec=140,scope_confirmed=True))
        for check in checks:
            if check.name in {'duplicates','material_count','total_duration'}:
                add(f'duplicate-{duplicate}-{check.name}','violation' if duplicate else 'passed',check)
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    rows=scenarios()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    result={'kind':'synthetic_numeric_controls','controls':len(rows),
            'correct':sum(r['expected_status']==r['actual_status'] for r in rows),
            'all_status_accuracy':sum(r['expected_status']==r['actual_status'] for r in rows)/len(rows),
            'metrics':evaluate(rows),'records':rows}
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='records'},ensure_ascii=False,indent=2))


if __name__=='__main__': main()
