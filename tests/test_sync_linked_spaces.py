"""Linked space identity, cleanup scope and mocked API/transaction checks."""

import copy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


BUNDLE = (Path(__file__).resolve().parents[1] / "CustomPyRevit.extension"
          / "ETC PyTools.tab" / "Spaces.panel" / "Sync Linked Spaces.pushbutton")
spec = importlib.util.spec_from_file_location("space_sync_logic", BUNDLE / "lib/space_sync_logic.py")
logic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(logic)
HEIGHT = 3000 / 304.8
KEY = ("link-a", "room-a", "phase-a")


def room(key=KEY, level="1", point=(10, 20, 0), valid=True):
    return {"key": key, "level": level, "point": point, "valid": valid,
            "name": "Office", "number": "101"}


def space(identifier="10", key=KEY, level="1", point=(10, 20, 0), name="Office", number="101"):
    tracking = {"links": [key[0]], "phase": key[2], "key": key} if key else None
    return {"id": identifier, "uid": "uid-" + identifier, "tracking": tracking, "level": level,
            "point": point, "name": name, "number": number, "upper_level": level,
            "base_offset": 0, "limit_offset": HEIGHT, "area": 100, "pinned": False}


def classify(existing, rooms, matches, links=("link-a",), levels=("1",), cleanup_safe=True,
             manage_all=True, cleanup_mode="default_named_only"):
    return logic.classify_space(existing, rooms, matches, links, levels, "phase-a",
                                cleanup_safe, manage_all=manage_all, cleanup_mode=cleanup_mode)


