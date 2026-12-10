from pathlib import Path, PureWindowsPath
from hashlib import sha256
from tempfile import NamedTemporaryFile
import json
import os
import subprocess
import threading


class ProcessingError(Exception):
    """Recoverable processing failure, safe message for API clients."""


def storage_path(root: Path, relative: str, max_bytes: int) -> Path:
    if not relative or '\\' in relative or ':' in relative or PureWindowsPath(relative).is_absolute():
        raise ValueError('Ожидается относительный POSIX-путь внутри storage.')
    parts = relative.split('/')
    if relative.startswith('/') or any(p in {'', '.', '..'} for p in parts):
        raise ValueError('Недопустимый путь к файлу.')
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Выход за пределы storage запрещён.')
    if not path.is_file():
        raise FileNotFoundError(relative)
    if path.stat().st_size > max_bytes:
        raise ValueError('Файл превышает допустимый размер.')
    return path


def file_hash(path: Path) -> str:
    digest = sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def run_process(args: list[str], timeout: int = 180) -> str:
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout, check=True,
                                encoding='utf-8', errors='replace')
        return result.stdout
    except FileNotFoundError as exc:
        raise ProcessingError(f'Не установлена утилита: {Path(args[0]).name}') from exc
    except subprocess.TimeoutExpired as exc:
        raise ProcessingError(f'Превышено время выполнения {Path(args[0]).name}') from exc
    except subprocess.CalledProcessError as exc:
        # stderr may contain full local paths or confidential text; keep it private.
        raise ProcessingError(f'{Path(args[0]).name}: файл повреждён или формат не поддерживается') from exc


class JsonCache:
    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.RLock()

    def key(self, payload: dict) -> str:
        return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def get(self, key: str):
        try:
            return json.loads((self.root / f'{key}.json').read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            return None

    def put(self, key: str, value):
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            temp_name = None
            try:
                with NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.root, delete=False) as out:
                    temp_name = out.name
                    json.dump(value, out, ensure_ascii=False, allow_nan=False)
                os.replace(temp_name, self.root / f'{key}.json')
            finally:
                if temp_name and Path(temp_name).exists():
                    Path(temp_name).unlink()
