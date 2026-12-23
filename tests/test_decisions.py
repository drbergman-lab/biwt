"""The decisions record: the user's final answer at each step, returned to the host.

Two layers.  ``build_decisions`` is pure Python over a session, so most cases
drive the session directly; the Positions placements only exist on the window,
so those are driven through a real walkthrough.
"""
from __future__ import annotations

import json

import pytest

from biwt.core.decisions import build_decisions
from biwt.core.positioning import build_ic_dataframe
from biwt.gui.walkthrough import WalkthroughSession, _STEP_FIELDS
from biwt.types import BiwtInput, BiwtResult
from helpers import DOMAIN, FIXTURES, keep_all, pick_column, rename_to
from biwt.core import data_loader


def _session(csv="nonspatial.csv"):
    s = WalkthroughSession(biwt_input=BiwtInput(preferred_domain=DOMAIN))
    s.data = data_loader.load(str(FIXTURES / csv))
    return s


class TestBuildDecisions:
    def test_an_untouched_session_is_serializable(self):
        s = WalkthroughSession(biwt_input=BiwtInput(preferred_domain=DOMAIN))
        record = build_decisions(s)
        json.dumps(record)       # no numpy, no tuples, no NaN
        assert "schema_version" not in record
        assert record["input"]["file"] is None
        assert all(not step.get("shown", True)
                   for name, step in record["steps"].items() if name != "Domain")

    def test_environment_records_package_versions(self):
        from importlib import metadata
        import platform
        s = WalkthroughSession(biwt_input=BiwtInput(preferred_domain=DOMAIN))
        env = build_decisions(s)["environment"]
        assert env["python"] == platform.python_version()
        assert env["packages"]["pandas"] == metadata.version("pandas")
        assert env["packages"]["anndata"] == metadata.version("anndata")
        assert set(env["packages"]) >= {"numpy", "rpy2", "anndata2ri"}

    def test_r_is_null_when_r_was_never_started(self, monkeypatch):
        import sys
        monkeypatch.delitem(sys.modules, "rpy2.robjects", raising=False)
        s = WalkthroughSession(biwt_input=BiwtInput(preferred_domain=DOMAIN))
        assert build_decisions(s)["environment"]["r"] is None

    def test_no_host_name_or_domain_source(self):
        s = WalkthroughSession(biwt_input=BiwtInput(preferred_domain=DOMAIN))
        record = build_decisions(s)
        assert "name" not in record["host"]
        assert "source" not in record["host"]["preferred_domain"]
        assert "source" not in record["steps"]["Domain"]["domain_used"]

    def test_deletions_merges_and_renames(self):
        s = _session()
        pick_column(s)
        s.spatial_query_answer = False
        s.cell_type_dict_on_edit = {
            "Macrophage": None, "T_cell": "Immune", "Tumor": "Immune",
        }
        s.compute_intermediate_types()
        # As RenameCellTypesWindow commits it: keyed by *original* label, which
        # differs from the intermediate name once types are merged.
        s.cell_types_list_final = ["Lymphoid"]
        s.cell_type_dict_on_rename = {"T_cell": "Lymphoid", "Tumor": "Lymphoid"}
        s.apply_rename()

        steps = build_decisions(s)["steps"]
        assert steps["ClusterColumn"] == {"shown": True, "column": "type"}
        assert steps["EditCellTypes"]["deleted"] == ["Macrophage"]
        assert steps["EditCellTypes"]["merged"] == {"Immune": ["T_cell", "Tumor"]}
        assert steps["RenameCellTypes"]["renamed"] == {"Immune": "Lymphoid"}
        assert steps["RenameCellTypes"]["final_types"] == ["Lymphoid"]

    def test_an_unrenamed_type_is_not_reported_as_renamed(self):
        s = _session()
        pick_column(s)
        keep_all(s)
        rename_to(s)
        assert build_decisions(s)["steps"]["RenameCellTypes"]["renamed"] == {}

    def test_templates_record_path_and_name_not_content(self):
        s = _session()
        pick_column(s)
        keep_all(s)
        rename_to(s)
        s.cell_templates = {"Tumor": ("/x/lib.toml", "tumor_v2", "<phenotype/>")}
        s.templates_assigned = True

        tmpl = build_decisions(s)["steps"]["LoadCellTemplates"]
        assert tmpl["assigned"] == {"Tumor": {"path": "/x/lib.toml",
                                              "template": "tumor_v2"}}
        assert sorted(tmpl["unassigned"]) == ["Macrophage", "T_cell"]
        assert "<phenotype/>" not in json.dumps(tmpl)

    def test_numpy_values_become_plain_json(self):
        import numpy as np

        s = _session()
        s.scale_factor = np.float64(0.5)
        s.cell_counts = {"Tumor": np.int64(3)}
        record = build_decisions(s)
        assert type(record["steps"]["Domain"]["scale_factor"]) is float
        assert type(record["steps"]["CellCounts"]["counts"]["Tumor"]) is int

    def test_going_back_invalidates_the_downstream_answers(self):
        """The record is read off the session, so it is only as fresh as the
        session's own invalidation — these fields have to be in its table."""
        assert "placements" in _STEP_FIELDS["Positions"]
        assert "cell_counts_mode" in _STEP_FIELDS["CellCounts"]


