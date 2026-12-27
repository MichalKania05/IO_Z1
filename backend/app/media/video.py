"""Maskowanie klatek z zachowaniem ich czasu prezentacji."""

from collections.abc import Callable
from fractions import Fraction
from itertools import chain
from pathlib import Path

import av
import cv2

from app.ai.vision import VisualRun
from app.config import settings
from app.media.transcoder import MediaTranscodeError


def masked_video(
    source: Path,
    destination: Path,
    visual: VisualRun,
    duration: float,
    on_progress: Callable[[int, str], None] | None,
    on_preview: Callable[[bytes], None] | None = None,
    *,
    live: bool = False,
    time_offset: float = 0,
) -> None:
    try:
        with (
            av.open(str(source), options={"protocol_whitelist": "file,pipe"}) as inp,
            av.open(str(destination), "w") as out,
        ):
            track = next(
                item
                for item in inp.streams.video
                if not (item.disposition & av.stream.Disposition.attached_pic)
            )
            track.codec_context.thread_count = settings.inference_threads
            frames = inp.decode(track)
            first = next(frames, None)
            if first is None:
                raise MediaTranscodeError("Wideo nie zawiera dostępnych klatek.")
            orientation = first.rotation % 360
            rotate = {
                90: cv2.ROTATE_90_COUNTERCLOCKWISE,
                180: cv2.ROTATE_180,
                270: cv2.ROTATE_90_CLOCKWISE,
            }.get(orientation)
            rate = track.average_rate or track.guessed_rate or Fraction(25)
            clock = track.time_base or 1 / rate
            origin = Fraction(inp.start_time or 0, av.time_base)
            target = out.add_stream("libx264", rate=rate)
            width, height = (
                (first.height, first.width)
                if orientation in (90, 270)
                else (first.width, first.height)
            )
            target.width, target.height = (width + 1) // 2 * 2, (height + 1) // 2 * 2
            target.pix_fmt = "yuv420p"
            target.time_base = clock
            target.codec_context.time_base = clock
            target.codec_context.thread_count = settings.inference_threads
            target.options = {
                "preset": "ultrafast" if live else "veryfast",
                "crf": "20",
                "tune": "zerolatency",
            }
            previous, last_progress, next_preview = -1, -1, 0.0
            for frame in chain((first,), frames):
                if frame.pts is not None and frame.time_base:
                    tick = max(
                        previous + 1,
                        round((frame.pts * frame.time_base - origin) / clock),
                    )
                else:
                    tick = previous + max(1, round(1 / (rate * clock)))
                previous = tick
                timestamp = float(tick * clock)
                image = frame.to_ndarray(format="bgr24")
                if rotate is not None:
                    image = cv2.rotate(image, rotate)
                image = visual.process(image, time_offset + timestamp)
                if on_preview and timestamp >= next_preview:
                    next_preview = timestamp + 0.45
                    h, w = image.shape[:2]
                    preview = (
                        cv2.resize(
                            image,
                            (800, round(h * 800 / w)),
                            interpolation=cv2.INTER_AREA,
                        )
                        if w > 800
                        else image
                    )
                    ok, jpeg = cv2.imencode(".jpg", preview)
                    if ok:
                        on_preview(jpeg.tobytes())
                encoded = av.VideoFrame.from_ndarray(image, format="bgr24")
                if (encoded.width, encoded.height) != (target.width, target.height):
                    encoded = encoded.reformat(width=target.width, height=target.height)
                encoded.pts, encoded.time_base = tick, clock
                for packet in target.encode(encoded):
                    out.mux(packet)
                progress = min(83, 10 + int(timestamp / duration * 73))
                if on_progress and progress != last_progress:
                    on_progress(progress, "Maskowanie klatek")
                    last_progress = progress
            for packet in target.encode(None):
                out.mux(packet)
    except (av.FFmpegError, StopIteration) as error:
        raise MediaTranscodeError(
            "Nie można odczytać lub zapisać klatek wideo."
        ) from error
