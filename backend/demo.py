"""Create a clearly labelled demo through the public HTTP API. Server must be running."""
import io
import math
import struct
import time
import wave
import httpx


def wait(client, identifier, expected):
    for _ in range(120):
        res = client.get(f'/reports/{identifier}')
        res.raise_for_status()
        data = res.json()
        if data['status'] in expected:
            return data
        if data['status'] == 'documents_error':
            raise RuntimeError(data['error'])
        time.sleep(0.5)
    raise TimeoutError('Demo job did not finish in 60 seconds')


def main():
    with httpx.Client(base_url='http://127.0.0.1:8000/api', timeout=60) as client:
        health = client.get('/health')
        health.raise_for_status()
        if health.json().get('ai_mode') != 'mock':
            raise RuntimeError('Demo generation is allowed only with mock AI')
        res = client.post('/reports', json={'organization': 'ДЕМО · Редакция «Новости края»',
            'project': 'Социально значимые материалы о Красноярском крае', 'month': 12, 'year': 2026})
        res.raise_for_status()
        identifier = res.json()['id']
        for kind in ['regulation', 'agreement', 'project', 'report', 'financial']:
            res = client.post(f'/reports/{identifier}/files', data={'kind': kind},
                files={'file': (f'demo-{kind}.txt', 'Демонстрационный документ. Не является реальной отчётностью.'.encode(), 'text/plain')})
            res.raise_for_status()
        client.post(f'/reports/{identifier}/extract').raise_for_status()
        report = wait(client, identifier, {'criteria'})
        client.post(f'/reports/{identifier}/confirm', json={'criteria': report['criteria'],
            'monthly_plan': {'material_count': 3, 'total_duration_sec': 480, 'confirmed': True}}).raise_for_status()
        for index, title in enumerate(['Строительство школы', 'Ремонт дорог', 'Интервью о развитии края']):
            buffer = io.BytesIO()
            with wave.open(buffer, 'wb') as sound:
                sound.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                sound.writeframes(b''.join(struct.pack('<h', int(500 * math.sin(2 * math.pi * (220 + index * 110) * i / 8000))) for i in range(8000 * 30)))
            res = client.post(f'/reports/{identifier}/files', data={'kind': 'media'},
                files={'file': (title + '.wav', buffer.getvalue(), 'audio/wav')})
            res.raise_for_status()
        client.post(f'/reports/{identifier}/analyze').raise_for_status()
        wait(client, identifier, {'completed'})
        print(f'Demo created: http://localhost:5173/#/reports/{identifier}')
        print(f'Docker UI: http://localhost:8080/#/reports/{identifier}')


if __name__ == '__main__':
    main()
