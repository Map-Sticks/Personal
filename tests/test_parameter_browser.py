"""Parameter Browser logic and modeless wiring tests; no Revit/WPF installation needed."""

import importlib.util
import os
from pathlib import Path
import re
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET


BUNDLE = (Path(__file__).resolve().parents[1] / "CustomPyRevit.extension"
          / "ETC PyTools.tab" / "Electrical.panel" / "ParameterBrowser.pushbutton")

spec = importlib.util.spec_from_file_location(
    "parameter_browser_logic", BUNDLE / "lib" / "parameter_browser_logic.py")
logic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logic)

picked_spec = importlib.util.spec_from_file_location(
    "picked_spaces_logic", BUNDLE / "lib" / "picked_spaces_logic.py")
picked = importlib.util.module_from_spec(picked_spec)
with patch.dict(sys.modules, {"parameter_browser_logic": logic}):
    picked_spec.loader.exec_module(picked)


class Cancelled(Exception):
    pass


class Id:
    def __init__(self, value):
        self.Value = value


class XYZ:
    def __init__(self, x, y, z):
        self.X, self.Y, self.Z = x, y, z


class Outline:
    def __init__(self, minimum, maximum):
        self.Minimum, self.Maximum = minimum, maximum


class IdentityTransform:
    def OfPoint(self, point):
        return point


class Param:
    def __init__(self, name, value_string=None, storage="StorageType.String", value=None, has_value=True):
        self.Definition = SimpleNamespace(Name=name)
        self.value_string = value_string
        self.StorageType = storage
        self.value = value
        self.HasValue = has_value

    def AsValueString(self):
        return self.value_string

    def AsString(self):
        return self.value

    def AsInteger(self):
        return self.value

    def AsDouble(self):
        return self.value

    def AsElementId(self):
        return self.value


class Element:
    def __init__(self, eid, level_id, params):
        self.Id = Id(eid)
        self.LevelId = Id(level_id)
        self.Category = SimpleNamespace(Name="Spaces")
        self.Parameters = list(params)
        self.lookups = []

    def LookupParameter(self, name):
        self.lookups.append(name)
        for p in self.Parameters:
            if p.Definition.Name == name:
                return p
        return None


class IdList(list):
    def Add(self, item):
        self.append(item)

    @property
    def Count(self):
        return len(self)


class NodeList(list):
    @property
    def Count(self):
        return len(self)

    def Add(self, item):
        self.append(item)

    def Clear(self):
        del self[:]


class GenericListFactory:
    def __getitem__(self, _item_type):
        return IdList


class TreeNode:
    def __init__(self):
        self.Items = NodeList()
        self.Header = None
        self.Tag = None
        self.IsExpanded = False


class LogicTests(unittest.TestCase):
    def test_settings_are_normalised(self):
        self.assertEqual(("Spaces", "Whole project", logic.DEFAULT_FIELDS), logic.normalize_settings(None))
        self.assertEqual(("Rooms", "Level", ["Area"]), logic.normalize_settings(
            {"source": "Rooms", "scope": "Level", "fields": ["Area", " "]}))
        self.assertEqual(("Spaces", "Whole project", logic.DEFAULT_FIELDS), logic.normalize_settings(
            {"source": "Doors", "scope": "x", "fields": "Name"}))

    def test_resolve_fields_keeps_order_and_falls_back(self):
        self.assertEqual(["Name", "Number"], logic.resolve_fields(["Name", "Gone", "Number", "Name"],
                                                                  ["Number", "Name"]))
        self.assertEqual(["Number", "Level"], logic.resolve_fields(["Gone"], ["Level", "Number"]))
        self.assertEqual(["Element Id"], logic.resolve_fields(["Gone"], ["Other"]))

    def test_column_choices_put_selected_first(self):
        self.assertEqual(["Name", "Area", "level", "Number"],
                         logic.column_choices(["Number", "level", "Name", "Area"], ["Name"]))

    def test_scope_filters(self):
        recs = [{"id": 1, "level": "L1", "visible": True}, {"id": 2, "level": "L2", "visible": False}]
        self.assertEqual(2, len(logic.filter_records(recs, "Whole project")))
        self.assertEqual([1], [r["id"] for r in logic.filter_records(recs, "Current view")])
        self.assertEqual([2], [r["id"] for r in logic.filter_records(recs, "Level", "L2")])
        self.assertEqual([], logic.filter_records(recs, "Level", None))
        self.assertEqual(["L1", "L2"], logic.level_options(recs + [{"level": ""}]))

    def test_scoped_record_merge_preserves_rows_outside_the_refreshed_scope(self):
        existing = [
            {"id": 1, "level": "L1", "visible": False},
            {"id": 2, "level": "L2", "visible": True},
        ]
        refreshed = [{"id": 3, "level": "L2", "visible": True}]
        merged = logic.merge_scoped_records(existing, refreshed, "Level", "L2")
        self.assertEqual([1, 3], [rec["id"] for rec in merged])
        self.assertEqual([3], [rec["id"] for rec in logic.merge_scoped_records(
            existing, refreshed, "Whole project")])

    def test_missing_fields_ignore_pseudo_fields(self):
        recs = [{"values": {"Name": "A"}}, {"values": {}}]
        self.assertEqual(["Name", "Area"], logic.missing_fields(recs, ["Element Id", "Level", "Name", "Area"]))
        self.assertEqual([], logic.missing_fields([], ["Name"]))

    def test_record_values(self):
        rec = {"id": 2 ** 40, "level": "L1", "category": "Rooms", "values": {"Name": "Office"}}
        self.assertEqual(["1099511627776", "L1", "Rooms", "Office", ""],
                         [logic.record_value(rec, f) for f in ("Element Id", "Level", "Category", "Name", "X")])

    def test_row_filter_escapes_and_requires_all_tokens(self):
        self.assertEqual("", logic.build_row_filter("   "))
        self.assertEqual("[__search] LIKE '%ab%' AND [__search] LIKE '%1%'", logic.build_row_filter("AB 1"))
        self.assertEqual("[__search] LIKE '%o''[*][%][[][]]%'", logic.build_row_filter("o'*%[]"))

    def test_format_parameter_value(self):
        self.assertEqual("", logic.format_parameter_value(None))
        self.assertEqual("12 m²", logic.format_parameter_value(Param("A", "12 m²", "Double", 1.0)))
        self.assertEqual("Office", logic.format_parameter_value(Param("N", None, "String", "Office")))
        self.assertEqual("", logic.format_parameter_value(Param("N", None, "String", None)))
        self.assertEqual("3", logic.format_parameter_value(Param("I", None, "Integer", 3)))
        self.assertEqual("", logic.format_parameter_value(Param("I", None, "Integer", 3, has_value=False)))
        self.assertEqual("Level 1", logic.format_parameter_value(
            Param("L", None, "ElementId", Id(5)), lambda eid: "Level 1"))
        self.assertEqual("5", logic.format_parameter_value(Param("L", None, "ElementId", Id(5)), lambda eid: None))
        self.assertEqual("", logic.format_parameter_value(Param("L", None, "ElementId", Id(-1))))
        self.assertEqual("17", logic.format_parameter_value(
            Param("L", None, "ElementId", SimpleNamespace(IntegerValue=17))))

    def test_action_queue_runs_in_order_and_isolates_errors(self):
        queue, calls, errors = logic.ActionQueue(), [], []
        queue.add("a", lambda app: calls.append(("a", app)))
        queue.add("b", lambda app: 1 / 0)
        queue.add("c", lambda app: calls.append(("c", app)))
        self.assertEqual(3, queue.drain("APP", lambda label, ex: errors.append(label)))
        self.assertEqual([("a", "APP"), ("c", "APP")], calls)
        self.assertEqual(["b"], errors)
        self.assertEqual(0, len(queue))


