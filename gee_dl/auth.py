from __future__ import annotations

import logging
import time

import ee

from .config import Settings

HIGH_VOLUME_URL = "https://earthengine-highvolume.googleapis.com"
log = logging.getLogger(__name__)


class AuthError(RuntimeError):
    pass


def initialise(
    settings: Settings,
    max_retries: int = 5,
    wait_time: float = 2.0,
    high_volume: bool = True,
) -> None:
    kwargs: dict = {}
    if settings.project:
        kwargs["project"] = settings.project
    if high_volume:
        kwargs["opt_url"] = HIGH_VOLUME_URL

    credentials = None
    if settings.uses_service_account:
        credentials = ee.ServiceAccountCredentials(settings.service_account, str(settings.key_file))

    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            if credentials is not None:
                ee.Initialize(credentials, **kwargs)
            else:
                ee.Initialize(**kwargs)
            return
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            log.warning("Failed to initialize EE (attempt %d/%d): %s", attempt, max_retries, exc)
            time.sleep(wait_time * attempt)
    raise AuthError(
        f"Unable to initialize Earth Engine: {last_exc}. "
        "Configure GEE_KEY_FILE or run `earthengine authenticate` and pass --project / GEE_PROJECT."
    )
