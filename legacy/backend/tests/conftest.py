import os
import tempfile
import pytest

# Set before importing the application; never touch the development database.
temporary_storage = tempfile.TemporaryDirectory(prefix='mediacontrol-tests-')
os.environ['STORAGE_DIR'] = temporary_storage.name
os.environ['AI_MODE'] = 'mock'
os.environ.pop('DATABASE_URL', None)


@pytest.fixture(scope='session', autouse=True)
def dispose_test_database():
    yield
    from backend.db import engine
    engine.dispose()
    temporary_storage.cleanup()