class ContentsLogicTests(unittest.TestCase):
    ITEMS = [
        {"id": 3, "category": "Lighting Fixtures", "family": "Downlight", "type": "LED", "mark": "B", "level": "L1", "space": 10},
        {"id": 1, "category": "Lighting Fixtures", "family": "Downlight", "type": "LED", "mark": "A", "level": "L1", "space": 10},
        {"id": 2, "category": "Data Devices", "family": "Outlet", "type": "Double", "mark": "", "level": "", "space": 10},
        {"id": 4, "category": "Electrical Fixtures", "family": "GPO", "type": "Single", "mark": "", "level": "L2", "space": None},
    ]

    def test_index_and_counts(self):
        index = logic.index_contents(self.ITEMS, "space")
        self.assertEqual([3, 1, 2], [i["id"] for i in index[10]])
        self.assertEqual([4], [i["id"] for i in index[None]])
        self.assertEqual({"Lighting Fixtures": 2, "Data Devices": 1}, logic.category_counts(index[10]))

    def test_grouping_orders_categories_types_and_marks(self):
        groups = logic.group_contents(self.ITEMS[:3])
        self.assertEqual(["Lighting Fixtures", "Data Devices"], [g[0] for g in groups])
        name, ids, instances = groups[0][2][0]
        self.assertEqual("Downlight : LED", name)
        self.assertEqual([1, 3], ids)
        self.assertEqual("Mark A \u00b7 L1 \u00b7 Id 1", instances[0][0])
        self.assertEqual([("Id 2", 2)], groups[1][2][0][2])

    def test_grouping_respects_category_filter(self):
        self.assertEqual(["Data Devices"], [g[0] for g in logic.group_contents(self.ITEMS, ["Data Devices"])])
        self.assertEqual([], logic.group_contents(self.ITEMS, []))

    def test_phases_are_ordered_latest_first(self):
        self.assertEqual([30, 10, 99], logic.order_phase_ids([10, 99, 30], [10, 20, 30]))
        self.assertEqual([], logic.order_phase_ids([], [1]))

    def test_content_category_settings(self):
        self.assertEqual(logic.CONTENT_LABELS, logic.normalize_content_categories(None))
        self.assertEqual(["Lighting Fixtures", "Data Devices"],
                         logic.normalize_content_categories(["Data Devices", "Doors", "Lighting Fixtures"]))
        self.assertEqual([], logic.normalize_content_categories([]))

    def test_count_fields_are_numbers_and_never_read_from_model(self):
        field = logic.count_field("Data Devices")
        self.assertTrue(logic.is_count_field(field))
        self.assertIn(field, logic.count_fields())
        rec = {"values": {}, "counts": {"Data Devices": 3}}
        self.assertEqual(3, logic.record_value(rec, field))
        self.assertEqual(0, logic.record_value(rec, logic.count_field("Lighting Fixtures")))
        self.assertEqual([], logic.missing_fields([rec], [field]))


