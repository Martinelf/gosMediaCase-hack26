"""Read-only provider connectivity check. Prints no secrets or unfiltered API errors."""
import asyncio
import argparse
import json
import os
import socket
import ssl
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from app.config import Settings
from app.providers import YandexProvider


async def network_diagnostics(endpoint, timeout=4):
    """Credential-free direct probes. Proxy URLs and exception messages are never printed."""
    parsed=urlsplit(endpoint)
    host,port=parsed.hostname,parsed.port or 443
    result={'host':host,'port':port,
            'proxy_environment_present':any(os.environ.get(k) for k in (
                'HTTPS_PROXY','https_proxy','ALL_PROXY','all_proxy')),
            'sandbox_network_disabled':os.environ.get('CODEX_SANDBOX_NETWORK_DISABLED','').lower() in ('1','true'),
            'note':'DNS/TCP/TLS probes use a direct route. The API request respects proxy environment variables.'}
    try:
        addresses=await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            host,port,type=socket.SOCK_STREAM),timeout)
        result['dns']={'ok':bool(addresses)}
    except (OSError,TimeoutError) as exc:
        result['dns']={'ok':False,'error_type':type(exc).__name__}
        return result
    for label,context in [('tcp',None),('tls',ssl.create_default_context())]:
        writer=None
        try:
            kwargs={'ssl':context,'server_hostname':host} if context else {}
            _,writer=await asyncio.wait_for(asyncio.open_connection(host,port,**kwargs),timeout)
            result[label]={'ok':True}
        except (OSError,TimeoutError) as exc:
            result[label]={'ok':False,'error_type':type(exc).__name__}
            if label=='tcp':
                break
        finally:
            if writer:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(),1)
                except (OSError,TimeoutError):
                    pass
    return result


async def main(timeout=300):
    settings=Settings()
    report={'checked_at':datetime.now(timezone.utc).isoformat(),
            'api_key_present':bool(settings.yandex_api_key.get_secret_value()),
            'folder_id_present':bool(settings.yandex_folder_id),
            'status':'not_run','credentials_verified':False}
    if not (report['api_key_present'] or settings.yandex_iam_token.get_secret_value()):
        report.update(status='not_configured',message='API key or IAM token missing.')
    else:
        async with httpx.AsyncClient(follow_redirects=False,timeout=timeout) as client:
            provider=YandexProvider(settings,client)
            headers={k:v for k,v in provider.headers().items() if v}
            try:
                r=await client.get(settings.yandex_ai_endpoint+'/v1/models',headers=headers)
                report['http_status']=r.status_code
                if r.is_success:
                    ids=[x['id'] for x in r.json().get('data',[]) if isinstance(x.get('id'),str)]
                    report.update(status='models_available',credentials_verified=True,models=ids)
                    folders=sorted(set(x.split('/')[2] for x in ids if x.startswith('gpt://') and len(x.split('/'))>3))
                    if not settings.yandex_folder_id and len(folders)==1:
                        report['discovered_folder_id']=folders[0]
                else:
                    report.update(status='provider_rejected',message='Check folder ID, key scopes and service account roles. Raw response suppressed.')
            except httpx.HTTPError as exc:
                report.update(status='network_unreachable',
                    message='No HTTP response received. Connectivity failed; this does not establish that the API key is invalid or that traffic is deliberately blocked.',
                    error_type=type(exc).__name__)
                report['diagnostics']=await network_diagnostics(settings.yandex_ai_endpoint)
            except (ValueError,TypeError,KeyError):
                report.update(status='invalid_response',message='The provider returned an unexpected response.')
    destination=ROOT/'artifacts/connection.json'
    destination.parent.mkdir(exist_ok=True)
    destination.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report['credentials_verified'] else 2


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timeout',type=float,default=300)
    args=parser.parse_args()
    if not 1<=args.timeout<=86400:
        parser.error('--timeout must be between 1 and 86400 seconds')
    raise SystemExit(asyncio.run(main(args.timeout)))
