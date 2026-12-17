"""Planar registration inputs for the calibrated lab stereo cameras."""

import hashlib
import json
import os
from pathlib import Path

import cv2
import numpy as np

IMAGE_SIZE = (1920, 1080)
CAPTURE_POSE = (100.0, 222.94, 200.0)
DEFAULT_PROFILE = Path(__file__).with_name("replacement-bed-20261212.json")


def profile_path(path=None):
    return Path(path or os.environ.get("LAB_BED_PROFILE") or DEFAULT_PROFILE)


def profile_data(path=None):
    file = profile_path(path)
    profile = json.loads(file.read_bytes())
    if (
        tuple(profile["image_size"]) != IMAGE_SIZE
        or tuple(profile["capture_printer_xyz_mm"]) != CAPTURE_POSE
    ):
        raise ValueError("Bed profile does not match the calibrated camera geometry.")
    patches = file.with_name(profile["mark_templates"]).read_bytes()
    return profile, patches


def calibration_revision(path=None):
    profile, patches = profile_data(path)
    return hashlib.sha256(
        json.dumps(profile, sort_keys=True).encode() + patches
    ).hexdigest()


def load_registration(path=None):
    profile, patches = profile_data(path)
    anchors = profile["anchors"]
    patches = cv2.imdecode(np.frombuffer(patches, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if (
        [a["mark"] for a in anchors] != list("ABCD")
        or patches is None
        or patches.shape != (38, 76)
    ):
        raise ValueError("Missing or invalid A/B/C/D camera templates.")
    return anchors, patches
