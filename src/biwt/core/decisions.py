"""
The user's decisions in one walkthrough run, as a JSON-ready dict.

``build_decisions`` reads the final state of a ``WalkthroughSession`` — what the
user ended up choosing at each step, not every click on the way there — and
returns plain ``dict`` / ``list`` / ``str`` / number / ``bool`` / ``None`` values,
so ``json.dumps`` needs no help.  It is built from the same session the result is,
at the same moment, so the record cannot disagree with the cells it describes.

Pure Python and duck-typed on the session: nothing here imports Qt.

Steps that did not run in this walkthrough appear with ``"shown": false`` rather
than being dropped, so a reader can tell "not asked" from "answered no".
"""

from __future__ import annotations

import math
import platform
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from importlib import metadata
from typing import Any, Optional

# Python distributions whose versions are recorded: the data stack a file is
# read through.  These change often and change what a file loads as.
_PY_PACKAGES = ("numpy", "pandas", "anndata", "rpy2", "anndata2ri")

# R packages behind .rds / .rda loading (see data_loader._load_r_file).
_R_PACKAGES = ("Seurat", "SeuratObject", "SingleCellExperiment",
               "SpatialExperiment", "SummarizedExperiment")


def _jsonable(value: Any) -> Any:
    """*value* with numpy scalars, tuples and non-finite floats made JSON-safe."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item") and callable(value.item):    # numpy scalar
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _domain(d) -> Optional[dict]:
    # `source` is left out: whether the domain used is the host's, the data's
    # or the user's can be read by comparing `domain_used` with
    # `host.preferred_domain` and `data_domain`, which are all in the record.
    if d is None:
        return None
    out = asdict(d)
    out.pop("source", None)
    return out


def _edit_step(s) -> dict:
    edit = s.cell_type_dict_on_edit or {}
    pre_image = s.intermediate_type_pre_image or {}
    return {
        "shown": s.cell_type_dict_on_edit is not None,
        "original_types": list(s.cell_types_list_original or []),
        "deleted": [orig for orig, kept in edit.items() if kept is None],
        "merged": {name: list(group) for name, group in pre_image.items()
                   if len(group) > 1},
        "mapping": dict(edit),
    }


def _rename_step(s) -> dict:
    final = s.cell_type_dict_on_rename or {}
    pre_image = s.intermediate_type_pre_image or {}
    # Renames are reported per surviving type (post-merge), which is what the
    # window shows one line edit for.
    renamed = {}
    for intermed, group in pre_image.items():
        new = final.get(group[0]) if group else None
        if new is not None and new != intermed:
            renamed[intermed] = new
    return {
        "shown": s.cell_types_list_final is not None,
        "renamed": renamed,
        "final_types": list(s.cell_types_list_final or []),
    }


def _templates_step(s) -> dict:
    # Content is left out on purpose: it is the template's text, already in the
    # file named by `path`, and would bury the decision under the data.
    return {
        "shown": bool(s.templates_assigned),
        "library_files": list(s.template_library_paths or []),
        "assigned": {
            ct: {"path": path, "template": name}
            for ct, (path, name, _content) in (s.cell_templates or {}).items()
        },
        "unassigned": [ct for ct in (s.cell_types_list_final or [])
                       if ct not in (s.cell_templates or {})],
    }


def _py_version(dist: str) -> Optional[str]:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return None


def _r_environment() -> Optional[dict]:
    """R and its data packages, or ``None`` if R was not started in this process.

    Only read when rpy2 has already started R (an R file was loaded): starting
    R just to record versions would be slow, and would fail where R is absent.
    """
    if "rpy2.robjects" not in sys.modules:
        return None
    try:
        from rpy2.robjects import r as reval
        version = str(reval("R.version.string")[0])
        packages = {}
        for pkg in _R_PACKAGES:
            # "" for a package not installed in the R that rpy2 bound to.
            v = str(reval(
                f'tryCatch(as.character(utils::packageVersion("{pkg}")), '
                f'error = function(e) "")'
            )[0])
            packages[pkg] = v or None
        return {"version": version, "packages": packages}
    except Exception:
        return None


def _environment() -> dict:
    """Versions of Python, the data packages, and R if it was used."""
    return {
        "python": platform.python_version(),
        "packages": {dist: _py_version(dist) for dist in _PY_PACKAGES},
        "r": _r_environment(),
    }


def build_decisions(session, *, biwt_version: str = "") -> dict:
    """The user's final answer at every walkthrough step, as a JSON-ready dict.

    Parameters
    ----------
    session:
        A ``WalkthroughSession`` at (or after) the end of a run.
    biwt_version:
        The package version that made the decisions.
    """
    s = session
    data = s.data
    host = s.biwt_input
    use_spatial = bool(s.use_spatial_data) if data is not None else False

    record = {
        "biwt_version": biwt_version,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "environment": _environment(),
        "host": {
            "preferred_domain": _domain(host.preferred_domain),
            "cell_type_names": list(host.host_cell_type_names),
        },
        "input": {
            "file": data.file_path if data is not None else None,
            "n_cells": data.n_cells if data is not None else 0,
            "spatial_location": data.spatial_location if data is not None else None,
        },
        "steps": {
            "SpotDeconvQuery": {
                "shown": bool(s.spot_deconv_asked),
                "perform_spot_deconvolution": bool(s.perform_spot_deconvolution),
            },
            "ClusterColumn": {
                "shown": s.current_column is not None,
                "column": s.current_column,
            },
            "SpatialQuery": {
                "shown": s.spatial_query_answer is not None,
                "answer": s.spatial_query_answer,
                "use_spatial_data": use_spatial,
            },
            "EditCellTypes": _edit_step(s),
            "RenameCellTypes": _rename_step(s),
            "CellCounts": {
                "shown": bool(s.cell_counts_confirmed),
                "mode": s.cell_counts_mode,
                "counts": dict(s.cell_counts or {}),
            },
            "Domain": {
                "user_edited": s.user_domain is not None,
                "domain_used": _domain(s.effective_domain),
                "data_domain": _domain(s.data_domain),
                "scale_factor": s.scale_factor,
                "apply_scale": bool(s.apply_scale),
            },
            "Positions": {
                "shown": bool(s.positions_set),
                "placements": {ct: list(p) for ct, p in (s.placements or {}).items()},
                "cells_placed": {ct: int(len(c)) for ct, c in
                                 (s.coords_by_type or {}).items()},
            },
            "LoadCellTemplates": _templates_step(s),
        },
        "cell_type_map": s.resolved_cell_type_map(),
    }
    return _jsonable(record)
