"""Exercise CircuitHub Load Name actions through the mock ExternalEvent."""

import unittest
from unittest.mock import MagicMock, Mock, call

if __package__:
    from . import test_circuit_hub as hub
else:
    import test_circuit_hub as hub


class LoadRenameTests(unittest.TestCase):
    def setUp(self):
        hub.CircuitHubTests.setUp(self)
        self.db.BuiltInParameter.RBS_ELEC_CIRCUIT_NAME = "Load Name"
        self.window.target_circuit_id = 1
        self.window.selected_tags.return_value = [
            ("circuit", 1), ("element", 101, 1), ("element", 102, 2)]
        self.forms.CommandSwitchWindow = Mock()
        self.forms.CommandSwitchWindow.show.return_value = "Add prefix"
        self.forms.ask_for_string.return_value = "L-"
        self.forms.ProgressBar = MagicMock()
        self.progress = self.forms.ProgressBar.return_value.__enter__.return_value
        self.progress.cancelled = False

    def run_rename(self, single=False):
        handler = self.window.on_rename_load if single else self.window.on_bulk_rename_loads
        handler(None, None)
        self.forms.ask_for_string.assert_not_called()
        self.window.execute_pending_external_event(self.app)
        self.mod.show_error.assert_not_called()

    def test_single_target_trims_previews_and_commits(self):
        self.forms.ask_for_string.return_value = "  Light  "
        self.run_rename(single=True)
        self.assertIn("A -> Light", self.forms.alert.call_args.kwargs["expanded"])
        self.assertEqual("Light", self.panels[1].value)
        self.assertEqual("B", self.panels[2].value)
        self.native.Commit.assert_called_once()
        self.window.refresh.assert_called_once()

    def test_batch_deduplicates_fixture_parents_and_allows_repeated_names(self):
        self.forms.CommandSwitchWindow.show.return_value = "Set same name"
        self.run_rename()
        self.assertEqual(["L-", "L-"], [p.value for p in self.panels.values()])
        self.assertEqual([call(1, 2), call(2, 2)], self.progress.update_progress.call_args_list)
        self.native.Start.assert_called_once()
        self.native.Commit.assert_called_once()

    def test_unchanged_result_needs_no_confirmation(self):
        self.forms.CommandSwitchWindow.show.return_value = "Find and replace"
        self.forms.ask_for_string.side_effect = ["a", "new"]
        self.run_rename()
        self.forms.alert.assert_not_called()
        self.native.Start.assert_not_called()

    def test_declined_preview_does_not_start(self):
        self.forms.alert.return_value = False
        self.run_rename()
        self.native.Start.assert_not_called()

    def test_readonly_parameter_blocks_batch_before_prompts(self):
        self.panels[2].param.IsReadOnly = True
        self.run_rename()
        self.mod.show_warning.assert_called_once()
        self.forms.CommandSwitchWindow.show.assert_not_called()
        self.native.Start.assert_not_called()

    def test_invalid_name_rejects_entire_plan(self):
        for value in ("  ", "\nX", "a\tb", "X\x7f"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                hub.logic.load_rename_plan([(1, "A", "New"), (2, "B", value)])

    def test_stale_preview_rolls_back_prior_writes(self):
        def change_name(*args, **kwargs):
            self.panels[2].value = "Changed"
            return True
        self.forms.alert.side_effect = change_name
        self.run_rename()
        self.native.RollBack.assert_called_once()
        self.assertEqual("A", self.panels[1].value)
        self.assertEqual("Changed", self.panels[2].value)

    def test_refusal_rolls_back_batch(self):
        self.panels[2].param.Set.side_effect = lambda value: False
        self.run_rename()
        self.native.RollBack.assert_called_once()
        self.assertEqual("A", self.panels[1].value)
        self.window.refresh.assert_not_called()

    def test_cancel_during_progress_rolls_back_batch(self):
        self.progress.update_progress.side_effect = lambda *_: setattr(self.progress, "cancelled", True)
        self.run_rename()
        self.native.RollBack.assert_called_once()
        self.native.Commit.assert_not_called()
        self.assertEqual("A", self.panels[1].value)
        self.panels[2].param.Set.assert_not_called()