class ClassificationTests(unittest.TestCase):
    def test_all_existing_spaces_are_managed_and_only_default_space_orphans_are_deleted(self):
        # Untracked Revit/dRofus space sitting over a valid linked room is updated in place
        untracked = space(key=None, name="Space", number="1")
        self.assertEqual("update", classify(untracked, [room()], [room()])[0])
        # Unmatched default 'Space' or blank-named space is queued for deletion
        self.assertEqual("delete", classify(space(key=None, name="Space"), [], [])[0])
        self.assertEqual("delete", classify(space(key=None, name="  "), [], [])[0])
        # Unmatched custom-named space is kept for review, never deleted
        self.assertEqual("orphan_keep", classify(space(key=None, name="Main Switchroom"), [], [])[0])
        self.assertEqual("orphan_keep", classify(space(key=KEY, name="Main Switchroom"), [], [])[0])

    def test_legacy_tracked_only_mode_still_protects_untracked_spaces(self):
        for matches in ([], [room()]):
            self.assertEqual(
                "protected",
                classify(space(key=None), [room()], matches, manage_all=False)[0],
            )

    def test_missing_or_invalid_room_removes_only_default_named_in_selected_scope(self):
        default_sp = space(name="Space")
        for rooms in ([], [room(valid=False)]):
            self.assertEqual("delete", classify(default_sp, rooms, [])[0])
        for existing in (space(level="2", name="Space"),
                         space(key=("link-b", "r", "phase-a"), name="Space"),
                         space(key=("link-a", "r", "phase-b"), name="Space")):
            self.assertEqual("protected", classify(existing, [], [])[0])

    def test_pending_native_space_matches_or_is_cleaned_up_by_name_rule(self):
        pending = space(name="Space")
        pending["tracking"]["key"] = None
        self.assertEqual("update", classify(pending, [room()], [room()])[0])
        self.assertEqual("delete", classify(pending, [room()], [])[0])
        pending["tracking"]["links"].append("link-b")
        self.assertEqual("protected", classify(pending, [], [])[0])

    def test_pinned_space_is_never_modified_or_deleted(self):
        pinned = space(name="Space")
        pinned["pinned"] = True
        self.assertEqual("pinned", classify(pinned, [room()], [room()])[0])
        self.assertEqual("pinned", classify(pinned, [], [])[0])

    def test_level_matching_ignores_unrelated_levels_far_from_selected(self):
        host_levels = [
            {"id": "1", "elevation": 0.0},       # GROUND
            {"id": "2", "elevation": 0.0},       # CEPS GROUND (ambiguous at 0.0)
            {"id": "4", "elevation": 40.0},      # LEVEL 4 (selected)
        ]
        # Linked GROUND at 0.0 is >500 mm from LEVEL 4 -> ignored without ambiguity
        status, lid = logic.match_linked_level(0.0, host_levels, {"4"})
        self.assertEqual("ignore", status)
        self.assertIsNone(lid)
        # Linked L4 at 40.0 -> matches LEVEL 4
        status, lid = logic.match_linked_level(40.0, host_levels, {"4"})
        self.assertEqual("matched", status)
        self.assertEqual("4", lid)
        # Linked level 100 mm away from LEVEL 4 -> needs prompt
        status, lid = logic.match_linked_level(40.0 + 100.0 / 304.8, host_levels, {"4"})
        self.assertEqual("prompt", status)

    def test_missing_rooms_returns_only_valid_unmatched_rooms_on_selected_levels(self):
        r1 = room(key=("l", "r1", "p"), level="1")
        r2 = room(key=("l", "r2", "p"), level="1")
        r3 = room(key=("l", "r3", "p"), level="2")
        r4 = room(key=("l", "r4", "p"), level="1", valid=False)
        missing = logic.missing_rooms([r1, r2, r3, r4], {r1["key"]}, {"1"})
        self.assertEqual([r2], missing)

    def test_should_copy_parameter_filters_to_writable_custom_shared_instance_params(self):
        self.assertTrue(logic.should_copy_parameter(False, True, False, "String"))
        self.assertTrue(logic.should_copy_parameter(False, True, False, "Double"))
        self.assertFalse(logic.should_copy_parameter(False, True, True, "String"))
        self.assertFalse(logic.should_copy_parameter(True, True, False, "String"))
        self.assertFalse(logic.should_copy_parameter(False, False, False, "String"))
        self.assertFalse(logic.should_copy_parameter(False, True, False, "None"))

    def test_existing_id_updates_or_relocates_using_identity_not_name_or_number(self):
        existing = space()
        existing.update(name="Old", number="Old")
        self.assertEqual("update", classify(existing, [room()], [room()])[0])
        self.assertEqual("relocate", classify(existing, [room()], [])[0])

    def test_skipped_and_unreadable_sources_are_protected(self):
        skipped = room(level=None)
        unreadable = room(valid=False)
        unreadable["protected"] = True
        for source in (skipped, unreadable, room(level="2")):
            self.assertEqual("protected", classify(space(), [source], [])[0])
        self.assertEqual("protected", classify(space(), [], [], cleanup_safe=False)[0])

    def test_level_change_requires_destination_success_and_selected_old_level(self):
        destination = room(level="2")
        self.assertEqual("replace", classify(space(), [destination], [], levels=("1", "2"))[0])
        self.assertEqual("protected", classify(space(), [destination], [], levels=("2",))[0])

    def test_ambiguous_matching_is_reported_without_deleting(self):
        second = room(("link-a", "room-b", "phase-a"))
        self.assertEqual("ambiguous", classify(space(), [room(), second], [room(), second])[0])

    def test_new_architectural_room_at_same_location_reuses_automatic_space(self):
        replacement = room(("link-a", "room-b", "phase-a"))
        action, source, _ = classify(space(), [replacement], [replacement])
        self.assertEqual("update", action)
        self.assertEqual(replacement["key"], source["key"])

    def test_unplaced_correlated_space_is_not_recreated(self):
        self.assertEqual("protected", classify(space(point=None), [room()], [])[0])

    def test_height_validation_and_exact_mm_conversion(self):
        self.assertEqual(HEIGHT, logic.height_feet("3000"))
        for value in ("", "abc", "nan", "inf", "-inf", 0, -5, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                logic.height_feet(value)

    def test_level_matching_threshold_and_ambiguity(self):
        levels = [{"id": "1", "elevation": 0}, {"id": "2", "elevation": 10}]
        self.assertEqual("1", logic.matching_level(1 / 304.8, levels))
        self.assertIsNone(logic.matching_level(1.001 / 304.8, levels))
        self.assertIsNone(logic.matching_level(0, levels + [{"id": "3", "elevation": 0}]))

    def test_source_storage_round_trip_and_damage_is_not_silently_ignored(self):
        self.assertEqual(KEY, logic.decode_source(logic.source_payload(KEY)))
        for payload in ('{}', '[]', '{"version":2}', '{"version":1,"link":123}',
                        '{"version":1,"link":"","room":"r","phase":"p"}', 'bad json'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                logic.decode_source(payload)

    def test_native_tracking_survives_cancel_and_accepts_legacy_tool_spaces(self):
        pending = logic.decode_tracking(logic.tracking_payload(["link-a"], "phase-a"))
        self.assertIsNone(pending["key"])
        assigned = logic.decode_tracking(logic.tracking_payload(["link-a"], "phase-a", KEY))
        self.assertEqual(KEY, assigned["key"])
        self.assertEqual(assigned, logic.decode_tracking(logic.source_payload(KEY)))
        for payload in ('{}', '{"version":2,"links":[],"phase":"p"}',
                        logic.tracking_payload(["link-b"], "phase-a", KEY)):
            with self.assertRaises(ValueError):
                logic.decode_tracking(payload)


class Point:
    def __init__(self, x, y, z):
        self.X, self.Y, self.Z = x, y, z


class Location:
    def __init__(self, point):
        self.Point = point


class Progress:
    def __init__(self, **kwargs):
        self.cancelled = False
        self.cancellable = kwargs.get("cancellable", False)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def update_progress(self, *args):
        pass


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.forms = SimpleNamespace(TemplateListItem=object, ProgressBar=Progress,
                                     alert=Mock(), CommandSwitchWindow=SimpleNamespace(show=Mock()))
        self.revit = SimpleNamespace(doc=None, query=SimpleNamespace(get_name=lambda obj: obj.Name))
        self.db = SimpleNamespace(XYZ=Point, UV=lambda x, y: (x, y), LocationPoint=Location,
                                  IFailuresPreprocessor=object, ITransactionFinalizer=object,
                                  StorageType=SimpleNamespace(String="String", Double="Double",
                                                              Integer="Integer", ElementId="ElementId",
                                                              None_="None"),
                                  BuiltInParameter=SimpleNamespace(INVALID=-1,
                                                                  ROOM_NAME="name",
                                                                  ROOM_NUMBER="number",
                                                                  ROOM_PHASE="phase",
                                                                  ROOM_UPPER_LEVEL="upper",
                                                                  ROOM_UPPER_OFFSET="offset",
                                                                  ROOM_LOWER_OFFSET="lower",
                                                                  WALL_ATTR_ROOM_BOUNDING="bounding"),
                                  BuiltInCategory=SimpleNamespace(OST_Rooms="rooms",
                                                                  OST_MEPSpaces="spaces",
                                                                  OST_MEPSpaceTags="tags"))
        # Add DB.StorageType.None attribute (reserved keyword in Python 3)
        setattr(self.db.StorageType, "None", "None")
        pyrevit = ModuleType("pyrevit")
        pyrevit.forms, pyrevit.revit, pyrevit.DB = self.forms, self.revit, self.db
        pyrevit.script = SimpleNamespace(get_logger=Mock(return_value=Mock()),
                                         get_output=Mock(return_value=Mock()))
        storage = ModuleType("Autodesk.Revit.DB.ExtensibleStorage")
        for symbol in ("AccessLevel", "Entity", "Schema", "SchemaBuilder"):
            setattr(storage, symbol, Mock())
        exceptions = ModuleType("Autodesk.Revit.Exceptions")
        exceptions.RegenerationFailedException = type("RegenerationFailedException", (Exception,), {})
        modules = {"pyrevit": pyrevit, "System": ModuleType("System"),
                   "Autodesk.Revit.Exceptions": exceptions,
                   "Autodesk.Revit.DB.ExtensibleStorage": storage, "space_sync_logic": logic}
        spec = importlib.util.spec_from_file_location("sync_spaces_button", BUNDLE / "script.py")
        self.button = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(self.button)

    def test_room_scan_uses_transformed_project_elevation_and_mapped_phase(self):
        eid = lambda value: SimpleNamespace(Value=value)
        host_level = SimpleNamespace(Id=eid(1), ProjectElevation=10, Name="Host L1")
        source_level = SimpleNamespace(Id=eid(20), ProjectElevation=5, Name="Architect L1")
        source_phase = SimpleNamespace(Id=eid(30), Name="Architect New")
        host_phase = SimpleNamespace(Id=eid(3), UniqueId="phase-a", Name="MEP New")
        def room_parameter(field):
            if field == "phase":
                return SimpleNamespace(HasValue=True, AsElementId=lambda: eid(30))
            return SimpleNamespace(AsString=lambda: "Office" if field == "name" else "101")
        linked_room = SimpleNamespace(Id=eid(40), UniqueId="room-a", Area=100,
                                      Location=Location(Point(10, 20, 5)), LevelId=eid(20),
                                      BaseOffset=0, UnboundedHeight=9, get_Parameter=room_parameter,
                                      IsPointInRoom=Mock(return_value=True))
        wrong_phase = copy.copy(linked_room)
        wrong_phase.get_Parameter = lambda field: SimpleNamespace(
            HasValue=True, AsElementId=lambda: eid(31))
        source_elements = {20: source_level, 30: source_phase}
        source_doc = SimpleNamespace(GetElement=lambda identifier: source_elements[identifier.Value])
        class PhaseMap:
            def ContainsKey(self, identifier):
                return identifier.Value == 3
            def __getitem__(self, identifier):
                return eid(30)
        link_type = SimpleNamespace(get_Parameter=lambda field: SimpleNamespace(AsInteger=lambda: 1),
                                    GetPhaseMap=PhaseMap)
        transform = SimpleNamespace(BasisX=Point(1, 0, 0), BasisY=Point(0, 1, 0),
                                    BasisZ=Point(0, 0, 1),
                                    OfPoint=lambda point: Point(point.X + 100, point.Y - 10, point.Z + 5))
        link = SimpleNamespace(UniqueId="link-a", Name="Architecture instance",
                               GetLinkDocument=lambda: source_doc, GetTypeId=lambda: eid(9),
                               GetTotalTransform=lambda: transform)
        doc = SimpleNamespace(GetElement=lambda identifier: link_type)
        source_rooms = [linked_room, wrong_phase]
        source_levels = [source_level]
        class Collector:
            def __init__(self, document):
                self.document = document
                self._items = source_rooms
            def OfClass(self, cls):
                self._items = source_levels
                return self
            def OfCategory(self, category):
                self._items = source_rooms
                return self
            def WhereElementIsNotElementType(self):
                return self._items
            def __iter__(self):
                return iter(self._items)
        output = Mock()
        self.db.FilteredElementCollector = Collector
        self.db.Level = object
        records = self.button.scan_rooms(doc, [link], host_phase, [host_level], {"1"}, output, [])
        self.assertEqual(1, len(records))
        self.assertEqual(KEY, records[0]["key"])
        self.assertEqual("1", records[0]["level"])
        self.assertEqual((110, 10, 10), records[0]["point"])
        linked_room.IsPointInRoom.assert_not_called()
        self.assertEqual("Architect New", output.print_table.call_args_list[0].kwargs["table_data"][0][1])
        ground_level = SimpleNamespace(Id=eid(21), ProjectElevation=0, Name="GROUND")
        source_elements[21] = ground_level
        source_levels.append(ground_level)
        ground_room = copy.copy(linked_room)
        ground_room.UniqueId, ground_room.LevelId = "ground-room", eid(21)
        ground_invalid = copy.copy(ground_room)
        ground_invalid.UniqueId, ground_invalid.Area = "ground-invalid", 0
        selected_invalid = copy.copy(linked_room)
        selected_invalid.UniqueId, selected_invalid.Area = "selected-invalid", 0
        source_rooms.extend([ground_room, ground_invalid, selected_invalid])
        ground_a = SimpleNamespace(Id=eid(2), ProjectElevation=5, Name="GROUND")
        ground_b = SimpleNamespace(Id=eid(3), ProjectElevation=5, Name="CEPS GROUND")
        scoped_output = Mock()
        with patch.object(self.button, "pick", side_effect=AssertionError("Unrelated level prompted")):
            self.button.scan_rooms(doc, [link], host_phase, [host_level, ground_a, ground_b],
                                   {"1"}, scoped_output, [])
        mapping = scoped_output.print_table.call_args_list[0].kwargs["table_data"]
        self.assertEqual(1, len(mapping))
        self.assertEqual("Host L1", mapping[0][4])
        original_parameter = linked_room.get_Parameter
        linked_room.get_Parameter = lambda field: (
            SimpleNamespace(AsString=lambda: " ") if field == "name" else original_parameter(field))
        records = self.button.scan_rooms(doc, [link], host_phase, [host_level, ground_a, ground_b],
                                        {"1"}, output, [])
        self.assertFalse(records[0]["valid"])
        self.assertIn("no name or number", records[0]["exclusion"])
        linked_room.get_Parameter = original_parameter
        linked_room.UnboundedHeight = 0
        records = self.button.scan_rooms(doc, [link], host_phase, [host_level, ground_a, ground_b],
                                        {"1"}, output, [])
        self.assertTrue(records[0]["protected"])

    def test_native_space_reference_is_matched_in_link_coordinates_at_interior_height(self):
        source = room()
        lookup = Mock(side_effect=lambda point, phase: SimpleNamespace(UniqueId=KEY[1])
                      if point.X == 10 and point.Y == 20 and point.Z > 6 else None)
        source.update(source_base=5, source_height=9,
                      element=SimpleNamespace(get_BoundingBox=lambda view: None),
                      source_doc=SimpleNamespace(GetRoomAtPoint=lookup), source_phase="phase",
                      linked_level="20",
                      transform=SimpleNamespace(Inverse=SimpleNamespace(
                          OfPoint=lambda point: Point(point.X - 100, point.Y + 10, point.Z))))
        index = self.button.room_query_index([source])
        matches = self.button.matching_rooms(space(point=(110, 10, 10)), index, lambda: None)
        self.assertEqual([source], matches)
        self.assertEqual(9.5, lookup.call_args.args[0].Z)
        source["level"] = "2"
        self.assertEqual([], self.button.matching_rooms(
            space(), self.button.room_query_index([source]), lambda: None))

    def test_room_seed_above_raised_floor_keeps_reference_xy(self):
        spatial = SimpleNamespace(Location=Location(Point(10, 20, 0)),
                                  BaseOffset=0, UnboundedHeight=10,
                                  IsPointInRoom=Mock(side_effect=lambda point: 1 < point.Z < 9),
                                  get_BoundingBox=Mock(),
                                  ClosedShell=None)
        seed, recovered = self.button.room_seed(
            spatial, SimpleNamespace(ProjectElevation=0), lambda: None)
        self.assertEqual((10, 20, 5), (seed.X, seed.Y, seed.Z))
        self.assertFalse(recovered)
        spatial.get_BoundingBox.assert_not_called()

    def test_volume_probe_uses_actual_bounds_when_nominal_heights_are_clipped(self):
        spatial = SimpleNamespace(
            get_BoundingBox=Mock(return_value=SimpleNamespace(
                Min=Point(0, 0, 8), Max=Point(20, 20, 9))))
        contains = Mock(side_effect=lambda point: 8 < point.Z < 9)
        seed = self.button.probe_volume(spatial, contains, 10, 10, 0, 100)
        self.assertIsNotNone(seed)
        self.assertEqual((10, 10, 8.5), (seed.X, seed.Y, seed.Z))

    def test_room_seed_recovers_bad_reference_xy_from_verified_shell_triangle(self):
        vertices = [[Point(0, 0, 0), Point(9, 0, 0), Point(0, 9, 0)],
                    [Point(4, 0, 0), Point(10, 0, 0), Point(4, 9, 0)]]
        triangles = [SimpleNamespace(get_Vertex=lambda index, points=points: points[index])
                     for points in vertices]
        mesh = SimpleNamespace(NumTriangles=2, get_Triangle=lambda index: triangles[index],
                               Dispose=Mock())
        solid_type = type("Solid", (), {})
        self.db.Solid = solid_type
        solid = solid_type()
        solid.Faces = [SimpleNamespace(Triangulate=lambda: mesh)]
        spatial = SimpleNamespace(
            Location=Location(Point(20, 20, 0)), BaseOffset=0, UnboundedHeight=10,
            get_BoundingBox=lambda view: SimpleNamespace(Min=Point(0, 0, 0), Max=Point(9, 9, 10)),
            ClosedShell=[solid],
            IsPointInRoom=Mock(side_effect=lambda point:
                               0 < point.X < 12 and 0 < point.Y < 10
                               and not (2 < point.X < 4 and 2 < point.Y < 4)
                               and 1 < point.Z < 9))
        seed, recovered = self.button.room_seed(
            spatial, SimpleNamespace(ProjectElevation=0), lambda: None)
        self.assertTrue(recovered)
        self.assertEqual((6, 3, 5), (seed.X, seed.Y, seed.Z))
        self.assertTrue(spatial.IsPointInRoom(seed))
        mesh.Dispose.assert_called_once()

    def test_volume_probe_never_accepts_a_void_just_because_it_is_in_the_box(self):
        spatial = SimpleNamespace(get_BoundingBox=lambda view: SimpleNamespace(
            Min=Point(0, 0, 0), Max=Point(10, 10, 10)))
        contains = Mock(side_effect=lambda point:
                        not (4 < point.X < 6 and 4 < point.Y < 6) and 0 < point.Z < 10)
        self.assertIsNone(self.button.probe_volume(spatial, contains, 5, 5, 0, 10))

    def test_room_seed_rejects_unverified_geometry_and_checks_cancellation(self):
        spatial = SimpleNamespace(
            Id=SimpleNamespace(Value=40), Location=Location(Point(0, 0, 0)),
            BaseOffset=0, UnboundedHeight=10, get_BoundingBox=lambda view: None,
            ClosedShell=None, IsPointInRoom=Mock(return_value=False))
        with self.assertRaisesRegex(self.button.UserError, "verified interior"):
            self.button.room_seed(spatial, SimpleNamespace(ProjectElevation=0), lambda: None)
        spatial.ClosedShell = [object()]
        with self.assertRaises(self.button.Cancelled):
            self.button.room_seed(spatial, SimpleNamespace(ProjectElevation=0),
                                  Mock(side_effect=self.button.Cancelled()))

    def test_update_uses_existing_location_and_metadata_without_newspace(self):
        parameters = {"name": "Old Office", "number": "99"}
        setters = {}
        def parameter(field):
            setter = Mock(side_effect=lambda value: parameters.__setitem__(field, value) or True)
            setters[field] = setter
            return SimpleNamespace(AsString=lambda: parameters[field], IsReadOnly=False, Set=setter)
        original = SimpleNamespace(Id=SimpleNamespace(Value=10), Pinned=False,
                                   LevelId=SimpleNamespace(Value=1),
                                   Location=Location(Point(1, 2, 0)), get_Parameter=parameter,
                                   SetEntity=Mock())
        schema = SimpleNamespace(GetField=Mock(return_value="Payload"))
        generic_set = Mock()
        entity = SimpleNamespace(Set=SimpleNamespace())
        entity.Set = Mock()
        entity.Set.__getitem__ = Mock(return_value=generic_set)
        self.button.System.String = str
        with patch.object(self.button, "Entity", return_value=entity):
            self.button.update_space(original, room(), "level", schema)
        self.assertEqual((1, 2), (original.Location.Point.X, original.Location.Point.Y))
        self.assertEqual({"name": "Office", "number": "101"}, parameters)
        self.assertFalse(hasattr(original, "LimitOffset"))
        generic_set.assert_called_once_with("Payload", logic.tracking_payload(["link-a"], "phase-a", KEY))
        original.SetEntity.assert_called_once_with(entity)
        self.assertEqual(10, original.Id.Value)

    def test_check_only_does_not_auto_place_or_open_transactions(self):
        doc = SimpleNamespace(IsFamilyDocument=False, IsReadOnly=False)
        self.revit.doc = doc
        phase = SimpleNamespace(UniqueId="phase-a", Name="New")
        level = SimpleNamespace(Id=SimpleNamespace(Value=1), Name="L1")
        link = SimpleNamespace(UniqueId="link-a", Name="Arch")
        self.db.Transaction = Mock()
        r = room()
        r["link"] = link
        with patch.object(self.button, "choose_scope",
                          return_value=(self.button.MODE_CHECK_ONLY, [link], phase, [level], [level], None)), \
             patch.object(self.button, "scan_rooms", return_value=[r]), \
             patch.object(self.button, "room_query_index", return_value={}), \
             patch.object(self.button, "scan_spaces", return_value=[]), \
             patch.object(self.button, "audit_spaces", return_value=[]), \
             patch.object(self.button, "synchronize") as synchronize:
            self.button.main()
        self.db.Transaction.assert_not_called()
        synchronize.assert_not_called()

    def test_naming_verification_is_independent_of_height_and_area(self):
        original = SimpleNamespace(IsValidObject=True, Id=SimpleNamespace(Value=10),
                                   LevelId=SimpleNamespace(Value=1), Area=100,
                                   Location=Location(Point(10, 20, 0)),
                                   UpperLimit=SimpleNamespace(Id=SimpleNamespace(Value=1)),
                                   BaseOffset=0, LimitOffset=HEIGHT, UnboundedHeight=HEIGHT,
                                   get_Parameter=lambda field: SimpleNamespace(
                                       AsString=lambda: "Office" if field == "name" else "101"),
                                   IsPointInSpace=Mock(return_value=True))
        source = room()
        source.update(source_base=0, source_height=HEIGHT,
                      transform=SimpleNamespace(Inverse=SimpleNamespace(OfPoint=lambda point: point)),
                      element=SimpleNamespace(IsPointInRoom=Mock(return_value=True)))
        with patch.object(self.button, "source_key", return_value=KEY):
            self.button.verify_space(original, source, "schema")
            original.UnboundedHeight = 2
            self.button.verify_space(original, source, "schema")
            for field, value in (("Area", 0), ("LimitOffset", 2), ("BaseOffset", 1)):
                with self.subTest(field=field):
                    previous = getattr(original, field)
                    setattr(original, field, value)
                    self.button.verify_space(original, source, "schema")
                    setattr(original, field, previous)
            original.get_Parameter = lambda field: SimpleNamespace(AsString=lambda: "wrong")
            with self.assertRaises(self.button.UserError):
                self.button.verify_space(original, source, "schema")

    def transaction_fixture(self):
        state, transactions = {}, []
        statuses = SimpleNamespace(Started="Started", Committed="Committed",
                                   RolledBack="RolledBack", Pending="Pending")
        self.db.TransactionStatus = statuses
        class Transaction:
            def __init__(self, document, label=None):
                self.status = None
                self.label = label
                self.options = Mock()
                self.disposed = False
                self.commit_status = statuses.Committed
                transactions.append(self)
            def Start(self):
                self.before = copy.deepcopy(state)
                self.status = statuses.Started
                return self.status
            def GetFailureHandlingOptions(self):
                return self.options
            def SetFailureHandlingOptions(self, options):
                self.options = options
            def Commit(self):
                self.status = self.commit_status
                if self.status == statuses.RolledBack:
                    state.clear()
                    state.update(self.before)
                return self.status
            def GetStatus(self):
                return self.status
            def RollBack(self):
                state.clear()
                state.update(self.before)
                self.status = statuses.RolledBack
                return self.status
            def Dispose(self):
                self.disposed = True
        self.db.Transaction = Transaction
        self.db.SubTransaction = Transaction
        doc = SimpleNamespace(Regenerate=Mock())
        return doc, state, transactions

    def test_later_failed_verification_keeps_native_placement_and_earlier_updates(self):
        doc, state, transactions = self.transaction_fixture()
        state.update({"uid-10": "native", "uid-11": "native"})
        elements = {uid: SimpleNamespace(Pinned=False, UniqueId=uid) for uid in state}
        doc.GetElement = elements.get
        first, second = space(), space("11")
        first["name"] = second["name"] = "Not named"
        operations = [{"action": "update", "space": existing, "room": room(),
                       "detail": "", "needs_meta": True, "needs_height": False}
                      for existing in (first, second)]
        def update(element, *args, **kwargs):
            state[element.UniqueId] = "updated"
        def verify(element, *args):
            if element.UniqueId == "uid-11":
                raise self.button.UserError("Tiny item read-back failure")
        report, dest_spaces = [], {}
        with patch.object(self.button, "update_space", side_effect=update), \
             patch.object(self.button, "verify_space", side_effect=verify):
            self.button.process_operations(doc, operations, {"1": "level"}, "schema",
                                           report, dest_spaces)
        self.assertEqual({"uid-10": "updated", "uid-11": "native"}, state)
        self.assertEqual(["UPDATE COMMITTED", "FAILED"], [row[0] for row in report])
        self.assertTrue(all(transaction.disposed for transaction in transactions))
        self.assertEqual(1, sum(transaction.label is not None for transaction in transactions))
        self.assertEqual(1, doc.Regenerate.call_count)

    def test_cancel_rolls_back_only_current_item_and_keeps_prior_commits(self):
        doc, state, transactions = self.transaction_fixture()
        self.button.run_transaction(doc, "first", lambda: state.update(first="committed"))
        def cancelled():
            state["second"] = "unfinished"
            raise self.button.Cancelled()
        with self.assertRaises(self.button.Cancelled):
            self.button.run_transaction(doc, "second", cancelled)
        self.assertEqual({"first": "committed"}, state)
        self.assertEqual("RolledBack", transactions[-1].status)

    def test_commit_rollback_is_not_reported_as_success(self):
        doc, state, transactions = self.transaction_fixture()
        def rejected():
            state["new"] = "space"
            transactions[-1].commit_status = "RolledBack"
        with self.assertRaisesRegex(self.button.UserError, "did not commit"):
            self.button.run_transaction(doc, "rejected", rejected)
        self.assertEqual({}, state)
        self.assertTrue(transactions[-1].disposed)

    def test_regeneration_failure_stops_batch_without_reverting_earlier_commits(self):
        doc, state, _ = self.transaction_fixture()
        self.button.run_transaction(doc, "first", lambda: state.update(first="committed"))
        doc.Regenerate.side_effect = self.button.RegenerationFailedException("bad geometry")
        with self.assertRaises(self.button.BatchStop):
            self.button.run_transaction(doc, "second", lambda: state.update(second="new"))
        self.assertEqual({"first": "committed"}, state)

    def test_pending_transaction_stops_and_defers_disposal_until_revit_finishes(self):
        doc, state, transactions = self.transaction_fixture()
        def pending():
            transactions[-1].commit_status = "Pending"
        with self.assertRaises(self.button.BatchStop):
            self.button.run_transaction(doc, "pending", pending)
        self.assertFalse(transactions[-1].disposed)
        finalizer = self.button._PENDING_TRANSACTIONS[0]
        finalizer.OnCommitted(doc, "pending")
        self.assertTrue(transactions[-1].disposed)
        self.assertEqual([], self.button._PENDING_TRANSACTIONS)

    def test_places_spaces_only_in_circuits_matching_linked_rooms_and_skips_voids(self):
        doc, state, _ = self.transaction_fixture()
        levels = [SimpleNamespace(Id=SimpleNamespace(Value=i), Name="L" + str(i),
                                  ProjectElevation=i * 10.0) for i in (1, 2)]
        phase = SimpleNamespace(Id=SimpleNamespace(Value=3), UniqueId="phase-a")
        uv = lambda x: SimpleNamespace(U=x, V=0.0)
        # Circuits 0..4: 0 is occupied, 1..2 have linked rooms, 3..4 are empty voids/shafts
        circuits = [SimpleNamespace(Area=100.0, GetPointInside=lambda x=x: uv(float(x)))
                    for x in range(5)]
        state["existing"] = {"xy": (0.0, 10.0)}
        doc.get_PlanTopology = lambda level, ph: SimpleNamespace(Circuits=circuits)

        def at_point(point, ph):
            return next((uid for uid, item in state.items()
                         if item["xy"] == (point.X, point.Z - point.Z % 10)), None)

        def create(level, ph, point):
            uid = "{}-{}".format(level.Name, int(point.U))
            params = {"name": "Space", "number": "0",
                      "upper": level.Id, "lower": 0.0, "offset": 0.0}
            state[uid] = {"xy": (point.U, level.ProjectElevation), "params": params}
            return SimpleNamespace(
                Id=SimpleNamespace(Value=uid),
                UniqueId=uid,
                get_Parameter=lambda field: SimpleNamespace(
                    IsReadOnly=False,
                    AsString=lambda: params[field],
                    AsElementId=lambda: params[field],
                    AsDouble=lambda: params[field],
                    Set=lambda v: params.__setitem__(field, v) or True,
                ),
            )

        doc.GetSpaceAtPoint = Mock(side_effect=at_point)
        doc.Create = SimpleNamespace(NewSpace=Mock(side_effect=create), NewSpaces2=Mock())

        def fake_match(x, y, level_id, room_index, check_cancel=None):
            if x in (1.0, 2.0):
                return [room(key=("link-a", "r-{}-{}".format(level_id, int(x)), "phase-a"),
                             level=level_id)]
            return []

        report = []
        with patch.object(self.button, "write_tracking"), \
             patch.object(self.button, "ensure_schema", return_value="schema"), \
             patch.object(self.button, "matching_rooms_at_xy", side_effect=fake_match):
            for _ in range(2):
                self.button.synchronize(doc, [], phase, levels, HEIGHT, ["link-a"],
                                        report, False, [], {}, place_new=True)
        doc.Create.NewSpaces2.assert_not_called()
        # 2 rooms per level * 2 levels = 4 spaces total (voids at x=3,4 never created)
        self.assertEqual(4, doc.Create.NewSpace.call_count)
        self.assertEqual("Office", state["L1-1"]["params"]["name"])
        self.assertEqual("101", state["L1-1"]["params"]["number"])
        placed = [row[2] for row in report if row[0] == "PLACE COMMITTED"]
        self.assertIn("2 new spaces placed & named; 1 already occupied; 2 non-room voids skipped", placed[0])
        self.assertIn("0 new spaces placed & named; 3 already occupied; 2 non-room voids skipped", placed[2])

    def test_sync_existing_mode_does_not_create_new_spaces(self):
        doc, state, _ = self.transaction_fixture()
        level = SimpleNamespace(Id=SimpleNamespace(Value=1), Name="L1", ProjectElevation=0.0)
        phase = SimpleNamespace(Id=SimpleNamespace(Value=3), UniqueId="phase-a")
        report = []
        with patch.object(self.button, "ensure_schema", return_value="schema"), \
             patch.object(self.button, "circuit_place") as place_mock:
            self.button.synchronize(doc, [], phase, [level], HEIGHT, ["link-a"],
                                    report, False, [], {}, place_new=False)
        place_mock.assert_not_called()

    def test_circuit_place_skips_degenerate_circuit_and_deduplicates_room(self):
        DB = self.button.DB
        level = SimpleNamespace(Id=SimpleNamespace(Value=1), ProjectElevation=0.0, Name="LEVEL 4")
        phase = SimpleNamespace(Id=SimpleNamespace(Value=10), UniqueId="ph-1")

        class BadCircuit:
            Area = 0.01
            IsSpaceLocated = False
            def GetPointInside(self):
                raise Exception("Could not obtain valid UV point in this project from circuit.")

        class GoodCircuit:
            def __init__(self, u, v):
                self.Area = 10.0
                self.IsSpaceLocated = False
                self._u = u
                self._v = v
            def GetPointInside(self):
                return SimpleNamespace(U=self._u, V=self._v)

        created_spaces = []

        class FakeSpace:
            def __init__(self, idx):
                self.Id = SimpleNamespace(Value=idx)
                self.UniqueId = "sp-{}".format(idx)
                self.params = {}
            def get_Parameter(self, bip):
                outer = self
                class P:
                    IsReadOnly = False
                    def Set(self, val):
                        outer.params[bip] = val
                        return True
                    def AsElementId(self):
                        return None
                    def AsDouble(self):
                        return 0.0
                return P()

        doc = SimpleNamespace(
            Create=SimpleNamespace(NewSpace=lambda lvl, ph, uv: (
                created_spaces.append(FakeSpace(100 + len(created_spaces))) or created_spaces[-1])),
            get_PlanTopology=lambda lvl, ph: SimpleNamespace(
                Circuits=[BadCircuit(), GoodCircuit(1.0, 2.0), GoodCircuit(1.5, 2.5)]),
            GetSpaceAtPoint=lambda pt, ph: None,
        )
        r = room()
        with patch.object(self.button, "matching_rooms_at_xy", return_value=[r]), \
             patch.object(self.button, "write_tracking"):
            created_map, occupied, skipped_unmatched, ambiguous = self.button.circuit_place(
                doc, level, phase, ["link-a"], None, {}, None, lambda: None)
        self.assertEqual(1, len(created_map))
        self.assertEqual(1, len(created_spaces))
        self.assertEqual(1, skipped_unmatched)
        self.assertEqual(1, occupied)

    def test_replacements_keep_old_space_until_destination_succeeds_and_transfer_custom_params(self):
        doc, state, _ = self.transaction_fixture()
        old_shared = SimpleNamespace(
            IsShared=True, IsReadOnly=False, HasValue=True, StorageType="String",
            GUID="guid-drofus", Definition=SimpleNamespace(Name="dRofus_ID", BuiltInParameter=-1),
            AsString=lambda: "DR-42",
        )
        new_shared_val = {"val": ""}
        new_shared = SimpleNamespace(
            IsShared=True, IsReadOnly=False, HasValue=False, StorageType="String",
            GUID="guid-drofus", Definition=SimpleNamespace(Name="dRofus_ID", BuiltInParameter=-1),
            Set=lambda v: new_shared_val.__setitem__("val", v) or True,
        )
        old_builtin = SimpleNamespace(
            IsShared=False, IsReadOnly=False, HasValue=True, StorageType="String",
            Definition=SimpleNamespace(Name="Comments", BuiltInParameter=999),
            AsString=lambda: "builtin-comment",
        )
        original = SimpleNamespace(Pinned=False, Id=SimpleNamespace(Value=10),
                                   Parameters=[old_shared, old_builtin])
        dest = SimpleNamespace(Pinned=False, Id=SimpleNamespace(Value=20),
                               Parameters=[new_shared])
        state["uid-10"] = "old"
        state["uid-20"] = "new"
        doc.GetElement = lambda uid: original if uid == "uid-10" and uid in state else (
            dest if uid == "uid-20" else None)
        doc.Delete = lambda identifier: state.pop("uid-10") and [identifier]
        op = {"action": "replace", "space": space(), "room": room(level="2"), "detail": ""}
        report = []
        # Without destination space in dest_spaces, old space is retained
        self.button.process_operations(doc, [op], {"1": "old", "2": "new"},
                                       "schema", report, {}, replacements=True)
        self.assertIn("uid-10", state)
        # With destination space present, custom shared param transfers and old space is removed
        self.button.process_operations(doc, [op], {"1": "old", "2": "new"},
                                       "schema", report, {KEY: "uid-20"}, replacements=True)
        self.assertNotIn("uid-10", state)
        self.assertEqual("DR-42", new_shared_val["val"])
        self.assertIn("Transferred 1 custom param(s)", report[-1][2])

    def test_unchanged_matching_space_is_not_recreated_or_rewritten(self):
        doc, state, transactions = self.transaction_fixture()
        report, dest_spaces = [], {}
        op = {"action": "update", "space": space(), "room": room(),
              "detail": "Already matches", "needs_meta": False, "needs_height": False}
        self.button.process_operations(doc, [op], {"1": "level"},
                                       "schema", report, dest_spaces)
        self.assertEqual([], transactions)
        self.assertEqual({KEY: "uid-10"}, dest_spaces)

    def test_one_level_placement_failure_does_not_undo_other_levels(self):
        doc, state, _ = self.transaction_fixture()
        first = SimpleNamespace(Id=SimpleNamespace(Value=1), Name="L1", ProjectElevation=0)
        second = SimpleNamespace(Id=SimpleNamespace(Value=2), Name="L2", ProjectElevation=10)
        phase = SimpleNamespace(Id=SimpleNamespace(Value=3), UniqueId="phase-a")
        def create(doc, level, *args):
            if level.Name == "L1":
                state["L1"] = "unfinished"
                raise self.button.UserError("This level could not be placed")
            state["L2"] = "native spaces"
            return {KEY: "uid-new"}, 0, 0, 0
        report = []
        with patch.object(self.button, "circuit_place", side_effect=create), \
             patch.object(self.button, "ensure_schema", return_value="schema"):
            self.button.synchronize(doc, [], phase, [first, second], HEIGHT, ["link-a"],
                                    report, False, [], {}, place_new=True)
        self.assertEqual({"L2": "native spaces"}, state)
        self.assertEqual(["PLACE FAILED", "PLACE COMMITTED"], [row[0] for row in report])

    def test_cleanup_removes_generated_orphan_and_not_manual_space(self):
        doc, state, _ = self.transaction_fixture()
        state.update({"uid-10": "automatic void", "manual": "manual void"})
        generated = SimpleNamespace(Pinned=False, Id=SimpleNamespace(Value=10))
        doc.GetElement = lambda uid: generated if uid in state else None
        doc.Delete = lambda identifier: state.pop("uid-10") and [identifier]
        op = {"action": "delete", "space": space(name="Space"), "room": None, "detail": ""}
        report = []
        self.button.process_operations(doc, [op], {"1": "level"}, "schema",
                                       report, {})
        self.assertEqual({"manual": "manual void"}, state)
        self.assertEqual("DELETE COMMITTED", report[0][0])

    def test_unreadable_rooms_do_not_block_default_space_cleanup(self):
        bad_other = dict(room(level="9", valid=False), protected=True)
        bad_unknown = dict(room(level=None, valid=False), protected=True)
        self.assertFalse(self.button.cleanup_blocked([room(), bad_other], {"1"}))
        self.assertFalse(self.button.cleanup_blocked([room(), bad_unknown], {"1"}))
        self.assertFalse(self.button.cleanup_blocked(
            [dict(room(valid=False), protected=True)], {"1"}))

    def test_hundreds_of_names_use_one_outer_commit_and_one_regeneration(self):
        doc, state, transactions = self.transaction_fixture()
        operations = []
        for index in range(400):
            existing = space(str(index))
            existing["name"] = "Old"
            state[existing["uid"]] = "old"
            operations.append({"action": "update", "space": existing, "room": room(),
                               "detail": "", "needs_meta": True, "needs_height": False})
        doc.GetElement = lambda uid: SimpleNamespace(Pinned=False, UniqueId=uid)
        report = []
        with patch.object(self.button, "update_space",
                          side_effect=lambda element, *args, **kwargs: state.update({element.UniqueId: "named"})), \
             patch.object(self.button, "verify_space"):
            matched = self.button.process_operations(doc, operations, {"1": "level"}, "schema",
                                                     report, {})
        self.assertEqual(400, len(matched))
        self.assertEqual({"named"}, set(state.values()))
        self.assertEqual(1, sum(t.label is not None for t in transactions))
        self.assertEqual(1, doc.Regenerate.call_count)

    def test_native_room_lookup_is_once_per_space_for_common_height_and_manages_all_spaces(self):
        source = room()
        bbox = Mock()
        lookup = Mock(return_value=SimpleNamespace(UniqueId=KEY[1]))
        source.update(source_base=0, source_height=10, linked_level="20",
                      source_doc=SimpleNamespace(GetRoomAtPoint=lookup), source_phase="phase",
                      element=SimpleNamespace(get_BoundingBox=bbox),
                      transform=SimpleNamespace(Inverse=SimpleNamespace(OfPoint=lambda point: point)))
        spaces = [space(str(index)) for index in range(400)] + [space("untracked", key=None, name="Space")]
        operations = self.button.audit_spaces(spaces, [source], ["link-a"], {"1"}, "phase-a", [])
        self.assertEqual(401, lookup.call_count)
        # No up-front get_BoundingBox calls for fast indexing
        bbox.assert_not_called()
        self.assertEqual("update", operations[-1]["action"])

    def test_indexed_room_lookup_recovers_clipped_height_and_rejects_void(self):
        source = room()
        lookup = Mock(side_effect=lambda point, phase: (
            SimpleNamespace(UniqueId=KEY[1]) if 8 < point.Z < 9 and point.X != 15 else None))
        source.update(source_base=0, source_height=100, linked_level="20",
                      source_doc=SimpleNamespace(GetRoomAtPoint=lookup), source_phase="phase",
                      element=SimpleNamespace(get_BoundingBox=Mock()),
                      transform=SimpleNamespace(Inverse=SimpleNamespace(OfPoint=lambda point: point)))
        index = self.button.room_query_index([source])
        self.assertEqual([source], self.button.matching_rooms(space(), index, lambda: None))
        self.assertEqual([], self.button.matching_rooms(space(point=(15, 15, 0)), index, lambda: None))

    def test_cancel_during_naming_commits_completed_items_but_not_current_item(self):
        doc, state, transactions = self.transaction_fixture()
        state.update({"uid-10": "old", "uid-11": "old"})
        doc.GetElement = lambda uid: SimpleNamespace(Pinned=False, UniqueId=uid)
        operations = []
        for identifier in ("10", "11"):
            existing = space(identifier)
            existing["name"] = "Old"
            operations.append({"action": "update", "space": existing, "room": room(),
                               "detail": "", "needs_meta": True, "needs_height": False})
        def update(element, *args, **kwargs):
            state[element.UniqueId] = "named"
            if element.UniqueId == "uid-11":
                raise self.button.Cancelled()
        report = []
        with patch.object(self.button, "update_space", side_effect=update), \
             patch.object(self.button, "verify_space"):
            with self.assertRaises(self.button.Cancelled):
                self.button.process_operations(doc, operations, {"1": "level"}, "schema", report, {})
        self.assertEqual({"uid-10": "named", "uid-11": "old"}, state)
        self.assertEqual("UPDATE COMMITTED", report[0][0])

    def test_failed_outer_commit_never_reports_item_success(self):
        doc, state, transactions = self.transaction_fixture()
        state["uid-10"] = "old"
        doc.GetElement = lambda uid: SimpleNamespace(Pinned=False, UniqueId=uid)
        existing = space()
        existing["name"] = "Old"
        def update(element, *args, **kwargs):
            state[element.UniqueId] = "named"
            transactions[0].commit_status = "RolledBack"
        report, dest_spaces = [], {}
        with patch.object(self.button, "update_space", side_effect=update), \
             patch.object(self.button, "verify_space"):
            with self.assertRaises(self.button.UserError):
                self.button.process_operations(
                    doc, [{"action": "update", "space": existing, "room": room(),
                           "detail": "", "needs_meta": True, "needs_height": False}],
                    {"1": "level"}, "schema", report, dest_spaces)
        self.assertEqual({"uid-10": "old"}, state)
        self.assertEqual("STAGE ROLLED BACK", report[0][0])
        self.assertEqual({}, dest_spaces)

    def test_height_parameters_use_checked_set_skip_unchanged_and_report_read_only(self):
        values = {"upper": SimpleNamespace(Value=1), "lower": 0, "offset": HEIGHT}
        setters = {}
        def parameter(field):
            setters[field] = Mock(side_effect=lambda value: values.__setitem__(field, value) or True)
            return SimpleNamespace(IsReadOnly=False, AsElementId=lambda: values[field],
                                   AsDouble=lambda: values[field], Set=setters[field])
        original = SimpleNamespace(get_Parameter=parameter)
        level = SimpleNamespace(Id=SimpleNamespace(Value=1))
        self.button.height_parameters(original, level, HEIGHT)
        self.assertTrue(all(not setter.called for setter in setters.values()))
        values["offset"] = 2
        self.button.height_parameters(original, level, HEIGHT)
        setters["offset"].assert_called_once_with(HEIGHT)
        original.get_Parameter = lambda field: SimpleNamespace(IsReadOnly=True)
        with self.assertRaisesRegex(self.button.UserError, "read-only"):
            self.button.height_parameters(original, level, HEIGHT)


if __name__ == "__main__":
    unittest.main()
