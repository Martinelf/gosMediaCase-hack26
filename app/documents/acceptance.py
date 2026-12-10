"""Reproducible, offline inventory and document acceptance on supplied materials.

Usage: python -m app.documents.acceptance --materials "D:/ИИ Интенсив/Конкурс"
Cloud OCR is run by process_document separately; this command never hides its absence.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from .readers import read_document
from .layout import certificate_word_tables
from .air_certificate import parse_air_certificate
from ..matching import propose_matches


def run(materials: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    results = []
    for pdf in sorted(materials.glob('*/scan.pdf')):
        doc = read_document(pdf).to_dict()
        doc['relative_path'] = pdf.relative_to(materials).as_posix()
        doc['tables'] = certificate_word_tables(pdf)
        certificate = parse_air_certificate(doc)
        files = []
        for path in sorted(pdf.parent.glob('*.mp4')):
            relative = path.relative_to(materials).as_posix()
            metadata = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                       '-of', 'json', str(path)], capture_output=True, text=True, timeout=60)
            item = {'file_id': hashlib.sha256(relative.encode()).hexdigest()[:24], 'relative_path':relative,
                    'status':'error' if metadata.returncode else 'success', 'duration_seconds':None,
                    'coverage':'metadata_only'}
            if not metadata.returncode:
                item['duration_seconds'] = float(json.loads(metadata.stdout)['format']['duration'])
            files.append(item)
        proposal = propose_matches(files, certificate['rows'])
        result = {'source_sha256':doc['sha256'], 'certificate':certificate, 'media':files,
                  'proposal':proposal,'limitations':['Существующий текстовый слой требует сверки',
                    'Облачный OCR не подтверждён этим прогоном', 'Метаданные не подтверждают содержание и факт эфира',
                    'Привязки не подтверждены человеком']}
        (output / (pdf.parent.name + '.json')).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        results.append({'folder':pdf.parent.name,'rows':len(certificate['rows']),
                        'month':certificate['month'],'repeats':sum(len(r['repeats']) for r in certificate['rows']),
                        'media_files':len(files),'processed_metadata':sum(f['status']=='success' for f in files)})
    manifest={'mode':'pdf_text_layer_and_ffprobe','packages':results}
    (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    return manifest


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--materials',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('runtime/agent1-real-results'))
    args=parser.parse_args()
    print(json.dumps(run(args.materials,args.output),ensure_ascii=False,indent=2))
