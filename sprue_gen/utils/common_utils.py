#  SHARED BUILD SETTINGS AND REPORTING
# Used by every step of the sprue build: debug output, the settings every
# step reads (BuildConfig), and the problems collected for the user (BuildReport).

import math
from dataclasses import dataclass, field

DEBUG = False
GATE_MAX_FACING_ANGLE_DEG = 10.0


def debug(*args):
    """Print to the system console when DEBUG is on."""
    if DEBUG:
        print("[SPRUE]", *args)


@dataclass(frozen=True)
class BuildConfig:
    """Every setting the sprue build uses. All lengths are in mm."""

    min_weight: float  # painted weight a vertex needs to count as gate priority
    runner_spacing: float  # gap between parts (UI: Piece spacing)
    gate_length: (
        float  # how far a gate sticks out past the part's edge (UI: Gate length)
    )
    gate_diameter: float
    gate_volume_step: (
        float  # part volume needed for each extra gate (UI: gate volume step)
    )
    max_gates_per_part: int  # (UI: max gates per part)
    frame_padding: float  # gap between the outermost part and the frame
    frame_diameter: float  # diameter of the round frame bars

    sprue_height: float = 30.0  # height of the central injection sprue
    injection_diameter: float = 10.0  # This is a guess but can be adjusted later
    max_row_width: float = (
        90.0  # how far a row can extend from the sprue before wrapping
    )
    runner_diameter: float = (
        3.0  # diameter of the round runners (must be under runner_spacing)
    )
    feeder_clearance: float = 1.0  # how close a feeder may get to a part

    min_gate_gap_ratio: float = 0.35  # closest two gates may be, as a fraction of the part's bounding box diagonal
    min_painted_gate_gap: float = 10.0  # closest a gate may be to another when it goes on a different painted region
    min_gate_fit: float = (
        0.75  # how much of the gate's end must sit on flat surface (1.0 = all of it)
    )
    max_gate_slope_deg: float = 10.0  # steepest a gate may climb or drop (0 = flat)
    fallback_gate_fit: float = (
        0.5  # extra gates settle for this if nothing fits as well as min_gate_fit
    )
    gate_embed_depth: float = (
        0.5  # how far gates sink into the part so they are fully "on" it
    )

    gate_extend_max_distance: float = (
        15.0  # a gate this close to the Y trunk or outer frame runs straight into it
    )
    gate_extend_overlap: float = (
        1.0  # how far the link bar goes into the wall so the two meshes overlap
    )

    @classmethod
    def from_settings(cls, settings):
        """Build the config from the scene's SprueGenProperties."""
        runner_spacing = settings.piece_spacing
        return cls(
            min_weight=settings.gate_priority_min_weight,
            runner_spacing=runner_spacing,
            # Keep the gate base inside the gap between parts, clear of the neighbouring part
            gate_length=min(
                settings.gate_length, runner_spacing - cls.runner_diameter / 2
            ),
            gate_diameter=settings.gate_diameter,
            gate_volume_step=settings.gate_volume_step,
            max_gates_per_part=settings.max_gates_per_piece,
            frame_padding=settings.frame_padding,
            frame_diameter=settings.frame_diameter,
        )

    @property
    def gate_radius(self):
        return self.gate_diameter / 2

    @property
    def max_gate_slope(self):
        """max_gate_slope_deg as rise over run."""
        return math.tan(math.radians(self.max_gate_slope_deg))


@dataclass
class BuildReport:
    """Problems found while building, turned into messages for the operator to report."""

    missing_priority: bool = False  # some part had no painted gate priority
    unfaceable_parts: list = field(
        default_factory=list
    )  # paint can't face a gate once lying flat
    avoid_touched_parts: list = field(
        default_factory=list
    )  # a gate had to touch an avoid area
    poor_fit_parts: list = field(
        default_factory=list
    )  # (part name, fit) where gate 1 doesn't sit flat
    missing_gate_parts: list = field(
        default_factory=list
    )  # (part name, extra gates wanted, placed)

    def add_part(self, placed):
        """Note any orientation problem with a placed part (a layout_utils.PlacedPart)."""
        if not placed.has_priority:
            self.missing_priority = True
        elif not placed.gate_can_face:
            self.unfaceable_parts.append(placed.obj.name)

    def add_gates(self, part_name, part_gates):
        """Note any gating problem on a part (a gates_utils.PartGates)."""
        if not part_gates.first_fit_ok:
            self.poor_fit_parts.append((part_name, part_gates.first_fit))
        if part_gates.extra_placed < part_gates.extra_wanted:
            self.missing_gate_parts.append(
                (part_name, part_gates.extra_wanted, part_gates.extra_placed)
            )
        if part_gates.touched_avoid:
            self.avoid_touched_parts.append(part_name)

    def messages(self, gate_count, runner_count, link_count, part_count):
        """Every message for the user, as [(level, text), ...], warnings first."""
        messages = []
        if self.missing_priority:
            messages.append(("WARNING", "Some parts had no painted gate priority."))

        if self.unfaceable_parts:
            messages.append(
                (
                    "WARNING",
                    "Painted area can't face a gate with the part lying flat "
                    "(paint a side edge instead): " + ", ".join(self.unfaceable_parts),
                )
            )

        if self.avoid_touched_parts:
            messages.append(
                (
                    "WARNING",
                    "No gate spot clear of the avoid paint, so a gate touches it on: "
                    + ", ".join(self.avoid_touched_parts),
                )
            )

        if self.poor_fit_parts:
            descriptions = [
                f"{part_name} ({fit * 100:.0f}% fit)"
                for part_name, fit in self.poor_fit_parts
            ]
            messages.append(
                ("WARNING", "Gate does not sit flat on: " + ", ".join(descriptions))
            )

        if self.missing_gate_parts:
            descriptions = [
                f"{part_name} (wanted {wanted + 1} gates, placed {placed + 1})"
                for part_name, wanted, placed in self.missing_gate_parts
            ]
            messages.append(
                (
                    "WARNING",
                    "Fewer gates than the volume called for: "
                    + ", ".join(descriptions),
                )
            )

        messages.append(
            (
                "INFO",
                f"Sprue built: {gate_count} gate(s), {runner_count} runner(s), "
                f"{link_count} gate(s) linked straight to a wall, {part_count} part(s) joined",
            )
        )
        return messages
