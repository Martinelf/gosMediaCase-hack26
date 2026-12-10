"""Probe OCR access and resume the real three-certificate acceptance safely.

Secrets are read from a dotenv file; never printed or written to result artifacts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from ..config import Settings
from ..logging_config import configure_logging
from .ocr import OcrError, recognize_pdf_page
from .service import process_document


def run(*, env_file: Path, materials: Path, output: Path, probe_only: bool = False,
        provider_name: str = 'yandex', ca_bundle: Path | None = None) -> dict:
    settings = Settings(_env_file=env_file, log_file=output / 'ocr.log')
    configure_logging(settings)
    files = sorted(materials.glob('*/scan.pdf'))
    if not files:
        raise ValueError('Не найдены */scan.pdf в папке материалов')
    output.mkdir(parents=True, exist_ok=True)
    options = dict(folder_id=settings.yandex_folder_id,
                   api_key=settings.yandex_api_key.get_secret_value(),
                   iam_token=settings.yandex_iam_token.get_secret_value())
    provider = None
    recognize = recognize_pdf_page
    if provider_name == 'sber':
        from .sber_ocr import SberScanOCR
        from .sber_tls import prepare_ca
        ca_bundle = prepare_ca(ca_bundle or output / 'certs' / 'russian_trusted_root_ca_pem.crt')
        provider = SberScanOCR(auth_key=settings.sber_auth_key.get_secret_value(),
                               scope=settings.sber_scope,ca_bundle=ca_bundle)
        recognize = provider.recognize_pdf_page
        options = {}
    first_id = hashlib.sha256(files[0].read_bytes()).hexdigest()[:24]
    result = {'folder_id':settings.yandex_folder_id,'endpoint':'https://ai.api.cloud.yandex.net/ocr/v1/recognizeText',
              'status':'not_run','packages':[]}
    if provider is not None:
        result.update(provider='sber',model=provider.model,folder_id=None,endpoint='https://api.giga.chat/v1/chat/completions')
    try:
        # Exactly one request establishes access. Its successful result is reused by the full run.
        recognize(files[0],1,model='table', cache_dir=output / first_id / 'cache', force=True, **options)
    except OcrError as exc:
        result.update(status='blocked' if exc.http_status in (401,403) else 'error',
                      error_code=exc.code,http_status=exc.http_status,
                      request_id=exc.request_id,reason=str(exc))
    else:
        result['status']='access_ok'
        if not probe_only:
            for path in files:
                document = process_document(path,artifact_dir=output,ocr_options=options,
                                            table_document=True,batch_id='ocr-real-acceptance',ocr_provider=provider,
                                            ocr_backend=provider_name)
                extracted = document['extraction']
                pages = document['pages']
                result['packages'].append({'file':path.relative_to(materials).as_posix(),
                    'document_id':document['document_id'],'status':document['status'],
                    'pages':[{'page':p['page'],'status':p['status'],'method':p['method'],
                              'http_status':p.get('http_status')} for p in pages],
                    'rows':len(extracted['rows']),'month':extracted.get('month'),
                    'requires_review':bool(extracted.get('requires_review') or extracted.get('incomplete')),
                    'repeats':sum(len(r['repeats']) for r in extracted['rows'])})
            complete=all(p['status']=='success' for p in result['packages'])
            structurally_valid = len(result['packages']) == 3 and sorted(p['rows'] for p in result['packages']) == [11,13,14]
            result['status']='completed' if complete and structurally_valid and not any(p['requires_review'] for p in result['packages']) else 'needs_review'
    if provider is not None: provider.close()
    (output/'ocr-status.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file',type=Path,required=True)
    parser.add_argument('--materials',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('runtime/agent1-ocr'))
    parser.add_argument('--probe-only',action='store_true')
    parser.add_argument('--provider',choices=['sber','yandex'],default='sber')
    parser.add_argument('--ca-bundle',type=Path)
    args=parser.parse_args()
    result=run(env_file=args.env_file,materials=args.materials,output=args.output,probe_only=args.probe_only,
               provider_name=args.provider,ca_bundle=args.ca_bundle)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0 if result['status'] in {'completed','access_ok'} else 2


if __name__ == '__main__':
    raise SystemExit(main())
