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
    key_file: Optional[Path]
    service_account: Optional[str]
    project: Optional[str]

    @property
    def uses_service_account(self) -> bool:
        return self.key_file is not None


def load_settings(project_override: Optional[str] = None) -> Settings:
    """Load Earth Engine authentication settings from environment / .env.

    Supports two modes:
      1. Service Account: set GEE_KEY_FILE (and optionally GEE_SERVICE_ACCOUNT / GEE_PROJECT).
      2. Default OAuth / ADC: omit GEE_KEY_FILE and use local `earthengine authenticate`
         credentials with GEE_PROJECT (or --project on the CLI).
    """
    load_dotenv()

    raw_key = os.getenv("GEE_KEY_FILE")
    if not raw_key:
        project = project_override or os.getenv("GEE_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT")
        return Settings(key_file=None, service_account=None, project=project)

    key_file = Path(raw_key).expanduser().resolve()
    if not key_file.is_file():
        raise ConfigError(f"GEE_KEY_FILE points to a non-existent file: {key_file}")

    try:
        data = json.loads(key_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"The key {key_file} is not a valid JSON: {exc}") from exc

    service_account = os.getenv("GEE_SERVICE_ACCOUNT") or data.get("client_email")
    if not service_account:
        raise ConfigError("Unable to find client_email in the key; set GEE_SERVICE_ACCOUNT in .env.")

    project = project_override or os.getenv("GEE_PROJECT") or data.get("project_id")
    return Settings(key_file=key_file, service_account=service_account, project=project)
