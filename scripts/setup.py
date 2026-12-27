"""Konfiguracja lokalna i zweryfikowane pobieranie modeli."""

import argparse
import base64
import hashlib
import io
import json
import os
import secrets
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/48b10fa505aeb51fbd127fc60a5c660040e823b7/models"
SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
WHISPER = "https://huggingface.co/Systran/faster-whisper-tiny/resolve/d90ca5fe260221311c53c58e660288d3deb8d356"
TESS = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd"
MODELS = {
    "face.onnx": (
        "https://huggingface.co/deepghs/yolo-face/resolve/f021c3c2ca45fff1a575b5925c3a9d3ef1eb4a43/yolov8n-face/model.onnx",
        "fd27189bfe5750a017648445700473459a6d02e7c3b0a3bfd8a54af77dd3b046",
    ),
    "plate.onnx": (
        "https://huggingface.co/joker5914/yolov8n-license-plate/resolve/8286762929bd4b111a19186f2a05e0a5940b6088/best.onnx",
        "a599289e5c25ab693fd7c6a152093f95fc34aef9b59b2c798127173e6e7ba2d9",
    ),
    "text.onnx": (
        f"{ZOO}/text_detection_ppocr/text_detection_en_ppocrv3_2023may.onnx",
        "03f550c6b406fda8bf54bd8327815f6c7e2edd98cea02348c93d879254366587",
    ),
    "yunet.onnx": (
        f"{ZOO}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "sface.onnx": (
        f"{ZOO}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
    ),
    "speaker.onnx": (
        f"{SHERPA}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34.onnx",
        "6928c40c3b5c695352998c261cb6f2250c4e52a991e324c0f63c2e10fe7c31f8",
    ),
    "diarization.onnx": (
        f"{SHERPA}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
    ),
    "tessdata/eng.traineddata": (
        f"{TESS}/eng.traineddata",
        "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
    ),
    "tessdata/pol.traineddata": (
        f"{TESS}/pol.traineddata",
        "c4476cdbc0e33d898d32345122b7be1cbf85ace15f920f06c7714756e1ef79b2",
    ),
    "whisper-tiny/model.bin": (
        f"{WHISPER}/model.bin",
        "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1",
    ),
    "whisper-tiny/config.json": (
        f"{WHISPER}/config.json",
        "a73a28cdfe1c43ccc7202fa333d1f89c202477271407ae9a7f19afa52039cac8",
    ),
    "whisper-tiny/tokenizer.json": (
        f"{WHISPER}/tokenizer.json",
        "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    ),
    "whisper-tiny/vocabulary.txt": (
        f"{WHISPER}/vocabulary.txt",
        "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
    ),
}


def checksum(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def download_model(directory: Path, name: str) -> str:
    url, expected = MODELS[name]
    destination = directory / name
    if destination.is_file() and checksum(destination) == expected:
        return f"{name} jest gotowy"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        stage = Path(work) / "model"
        with (
            urllib.request.urlopen(url, timeout=90) as response,
            stage.open("wb") as target,
        ):
            if name == "diarization.onnx":
                data = io.BytesIO(response.read(8_000_000))
                with tarfile.open(fileobj=data, mode="r:bz2") as archive:
                    member = archive.extractfile(
                        "sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
                    )
                    if member is None:
                        raise ValueError("Archiwum nie zawiera modelu diarizacji.")
                    with member:
                        shutil.copyfileobj(member, target)
            else:
                shutil.copyfileobj(response, target)
        if checksum(stage) != expected:
            raise ValueError(f"Nieprawidłowa suma SHA-256: {name}")
        stage.replace(destination)
    return f"Pobrano {name}"


def init() -> None:
    import pyotp

    password = secrets.token_urlsafe(20)
    secret = pyotp.random_base32()
    replacements = {
        "JWT_SECRET_KEY": secrets.token_urlsafe(48),
        "AES_256_KEY_BASE64": base64.b64encode(secrets.token_bytes(32)).decode(),
        "DEFAULT_ADMIN_PASSWORD": password,
        "DEFAULT_ADMIN_TOTP_SECRET": secret,
    }
    template = Path(".env.example").read_text(encoding="utf-8")
    content = (
        "\n".join(
            f"{key}={replacements[key]}"
            if (key := line.partition("=")[0]) in replacements
            else line
            for line in template.splitlines()
        )
        + "\n"
    )
    with os.fdopen(
        os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as target:
        target.write(content)
    print("Konto lokalne: admin")
    print(f"Hasło: {password}")
    print(f"Klucz TOTP (6 cyfr, 30 s): {secret}")


def user_operation(args) -> None:
    from sqlalchemy import select
    from app.auth.totp import seal_totp
    from app.config import settings
    from app.database import SessionLocal
    from app.models import AuditLog, TotpUse, UserAccount

    with SessionLocal() as session:
        user = session.scalar(
            select(UserAccount).where(
                UserAccount.username == args.username.strip().casefold()
            )
        )
        if user is None:
            raise ValueError("Uruchom backend i utwórz konto operatora.")
        if args.action == "totp":
            import pyotp

            secret = pyotp.random_base32()
            user.totp_secret_ciphertext = seal_totp(secret, user.id)
            last_used = session.get(TotpUse, user.id)
            if last_used is not None:
                session.delete(last_used)
            session.add(
                AuditLog(
                    action="auth.totp_reset_local",
                    actor=str(user.id),
                    target_id=user.id,
                )
            )
            session.commit()
            print(f"Nowy klucz TOTP dla {user.username}: {secret}")
            return

        path = settings.reporter_consents_path
        if path is None:
            raise ValueError("Ustaw REPORTER_CONSENTS_PATH w .env.")
        path.parent.mkdir(parents=True, exist_ok=True)
        records = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        record = {
            "operator_id": str(user.id),
            "reporter_id": args.reporter_id,
            "record_id": args.record_id,
        }
        if record not in records:
            records.append(record)
        with tempfile.TemporaryDirectory(dir=path.parent) as work:
            stage = Path(work) / "consents.json"
            stage.write_text(
                json.dumps(records, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            stage.chmod(0o600)
            stage.replace(path)
        print("Zapisano identyfikator zweryfikowanej zgody.")


def main() -> None:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "backend"))
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init")
    models = commands.add_parser("models")
    models.add_argument("--directory", type=Path, default=Path("models"))
    totp = commands.add_parser("totp")
    totp.add_argument("username")
    consent = commands.add_parser("allow-reporter")
    consent.add_argument("username")
    consent.add_argument("reporter_id")
    consent.add_argument("record_id")
    args = parser.parse_args()
    try:
        if args.action == "models":
            with ThreadPoolExecutor(max_workers=4) as executor:
                for message in executor.map(
                    lambda name: download_model(args.directory, name), MODELS
                ):
                    print(message)
        elif args.action == "init":
            init()
        else:
            user_operation(args)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
