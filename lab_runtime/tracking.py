"""Check same-slide and same-drop identity against the original evidence for this run."""

import math

# The stereo matcher permits a 4 mm residual for the two independently estimated
# centers. This is an association gate, not a claim of absolute positioning accuracy.
ASSOCIATION_MM = 4.0


def _xy(point):
    return (
        isinstance(point, (list, tuple))
        and len(point) == 2
        and all(type(v) in (int, float) and math.isfinite(v) for v in point)
    )


def _corners(frame):
    points = frame.get("slide_polygon_xy")
    return (
        points
        if isinstance(points, (tuple, list))
        and len(points) == 4
        and all(map(_xy, points))
        else None
    )


def _single_drop_center(frame):
    drops = frame.get("drops", [])
    if frame.get("center_quality", frame.get("quality")) == "ok" and len(drops) == 1:
        row = drops[0]
        if row.get("status") == "matched" and _xy(row.get("center_xy")):
            return row["center_xy"]
    return None


def assess_observation(run: dict, observation: dict) -> str | None:
    """Flag an identity change; ordinary glare / occlusion can still be reobserved."""
    if observation.get("kind") != "observation":
        return None
    history = run["observations"]
    reference = next(
        (
            frame
            for frame in reversed(history)
            if frame["kind"] == "reference"
            and frame.get("quality") == "ok"
            and not frame.get("drops")
        ),
        None,
    )
    if reference is None:
        return (
            "Drop identity cannot be verified without this run's clean-slide reference."
        )
    center = _single_drop_center(observation)
    for key in ("calibration_revision", "camera_ids", "camera_order"):
        if center is not None and (
            reference.get(key) is None or observation.get(key) is None
        ):
            return "The camera identity or registration of this drop could not be verified."
        if (
            reference.get(key) != observation.get(key)
            and observation.get(key) is not None
        ):
            return "Camera identity or registration changed since the empty-slide reference."

    witness = observation.get("slide_center_xy")
    reference_center = reference.get("slide_center_xy")
    vertices, original = _corners(observation), _corners(reference)
    if not (_xy(reference_center) and _xy(witness) and original and vertices):
        if center is None:
            return None  # An obscured frame provides no further identity evidence.
        return "The drop has no verifiable slide registration in this pair."

    # Corners are interchangeable under a change of detector enumeration order.
    # A two-way distance catches both translation and rotation around the center.
    corner_shift = max(
        min(math.dist(p, q) for q in other)
        for points, other in ((original, vertices), (vertices, original))
        for p in points
    )
    if max(math.dist(reference_center, witness), corner_shift) > ASSOCIATION_MM:
        return "The registered slide moved more than 4 mm from its clean reference; inspect both frames."

    if sum(row.get("status") == "matched" for row in observation.get("drops", [])) > 1:
        return "Several stereo-matched drops are visible. The tracked drop's identity requires review."
    if center is None:
        return None
    # The registered A–D marks bound a 200 x 200 mm bed square.
    if any(v < 0 or v > 200 for v in center):
        return "The measured drop center is outside the registered A–D bed area."
    interval = run.get("deposition_interval")
    if not interval:
        return (
            None  # The landing point can legitimately differ from the planned target.
        )

    # Use the original observed landing, not the last candidate. Glare and
    # gradual identity changes must never reset the association origin.
    for frame in history:
        if frame["kind"] == "observation" and frame.get("captured_at") == interval[1]:
            first = _single_drop_center(frame)
            if first is not None:
                if math.dist(center, first) > ASSOCIATION_MM:
                    return "The detected center is more than 4 mm from the first observed landing. Confirm this is the same drop."
                return None
    return "The original observed landing is missing. Drop identity cannot be verified."
