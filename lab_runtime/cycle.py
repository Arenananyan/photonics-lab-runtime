"""Public step schema shared by the chat tool, HTTP API and device planner."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from .hardware.printer_policy import MAX_ABSOLUTE_XY_SPEED, MAX_Z_SPEED


class CycleSpeeds(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    xy_mm_s: Annotated[float, Field(gt=0, le=MAX_ABSOLUTE_XY_SPEED)]
    z_mm_s: Annotated[float, Field(gt=0, le=MAX_Z_SPEED)]


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


Coordinate = Annotated[float, Field(allow_inf_nan=False)]
XY = Annotated[list[Coordinate], Field(min_length=2, max_length=2)]
XYZ = Annotated[list[Coordinate], Field(min_length=3, max_length=3)]

class DropletRecipe(Step):
    material: str = Field(title="Loaded material", description="Single-line name of the material in this pump for this experiment.",
                          min_length=1, max_length=200, pattern=r"^[^\u0000-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069]+$")
    power_pct: int = Field(title="One-droplet pump power (%)", description="Forward power calibrated for one droplet, in whole percent.",
                           ge=1, le=100)
    seconds: float = Field(title="One-droplet pulse duration (seconds)", description="Pump-on time calibrated for one droplet, in seconds.",
                           gt=0)

    @field_validator("material")
    @classmethod
    def material_name(cls, value):
        if not value.strip():
            raise ValueError("Enter the name of the loaded material.")
        return value.strip()


PumpKey = Literal["1", "2", "3", "4"]
DropletSettings = dict[PumpKey, DropletRecipe]
_recipes = TypeAdapter(DropletSettings)


def normalized_droplet_settings(values):
    return {channel: recipe.model_dump() for channel, recipe in _recipes.validate_python(values, strict=True).items()}


def droplet_recipe(settings, channel):
    if not settings or str(channel) not in settings:
        raise ValueError(f"Specify the material, power and duration for one droplet from pump {channel} in this experiment.")
    return settings[str(channel)]


class OutletTarget(Step):
    channel: Annotated[int, Field(ge=1, le=4)]
    target_xy: XY = Field(description="Outlet target in bed millimetres [X, Y].")
    target_z_mm: float | None = Field(default=None, description="Optional confirmation of the calibrated absolute printer Z.")


class DropletStep(OutletTarget):
    action: Literal["droplet"]


class PumpStep(OutletTarget):
    action: Literal["pump"]
    power_pct: Annotated[int, Field(ge=1, le=100)]
    seconds: Annotated[float, Field(gt=0)]


class MoveStep(Step):
    action: Literal["move"]
    tool: Literal["nozzle", "raman"]
    target_xyz: XYZ = Field(description="Tool target X, Y in bed millimetres, followed by absolute printer Z.")


class CaptureStep(Step):
    action: Literal["capture"]


class CameraPairStep(Step):
    """Two unregistered frames at the reviewed camera pose, including on Windows."""
    action: Literal["camera_pair"]


class SpectrumSettings(Step):
    integration_ms: float = Field(ge=0.01, le=60000, description="Detector integration time in ms per scan.")
    averages: int = Field(default=1, ge=1, le=100)
    serial: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,10}$",
                               description="AvaSpec USB serial. Required if multiple instruments are detected.")
    excitation_nm: float | None = Field(default=None, ge=1, le=100000,
                                        description="Known excitation wavelength for calculating shift only.")

    @model_validator(mode="after")
    def bounded_exposure(self):
        if self.integration_ms * self.averages > 60000:
            raise ValueError("Integration time times averages may not exceed 60000 ms per spectrum.")
        return self


class SpectrumStep(SpectrumSettings):
    action: Literal["spectrum"]
    target_xyz: XYZ = Field(description="Raman spot bed X/Y and verified absolute printer Z in mm.")


class HomeStep(Step):
    action: Literal["home"]


CycleStep = Annotated[PumpStep | DropletStep | MoveStep | CaptureStep | CameraPairStep | SpectrumStep | HomeStep, Field(discriminator="action")]
CycleSteps = Annotated[list[CycleStep], Field(min_length=1, max_length=100)]
_steps = TypeAdapter(CycleSteps)


def normalized_steps(values):
    return [step.model_dump(exclude_none=True) for step in _steps.validate_python(values)]


class PumpSite(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    target_xy: XY
    pump_working_z_mm: Annotated[dict[Literal["1", "2", "3", "4"], Coordinate], Field(min_length=1)]


_sites = TypeAdapter(list[PumpSite])


def site_heights(profile):
    """Index point-specific calibration. An ambiguous site must never supply an executable Z."""
    heights = {}
    for site in _sites.validate_python(profile.get("pump_sites", []), strict=True):
        point = tuple(site.target_xy)
        if point in heights:
            raise ValueError(f"Duplicate pump_sites calibration at bed XY {list(point)}.")
        heights[point] = site.pump_working_z_mm
    return heights
