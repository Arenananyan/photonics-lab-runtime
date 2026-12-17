"""Small, explicitly synthetic acquisition for future Raman adapter contract checks."""

import csv
from math import exp
from pathlib import Path
from uuid import uuid4


def spectral_fixture(runner, language):
    if runner.mode != "simulation":
        raise ValueError(
            "Offline spectral fixtures are only available in simulation mode."
        )
    rid = uuid4().hex
    relative = Path("runs", rid, "synthetic-spectrum.csv")
    path = runner.root / relative
    path.parent.mkdir(parents=True)
    with path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["simulation", "shift_cm_1", "synthetic_counts"])
        writer.writerows(
            (True, x, round(9 + 70 * exp(-(((x - 1000) / 40) ** 2)), 3))
            for x in range(200, 1801, 5)
        )
    now = runner.clock()
    row = dict(
        id=rid,
        goal="Offline Raman interface fixture",
        mode="simulation",
        status="completed",
        stage="fixture",
        revision=0,
        created_at=now,
        next_due=None,
        provider="fixture",
        language=language,
        answers=[],
        observations=[],
        ticket=None,
        question=None,
        plan=None,
        report={
            "summary": "Synthetic spectrum for interface testing.",
            "mode": "simulation",
            "artifact": relative.as_posix(),
            "limitations": "Synthetic counts. No instrument was used.",
        },
    )
    with runner.store.tx():
        runner.save(row, "synthetic_spectrum", row["report"])
    return runner.store.snapshot(rid)