class XamlWiringTests(unittest.TestCase):
    def test_every_xaml_handler_and_name_exists_in_script(self):
        root = ET.parse(str(BUNDLE / "UI.xaml")).getroot()
        source = (BUNDLE / "script.py").read_text(encoding="utf-8")
        handlers, names = set(), set()
        for el in root.iter():
            for key, value in el.attrib.items():
                if key in ("Click", "SelectionChanged", "TextChanged", "MouseDoubleClick", "Checked", "Unchecked"):
                    handlers.add(value)
                if key.endswith("}Name"):
                    names.add(value)
        self.assertTrue(handlers)
        for handler in handlers:
            self.assertRegex(source, r"def {}\(self, sender, args\)".format(handler))
        for used in set(re.findall(r"self\.((?:cmb|txt|lbl|chk|tree)[A-Z]\w*|grid)\b", source)):
            self.assertIn(used, names)


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        modules = {}

        def module(name, **members):
            result = ModuleType(name)
            result.__dict__.update(members)
            modules[name] = result
            return result

        module("clr", AddReference=Mock(), GetClrType=lambda value: value)
        module("System", Int32=int, Int64=int)
        module("System.Collections")
        module("System.Collections.Generic", List=GenericListFactory())
        module("System.Data", DataTable=Mock())
        module("System.Windows", Visibility=SimpleNamespace(Visible="Visible", Collapsed="Collapsed"))
        module("System.Windows.Controls", DataGridTextColumn=Mock(), DataGridLength=Mock(),
               DataGridRow=type("DataGridRow", (), {}), ItemsControl=Mock(), TreeViewItem=TreeNode)
        module("System.Windows.Data", Binding=Mock())
        module("Autodesk")
        module("Autodesk.Revit")
        module("Autodesk.Revit.UI")
        module("Autodesk.Revit.UI.Selection", ISelectionFilter=object, ObjectType=SimpleNamespace(Element="Element"))
        module("Autodesk.Revit.Exceptions", OperationCanceledException=Cancelled)
        self.forms = SimpleNamespace(WPFWindow=object, alert=Mock(), SelectFromList=Mock(),
                                     TemplateListItem=Mock())
        self.logger = Mock()
        self.FamilyInstance = type("FamilyInstance", (), {})
        built_in_category = type("BuiltInCategory", (), {
            "OST_MEPSpaces": "S", "OST_Rooms": "R", "OST_LightingFixtures": "LF",
            "OST_ElectricalFixtures": "EF", "OST_ElectricalEquipment": "EE",
            "OST_LightingDevices": "LD", "OST_FireAlarmDevices": "FA",
            "OST_CommunicationDevices": "CD", "OST_DataDevices": "DD",
            "OST_SecurityDevices": "SD", "OST_NurseCallDevices": "ND",
            "OST_GenericModel": "GM", "OST_SpecialityEquipment": "SE"})
        db = SimpleNamespace(ElementId=Id, FilteredElementCollector=Mock(), FamilyInstance=self.FamilyInstance,
                             Level=type("Level", (), {}), BuiltInCategory=built_in_category,
                             ElementMulticategoryFilter=Mock(), ElementLevelFilter=Mock(),
                             BoundingBoxIntersectsFilter=Mock(), Outline=Outline, XYZ=XYZ,
                             BuiltInParameter=SimpleNamespace(ALL_MODEL_MARK="Mark", ROOM_NAME="Name", ROOM_PHASE="Phase",
                                                              PHASE_DEMOLISHED="Demolished"),
                             Reference=lambda element: ("ref", element),
                             RevitLinkInstance=type("RevitLinkInstance", (), {}),
                             )
        ui = SimpleNamespace(IExternalEventHandler=object, ExternalEvent=Mock(),
                             ExternalEventRequest=SimpleNamespace(Accepted="Accepted", Pending="Pending"))
        self.revit = SimpleNamespace(doc=None, uidoc=None)
        module("pyrevit", DB=db, UI=ui, HOST_APP=SimpleNamespace(version="2025"), forms=self.forms,
               revit=self.revit, script=SimpleNamespace(get_logger=lambda: self.logger,
                                                        get_bundle_file=lambda n: n))
        modules["parameter_browser_logic"] = logic
        modules["picked_spaces_logic"] = picked
        script_spec = importlib.util.spec_from_file_location("parameter_browser_script", BUNDLE / "script.py")
        self.mod = importlib.util.module_from_spec(script_spec)
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {"APPDATA": self.temp.name}):
            script_spec.loader.exec_module(self.mod)

        self.elements = {
            10: Element(10, 1, [Param("Number", None, "String", "101"), Param("Area", "20 m²")]),
            11: Element(11, 2, [Param("Number", None, "String", "102")]),
        }
        self.doc = SimpleNamespace(IsValidObject=True, IsFamilyDocument=False, Title="Proj")
        self.doc.Equals = lambda other: other is self.doc
        self.doc.GetElement = lambda eid: (self.elements.get(eid.Value)
                                           or {1: SimpleNamespace(Name="L1"), 2: SimpleNamespace(Name="L2")}.get(eid.Value))
        self.uidoc = SimpleNamespace(Document=self.doc, Selection=Mock(), ShowElements=Mock())
        self.app = SimpleNamespace(ActiveUIDocument=self.uidoc)

        w = self.mod.ParameterBrowser.__new__(self.mod.ParameterBrowser)
        w.closed = False
        w.initialising = False
        w.queue = logic.ActionQueue()
        w.ext_event = Mock()
        w.ext_event.Raise.return_value = "Accepted"
        w.doc, w.doc_title, w.view_name = self.doc, "Proj", "Plan"
        w.fields = ["Number"]
        w.records = {"Spaces": [{"id": 10, "level": "L1", "visible": True, "category": "", "values": {"Number": "101"}},
                                {"id": 11, "level": "L2", "visible": False, "category": "", "values": {"Number": "102"}}],
                     "Rooms": []}
        w.param_names = {"Spaces": ["Area", "Element Id", "Level", "Number"], "Rooms": []}
        w.pending_fields = set()
        w.current_source = lambda: "Spaces"
        w.current_scope = lambda: "Whole project"
        w.current_level = lambda: None
        w.status = []
        w.set_status = w.status.append
        w.chkUnassigned = SimpleNamespace(IsChecked=False)
        w.lblContents = SimpleNamespace(Text="")
        w.treeContents = SimpleNamespace(Items=NodeList(), SelectedItem=None)
        w.content_categories = list(logic.CONTENT_LABELS)
        w.contents_ids = []
        w.phase_notes = {"Spaces": "Spaces matched in phase: NC"}
        w.contents = {"Spaces": logic.index_contents(ContentsLogicTests.ITEMS, "space"), "Rooms": {}}
        w.unassigned_contents = {"Spaces": [ContentsLogicTests.ITEMS[-1]], "Rooms": []}
        w.unassigned_scanned = True
        w.unassigned_stale = False
        w.unassigned_scanned_at = "2026-01-01 10:00"
        w.records["Spaces"][0]["label"] = "101 Office"
        self.w = w

    def test_no_project_alerts_and_opens_nothing(self):
        self.forms.alert.assert_called_once()
        self.assertIsNone(self.mod.WINDOW)

    def test_handler_delegates_to_owning_window(self):
        owner = Mock()
        self.mod.BrowserEventHandler(owner).Execute(self.app)
        owner.run_queued.assert_called_once_with(self.app)

    def test_selection_is_deferred_until_execute(self):
        self.w.selected_element_ids = lambda: [10, 11]
        self.w.select_clicked(None, None)
        self.uidoc.Selection.SetElementIds.assert_not_called()
        self.w.ext_event.Raise.assert_called_once()
        self.w.run_queued(self.app)
        self.uidoc.Selection.SetElementIds.assert_called_once()
        self.assertEqual(2, len(self.uidoc.Selection.SetElementIds.call_args[0][0]))
        self.uidoc.ShowElements.assert_not_called()

    def test_show_uses_show_elements(self):
        self.w.selected_element_ids = lambda: [10]
        self.w.show_clicked(None, None)
        self.w.run_queued(self.app)
        self.uidoc.ShowElements.assert_called_once()

    def test_other_active_document_is_refused(self):
        self.w.selected_element_ids = lambda: [10]
        self.w.select_clicked(None, None)
        other = SimpleNamespace(Document=SimpleNamespace(), Selection=Mock())
        self.w.run_queued(SimpleNamespace(ActiveUIDocument=other))
        other.Selection.SetElementIds.assert_not_called()
        self.assertIn("Switch back to 'Proj'", self.w.status[-1])

    def test_closed_window_drops_queued_work(self):
        self.w.selected_element_ids = lambda: [10]
        self.w.select_clicked(None, None)
        self.w.closed = True
        self.w.run_queued(self.app)
        self.uidoc.Selection.SetElementIds.assert_not_called()

    def test_rejected_raise_clears_queue(self):
        self.w.ext_event.Raise.return_value = "Denied"
        self.w.selected_element_ids = lambda: [10]
        self.w.select_clicked(None, None)
        self.assertEqual(0, len(self.w.queue))
        self.assertIn("could not queue", self.w.status[-1])

    def test_new_column_values_are_read_only_inside_execute(self):
        self.w.fields = ["Number", "Area"]
        self.w.rebuild_view()
        self.assertEqual([], self.elements[10].lookups)
        self.w.ext_event.Raise.assert_called_once()
        self.w.rebuild_view()
        self.w.ext_event.Raise.assert_called_once()
        self.w.rebuild_view = Mock()
        self.w.run_queued(self.app)
        self.assertEqual("20 m²", self.w.records["Spaces"][0]["values"]["Area"])
        self.assertEqual("", self.w.records["Spaces"][1]["values"]["Area"])
        self.assertEqual(set(), self.w.pending_fields)
        self.w.rebuild_view.assert_called_once()

    def test_ui_handler_reports_instead_of_raising(self):
        self.w.selected_element_ids = Mock(side_effect=RuntimeError("boom"))
        self.w.select_clicked(None, None)
        self.assertIn("boom", self.w.status[-1])

    def test_read_source_returns_plain_data(self):
        collector = self.mod.DB.FilteredElementCollector
        chain = collector.return_value.OfCategory.return_value.WhereElementIsNotElementType.return_value
        chain.ToElements.return_value = [self.elements[10], self.elements[11]]
        chain.ToElementIds.return_value = [Id(10)]
        records, names, elements = self.mod.read_source(self.doc, "S", ["Number"], view_id=Id(99))
        self.assertEqual(["Area", "Category", "Element Id", "Level", "Number"], names)
        self.assertEqual(2, len(elements))
        self.assertEqual([(10, "L1", True, "101"), (11, "L2", False, "102")],
                         [(r["id"], r["level"], r["visible"], r["values"]["Number"]) for r in records])
        self.assertNotIn("Area", records[0]["values"])

    def test_read_source_samples_parameter_names(self):
        collector = self.mod.DB.FilteredElementCollector
        chain = collector.return_value.OfCategory.return_value.WhereElementIsNotElementType.return_value
        elements = [Element(i, 1, [Param("Common")]) for i in range(20)]
        elements.append(Element(21, 1, [Param("Uncommon")]))
        chain.ToElements.return_value = elements
        records, names, _ = self.mod.read_source(self.doc, "S", ["Number"])
        self.assertIn("Common", names)
        self.assertNotIn("Uncommon", names)
        self.assertEqual(21, len(records))


    def fixture(self, eid, category_unused, space_id):
        e = self.FamilyInstance()
        e.Id, e.LevelId, e.Name = Id(eid), Id(1), "LED"
        e.Category = SimpleNamespace(BuiltInCategory=category_unused)
        e.Symbol = SimpleNamespace(FamilyName="Downlight")
        e.get_Parameter = lambda bip: Param("Mark", "M{}".format(eid))
        # Only the phase passed in matters; the phase-less .Space/.Room must not be used.
        e.get_Space = lambda phase: SimpleNamespace(Id=Id(space_id)) if (space_id and phase == "NC") else None
        e.get_Room = Mock(side_effect=RuntimeError("not in phase"))
        e.Space = property_trap = SimpleNamespace(Id=Id(-999))
        e.Room = property_trap
        return e

    def test_read_contents_records_space_and_skips_non_instances(self):
        collector = self.mod.DB.FilteredElementCollector
        chain = collector.return_value.WherePasses.return_value.WhereElementIsNotElementType.return_value
        chain.ToElements.return_value = [self.fixture(5, "LF", 10), object(), self.fixture(6, "DD", None)]
        spaces = self.mod.SpatialLookup("get_Space", ["Existing", "NC"])
        rooms = self.mod.SpatialLookup("get_Room", [SimpleNamespace(Name="NC")])
        items = self.mod.read_contents(self.doc, spaces, rooms)
        self.assertEqual(1, spaces.found)
        self.assertEqual(2, rooms.errors)
        self.assertIn("2 lookup error(s), first: not in phase", rooms.summary("rooms"))
        self.assertEqual("No spaces found in this model.", self.mod.SpatialLookup("get_Space", []).summary("spaces"))
        self.assertEqual([(5, "Lighting Fixtures", 10, None, "M5", "L1", "Downlight", "LED"),
                          (6, "Data Devices", None, None, "M6", "L1", "Downlight", "LED")],
                         [(i["id"], i["category"], i["space"], i["room"], i["mark"], i["level"], i["family"], i["type"])
                          for i in items])

    def test_scoped_contents_rechecks_cached_elements_assigned_to_refreshed_spaces(self):
        element = self.fixture(5, "LF", 10)
        item = {"id": 5, "category": "Lighting Fixtures", "family": "Downlight",
                "type": "LED", "mark": "M5", "level": "L1", "space": 10, "room": 20}
        box = SimpleNamespace(Min=XYZ(0, 0, 0), Max=XYZ(10, 10, 10), Transform=IdentityTransform())
        spatial = SimpleNamespace(get_BoundingBox=lambda view: box)
        self.doc.GetElement = lambda eid: element if eid.Value == 5 else None
        chain = (self.mod.DB.FilteredElementCollector.return_value.WherePasses.return_value
                 .WherePasses.return_value.WhereElementIsNotElementType.return_value)
        chain.ToElements.return_value = [element]
        lookup = self.mod.SpatialLookup("get_Space", ["NC"])

        refreshed, candidate_ids = self.mod.read_scoped_contents(
            self.doc, "Spaces", [spatial], lookup, {10: [item]}, {10})

        self.assertEqual({5}, candidate_ids)
        self.assertEqual([(10, 20)], [(rec["space"], rec["room"]) for rec in refreshed])
        self.mod.DB.ElementMulticategoryFilter.assert_called_once()
        self.mod.DB.BoundingBoxIntersectsFilter.assert_called_once()

    def test_spatial_phases_use_room_phase_parameter_in_sequence(self):
        def spatial(phase_value):
            return SimpleNamespace(CreatedPhaseId=Id(1), get_Parameter=lambda bip: SimpleNamespace(
                HasValue=True, AsElementId=lambda: Id(phase_value)))
        chain = self.mod.DB.FilteredElementCollector.return_value.OfCategory.return_value.WhereElementIsNotElementType.return_value
        chain.ToElements.return_value = [spatial(20), spatial(30), spatial(20), spatial(-1)]
        self.doc.Phases = [SimpleNamespace(Id=Id(1)), SimpleNamespace(Id=Id(20)), SimpleNamespace(Id=Id(30))]
        self.doc.GetElement = lambda eid: "phase{}".format(eid.Value)
        elements = [spatial(20), spatial(30), spatial(20), spatial(-1)]
        self.assertEqual(["phase30", "phase20", "phase1"], self.mod.spatial_phases(self.doc, elements))

    def test_selected_space_lists_its_elements(self):
        self.w.selected_element_ids = lambda: [10]
        self.w.update_contents()
        self.assertEqual("101 Office - 3 element(s)\nSpaces matched in phase: NC", self.w.lblContents.Text)
        self.assertEqual(["Lighting Fixtures (2)", "Data Devices (1)"], [n.Header for n in self.w.treeContents.Items])
        self.assertEqual(["Downlight : LED (2)"], [n.Header for n in self.w.treeContents.Items[0].Items])
        self.assertEqual([1, 3, 2], self.w.contents_ids)

    def test_unassigned_and_category_filter(self):
        self.w.selected_element_ids = lambda: []
        self.w.update_contents()
        self.assertIn("Select a space", self.w.lblContents.Text)
        self.w.chkUnassigned.IsChecked = True
        self.w.update_contents()
        self.assertEqual([4], self.w.contents_ids)
        self.w.content_categories = ["Data Devices"]
        self.w.update_contents()
        self.assertEqual([], self.w.contents_ids)
        self.assertIn("1 hidden by Categories", self.w.lblContents.Text)

    def test_contents_buttons_use_highlighted_node_or_everything(self):
        self.doc.GetElement = lambda eid: SimpleNamespace(Id=eid)
        self.w.selected_element_ids = lambda: [10]
        self.w.update_contents()
        self.w.contents_select_clicked(None, None)
        self.w.run_queued(self.app)
        self.assertEqual(3, len(self.uidoc.Selection.SetElementIds.call_args[0][0]))
        self.w.treeContents.SelectedItem = self.w.treeContents.Items[1]
        self.w.contents_show_clicked(None, None)
        self.w.run_queued(self.app)
        self.assertEqual([Id(2).Value], [i.Value for i in self.uidoc.Selection.SetElementIds.call_args[0][0]])
        self.uidoc.ShowElements.assert_called_once()


