"""Application-scoped trust for the official GigaChat certificate chain."""
from pathlib import Path
import ssl
import httpx

ROOT_CA_URL='https://gu-st.ru/content/lending/russian_trusted_root_ca_pem.crt'


def prepare_ca(path: str | Path) -> Path:
    """Fetch the documented root through verified HTTPS; do not modify OS/certifi stores."""
    path=Path(path)
    if not path.exists():
        response=httpx.get(ROOT_CA_URL,follow_redirects=True,timeout=30)
        response.raise_for_status()
        ssl.PEM_cert_to_DER_cert(response.text)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(response.text,encoding='ascii')
    context=ssl.create_default_context()
    context.load_verify_locations(cafile=str(path))
    return path
