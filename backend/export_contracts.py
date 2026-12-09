import json
from pathlib import Path
from backend import schemas as s

ENDPOINTS = {
    '/health': ('GET', None, s.HealthResponse),
    '/extract-criteria': ('POST', s.DocumentRequest, s.ExtractResponse),
    '/extract-criteria-details': ('POST', s.DocumentRequest, s.DetailedExtract),
    '/check-batch': ('POST', s.GroupRequest, s.CheckDocumentsResponse),
    '/check-documents': ('POST', s.CheckDocumentsRequest, s.CheckDocumentsResponse),
    '/analyze-media': ('POST', s.AnalyzeRequest, s.AnalyzeResponse),
}

if __name__ == '__main__':
    target = Path(__file__).resolve().parents[1] / 'contracts'
    target.mkdir(exist_ok=True)
    for path, (method, req, res) in ENDPOINTS.items():
        value = {'contract_version': '1.0', 'endpoint': path, 'method': method,
                 'request': req.model_json_schema() if req else None,
                 'response': res.model_json_schema()}
        (target / f'{path[1:]}.schema.json').write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