if __name__ == "__main__":
    unittest.main()


def picked_item(eid, source, space, status=None, category="Data Devices", family="Outlet", type_="Double",
                near=None, link_id=None):
    return {"id": eid, "source": source, "model": source if source == picked.HOST else "Arch.rvt : 1",
            "link_id": link_id, "category": category, "family": family, "type": type_, "mark": "",
            "level": "L1", "space": space, "status": status or picked.STATUS_COUNTED, "near": near or []}


class PickedSpacesLogicTests(unittest.TestCase):
    def snapshot(self):
        snap = picked.empty_snapshot()
        snap["space_ids"] = [1, 2]
        snap["spaces"] = {1: {"id": 1, "number": "001", "name": "Office", "level": "L1", "placed": True},
                          2: {"id": 2, "number": "002", "name": "Store", "level": "L1", "placed": True}}
        snap["links"] = [{"id": 50, "name": "Arch.rvt : 1", "loaded": True}]
        snap["items"] = [
            picked_item(10, picked.HOST, 1), picked_item(11, picked.HOST, 1),
            picked_item(12, picked.HOST, 1, category="Lighting Fixtures"),
            picked_item(20, picked.LINKED, 1, category="Electrical Fixtures", family="Socket", link_id=50),
            picked_item(21, picked.LINKED, 2, category="Electrical Fixtures", family="Socket", link_id=50),
            picked_item(22, picked.LINKED, None, picked.STATUS_OUTSIDE, "Electrical Fixtures", "Socket",
                        near=[2], link_id=50),
        ]
        return snap

    def test_pick_rounds_replace_visible_spaces_and_keep_hidden_ones(self):
        self.assertEqual([3, 1, 4], picked.replace_visible([3, 1, 2], visible=[1, 2, 4], picked=[1, 4, 1]))
        self.assertEqual([1, 2, 3], picked.add_ids([1, 2], [2, 3]))
        self.assertEqual([1], picked.remove_ids([1, 2], [2]))

    def test_classification_is_strict_and_ignores_unrelated_points(self):
        index = picked.BoxIndex()
        index.add(1, (0, 0, 0, 10, 10, 10))
        index.add(2, (10, 0, 0, 20, 10, 10))
        index.add(3, (0, 0, 0, 20, 10, 10))  # overlapping Space in a picked area
        volumes = {1: lambda p: p[0] <= 10 and p[2] <= 9, 2: lambda p: p[0] >= 10 and p[2] <= 9,
                   3: lambda p: False}
        contains = lambda key, p: volumes[key](p)
        self.assertEqual((picked.STATUS_COUNTED, 1, []), picked.classify_point((5, 5, 1), index, contains, {1}, 1.0))
        self.assertIsNone(picked.classify_point((15, 5, 1), index, contains, {1}, 1.0))
        self.assertEqual((picked.STATUS_AMBIGUOUS, None, [1]),
                         picked.classify_point((10, 5, 1), index, contains, {1}, 1.0))
        # Inside the box but above the Space volume: flagged, never snapped into the Space.
        self.assertEqual((picked.STATUS_OUTSIDE, None, [1]),
                         picked.classify_point((5, 5, 9.5), index, contains, {1}, 1.0))
        self.assertIsNone(picked.classify_point((50, 50, 1), index, contains, {1}, 1.0))

    def test_aggregate_uses_separate_host_and_link_filters(self):
        snap = self.snapshot()
        host = {"categories": ["Data Devices"], "text": ""}
        link = {"categories": ["Electrical Fixtures"], "text": "sock"}
        result = picked.aggregate(snap, host, link)
        self.assertEqual([("001", 2, 1), ("002", 0, 1)],
                         [(rec["number"], h, l) for rec, h, l in result["spaces"]])
        self.assertEqual([("Electrical Fixtures", "Socket", "Double", 0, 2), ("Data Devices", "Outlet", "Double", 2, 0)],
                         result["summary"])
        self.assertEqual((2, 2), (result["host_total"], result["linked_total"]))
        self.assertEqual({picked.HOST: 0, picked.LINKED: 1}, result["flagged"])
        self.assertEqual(5, len(result["instances"]))
        self.assertIn("Not counted (see Instances): host 0, linked 1", picked.totals_text(result, snap))

        only_first = picked.aggregate(snap, host, link, subset={1})
        self.assertEqual((2, 1, 0), (only_first["host_total"], only_first["linked_total"],
                                     only_first["flagged"][picked.LINKED]))
        no_match = picked.aggregate(snap, host, dict(link, text="outlet"))
        self.assertEqual(0, no_match["linked_total"])

    def test_removing_spaces_needs_no_rescan(self):
        snap = picked.drop_spaces(self.snapshot(), [2])
        self.assertEqual([1], snap["space_ids"])
        self.assertEqual([10, 11, 12, 20], [i["id"] for i in snap["items"]])

    def test_unavailable_links_are_reported_not_zeroed_silently(self):
        snap = self.snapshot()
        snap["links"].append({"id": 51, "name": "MEP.rvt", "loaded": False})
        result = picked.aggregate(snap, picked.default_filter(), picked.default_filter())
        self.assertIn("UNAVAILABLE link(s), not counted: MEP.rvt", picked.totals_text(result, snap))

    def test_filter_settings_are_normalised(self):
        host, link = picked.normalize_pick_settings({"picked_spaces": {"link_filter": {
            "categories": ["Bogus", "Generic Models"], "text": " outlet "}}})
        self.assertEqual(picked.DEFAULT_FILTER_CATEGORIES, host["categories"])
        self.assertEqual({"categories": ["Generic Models"], "text": "outlet"}, link)

    def test_workbook_keeps_space_numbers_as_text_and_counts_as_numbers(self):
        snap = self.snapshot()
        result = picked.aggregate(snap, picked.default_filter(),
                                  {"categories": ["Electrical Fixtures"], "text": ""})
        writes = {}

        class Sheet:
            def __init__(self, name):
                self.name = name

            def write_string(self, row, col, value, fmt=None):
                writes[(self.name, row, col)] = ("s", value)

            def write_number(self, row, col, value, fmt=None):
                writes[(self.name, row, col)] = ("n", value)

            def set_column(self, *args):
                pass

        book = Mock()
        book.add_worksheet.side_effect = Sheet
        fake = SimpleNamespace(Workbook=Mock(return_value=book))
        meta = picked.export_meta(snap, picked.default_filter(), picked.default_filter(), "Proj", "now", "All 2 picked")
        picked.write_workbook(fake, "out.xlsx", snap, result, meta)
        self.assertEqual(["Summary", "Per Space", "Instances", "Settings"],
                         [c[0][0] for c in book.add_worksheet.call_args_list])
        self.assertEqual(("s", "001"), writes[("Per Space", 1, 0)])
        self.assertEqual([("n", 3), ("n", 1), ("n", 2)], [writes[("Per Space", 1, c)] for c in (3, 4, 5)])
        self.assertEqual(("s", "Host - Linked"), writes[("Per Space", 0, 5)])
        book.close.assert_called_once()

        original = dict(writes)
        writes.clear()
        hidden = {
            "summary": ["Category", "Family", "Type", "Host", "Host - Linked"],
            "instances": [h for h in picked.INSTANCE_HEADERS if h not in ("Space Number", "Element Id")],
        }
        picked.write_workbook(fake, "out.xlsx", snap, result, meta, hidden)
        self.assertEqual({("Summary", 7, 0): ("s", "Linked")}, {
            k: v for k, v in writes.items() if k[:2] == ("Summary", 7)})
        self.assertEqual(("n", result["linked_total"]),
                         writes[("Summary", 8 + len(result["summary"]), 0)])
        self.assertEqual({("Instances", 0, 0): ("s", "Space Number"),
                          ("Instances", 0, 1): ("s", "Element Id")}, {
            k: v for k, v in writes.items() if k[:2] == ("Instances", 0)})
        self.assertEqual([("s", "001"), original[("Instances", 1, 9)]],
                         [writes[("Instances", 1, col)] for col in (0, 1)])
        self.assertEqual({k: v for k, v in original.items() if k[0] in ("Per Space", "Settings")
                          or (k[0] == "Summary" and k[1] < 7)},
                         {k: v for k, v in writes.items() if k[0] in ("Per Space", "Settings")
                          or (k[0] == "Summary" and k[1] < 7)})

        writes.clear()
        custom = {"summary": ["Type: Voltage", "Instance: Circuit"],
                  "instances": ["Instance: Circuit"]}
        for item in snap["items"][:2]:
            item["type_parameters"] = {"Type: Voltage": "120 V"}
        snap["items"][0]["instance_parameters"] = {"Instance: Circuit": "001-A"}
        hidden = {"summary": picked.summary_headers(True), "instances": picked.INSTANCE_HEADERS}
        picked.write_workbook(fake, "out.xlsx", snap, result, meta, hidden, custom)
        self.assertEqual([("s", "Type: Voltage"), ("s", "Instance: Circuit")],
                         [writes[("Summary", 7, col)] for col in (0, 1)])
        group_row = 8 + next(i for i, row in enumerate(result["summary"]) if row[0] == "Data Devices")
        self.assertEqual([("s", "120 V"), ("s", "Varies")],
                         [writes[("Summary", group_row, col)] for col in (0, 1)])
        instance_row = 1 + next(i for i, item in enumerate(result["instances"]) if item["id"] == 10)
        self.assertEqual(("s", "Instance: Circuit"), writes[("Instances", 0, 0)])
        self.assertEqual(("s", "001-A"), writes[("Instances", instance_row, 0)])

    @unittest.skipIf(importlib.util.find_spec("xlsxwriter") is None, "xlsxwriter not installed")
    def test_real_workbook_is_a_valid_xlsx(self):
        import xlsxwriter
        import zipfile
        snap = self.snapshot()
        result = picked.aggregate(snap, picked.default_filter(), picked.default_filter())
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, picked.default_export_name("Proj: A/B", "2026-01-01 1000"))
            picked.write_workbook(xlsxwriter, path, snap, result, [("Project", "Proj")])
            with zipfile.ZipFile(path) as archive:
                sheets = [n for n in archive.namelist() if n.startswith("xl/worksheets/sheet")]
        self.assertEqual(4, len(sheets))
        self.assertTrue(path.endswith("Proj_ A_B - Picked Spaces 2026-01-01 1000.xlsx"))


