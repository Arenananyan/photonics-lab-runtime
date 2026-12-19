"""Stream an explicitly assigned pair of V4L2 devices on Linux, without recording."""

from pathlib import Path
import re
import struct
import sys

import cv2


def devices(ids):
    names = []
    for value in ids:
        path = Path(value).resolve(strict=True)
        if not re.fullmatch(r"/dev/video[0-9]+", str(path)) or not path.is_char_device():
            raise ValueError("Assign two V4L2 camera paths.")
        names.append(str(path))
    if len(set(names)) != 2 or len(names) != 2:
        raise ValueError("Two distinct camera paths are required.")
    return names


def main(ids):
    cameras = []
    try:
        for name in devices(ids):
            cam = cv2.VideoCapture(name, cv2.CAP_V4L2)
            cameras.append(cam)
            if not cam.isOpened():
                raise RuntimeError("Cannot open camera")
        while True:
            if not all(cam.grab() for cam in cameras):
                break
            for cam in cameras:
                valid, frame = cam.retrieve()
                if not valid:
                    return
                height, width = frame.shape[:2]
                if width > 1280:
                    frame = cv2.resize(frame, (1280, max(1, round(height * 1280 / width))))
                ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 82])
                if not ok:
                    return
                sys.stdout.buffer.write(struct.pack("<I", jpeg.nbytes))
                sys.stdout.buffer.write(jpeg.tobytes())
            sys.stdout.buffer.flush()
    finally:
        for cam in cameras:
            cam.release()


if __name__ == "__main__":
    main(sys.argv[1:])
