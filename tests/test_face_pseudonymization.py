"""Testy lokalnej ścieżki maskowania twarzy w nagraniu wideo."""

from pathlib import Path

import cv2
import numpy as np

from app.ai.face_tracker import FaceBox
from app.auth.security import AuthenticatedPrincipal
from app.config import settings
from app.crypto_retention.cipher import decrypt_fragment
from app.media.loader import MediaInfo
from app.media.transcoder import FFmpegTranscoder
from app.models import PseudonymizationCategory
from app.services import runtime
from app.ai.pipeline import ProcessingConfig


def test_local_opencv_cascade_loads_and_ignores_blank_frame() -> None:
    from app.ai.opencv_face import OpenCVHaarFaceDetector

    detector = OpenCVHaarFaceDetector()
    encoded, frame = cv2.imencode(".jpg", np.full((120, 120, 3), 255, dtype=np.uint8))

    assert encoded
    assert detector.detect(frame.tobytes()) == ()


def test_opencv_cascade_is_available_for_profile_faces() -> None:
    from app.ai.opencv_face import OpenCVHaarFaceDetector

    detector = OpenCVHaarFaceDetector()
    assert len(detector._classifiers) == 2


class FixedFaceDetector:
    def detect(self, frame_jpeg: bytes) -> tuple[FaceBox, ...]:
        _ = frame_jpeg
        return (FaceBox(20, 20, 76, 76, 1.0),)


def test_video_processor_masks_detected_faces_and_records_reversible_region(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "source.mp4"
    writer = cv2.VideoWriter(
        str(source),
        cv2.VideoWriter_fourcc(*"mp4v"),
        5.0,
        (96, 96),
    )
    assert writer.isOpened()
    frame = np.indices((96, 96)).sum(axis=0).astype(np.uint8)
    image = np.stack((frame, np.flipud(frame), np.fliplr(frame)), axis=2)
    for _ in range(5):
        writer.write(image)
    writer.release()

    monkeypatch.setattr(settings, "media_storage_root", tmp_path)
    monkeypatch.setattr(
        runtime,
        "load_file",
        lambda path: MediaInfo(
            source=path,
            container="mp4",
            duration_seconds=1.0,
            video_codec="mpeg4",
            audio_codec=None,
            width=96,
            height=96,
        ),
    )
    monkeypatch.setattr(
        "app.ai.opencv_face.OpenCVHaarFaceDetector",
        FixedFaceDetector,
    )

    def copy_silent_video(
        self: FFmpegTranscoder,
        silent_video_path: Path,
        original_media_path: Path,
        output_path: Path,
        **kwargs: object,
    ) -> Path:
        _ = self, original_media_path, kwargs
        output_path.write_bytes(silent_video_path.read_bytes())
        return output_path

    monkeypatch.setattr(
        FFmpegTranscoder,
        "mux_original_audio",
        copy_silent_video,
    )

    outcome = runtime.FFmpegMediaProcessor().process_file(
        source,
        media_id="test-media",
        config=ProcessingConfig(
            enabled_categories=frozenset({PseudonymizationCategory.FACE}),
        ),
    )

    assert outcome.output_path.is_file()
    assert outcome.reversible_manifest
    first_region = outcome.reversible_manifest[0]
    assert first_region["category"] == "FACE"
    assert first_region["associated_data"] == "face:test-media:0:1"
    restored_region = decrypt_fragment(
        first_region["ciphertext"],
        associated_data=first_region["associated_data"].encode("utf-8"),
        principal=AuthenticatedPrincipal(
            subject="test-owner",
            scopes=frozenset({"media:decrypt"}),
            token_id="test-token",
        ),
    )
    assert restored_region.startswith(b"\xff\xd8")

    original = cv2.VideoCapture(str(source))
    processed = cv2.VideoCapture(str(outcome.output_path))
    original_ok, original_frame = original.read()
    processed_ok, processed_frame = processed.read()
    original.release()
    processed.release()
    assert original_ok and processed_ok
    assert not np.array_equal(
        original_frame[20:76, 20:76],
        processed_frame[20:76, 20:76],
    )