class Shift:
    def __init__(self, dx):
        self.dx = dx

    def OfPoint(self, point):
        return XYZ(point.X + self.dx, point.Y, point.Z)

    @property
    def Inverse(self):
        return Shift(-self.dx)


class PickedSpacesScriptTests(unittest.TestCase):
    def setUp(self):
        ScriptTests.setUp(self)  # same fakes, without re-running ScriptTests' own tests
        self.w.pick = picked.empty_snapshot()
        self.w.pick_result = None
        self.w.pick_custom_columns = picked.normalize_custom_columns(None)
        self.w.pick_hidden_columns = picked.normalize_hidden_columns(None)
        self.w.pick_host_filter, self.w.pick_link_filter = picked.normalize_pick_settings(None)
        self.w.pick_column_presets = picked.normalize_column_presets(None)
        self.w.pick_link_ids = [50]
        self.w.update_pick_view = Mock()
        self.w.Hide, self.w.Show, self.w.Activate = Mock(), Mock(), Mock()
        self.uidoc.ActiveView = SimpleNamespace(Id=Id(99))
        self.doc.GetElement = lambda eid: SimpleNamespace(Id=eid)
        visible = (self.mod.DB.FilteredElementCollector.return_value.OfCategory.return_value
                   .WhereElementIsNotElementType.return_value)
        visible.ToElementIds.return_value = [Id(1), Id(3)]

    def test_summary_column_choice_keeps_link_preferences_and_leaves_instances_alone(self):
        self.w.pick_hidden_columns = picked.normalize_hidden_columns({"picked_spaces": {
            "hidden_columns": {"summary": ["Linked", "Not a column"], "instances": ["Model"]}}})
        columns = NodeList(SimpleNamespace() for _ in picked.summary_headers(True))
        self.w.gridPickSummary = SimpleNamespace(Columns=columns)
        self.w.persist_settings = Mock()
        self.forms.TemplateListItem.side_effect = lambda item, checked: SimpleNamespace(item=item, state=checked)

        def choose(items, **kwargs):
            self.assertTrue(kwargs["return_all"])
            self.assertEqual(picked.summary_headers(False), [i.item for i in items])
            for item in items:
                item.state = item.item == "Family"
            return items

        self.forms.SelectFromList.show.side_effect = choose
        self.w.pick_summary_columns_clicked(None, None)
        self.assertEqual({"summary": ["Category", "Type", "Host", "Linked"], "instances": ["Model"]},
                         self.w.pick_hidden_columns)
        self.assertEqual(["Collapsed", "Visible", "Collapsed", "Collapsed", "Collapsed", "Collapsed"],
                         [column.Visibility for column in columns])
        self.w.persist_settings.assert_called_once()
        self.w.ext_event.Raise.assert_not_called()

    def test_column_preset_round_trip_preserves_both_tabs_and_leaves_filters_alone(self):
        w = self.w
        w.pick_hidden_columns["summary"] = ["Family"]
        w.pick_custom_columns["summary"] = ["Type: Voltage"]
        w.pick_hidden_columns["instances"] = ["Mark"]
        w.pick_custom_columns["instances"] = ["Instance: Circuit"]
        self.forms.ask_for_string = Mock(return_value="  Electrical QA  ")
        self.forms.CommandSwitchWindow = SimpleNamespace(show=Mock(return_value="Save Current Layout"))
        w.pick_column_presets_clicked(None, None)

        # Edit the active layout, then simulate reopening from the on-disk settings.
        w.pick_hidden_columns["summary"].append("Type")
        w.pick_custom_columns["instances"].append("Type: Panel")
        self.assertTrue(w.persist_settings())
        settings = self.mod.load_settings()
        w.pick_hidden_columns = picked.normalize_hidden_columns(settings)
        w.pick_custom_columns = picked.normalize_custom_columns(settings)
        w.pick_column_presets = picked.normalize_column_presets(settings)
        self.assertEqual(["Family", "Type"], w.pick_hidden_columns["summary"])
        self.assertEqual(["Instance: Circuit", "Type: Panel"], w.pick_custom_columns["instances"])

        w.pick_host_filter["text"] = "Outlets"
        w.update_pick_details = Mock()
        self.forms.CommandSwitchWindow.show.return_value = "Load Preset"
        self.forms.SelectFromList.show.return_value = "Electrical QA"
        w.pick_column_presets_clicked(None, None)
        self.assertEqual({"summary": ["Family"], "instances": ["Mark"]}, w.pick_hidden_columns)
        self.assertEqual({"summary": ["Type: Voltage"], "instances": ["Instance: Circuit"]},
                         w.pick_custom_columns)
        self.assertEqual("Outlets", w.pick_host_filter["text"])
        self.assertEqual(w.pick_custom_columns, picked.normalize_custom_columns(self.mod.load_settings()))
        w.update_pick_details.assert_called_once()
        w.ext_event.Raise.assert_not_called()

        self.forms.CommandSwitchWindow.show.return_value = "Delete Preset"
        self.forms.alert.return_value = True
        w.pick_column_presets_clicked(None, None)
        self.assertEqual({}, picked.normalize_column_presets(self.mod.load_settings()))
        self.assertEqual(["Type: Voltage"], w.pick_custom_columns["summary"])

    def test_preset_overwrite_requires_confirmation_and_failed_save_is_reported(self):
        w = self.w
        w.pick_column_presets = {"Existing": {"custom_columns": {"summary": ["Type: Voltage"]}}}
        self.forms.CommandSwitchWindow = SimpleNamespace(show=Mock(return_value="Save Current Layout"))
        self.forms.ask_for_string = Mock(return_value="existing")
        self.forms.alert.return_value = False
        w.persist_settings = Mock(return_value=False)
        w.pick_column_presets_clicked(None, None)
        w.persist_settings.assert_not_called()

        self.forms.alert.return_value = True
        w.pick_column_presets_clicked(None, None)
        self.assertEqual(["Existing"], list(w.pick_column_presets))
        self.assertIn("Could not save column presets", w.status[-1])

    def test_detail_grid_keeps_manual_width_through_rebuild_and_hide_show(self):
        grid = SimpleNamespace(Columns=NodeList())
        self.mod.DataGridTextColumn.side_effect = SimpleNamespace
        headers = picked.summary_headers(True)
        self.w.fill_grid(grid, headers, [], {3, 4, 5}, {0, 1, 2, 3})
        family = grid.Columns[1]
        self.assertIs(family.Width, self.mod.DataGridLength.Auto)
        family.Width = 275.0
        self.w.fill_grid(grid, headers, [], {3, 4, 5}, {0, 2, 3})
        self.assertEqual("Collapsed", family.Visibility)
        self.w.fill_grid(grid, headers, [], {3, 4, 5}, {0, 1, 2, 3, 4, 5})
        self.assertIs(family, grid.Columns[1])
        self.assertEqual(275.0, family.Width)
        self.assertEqual("Visible", family.Visibility)

        widths = {}
        self.w.fill_grid(grid, headers + ["Type: Voltage"], [], {3, 4, 5}, {1, 6}, widths)
        self.assertEqual(275.0, grid.Columns[1].Width)
        grid.Columns[6].Width = 190.0
        self.w.fill_grid(grid, headers, [], {3, 4, 5}, {1}, widths)
        self.w.fill_grid(grid, headers + ["Type: Voltage"], [], {3, 4, 5}, {1, 6}, widths)
        self.assertEqual(190.0, grid.Columns[6].Width)

    def test_column_picker_offers_filtered_parameters_and_can_add_one_instead_of_defaults(self):
        self.w.pick_hidden_columns = picked.normalize_hidden_columns(None)
        self.w.pick_result = {"instances": [
            dict(picked_item(1, picked.HOST, 1), instance_parameters={"Instance: Circuit": "A"}),
            dict(picked_item(2, picked.HOST, None, picked.STATUS_OUTSIDE),
                 type_parameters={"Type: Outside only": "B"}),
        ]}
        self.w.gridPickSummary = Mock()
        self.w.persist_settings = Mock()
        self.w.update_pick_detail_grid = Mock()
        self.forms.TemplateListItem.side_effect = lambda item, checked: SimpleNamespace(item=item, state=checked)

        def choose(items, **kwargs):
            self.assertEqual(picked.summary_headers(False) + ["Instance: Circuit"], [i.item for i in items])
            self.assertFalse(items[-1].state)
            for item in items:
                item.state = item.item == "Instance: Circuit"
            return items

        self.forms.SelectFromList.show.side_effect = choose
        self.w.pick_summary_columns_clicked(None, None)
        self.assertEqual({"summary": ["Instance: Circuit"], "instances": []}, self.w.pick_custom_columns)
        self.assertEqual({6}, self.w.pick_visible_indices("summary"))
        self.w.update_pick_detail_grid.assert_called_once_with("summary", self.w.gridPickSummary, self.w.pick_result)
        self.w.persist_settings.assert_called_once()

    def scan_result(self, doc, ids, link_ids, progress):
        snap = picked.empty_snapshot()
        snap["space_ids"] = list(ids)
        return snap

    def test_pick_starts_with_visible_set_and_keeps_spaces_from_other_views(self):
        self.w.pick["space_ids"] = [1, 2]
        self.uidoc.Selection.PickObjects.return_value = [SimpleNamespace(ElementId=Id(3))]
        with patch.object(self.mod, "scan_picked", side_effect=self.scan_result) as scan:
            self.w.pick_spaces_clicked(None, None)
            self.uidoc.Selection.PickObjects.assert_not_called()
            self.w.run_queued(self.app)
        args = self.uidoc.Selection.PickObjects.call_args[0]
        self.assertEqual(4, len(args))
        self.assertEqual(1, len(args[3]))  # only the visible picked Space is preselected
        self.w.Hide.assert_called_once()
        self.w.Show.assert_called_once()
        self.assertEqual([2, 3], self.w.pick["space_ids"])
        self.assertEqual([50], scan.call_args[0][2])

    def test_esc_keeps_previous_set_and_restores_window(self):
        self.w.pick["space_ids"] = [1, 2]
        self.uidoc.Selection.PickObjects.side_effect = Cancelled()
        with patch.object(self.mod, "scan_picked") as scan:
            self.w.pick_spaces_clicked(None, None)
            self.w.run_queued(self.app)
        scan.assert_not_called()
        self.w.Show.assert_called_once()
        self.assertEqual([1, 2], self.w.pick["space_ids"])
        self.assertIn("kept the previous 2", self.w.status[-1])

    def test_cancelled_scan_commits_nothing(self):
        self.w.pick["space_ids"] = [1]
        self.uidoc.Selection.PickObjects.return_value = [SimpleNamespace(ElementId=Id(3))]
        with patch.object(self.mod, "scan_picked", side_effect=self.mod.ScanCancelled()):
            self.w.pick_spaces_clicked(None, None)
            self.w.run_queued(self.app)
        self.assertEqual([1], self.w.pick["space_ids"])
        self.assertEqual([50], self.w.pick_link_ids)
        self.assertIn("unchanged", self.w.status[-1])

    def link_fixture(self, eid, point, demolished=False):
        e = self.FamilyInstance()
        e.Id, e.LevelId, e.Name = Id(eid), Id(1), "Double"
        e.Category = SimpleNamespace(BuiltInCategory="DD")
        e.Symbol = SimpleNamespace(Id=Id(100), FamilyName="Outlet", Parameters=[Param("Voltage", "120 V")])
        e.Parameters = [Param("Circuit", None, "String", "001"), Param("Panel", None, "ElementId", Id(1))]
        e.HasSpatialElementCalculationPoint = False
        e.Location = SimpleNamespace(Point=XYZ(*point)) if point else None
        box = SimpleNamespace(Min=XYZ(4, 4, 0), Max=XYZ(6, 6, 2), Transform=IdentityTransform())
        e.get_BoundingBox = lambda view: box
        e.get_Parameter = lambda bip: (Param("Phase", None, "ElementId", Id(7 if demolished else -1))
                                       if bip == "Demolished" else Param("Mark", "M{}".format(eid)))
        return e

    def test_linked_fixtures_are_transformed_and_classified_strictly(self):
        elements = [self.link_fixture(1, (5, 5, 1)), self.link_fixture(2, (15, 5, 1)),
                    self.link_fixture(3, (10, 5, 1)), self.link_fixture(4, (5, 5, 10.5)),
                    self.link_fixture(5, (5, 5, 1), demolished=True), self.link_fixture(6, None),
                    self.link_fixture(7, (50, 50, 1)), object()]
        chain = (self.mod.DB.FilteredElementCollector.return_value.WherePasses.return_value
                 .WherePasses.return_value.WhereElementIsNotElementType.return_value)
        chain.ToElements.return_value = elements
        space_index, picked_index = picked.BoxIndex(), picked.BoxIndex()
        space_index.add(10, (100, 0, 0, 110, 10, 10))
        space_index.add(11, (110, 0, 0, 120, 10, 10))
        picked_index.add(10, (100, 0, 0, 110, 10, 10))
        spaces = {10: SimpleNamespace(IsPointInSpace=lambda p: 100 <= p.X <= 110 and p.Z <= 10),
                  11: SimpleNamespace(IsPointInSpace=lambda p: 110 <= p.X <= 120 and p.Z <= 10)}
        link = SimpleNamespace(Id=Id(50), GetTotalTransform=lambda: Shift(100))
        link_doc = SimpleNamespace(GetElement=lambda eid: SimpleNamespace(Name="Link L1"))
        progress = SimpleNamespace(step=Mock())

        items = self.mod.read_link_items(link, link_doc, "Arch.rvt : 1", space_index, spaces, {10},
                                         picked_index, (99, -1, -1, 111, 11, 11), progress)

        self.assertEqual([(1, picked.STATUS_COUNTED, 10), (3, picked.STATUS_AMBIGUOUS, None),
                          (4, picked.STATUS_OUTSIDE, None), (5, picked.STATUS_DEMOLISHED, None),
                          (6, picked.STATUS_NO_POINT, None)],
                         [(i["id"], i["status"], i["space"]) for i in items])
        self.assertTrue(all(i["link_id"] == 50 and i["source"] == picked.LINKED for i in items))
        self.assertEqual(("Outlet", "Double", "Link L1"), (items[0]["family"], items[0]["type"], items[0]["level"]))
        self.assertEqual({"Instance: Circuit": "001", "Instance: Panel": "Link L1"},
                         items[0]["instance_parameters"])
        self.assertEqual({"Type: Voltage": "120 V"}, items[0]["type_parameters"])
        self.assertIs(items[0]["type_parameters"], items[1]["type_parameters"])
        local = self.mod.DB.BoundingBoxIntersectsFilter.call_args[0][0]
        self.assertEqual((-1, 11), (local.Minimum.X, local.Maximum.X))  # host box moved into link coordinates

    def test_remove_highlighted_and_linked_rows_are_not_selected_by_id(self):
        self.w.pick = PickedSpacesLogicTests().snapshot()
        self.w.gridPickSpaces = SimpleNamespace(SelectedItems=[SimpleNamespace(Row={"__id": "2", "__host": "1"})])
        self.w.pick_remove_clicked(None, None)
        self.assertEqual([1], self.w.pick["space_ids"])
        self.w.gridPickInstances = SimpleNamespace(SelectedItems=[SimpleNamespace(Row={"__id": "20", "__host": "0"})])
        self.w.pick_select_instances_clicked(None, None)
        self.w.ext_event.Raise.assert_not_called()
        self.assertIn("Linked instances cannot be selected", self.w.status[-1])