class TestResultJson:
    def test_decisions_to_json_writes_the_record(self, tmp_path):
        result = BiwtResult(
            coordinates=build_ic_dataframe({}), cell_type_map={},
            domain_used=DOMAIN, decisions={"steps": {"CellCounts": {"mode": "µ"}}},
        )
        out = tmp_path / "decisions.json"
        result.decisions_to_json(str(out))
        assert json.loads(out.read_text(encoding="utf-8")) == result.decisions

    def test_a_hand_built_result_has_empty_decisions(self):
        result = BiwtResult(coordinates=build_ic_dataframe({}), cell_type_map={},
                            domain_used=DOMAIN)
        assert result.decisions == {}


# ---------------------------------------------------------------------------
# Through the real walkthrough: placements live on the Positions window
# ---------------------------------------------------------------------------

DISC, EVERYWHERE = 2, 0


def _walk(qapp, make_widget, monkeypatch, positions_action):
    """Import nonspatial.csv, delete Macrophage, rename Tumor, run
    *positions_action(window)* at Positions, and finish.  Returns the result."""
    from PyQt5.QtWidgets import QDialog
    from biwt.gui.walkthrough import DomainEditorDialog

    monkeypatch.setattr(DomainEditorDialog, "exec_", lambda self: QDialog.Rejected)
    widget, completed = make_widget()
    widget._import_file(str(FIXTURES / "nonspatial.csv"))
    for _ in range(10):
        qapp.processEvents()
        name = type(widget.window).__name__
        if name == "EditCellTypesWindow":
            widget.window._checkbox["Macrophage"].setChecked(True)
            widget.window._delete_cb()
        elif name == "RenameCellTypesWindow":
            widget.window._line_edits["Tumor"].setText("Neoplastic")
        elif name == "PositionsWindow":
            positions_action(widget.window)
        if completed:
            return completed[0], widget
        widget.window.process_window()
    raise AssertionError("walkthrough never finished")


def _place(win, qapp, ct, plotter_id):
    win.checkbox_dict[ct].setChecked(True)
    win.cell_pos_button_group.button(plotter_id).setChecked(True)
    qapp.processEvents()
    win.plot_cell_pos()


class TestPlacementsThroughTheGui:
    def test_the_finished_result_carries_every_answer(self, qapp, make_widget,
                                                      monkeypatch):
        def place(win):
            _place(win, qapp, "Neoplastic", DISC)
            _place(win, qapp, "T_cell", EVERYWHERE)

        result, _ = _walk(qapp, make_widget, monkeypatch, place)
        d = result.decisions
        json.dumps(d)
        steps = d["steps"]
        assert d["input"]["file"].endswith("nonspatial.csv")
        assert steps["EditCellTypes"]["deleted"] == ["Macrophage"]
        assert steps["RenameCellTypes"]["renamed"] == {"Tumor": "Neoplastic"}
        assert steps["CellCounts"]["mode"] == "data"

        disc, = steps["Positions"]["placements"]["Neoplastic"]
        assert disc["plotter"] == "Disc"
        assert disc["dimensions"] == 2
        assert set(disc["parameters"]) == {"x0", "y0", "r"}
        assert disc["n_cells"] == 2

        everywhere, = steps["Positions"]["placements"]["T_cell"]
        assert everywhere["plotter"] == "Everywhere"
        assert "parameters" not in everywhere
        # The record agrees with the cells the host receives.
        placed = result.coordinates["type"].value_counts().to_dict()
        assert steps["Positions"]["cells_placed"] == placed

    def test_undo_forgets_the_placement(self, qapp, make_widget, monkeypatch):
        def place_undo_replace(win):
            _place(win, qapp, "Neoplastic", DISC)
            win._undo_cell_type("Neoplastic")
            _place(win, qapp, "Neoplastic", EVERYWHERE)
            _place(win, qapp, "T_cell", EVERYWHERE)

        result, _ = _walk(qapp, make_widget, monkeypatch, place_undo_replace)
        plotters = [p["plotter"] for p in
                    result.decisions["steps"]["Positions"]["placements"]["Neoplastic"]]
        assert plotters == ["Everywhere"]

    def test_a_plot_that_places_nothing_is_not_recorded(self, qapp, make_widget,
                                                        monkeypatch):
        seen = {}

        def place(win):
            # Nothing checked: Plot does nothing, and nothing is a decision.
            win.cell_pos_button_group.button(DISC).setChecked(True)
            qapp.processEvents()
            win.plot_cell_pos()
            seen.update(win.walkthrough.session.placements)
            _place(win, qapp, "Neoplastic", EVERYWHERE)
            _place(win, qapp, "T_cell", EVERYWHERE)

        _walk(qapp, make_widget, monkeypatch, place)
        assert seen == {}


@pytest.mark.parametrize("label,key", [
    ("x0", "x0"), ("θ1 (°)", "theta1_deg"), ("ϕ2 (°)", "phi2_deg"),
])
def test_parameter_labels_become_plain_keys(label, key):
    pytest.importorskip("PyQt5")
    from biwt.gui.windows.positions import _param_key
    assert _param_key(label) == key
