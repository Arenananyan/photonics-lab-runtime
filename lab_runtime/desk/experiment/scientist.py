"""Select a vessel using the measured heights of the current scene."""
from .codex import CodexDecision
from .groq import GroqCoordinator

GOAL = "Choose the shorter vessel for the water demo."


class Scientist:
    def __init__(self, *, use_codex=False):
        self.model = (
            CodexDecision() if use_codex else
            GroqCoordinator("GROQ_SCIENTIST_MODEL", "openai/gpt-oss-120b")
        )

    @property
    def engine(self):
        return self.model.model if self.model.configured else "local rule"

    def choose_vessel(self, vessels):
        if not self.model.configured:
            shorter, taller = sorted(vessels, key=lambda vessel: vessel.height_mm)
            if shorter.height_mm == taller.height_mm:
                return "", "The measured heights are equal."
            return shorter.vessel_id, f"{shorter.height_mm:g} mm is less than {taller.height_mm:g} mm."

        decision = self.model.decide(
            "You are the scientist for a simulated water experiment. "
            "Select the vessel with the smaller measured height. Return its ID and a short "
            "reason based on the measurements. Use an empty vessel ID if there is no unique shorter vessel.",
            {"goal": GOAL, "observations": [
                {"vessel_id": vessel.vessel_id, "height_mm": vessel.height_mm} for vessel in vessels
            ]},
            {
                "vessel_id": {"type": "string", "enum": ["", *(vessel.vessel_id for vessel in vessels)]},
                "message": {"type": "string"},
            },
        )
        return decision["vessel_id"], decision["message"]
