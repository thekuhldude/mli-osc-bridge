"""rig.json: which patched fixtures belong to which cell of a draft.

A draft knows 3 heights x 3 columns, optionally with a depth.  Everything about the real
rig (how many columns, which fixtures are "center", colours, flash timing) is a setting here.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

HEIGHTS = ("truss", "mid", "floor")
COLUMNS = ("left", "center", "right")
DEPTHS = ("front", "back")


class RigError(ValueError):
    """rig.json does not fit the draft format or the patch."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")     # a typo must not be ignored silently


class Flash(_Strict):
    hold_s: float = Field(default=0.1, ge=0.03)   # the fade-out needs its own event time
    fade_s: float = Field(default=1.0, ge=0)
    floor_pct: float = Field(default=0, ge=0, le=100)   # rest level, percent of the drafted level


class CyclesPerBeat(_Strict):
    pulse: float = Field(default=1, gt=0)
    chase: float = Field(default=0.25, gt=0)
    strobe: float = Field(default=4, gt=0)
    color_change: float = Field(default=1, gt=0)
    ab_switch: float = Field(default=1, gt=0)


class Rig(_Strict):
    # cells[height][column] = [ids]  or  {"front": [ids], "back": [ids]}
    cells: dict[str, dict[str, list[int] | dict[str, list[int]]]]
    colors: dict[str, tuple[int, int, int]] = Field(default_factory=dict)
    flash: Flash = Field(default_factory=Flash)
    cycles_per_beat: CyclesPerBeat = Field(default_factory=CyclesPerBeat)
    chase_reverse: bool = False

    @field_validator("cells")
    @classmethod
    def _check_cells(cls, cells: dict[str, Any]) -> dict[str, Any]:
        if set(cells) != set(HEIGHTS) or any(set(row) != set(COLUMNS) for row in cells.values()):
            raise ValueError(f"cells needs exactly the rows {HEIGHTS} with the columns {COLUMNS}")
        seen: set[int] = set()
        for height in HEIGHTS:
            for column in COLUMNS:
                cell = cells[height][column]
                if isinstance(cell, dict) and set(cell) != set(DEPTHS):
                    raise ValueError(f"{height}/{column}: a cell with depth needs front and back")
                for fid in _ids(cell):
                    if fid in seen:
                        raise ValueError(f"fixture {fid} is in more than one cell")
                    seen.add(fid)
        if not seen:
            raise ValueError("no fixtures in any cell")
        return cells

    @field_validator("colors")
    @classmethod
    def _check_colors(cls, colors: dict[str, tuple[int, int, int]]) -> dict[str, tuple[int, int, int]]:
        for name, rgb in colors.items():
            if any(not 0 <= v <= 255 for v in rgb):
                raise ValueError(f"colour {name}: values must be 0-255")
        return colors

    @property
    def fixtures(self) -> list[int]:
        return [fid for h in HEIGHTS for c in COLUMNS for fid in _ids(self.cells[h][c])]

    def in_cell(self, height: str, column: str, depths: set[str]) -> list[int]:
        """Fixtures of a cell; *depths* only matters if the rig splits this cell."""
        cell = self.cells[height][column]
        if isinstance(cell, list):
            return list(cell)
        return [fid for d in DEPTHS if d in depths for fid in cell[d]]

    def shows_depth(self, height: str, column: str) -> bool:
        return isinstance(self.cells[height][column], dict)

    def check_against(self, patched: list[dict[str, Any]]) -> list[str]:
        """Raise if a fixture is not patched; return warnings for unused ones."""
        ids = {int(f["id"]) for f in patched}
        missing = [fid for fid in self.fixtures if fid not in ids]
        if missing:
            raise RigError(f"rig.json uses fixtures that are not patched: {missing}")
        unused = sorted(ids - set(self.fixtures))
        return [f"Fixtures {unused} are patched but not in rig.json; they stay unused."] if unused else []


def _ids(cell: list[int] | dict[str, list[int]]) -> list[int]:
    return list(cell) if isinstance(cell, list) else [f for d in DEPTHS for f in cell.get(d, [])]


def load_rig(path: Path) -> Rig:
    try:
        return Rig(**json.loads(Path(path).read_text(encoding="utf-8")))
    except (json.JSONDecodeError, TypeError) as exc:
        raise RigError(f"{path} is not valid JSON: {exc}") from exc
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise RigError(f"{path}: {details}") from exc
