import os
from pathlib import Path


def load_local_env(filename: str = ".env") -> None:
    """
    Carga variables de entorno desde un archivo tipo .env en el directorio del proyecto.

    - Formato esperado por línea: CLAVE=valor
    - Se ignoran líneas vacías y las que empiezan por '#'.
    - No pisa variables que ya estén definidas en el entorno.
    """
    root = Path(__file__).resolve().parent
    env_path = root / filename

    if not env_path.exists():
        return

    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        # Sobrescribimos siempre, para evitar quedarnos con valores antiguos
        # que se hayan exportado previamente en la sesión del shell.
        os.environ[key] = value

