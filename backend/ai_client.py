import os
import httpx
from backend import mock_service
from backend.schemas import ExtractResponse, DetailedExtract, CheckDocumentsResponse, AnalyzeResponse, HealthResponse

AI_MODE = os.getenv('AI_MODE', 'mock')
if AI_MODE not in ('mock', 'http'):
    raise RuntimeError('AI_MODE must be mock or http')
AI_URL = os.getenv('AI_SERVICE_URL', 'http://localhost:8001').rstrip('/')
TIMEOUT = float(os.getenv('AI_TIMEOUT_SEC', '900'))


async def call(path, payload):
    response_types = {'/extract-criteria': ExtractResponse, '/extract-criteria-details': DetailedExtract,
                      '/check-batch': CheckDocumentsResponse, '/check-documents': CheckDocumentsResponse,
                      '/analyze-media': AnalyzeResponse}
    if AI_MODE == 'mock':
        functions = {'/extract-criteria': mock_service.extract, '/extract-criteria-details': mock_service.extract_details,
                     '/check-batch': mock_service.check_batch, '/check-documents': mock_service.check_documents,
                     '/analyze-media': mock_service.analyze}
        return functions[path](payload)
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.post(AI_URL + path, json=payload.model_dump(mode='json'))
        response.raise_for_status()
        return response_types[path].model_validate(response.json())


async def health():
    if AI_MODE == 'mock':
        return HealthResponse(mode='mock')
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(AI_URL + '/health')
        response.raise_for_status()
        return HealthResponse.model_validate(response.json())
