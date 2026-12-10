"""Local UI verification only. Fixed answers, NOT image recognition. Never deploy this file."""
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tests'))
from conftest import StubProvider
from app.config import Settings
from app.main import create_app


if __name__=='__main__':
    settings=Settings(_env_file=None,rate_limit_per_minute=1000)
    fixture=StubProvider()
    fixture.observation.title='Тест интерфейса — фиксированный ответ'
    fixture.observation.description='Это проверка отображения интерфейса, распознавание не выполнялось.'
    fixture.draft.title='ТЕСТ ИНТЕРФЕЙСА · фиксированный ответ'
    fixture.draft.description='Это тестовые данные для проверки загрузки, источников и уточняющих вопросов. Изображение не распознавалось.'
    uvicorn.run(create_app(settings,fixture),host='127.0.0.1',port=8092,access_log=False,log_level='critical')
