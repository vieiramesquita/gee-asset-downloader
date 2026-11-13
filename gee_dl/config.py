from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    key_file: Path
    service_account: str
    project: Optional[str]


def load_settings() -> Settings:
    """
    .env:
      GEE_KEY_FILE         (mandatory) path to the service account JSON
      GEE_SERVICE_ACCOUNT  (opcional)    default: JSON client_email
      GEE_PROJECT          (opcional)    default: JSON project_id
    """
    load_dotenv()

    raw = os.getenv("GEE_KEY_FILE")
    if not raw:
        raise ConfigError("Define GEE_KEY_FILE in .env (service account's JSON path).")

    key_file = Path(raw).expanduser().resolve()
    if not key_file.is_file():
        raise ConfigError(f"GEE_KEY_FILE points to a non-existent file: {key_file}")

    try:
        data = json.loads(key_file.read_text())
    except json.JSONDecodeError as exc:
        raise ConfigError(f"The key {key_file} is not a valid JSON: {exc}") from exc

    service_account = os.getenv("GEE_SERVICE_ACCOUNT") or data.get("client_email")
    if not service_account:
        raise ConfigError("Unable to find client_email in the key; define/revise GEE_SERVICE_ACCOUNT in the .env.")

    project = os.getenv("GEE_PROJECT") or data.get("project_id")
    return Settings(key_file=key_file, service_account=service_account, project=project)
