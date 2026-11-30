"""Weryfikacja twardego timeoutu RTSP i opcjonalnego testu źródła na żywo."""

import json
import os
import shutil
import subprocess
import time
from urllib.parse import urlsplit
from unittest.mock import patch

import pytest

from app.config import settings
from app.media.loader import load_rtsp


def test_rtsp_probe_uses_maximum_fifteen_second_timeout() -> None:
    """ffprobe dla RTSP dostaje limit twardego timeoutu wynoszący 15 sekund."""
    probe_data = {
        "format": {"format_name": "rtsp"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 1920,
                "height": 1080,
            }
        ],
    }
    completed = subprocess.CompletedProcess(
        args=["ffprobe"],
        returncode=0,
        stdout=json.dumps(probe_data),
        stderr="",
    )
    with patch("app.media.loader.subprocess.run", return_value=completed) as run:
        result = load_rtsp("rtsp://camera.test/live")

    assert result.container == "rtsp"
    assert run.call_args.kwargs["timeout"] <= 15
    arguments = run.call_args.args[0]
    timeout_position = arguments.index("-rw_timeout") + 1
    assert int(arguments[timeout_position]) <= 15_000_000


def test_live_rtsp_probe_finishes_within_fifteen_seconds() -> None:
    """Opcjonalny test integracyjny z adresem RTSP podanym lokalnie."""
    source_url = os.environ.get("RTSP_TEST_URL")
    if not source_url:
        pytest.skip("Ustaw RTSP_TEST_URL, aby zmierzyć dostępny strumień testowy.")
    if shutil.which(settings.ffprobe_binary) is None:
        pytest.skip("FFprobe nie jest zainstalowany.")

    host = urlsplit(source_url).hostname
    if not host:
        pytest.fail("RTSP_TEST_URL nie zawiera prawidłowej nazwy hosta.")
    previous_hosts = settings.rtsp_allowed_hosts
    settings.rtsp_allowed_hosts = (host,)
    started_at = time.monotonic()
    try:
        load_rtsp(source_url)
    finally:
        settings.rtsp_allowed_hosts = previous_hosts

    elapsed = time.monotonic() - started_at
    assert elapsed <= 15.0, f"Probe RTSP trwał {elapsed:.2f} s"
