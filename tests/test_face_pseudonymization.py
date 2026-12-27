"""Testy lokalnej ścieżki maskowania twarzy w nagraniu wideo."""

import cv2
import numpy as np

from app.ai.face_tracker import FaceBox
from app.config import settings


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
    def detect(self, frame) -> tuple[FaceBox, ...]:
        return (FaceBox(20, 20, 76, 76, 1.0),)


def test_result_masks_faces_and_original_can_be_restored(
    tmp_path, monkeypatch, session_factory
) -> None:
    from fractions import Fraction
    from uuid import uuid4

    import av
    from fastapi.testclient import TestClient
    from app.auth.security import create_access_token
    from app.crypto_retention.media_cipher import MAGIC
    from app.database import get_db
    from app.main import app

    source = tmp_path / "source.mp4"
    with av.open(str(source), "w") as output:
        track = output.add_stream("libx264", rate=5)
        track.width, track.height, track.pix_fmt = 1280, 720, "yuv420p"
        for index in range(5):
            frame = av.VideoFrame.from_ndarray(
                np.full((720, 1280, 3), 210, np.uint8), format="bgr24"
            )
            frame.pts, frame.time_base = index, Fraction(1, 5)
            for packet in track.encode(frame):
                output.mux(packet)
        for packet in track.encode(None):
            output.mux(packet)

    original = source.read_bytes()
    monkeypatch.setattr(settings, "media_storage_root", tmp_path / "media")
    monkeypatch.setattr(settings, "media_work_root", tmp_path / "work")
    monkeypatch.setattr("app.ai.vision.model_path", lambda name: tmp_path / name)
    monkeypatch.setattr("app.ai.vision._yolo", lambda *_: FixedFaceDetector())
    monkeypatch.setattr("app.crypto_retention.media_cipher.BLOCK_SIZE", 512)

    def db():
        with session_factory() as session:
            yield session

    user = str(uuid4())
    token = create_access_token(
        user_id=user, scopes=["media:write", "media:decrypt", "stats:read:own"]
    )
    headers = {"Authorization": f"Bearer {token}"}
    app.dependency_overrides[get_db] = db
    try:
        with TestClient(app) as client:
            upload = client.post(
                "/api/media/upload",
                files={"file": ("source.mp4", original, "video/mp4")},
                headers=headers,
            )
            assert upload.status_code == 201, upload.text
            storage = settings.media_storage_root
            assert all(
                path.read_bytes().startswith(MAGIC)
                for path in (storage / "uploads").iterdir()
            )
            input_id = upload.json()["id"]
            response = client.post(
                f"/api/media/{input_id}/process",
                json={"categories": ["FACE"], "retention_seconds": 30},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            media_id = response.json()["media"]["id"]
            assert (
                client.get(f"/api/media/{input_id}/result", headers=headers).status_code
                == 404
            )
            assert all(
                path.read_bytes().startswith(MAGIC)
                for folder in ("originals", "results")
                for path in (storage / folder).iterdir()
            )
            result = client.get(f"/api/media/{media_id}/result", headers=headers)
            assert result.status_code == 200
            result_path = tmp_path / "result.mp4"
            result_path.write_bytes(result.content)
            with av.open(str(result_path)) as video:
                processed = next(video.decode(video=0)).to_ndarray(format="bgr24")
            assert np.max(processed[30:66, 30:66]) < 10
            assert np.mean(processed[100:170, 100:170]) > 190
            assert (
                client.get(f"/api/media/{media_id}/original", headers=headers).content
                == original
            )
            viewer = create_access_token(user_id=user, scopes=["media:write"])
            assert (
                client.get(
                    f"/api/media/{media_id}/original",
                    headers={"Authorization": f"Bearer {viewer}"},
                ).status_code
                == 403
            )
            report = client.get(f"/api/stats/media/{media_id}", headers=headers)
            assert report.status_code == 200, report.text
            assert report.json()["faces"] == 5
            assert report.json()["output_bytes"] == len(result.content)
    finally:
        app.dependency_overrides.pop(get_db, None)
