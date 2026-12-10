"""Small explicit paid-API load test; cache bypass is intentional."""
import argparse
import asyncio
import json
import math
import mimetypes
import os
import statistics
import time
from pathlib import Path

import httpx


def bounded_number(maximum):
    def parse(value):
        number=int(value)
        if not 1<=number<=maximum:
            raise argparse.ArgumentTypeError(f'Value must be between 1 and {maximum}')
        return number
    return parse


async def run(args):
    image=Path(args.image).read_bytes()
    headers={'Authorization':'Bearer '+os.environ['SERVICE_TOKEN']} if os.environ.get('SERVICE_TOKEN') else {}
    slots=asyncio.Semaphore(args.concurrency)
    async with httpx.AsyncClient(base_url=args.base_url,headers=headers,timeout=httpx.Timeout(14500,connect=300)) as client:
        ready=await client.get('/health/ready')
        if not ready.is_success:
            print('BLOCKED: API credentials are not configured. No recognition requests sent.')
            return 2
        async def one(i):
            async with slots:
                started=time.monotonic()
                try:
                    r=await client.post('/api/analyze',files={'image':('sample',image,mimetypes.guess_type(args.image)[0])},
                                        data={'refresh':'true','question':f'Опиши видимые детали. Запрос {i}.'})
                    return {'status':r.status_code,'elapsed_ms':round((time.monotonic()-started)*1000),
                            'result_status':r.json().get('status'),
                            'provider_calls':r.json().get('provider_calls',0)}
                except httpx.HTTPError:
                    return {'status':'transport_error','elapsed_ms':round((time.monotonic()-started)*1000)}
        rows=await asyncio.gather(*(one(i) for i in range(args.requests)))
    good=sorted(r['elapsed_ms'] for r in rows if r['status']==200 and r['result_status']=='success')
    report={'requests':rows,'success_count':len(good),'concurrency':args.concurrency,
            'p50_ms':statistics.median(good) if good else None,
            'p95_ms':good[math.ceil(.95*len(good))-1] if good else None,
            'provider_calls':sum(r.get('provider_calls',0) for r in rows),
            'note':'Small sample, real paid APIs; not a capacity guarantee. One process; rate limits and cache are process-local.'}
    output=Path(args.output);output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='requests'},ensure_ascii=False))
    return 0 if len(good)==args.requests else 1


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('image')
    p.add_argument('--base-url',default='http://127.0.0.1:8091')
    p.add_argument('--requests',type=bounded_number(100000),default=6)
    p.add_argument('--concurrency',type=bounded_number(1024),default=3)
    p.add_argument('--output',default='artifacts/load-test.json')
    options=p.parse_args()
    raise SystemExit(asyncio.run(run(options)))
