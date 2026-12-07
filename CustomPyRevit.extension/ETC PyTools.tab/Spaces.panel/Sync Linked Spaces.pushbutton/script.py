"""Synchronize host MEP spaces with rooms in explicitly selected Revit links."""

__persistentengine__ = True

import traceback

import System
from pyrevit import DB, forms, revit, script
from Autodesk.Revit.DB.ExtensibleStorage import AccessLevel, Entity, Schema, SchemaBuilder
from Autodesk.Revit.Exceptions import RegenerationFailedException

import space_sync_logic as logic


MODE_PLACE_SYNC = "Place + Sync + Cleanup (all selected levels)"
MODE_SYNC_EXISTING = "Sync & Cleanup Existing (no new spaces)"
MODE_CHECK_ONLY = "Check Only (read-only audit)"

SCHEMA_ID = "8e232ef0-e6da-40df-9dd1-5c3f9f2dba19"
SCHEMA_NAME = "MapSticksLinkedSpaceSource"
FIELD = "Payload"
FALLBACK_Z_OFFSETS_FT = (1.0, 4.0, 8.5)
OCCUPIED_PROBES_FT = (1.0, 4.0)
logger = script.get_logger()


class Cancelled(Exception):
    pass


class UserError(Exception):
    pass


class BatchStop(UserError):
    pass


class Choice(forms.TemplateListItem):
    def __init__(self, item, label):
        forms.TemplateListItem.__init__(self, item)
        self.label = label

    @property
    def name(self):
        return self.label


def id_text(identifier):
    return str(identifier.Value if hasattr(identifier, "Value") else identifier.IntegerValue)


def name(element):
    return logic.text_type(revit.query.get_name(element))


def parameter_text(element, built_in):
    parameter = element.get_Parameter(built_in)
    if parameter is None:
        raise UserError("Element {} has no required {} parameter.".format(
            id_text(element.Id), built_in))
    return logic.text_type(parameter.AsString() or "")


def phase_id(element):
    parameter = element.get_Parameter(DB.BuiltInParameter.ROOM_PHASE)
    if parameter is None or not parameter.HasValue:
        raise UserError("Room/space {} has no phase.".format(id_text(element.Id)))
    return parameter.AsElementId()


def pick(items, title, multiple=False):
    result = forms.SelectFromList.show(items, title=title, multiselect=multiple,
                                      button_name="Select", width=780)
    if not result:
        raise Cancelled()
    return result


def tick(progress, index, total):
    step = max(1, total // 100)
    if index == 1 or index == total or index % step == 0:
        progress.update_progress(index, max(total, 1))
    if progress.cancelled:
        raise Cancelled()


def source_tracking(space, schema, phase):
    if schema is None:
        return None
    entity = space.GetEntity(schema)
    if not entity.IsValid():
        return None
    field = schema.GetField(FIELD)
    if field is None:
        return None
    try:
        tracking = logic.decode_tracking(entity.Get[System.String](field))
    except Exception:
        return None
    if tracking["phase"] != phase:
        return None
    return tracking


def source_key(space, schema, phase):
    tracking = source_tracking(space, schema, phase)
    return tracking["key"] if tracking else None


def write_tracking(space, schema, links, phase, key=None):
    entity = Entity(schema)
    entity.Set[System.String](schema.GetField(FIELD), logic.tracking_payload(links, phase, key))
    space.SetEntity(entity)


def ensure_schema():
    schema = Schema.Lookup(System.Guid(SCHEMA_ID))
    if schema is None:
        builder = SchemaBuilder(System.Guid(SCHEMA_ID))
        builder.SetSchemaName(SCHEMA_NAME)
        builder.SetReadAccessLevel(AccessLevel.Public)
        builder.SetWriteAccessLevel(AccessLevel.Public)
        builder.AddSimpleField(FIELD, System.String)
        schema = builder.Finish()
    if schema.GetField(FIELD) is None:
        raise UserError("The space source schema is incompatible.")
    return schema


def choose_scope(doc):
    mode = forms.CommandSwitchWindow.show(
        [MODE_PLACE_SYNC, MODE_SYNC_EXISTING, MODE_CHECK_ONLY],
        message="Synchronize linked architectural rooms with host MEP spaces")
    if mode is None:
        raise Cancelled()
    all_links = list(DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance))
    link_choices = []
    for link in all_links:
        linked_doc = link.GetLinkDocument()
        if linked_doc is None:
            continue
        room_count = (DB.FilteredElementCollector(linked_doc)
                      .OfCategory(DB.BuiltInCategory.OST_Rooms)
                      .WhereElementIsNotElementType()
                      .GetElementCount())
        if room_count <= 0:
            continue
        link_type = doc.GetElement(link.GetTypeId())
        bounding = (link_type.get_Parameter(DB.BuiltInParameter.WALL_ATTR_ROOM_BOUNDING)
                    if link_type is not None else None)
        rb_text = "Room Bounding ON" if (bounding is not None and bounding.AsInteger() == 1) else "Room Bounding OFF"
        link_choices.append((room_count, Choice(
            link, u"{} | {} rooms | {} | ID {}".format(
                name(link), room_count, rb_text, id_text(link.Id)))))
    if not link_choices:
        raise UserError("No loaded Revit links contain rooms. Load the architectural models first.")
    link_choices.sort(key=lambda item: -item[0])
    links = pick([item[1] for item in link_choices],
                 "Select architectural links with rooms", True)
    phase = pick([Choice(item, name(item)) for item in doc.Phases], "Select host phase")
    levels = sorted(list(DB.FilteredElementCollector(doc).OfClass(DB.Level)),
                    key=lambda level: (level.ProjectElevation, name(level)))
    if not levels:
        raise UserError("The host model has no levels.")
    method = forms.CommandSwitchWindow.show(
        ["Selected levels", "Active view level", "One level", "All levels"],
        message="Choose host-level scope")
    if method is None:
        raise Cancelled()
    choices = [Choice(level, u"{} | {:.0f} mm | ID {}".format(
        name(level), level.ProjectElevation * 304.8, id_text(level.Id))) for level in levels]
    if method == "Active view level":
        level = doc.ActiveView.GenLevel
        if level is None:
            raise UserError("The active view has no associated level. Choose a plan view "
                            "or use One level / Selected levels.")
        selected = [level]
    elif method == "All levels":
        selected = levels
    else:
        result = pick(choices, "Select host levels", method == "Selected levels")
        selected = result if method == "Selected levels" else [result]
    height = None
    if mode != MODE_CHECK_ONLY:
        while True:
            value = forms.ask_for_string(default="3000", title="Space height",
                                        prompt="Height in millimetres above the host level (base offset = 0):")
            if value is None:
                raise Cancelled()
            try:
                height = logic.height_feet(value)
                break
            except ValueError as error:
                forms.alert(str(error), title="Invalid space height")
    return mode, links, phase, levels, selected, height


def probe_volume(spatial, contains, x, y, base, height):
    """Test interior heights, not the floor boundary; never infer containment from a box."""
    for fraction in (0.5, 0.25, 0.75):
        point = DB.XYZ(x, y, base + height * fraction)
        if contains(point):
            return point
    box = spatial.get_BoundingBox(None)
    if box is not None and box.Max.Z > box.Min.Z:
        for fraction in (0.5, 0.25, 0.75):
            point = DB.XYZ(x, y, box.Min.Z + (box.Max.Z - box.Min.Z) * fraction)
            if contains(point):
                return point
    return None


def room_seed(room, level, check_cancel):
    reference = room.Location.Point
    base = level.ProjectElevation + room.BaseOffset
    height = room.UnboundedHeight
    seed = probe_volume(room, room.IsPointInRoom, reference.X, reference.Y, base, height)
    if seed is not None:
        return seed, False
    shell = room.ClosedShell
    if shell is not None:
        for solid in shell:
            check_cancel()
            if not isinstance(solid, DB.Solid):
                continue
            for face in solid.Faces:
                check_cancel()
                mesh = face.Triangulate()
                try:
                    for index in range(mesh.NumTriangles):
                        if index % 50 == 0:
                            check_cancel()
                        triangle = mesh.get_Triangle(index)
                        a, b, c = [triangle.get_Vertex(vertex) for vertex in range(3)]
                        # Vertical wall triangles cannot supply an interior plan point.
                        if abs((b.X - a.X) * (c.Y - a.Y)
                               - (b.Y - a.Y) * (c.X - a.X)) <= 1e-10:
                            continue
                        x, y = (a.X + b.X + c.X) / 3.0, (a.Y + b.Y + c.Y) / 3.0
                        seed = probe_volume(room, room.IsPointInRoom, x, y, base, height)
                        if seed is not None:
                            return seed, True
                finally:
                    mesh.Dispose()
    raise UserError("Linked room {} has no verified interior placement point. "
                    "Check its room reference point, boundaries and vertical limits. "
                    "Its existing managed space is protected; no cleanup is applied.".format(id_text(room.Id)))


def scan_rooms(doc, links, phase, levels, selected_levels, output, report=None):
    rooms, mapping_rows, ignored = [], [], []
    level_records = [{"id": id_text(level.Id), "elevation": level.ProjectElevation}
                     for level in levels]
    level_by_id = dict((id_text(level.Id), level) for level in levels)
    host_phase = logic.text_type(phase.UniqueId)
    for link in links:
        linked_doc = link.GetLinkDocument()
        if linked_doc is None:
            if report is not None:
                report.append(["LINK SKIPPED", name(link), "Link became unloaded"])
            continue
        link_type = doc.GetElement(link.GetTypeId())
        bounding = (link_type.get_Parameter(DB.BuiltInParameter.WALL_ATTR_ROOM_BOUNDING)
                    if link_type is not None else None)
        if bounding is None or bounding.AsInteger() != 1:
            if report is not None:
                report.append(["WARNING", name(link),
                               "Room Bounding is OFF on this link type; existing spaces can still "
                               "be checked/named, but Revit will not bound new spaces to its walls."])
        phase_map = link_type.GetPhaseMap()
        if not phase_map.ContainsKey(phase.Id):
            if report is not None:
                report.append(["LINK SKIPPED", name(link),
                               u"No phase mapping for host phase '{}'".format(name(phase))])
            continue
        linked_phase = linked_doc.GetElement(phase_map[phase.Id])
        if linked_phase is None:
            if report is not None:
                report.append(["LINK SKIPPED", name(link), "Invalid phase map entry"])
            continue
        transform = link.GetTotalTransform()
        if (abs(transform.BasisX.Z) > 1e-9 or abs(transform.BasisY.Z) > 1e-9
                or abs(transform.BasisZ.Z - 1.0) > 1e-9):
            if report is not None:
                report.append(["LINK SKIPPED", name(link),
                               "Link is tilted or inverted; horizontal level mapping unsupported"])
            continue

        # Map linked levels first so we only read rooms on selected host levels.
        link_levels = list(DB.FilteredElementCollector(linked_doc).OfClass(DB.Level))
        mapping = {}
        skipped = set()
        for level in sorted(link_levels, key=lambda item: item.ProjectElevation):
            identifier = id_text(level.Id)
            elevation = transform.OfPoint(DB.XYZ(0, 0, level.ProjectElevation)).Z
            status, target = logic.match_linked_level(elevation, level_records, selected_levels)
            if status == "ignore":
                continue
            if status == "prompt":
                skip = "skip"
                choices = [Choice(skip, "SKIP (ignore this linked level)")]
                choices.extend(Choice(item, u"{} | {:.0f} mm".format(
                    name(item), item.ProjectElevation * 304.8))
                               for item in levels if id_text(item.Id) in selected_levels)
                chosen = pick(choices, u"Architect level {} / {} ({:.0f} mm): choose its HOST level".format(
                    name(link), name(level), elevation * 304.8))
                target = None if chosen == skip else id_text(chosen.Id)
                if target is None:
                    skipped.add(identifier)
            mapping[identifier] = target
            if target in selected_levels or identifier in skipped:
                mapping_rows.append([name(link), name(linked_phase), name(level),
                                     "{:.0f}".format(elevation * 304.8),
                                     name(level_by_id[target]) if target else "SKIPPED",
                                     "In scope" if target in selected_levels else "Skipped"])

        mapped_level_ids = set(lvl_id for lvl_id, target in mapping.items()
                               if target in selected_levels)
        if not mapped_level_ids:
            continue

        linked_phase_id = id_text(linked_phase.Id)
        source_rooms = list(DB.FilteredElementCollector(linked_doc)
                            .OfCategory(DB.BuiltInCategory.OST_Rooms)
                            .WhereElementIsNotElementType())
        with forms.ProgressBar(title="Read rooms: " + name(link), cancellable=True) as progress:
            total_rooms = len(source_rooms)
            for index, room in enumerate(source_rooms):
                tick(progress, index + 1, total_rooms)
                lvl_id = id_text(room.LevelId)
                if lvl_id not in mapped_level_ids:
                    continue
                target_level = mapping[lvl_id]
                record = {"key": (logic.text_type(link.UniqueId), logic.text_type(room.UniqueId),
                                  host_phase), "valid": False, "protected": False,
                          "level": target_level, "name": "", "number": "", "point": None,
                          "element": room, "link": link, "transform": transform,
                          "linked_level": lvl_id, "source_doc": linked_doc,
                          "source_phase": linked_phase}
                try:
                    if id_text(phase_id(room)) != linked_phase_id:
                        continue
                    record["name"] = parameter_text(room, DB.BuiltInParameter.ROOM_NAME)
                    record["number"] = parameter_text(room, DB.BuiltInParameter.ROOM_NUMBER)
                    location = room.Location
                    level = linked_doc.GetElement(room.LevelId)
                    if level is not None:
                        record["source_level"] = level
                    record["valid"] = room.Area > 0 and isinstance(location, DB.LocationPoint)
                    if record["valid"] and (not record["name"].strip() or not record["number"].strip()):
                        record["valid"] = False
                        record["exclusion"] = "Architectural room has no name or number"
                    if record["valid"]:
                        if level is None or room.UnboundedHeight <= 0:
                            raise UserError("Placed room has an invalid level or height.")
                        point = transform.OfPoint(location.Point)
                        record["point"] = (point.X, point.Y, level_by_id[target_level].ProjectElevation)
                        record["source_base"] = level.ProjectElevation + room.BaseOffset
                        record["source_height"] = room.UnboundedHeight
                        record["source_level_elevation"] = level.ProjectElevation
                except RegenerationFailedException:
                    raise
                except Exception as error:
                    record.update(valid=False, protected=True)
                    ignored.append([name(link), record["number"], record["name"],
                                    "READ FAILED: {}".format(error)])
                    logger.error("Linked room {} read failed:\n{}".format(
                        id_text(room.Id), traceback.format_exc()))
                if not record["valid"] and not record["protected"]:
                    ignored.append([name(link), record["number"], record["name"],
                                    record.get("exclusion", "Unplaced, unenclosed or redundant")])
                rooms.append(record)
    if mapping_rows:
        output.print_table(table_data=mapping_rows,
                           columns=["Link", "Mapped link phase", "Linked level", "Host Z mm",
                                    "Host level", "Scope"])
    if ignored:
        output.print_table(table_data=ignored[:50],
                           columns=["Link", "Room number", "Room name", "Excluded source"])
        if len(ignored) > 50:
            output.print_md("_...and {} more excluded rooms._".format(len(ignored) - 50))
    output.print_table(table_data=[
        [name(link), name(level),
         sum(1 for room in rooms if room["key"][0] == logic.text_type(link.UniqueId)
             and room["valid"] and room["level"] == id_text(level.Id))]
        for link in links for level in levels if id_text(level.Id) in selected_levels],
        columns=["Selected link", "Selected host level", "Placed/enclosed source rooms"])
    return rooms


def scan_spaces(doc, phase, selected_levels, report):
    """Read ALL host spaces on the selected levels in the selected phase."""
    schema = Schema.Lookup(System.Guid(SCHEMA_ID))
    spaces = []
    phase_id_str = id_text(phase.Id)
    phase_uid = logic.text_type(phase.UniqueId)
    elements = list(DB.FilteredElementCollector(doc)
                    .OfCategory(DB.BuiltInCategory.OST_MEPSpaces)
                    .WhereElementIsNotElementType())
    with forms.ProgressBar(title="Read existing host spaces", cancellable=True) as progress:
        total = len(elements)
        for index, space in enumerate(elements):
            tick(progress, index + 1, total)
            try:
                level_id_str = id_text(space.LevelId)
                if level_id_str not in selected_levels:
                    continue
                if id_text(phase_id(space)) != phase_id_str:
                    continue
                tracking = source_tracking(space, schema, phase_uid)
                location = space.Location
                point = location.Point if isinstance(location, DB.LocationPoint) else None
                upper = space.UpperLimit
                spaces.append({"id": id_text(space.Id), "uid": logic.text_type(space.UniqueId),
                               "tracking": tracking, "level": level_id_str, "element": space,
                               "name": parameter_text(space, DB.BuiltInParameter.ROOM_NAME),
                               "number": parameter_text(space, DB.BuiltInParameter.ROOM_NUMBER),
                               "point": (point.X, point.Y, point.Z) if point is not None else None,
                               "upper_level": id_text(upper.Id) if upper is not None else None,
                               "base_offset": space.BaseOffset, "limit_offset": space.LimitOffset,
                               "area": space.Area, "pinned": space.Pinned})
            except RegenerationFailedException:
                raise
            except Exception as error:
                report.append(["READ FAILED", id_text(space.Id), str(error)])
                logger.error("Space read failed:\n{}".format(traceback.format_exc()))
    return spaces


def room_query_index(rooms):
    """Build a lightweight per-level lookup index without up-front BoundingBox geometry calls."""
    groups = {}
    for room in rooms:
        if not room["valid"] or room["level"] is None:
            continue
        key = (room["key"][0], room["level"], room["linked_level"])
        if key not in groups:
            groups[key] = {"doc": room["source_doc"], "phase": room["source_phase"],
                           "inverse": room["transform"].Inverse,
                           "level_elev": room.get("source_level_elevation", room["source_base"]),
                           "heights": [], "rooms": {}}
        group = groups[key]
        group["heights"].append(room["source_base"] + room["source_height"] * 0.5)
        group["rooms"][room["key"][1]] = room
    by_level = {}
    for key, group in groups.items():
        group["heights"].sort()
        median_z = group["heights"][len(group["heights"]) // 2]
        probe_zs = [median_z]
        for dz in FALLBACK_Z_OFFSETS_FT:
            z = group["level_elev"] + dz
            if all(abs(z - existing) > 0.25 for existing in probe_zs):
                probe_zs.append(z)
        group["probe_zs"] = probe_zs
        by_level.setdefault(key[1], []).append(group)
    return by_level


def matching_rooms_at_xy(x, y, level_id, index, check_cancel=None):
    """Fast native GetRoomAtPoint lookup in link coordinates using median + fallback Z probes."""
    matches = []
    for group in index.get(level_id, []):
        point = group["inverse"].OfPoint(DB.XYZ(x, y, 0.0))
        for z in group["probe_zs"]:
            if check_cancel is not None:
                check_cancel()
            found = group["doc"].GetRoomAtPoint(DB.XYZ(point.X, point.Y, z), group["phase"])
            if found is not None:
                room = group["rooms"].get(logic.text_type(found.UniqueId))
                if room is not None and room not in matches:
                    matches.append(room)
                break
    return matches


def matching_rooms(space, index, check_cancel):
    if space["point"] is None or space["area"] <= 0:
        return []
    return matching_rooms_at_xy(space["point"][0], space["point"][1], space["level"],
                                index, check_cancel)


def cleanup_blocked(rooms, levels):
    return False


def audit_spaces(spaces, rooms, links, levels, phase, report, room_index=None,
                 desired_height=None):
    operations = []
    if room_index is None:
        room_index = room_query_index(rooms)
    with forms.ProgressBar(title="Check spaces against architectural rooms",
                           cancellable=True) as progress:
        total = len(spaces)
        for index, space in enumerate(spaces):
            tick(progress, index + 1, total)
            try:
                matches = matching_rooms(space, room_index,
                                         lambda: tick(progress, index + 1, total))
                action, room, detail = logic.classify_space(
                    space, rooms, matches, links, levels, phase,
                    cleanup_safe=True, manage_all=True,
                    cleanup_mode="default_named_only")
                needs_meta, needs_height = False, False
                if action == "update" and room is not None:
                    needs_meta, needs_height, diff = logic.space_needs_update(
                        space, room, desired_height)
                    detail = diff if diff else "Name/number already match"
                operations.append({"action": action, "space": space, "room": room,
                                   "detail": detail, "needs_meta": needs_meta,
                                   "needs_height": needs_height})
            except (Cancelled, RegenerationFailedException):
                raise
            except Exception as error:
                report.append(["MATCH FAILED", space["id"], str(error)])
                logger.error("Architectural match failed:\n{}".format(traceback.format_exc()))
    return operations


def _param_lookup_key(param):
    if getattr(param, "IsShared", False):
        return ("guid", str(param.GUID))
    defn = param.Definition
    return ("name", logic.text_type(defn.Name), str(param.StorageType))


def copy_custom_parameters(source_space, target_space):
    """Copy writable shared/project custom instance parameters from source_space to target_space."""
    copied, failed = [], []
    targets = {}
    for param in target_space.Parameters:
        defn = param.Definition
        if defn is None or param.IsReadOnly:
            continue
        bip = getattr(defn, "BuiltInParameter", None)
        is_builtin = (bip is not None and bip != DB.BuiltInParameter.INVALID)
        if is_builtin:
            continue
        targets[_param_lookup_key(param)] = param

    for src in source_space.Parameters:
        defn = src.Definition
        if defn is None:
            continue
        bip = getattr(defn, "BuiltInParameter", None)
        is_builtin = (bip is not None and bip != DB.BuiltInParameter.INVALID)
        storage_str = str(src.StorageType)
        if not logic.should_copy_parameter(src.IsReadOnly, src.HasValue, is_builtin, storage_str):
            continue
        dst = targets.get(_param_lookup_key(src))
        if dst is None or dst.IsReadOnly or dst.StorageType != src.StorageType:
            continue
        try:
            ok = False
            if src.StorageType == DB.StorageType.String:
                val = src.AsString()
                if val is not None:
                    ok = dst.Set(val)
            elif src.StorageType == DB.StorageType.Integer:
                ok = dst.Set(src.AsInteger())
            elif src.StorageType == DB.StorageType.Double:
                ok = dst.Set(src.AsDouble())
            elif src.StorageType == DB.StorageType.ElementId:
                ok = dst.Set(src.AsElementId())
            if ok:
                copied.append(logic.text_type(defn.Name))
            else:
                failed.append(logic.text_type(defn.Name))
        except Exception as error:
            failed.append(u"{} ({})".format(logic.text_type(defn.Name), error))
    return copied, failed


def set_text(space, built_in, value):
    parameter = space.get_Parameter(built_in)
    if parameter is None or parameter.IsReadOnly or not parameter.Set(value):
        raise UserError("Cannot set {} on space {}.".format(built_in, id_text(space.Id)))


def update_space(space, room, level, schema, relocate=False, check_cancel=None, height=None):
    if space.Pinned:
        raise UserError("Space {} is pinned.".format(id_text(space.Id)))
    if id_text(space.LevelId) != room["level"]:
        raise UserError("Space base level does not match the planned target.")
    location = space.Location
    if not isinstance(location, DB.LocationPoint):
        raise UserError("Space {} has no movable reference point.".format(id_text(space.Id)))
    if relocate:
        seed, recovered = room_seed(room["element"], room["source_level"], check_cancel)
        target = room["transform"].OfPoint(seed)
        location.Point = DB.XYZ(target.X, target.Y, location.Point.Z)
        if recovered:
            logger.warning("Space {} relocated using a verified room-geometry point.".format(
                id_text(space.Id)))
    if parameter_text(space, DB.BuiltInParameter.ROOM_NAME) != room["name"]:
        set_text(space, DB.BuiltInParameter.ROOM_NAME, room["name"])
    if parameter_text(space, DB.BuiltInParameter.ROOM_NUMBER) != room["number"]:
        set_text(space, DB.BuiltInParameter.ROOM_NUMBER, room["number"])
    write_tracking(space, schema, [room["key"][0]], room["key"][2], room["key"])
    if height is not None:
        height_parameters(space, level, height)


def verify_space(space, room, schema):
    if space is None or not space.IsValidObject:
        raise UserError("A planned space is missing after synchronization.")
    if id_text(space.LevelId) != room["level"]:
        raise UserError("Space is on the wrong level.")
    if not isinstance(space.Location, DB.LocationPoint):
        raise UserError("Space {} is unplaced.".format(id_text(space.Id)))
    for built_in, field in ((DB.BuiltInParameter.ROOM_NAME, "name"),
                            (DB.BuiltInParameter.ROOM_NUMBER, "number")):
        if parameter_text(space, built_in) != room[field]:
            raise UserError("Space {} did not retain the room {}.".format(id_text(space.Id), field))
    if source_key(space, schema, room["key"][2]) != room["key"]:
        raise UserError("Space {} source tracking did not persist.".format(id_text(space.Id)))


class SpaceFailures(DB.IFailuresPreprocessor):
    def __init__(self):
        self.warnings, self.errors = [], []
        self.corrupted = False

    def PreprocessFailures(self, accessor):
        for failure in accessor.GetFailureMessages():
            description = logic.text_type(failure.GetDescriptionText())
            severity = failure.GetSeverity()
            if severity == DB.FailureSeverity.Warning:
                self.warnings.append(description)
                logger.warning(description)
                accessor.DeleteWarning(failure)
            else:
                self.errors.append(description)
                logger.error(description)
                if severity == DB.FailureSeverity.DocumentCorruption:
                    self.corrupted = True
        return (DB.FailureProcessingResult.ProceedWithRollBack if self.errors
                else DB.FailureProcessingResult.Continue)


_PENDING_TRANSACTIONS = []


class PendingCleanup(DB.ITransactionFinalizer):
    def __init__(self, transaction, options):
        self.transaction, self.options = transaction, options
        self.registry = _PENDING_TRANSACTIONS
        self.pending = False

    def defer(self):
        self.pending = True
        self.registry.append(self)
        raise BatchStop("Revit has pending failure handling. Resolve its dialog, then rerun "
                        "Check only. Earlier committed steps are retained.")

    def OnCommitted(self, document, transaction_name):
        self.finish("committed")

    def OnRolledBack(self, document, transaction_name):
        self.finish("rolled back")

    def finish(self, status):
        if not self.pending:
            return
        for resource in (self.options, self.transaction):
            try:
                resource.Dispose()
            except Exception:
                logger.error("Pending transaction cleanup failed:\n{}".format(traceback.format_exc()))
        self.registry.remove(self)
        self.pending = False
        forms.alert("Pending space step {}. Earlier successful steps were retained. "
                    "Run Check only to review the model.".format(status), title="Sync Linked Spaces")


def run_transaction(doc, label, operation, regenerate=True):
    """Commit each step independently; never let a final audit undo earlier successes."""
    transaction = DB.Transaction(doc, label)
    processor = SpaceFailures()
    options, finalizer = None, None
    try:
        if transaction.Start() != DB.TransactionStatus.Started:
            raise UserError("Could not start {}.".format(label))
        options = transaction.GetFailureHandlingOptions()
        finalizer = PendingCleanup(transaction, options)
        options.SetForcedModalHandling(True)
        options.SetClearAfterRollback(True)
        options.SetFailuresPreprocessor(processor)
        options.SetTransactionFinalizer(finalizer)
        transaction.SetFailureHandlingOptions(options)
        result = operation()
        if regenerate:
            doc.Regenerate()
        status = transaction.Commit()
        if status == DB.TransactionStatus.Pending:
            finalizer.defer()
        if processor.corrupted:
            raise BatchStop("Document corruption reported; stop and review Revit: {}.".format(
                "; ".join(processor.errors)))
        if status != DB.TransactionStatus.Committed:
            raise UserError("Step did not commit: {}.".format("; ".join(processor.errors) or status))
        return result, processor.warnings
    except Exception as error:
        if finalizer is not None and finalizer.pending:
            raise
        status = transaction.GetStatus()
        if status == DB.TransactionStatus.Pending and finalizer is not None:
            finalizer.defer()
        if status == DB.TransactionStatus.Started:
            try:
                rollback = transaction.RollBack()
            except Exception as rollback_error:
                if transaction.GetStatus() == DB.TransactionStatus.Pending and finalizer is not None:
                    finalizer.defer()
                raise BatchStop("Current step rollback failed; stop and review Revit: {}.".format(
                    rollback_error))
            if rollback == DB.TransactionStatus.Pending and finalizer is not None:
                finalizer.defer()
            if rollback != DB.TransactionStatus.RolledBack:
                raise BatchStop("Could not roll back the current space step. Review Revit.")
        if isinstance(error, RegenerationFailedException):
            raise BatchStop("Revit regeneration failed; stopped safely. Earlier commits remain: {}.".format(error))
        if processor.corrupted:
            raise BatchStop("Document corruption reported; stop and review Revit.")
        raise
    finally:
        if finalizer is None or not finalizer.pending:
            if options is not None:
                options.Dispose()
            transaction.Dispose()


def circuit_place(doc, level, phase, links, schema, room_index, height, check_cancel):
    """Place spaces only in empty enclosed circuits that have a single matching linked room."""
    circuits = list(doc.get_PlanTopology(level, phase).Circuits)
    phase_uid = logic.text_type(phase.UniqueId)
    level_id_str = id_text(level.Id)
    created_map = {}
    occupied = 0
    skipped_unmatched = 0
    ambiguous = 0

    def place_room_at_uv(room, uv):
        space = doc.Create.NewSpace(level, phase, uv)
        if space is None:
            return False
        set_text(space, DB.BuiltInParameter.ROOM_NAME, room["name"])
        set_text(space, DB.BuiltInParameter.ROOM_NUMBER, room["number"])
        write_tracking(space, schema, [room["key"][0]], phase_uid, room["key"])
        if height is not None:
            try:
                height_parameters(space, level, height)
            except Exception as error:
                logger.warning("Height set failed on new space {}: {}".format(
                    id_text(space.Id), error))
        created_map[room["key"]] = logic.text_type(space.UniqueId)
        return True

    for circuit in circuits:
        check_cancel()
        if getattr(circuit, "Area", 1.0) <= 0:
            continue
        if getattr(circuit, "IsSpaceLocated", False):
            occupied += 1
            continue
        try:
            uv = circuit.GetPointInside()
        except Exception as error:
            skipped_unmatched += 1
            logger.debug("Circuit GetPointInside skipped on {}: {}".format(
                name(level), error))
            continue
        if any(doc.GetSpaceAtPoint(DB.XYZ(uv.U, uv.V, level.ProjectElevation + dz), phase)
               is not None for dz in OCCUPIED_PROBES_FT):
            occupied += 1
            continue
        matches = matching_rooms_at_xy(uv.U, uv.V, level_id_str, room_index, check_cancel)
        if not matches:
            skipped_unmatched += 1
            continue
        if len(matches) > 1:
            ambiguous += 1
            continue
        room = matches[0]
        if room["key"] in created_map:
            occupied += 1
            continue
        try:
            if not place_room_at_uv(room, uv):
                skipped_unmatched += 1
        except (Cancelled, BatchStop, RegenerationFailedException):
            raise
        except Exception as error:
            skipped_unmatched += 1
            logger.warning("Circuit space placement failed on {} ({} {}): {}".format(
                name(level), room["number"], room["name"], error))

    # Fallback: place at the architectural room's own LocationPoint for any valid room
    # whose circuit had a degenerate GetPointInside() or wasn't hit by the circuit pass.
    for group in room_index.get(level_id_str, ()):
        for room in group["rooms"].values():
            check_cancel()
            if room["key"] in created_map or room["point"] is None:
                continue
            x, y, _ = room["point"]
            if any(doc.GetSpaceAtPoint(DB.XYZ(x, y, level.ProjectElevation + dz), phase)
                   is not None for dz in OCCUPIED_PROBES_FT):
                continue
            try:
                place_room_at_uv(room, DB.UV(x, y))
            except (Cancelled, BatchStop, RegenerationFailedException):
                raise
            except Exception as error:
                logger.debug("Fallback placement skipped on {} ({} {}): {}".format(
                    name(level), room["number"], room["name"], error))

    return created_map, occupied, skipped_unmatched, ambiguous


def isolated_item(doc, operation):
    transaction = DB.SubTransaction(doc)
    try:
        if transaction.Start() != DB.TransactionStatus.Started:
            raise UserError("Could not start item subtransaction.")
        result = operation()
        if transaction.Commit() != DB.TransactionStatus.Committed:
            raise UserError("Item subtransaction did not commit.")
        return result
    except Exception:
        if transaction.GetStatus() == DB.TransactionStatus.Started:
            if transaction.RollBack() != DB.TransactionStatus.RolledBack:
                raise BatchStop("Could not roll back current item.")
        raise
    finally:
        transaction.Dispose()


def process_operations(doc, operations, levels, schema, report, dest_spaces,
                       replacements=False, height=None):
    rows, matched = [], []
    cancelled = [False]

    def unchanged(op):
        if op["action"] != "update":
            return False
        tracking = op["space"].get("tracking")
        same_key = (tracking is not None and tracking.get("key") == op["room"]["key"])
        return (same_key and not op.get("needs_meta") and not op.get("needs_height"))

    def batch():
        with forms.ProgressBar(title="Sync / cleanup spaces (Cancel keeps completed items)",
                               cancellable=True) as progress:
            total = max(1, len(operations))
            for index, op in enumerate(operations):
                tick(progress, index + 1, total)
                action, space, room = op["action"], op["space"], op["room"]
                if action in ("protected", "ambiguous", "orphan_keep", "pinned"):
                    rows.append([action.upper(), space["id"], op["detail"]])
                    continue
                if unchanged(op):
                    matched.append((room["key"], space["uid"]))
                    continue
                if action == "replace":
                    dest_uid = dest_spaces.get(room["key"])
                    if not replacements or not dest_uid:
                        rows.append(["PROTECTED", space["id"],
                                     "Destination space not present; old space retained"])
                        continue
                    try:
                        def replace_op():
                            old_el = doc.GetElement(space["uid"])
                            new_el = doc.GetElement(dest_uid)
                            if old_el is None or old_el.Pinned:
                                raise UserError("Old space is missing or pinned.")
                            if new_el is None:
                                raise UserError("Destination space is missing.")
                            copied, failed_params = copy_custom_parameters(old_el, new_el)
                            deleted = doc.Delete(old_el.Id)
                            msg = "Transferred {} custom param(s) to {}; removed IDs: {}".format(
                                len(copied), id_text(new_el.Id),
                                ", ".join(id_text(identifier) for identifier in deleted))
                            if failed_params:
                                msg += " (failed params: {})".format(", ".join(failed_params))
                            return msg
                        detail = isolated_item(doc, replace_op)
                        rows.append(["REPLACE COMMITTED", space["id"], detail])
                    except Cancelled:
                        cancelled[0] = True
                        break
                    except (BatchStop, RegenerationFailedException):
                        raise
                    except Exception as error:
                        rows.append(["FAILED", space["id"], str(error)])
                        logger.error("Space {}: {}".format(space["id"], error))
                    continue
                try:
                    def operation():
                        element = doc.GetElement(space["uid"])
                        if element is None or element.Pinned:
                            raise UserError("Space is missing or pinned.")
                        if action == "delete":
                            deleted = doc.Delete(element.Id)
                            return "Removed IDs: " + ", ".join(id_text(identifier) for identifier in deleted)
                        update_space(element, room, levels[room["level"]], schema,
                                     action == "relocate",
                                     lambda: tick(progress, index + 1, total),
                                     height=height)
                        verify_space(element, room, schema)
                        return u"{} / {}".format(room["number"], room["name"])
                    detail = isolated_item(doc, operation)
                    rows.append([action.upper() + " COMMITTED", space["id"], detail])
                    if action != "delete":
                        matched.append((room["key"], space["uid"]))
                except Cancelled:
                    cancelled[0] = True
                    break
                except (BatchStop, RegenerationFailedException):
                    raise
                except Exception as error:
                    rows.append(["FAILED", space["id"], str(error)])
                    logger.error("Space {}: {}".format(space["id"], error))
        return matched

    if operations:
        try:
            writes = any(op["action"] not in ("protected", "ambiguous", "orphan_keep", "pinned")
                         and not unchanged(op)
                         and (op["action"] != "replace" or
                              (replacements and op["room"]["key"] in dest_spaces))
                         for op in operations)
            result, warnings = (run_transaction(doc, "Sync / cleanup linked spaces", batch)
                                if writes else (batch(), []))
        except Exception as error:
            label = "STAGE NOT CONFIRMED" if isinstance(error, BatchStop) else "STAGE ROLLED BACK"
            report.extend([[label, row[1], row[2]] if "COMMITTED" in row[0] else row
                           for row in rows])
            raise
        report.extend(rows)
        for warning in warnings:
            report.append(["REVIT WARNING", "-", warning])
        for key, uid in result:
            dest_spaces[key] = uid
    if cancelled[0]:
        raise Cancelled()
    return matched


def height_parameters(space, level, height):
    desired = ((DB.BuiltInParameter.ROOM_UPPER_LEVEL, level.Id),
               (DB.BuiltInParameter.ROOM_LOWER_OFFSET, 0.0),
               (DB.BuiltInParameter.ROOM_UPPER_OFFSET, height))
    for built_in, value in desired:
        parameter = space.get_Parameter(built_in)
        if parameter is None or parameter.IsReadOnly:
            raise UserError("Height parameter {} is missing/read-only.".format(built_in))
        current = (parameter.AsElementId() if built_in == DB.BuiltInParameter.ROOM_UPPER_LEVEL
                   else parameter.AsDouble())
        same = (id_text(current) == id_text(value) if built_in == DB.BuiltInParameter.ROOM_UPPER_LEVEL
                else abs(current - value) <= 0.1 / 304.8)
        if not same and not parameter.Set(value):
            raise UserError("Revit rejected height parameter {}.".format(built_in))


def synchronize(doc, rooms, phase, selected, height, link_ids, report, replacements,
                existing_operations, room_index, place_new=True):
    levels = dict((id_text(level.Id), level) for level in selected)
    schema = ensure_schema()
    dest_spaces = {}

    # 1. Update and relocate existing spaces in place (preserves IDs & all parameters).
    update_ops = [op for op in existing_operations if op["action"] in ("update", "relocate")]
    process_operations(doc, update_ops, levels, schema, report, dest_spaces,
                       replacements=False, height=height)

    # 2. Optionally place new spaces ONLY in empty circuits that have a linked architectural room.
    if place_new:
        with forms.ProgressBar(title="Place spaces in empty linked rooms - one commit per level",
                               cancellable=True) as progress:
            total = max(1, len(selected))
            for index, level in enumerate(selected):
                tick(progress, index + 1, total)
                try:
                    (created_map, occupied, skipped_unmatched, ambiguous), warnings = run_transaction(
                        doc, "Place linked spaces - " + name(level),
                        lambda: circuit_place(doc, level, phase, link_ids, schema,
                                              room_index, height,
                                              lambda: tick(progress, index + 1, total)))
                    dest_spaces.update(created_map)
                    summary = ("{} new spaces placed & named; {} already occupied; "
                               "{} non-room voids skipped").format(
                                   len(created_map), occupied, skipped_unmatched)
                    if ambiguous:
                        summary += "; {} ambiguous circuits skipped".format(ambiguous)
                    report.append(["PLACE COMMITTED", name(level), summary])
                    report.extend(["REVIT WARNING", name(level), warning] for warning in warnings)
                except (Cancelled, BatchStop):
                    raise
                except Exception as error:
                    report.append(["PLACE FAILED", name(level), str(error)])
                    logger.error("Place linked spaces: {}".format(error))

    # 3. Clean up unmatched default 'Space' elements and perform confirmed level replacements
    #    (transferring writable shared/project custom parameters before removing old spaces).
    cleanup_ops = [op for op in existing_operations
                   if op["action"] in ("delete", "replace")]
    process_operations(doc, cleanup_ops, levels, schema, report, dest_spaces,
                       replacements=replacements, height=height)


def print_audit_summary(output, operations, rooms, selected_ids, level_names):
    ok_count = 0
    actionable = []
    matched_room_keys = set()
    counts = {"ok": 0, "update": 0, "relocate": 0, "replace": 0,
              "delete": 0, "orphan_keep": 0, "ambiguous": 0, "pinned": 0, "protected": 0}
    for op in operations:
        action = op["action"]
        space = op["space"]
        room = op["room"]
        if room is not None and action in ("update", "relocate", "pinned"):
            matched_room_keys.add(room["key"])
        if action == "update" and not op.get("needs_meta") and not op.get("needs_height"):
            counts["ok"] += 1
            ok_count += 1
            continue
        counts[action] = counts.get(action, 0) + 1
        current_label = u"{} / {}".format(space["number"], space["name"])
        room_label = u"{} / {}".format(room["number"], room["name"]) if room else "-"
        actionable.append([
            action.upper(),
            level_names.get(space["level"], space["level"]),
            space["id"],
            current_label,
            room_label,
            op["detail"],
        ])

    missing = logic.missing_rooms(rooms, matched_room_keys, selected_ids)

    output.print_table(
        table_data=[
            ["Matched & up-to-date", str(counts["ok"])],
            ["To update (name/number/height)", str(counts["update"])],
            ["To relocate (same level)", str(counts["relocate"])],
            ["To replace (level changed, custom params transferred)", str(counts["replace"])],
            ["Default 'Space' to remove (no linked room)", str(counts["delete"])],
            ["Custom-named unmatched spaces (kept for review)", str(counts["orphan_keep"])],
            ["Ambiguous (multiple rooms)", str(counts["ambiguous"])],
            ["Pinned (skipped)", str(counts["pinned"])],
            ["Linked rooms missing a host space", str(len(missing))],
        ],
        columns=["Audit category", "Count"],
    )

    if actionable:
        output.print_table(
            table_data=actionable[:150],
            columns=["Action", "Level", "Space ID", "Current space", "Linked room", "Detail"],
        )
        if len(actionable) > 150:
            output.print_md("_...and {} more space items._".format(len(actionable) - 150))

    if missing:
        output.print_table(
            table_data=[[level_names.get(r["level"], r["level"]), name(r["link"]),
                         r["number"], r["name"]] for r in missing[:100]],
            columns=["Host level", "Link", "Missing room number", "Missing room name"],
        )
        if len(missing) > 100:
            output.print_md("_...and {} more linked rooms without a host space._".format(len(missing) - 100))

    return counts, missing


def main():
    output = script.get_output()
    doc = revit.doc
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open the host Revit project first.", title="Sync Linked Spaces")
        return
    report = []
    try:
        mode, links, phase, all_levels, selected, height = choose_scope(doc)
        if doc.IsReadOnly and mode != MODE_CHECK_ONLY:
            raise UserError("The host project is read-only. Use Check Only or open an editable project.")
        selected_ids = set(id_text(level.Id) for level in selected)
        level_names = dict((id_text(level.Id), name(level)) for level in selected)
        output.print_md(u"## Sync Linked Spaces - {}".format(mode))
        height_str = "{:.0f} mm".format(height * 304.8) if height is not None else "Check only"
        output.print_md(u"Host phase: **{}** | Height: **{}** | Levels: **{}**".format(
            name(phase), height_str, ", ".join(name(level) for level in selected)))

        rooms = scan_rooms(doc, links, phase, all_levels, selected_ids, output, report)
        room_index = room_query_index(rooms)
        link_ids = [logic.text_type(link.UniqueId) for link in links]
        spaces = scan_spaces(doc, phase, selected_ids, report)
        operations = audit_spaces(spaces, rooms, link_ids, selected_ids,
                                  logic.text_type(phase.UniqueId), report,
                                  room_index=room_index, desired_height=height)
        counts, missing = print_audit_summary(output, operations, rooms, selected_ids, level_names)

        if mode == MODE_CHECK_ONLY:
            forms.alert(
                "Check complete (no model changes made).\n\n"
                "Matched & OK: {}\n"
                "Mismatched / to update: {}\n"
                "Unmatched default 'Space' (cleanup candidates): {}\n"
                "Unmatched custom-named (kept): {}\n"
                "Linked rooms missing a host space: {}\n\n"
                "See the output window for full details.".format(
                    counts["ok"], counts["update"] + counts["relocate"],
                    counts["delete"], counts["orphan_keep"], len(missing)),
                title="Sync Linked Spaces - Check Only")
            return

        replacements = counts["replace"] > 0
        if replacements and not forms.alert(
                "{} tracked space(s) moved to a different host level.\n\n"
                "Permit replacement? Writable shared/project custom instance parameters "
                "will be transferred to the destination space before the old space is removed.".format(
                    counts["replace"]),
                title="Confirm level-change replacements", yes=True, no=True):
            replacements = False

        place_new = (mode == MODE_PLACE_SYNC)
        action_summary = (
            "Mode: {}\n"
            "Levels: {}\n"
            "Height: {:.0f} mm\n\n"
            "- Update / relocate existing spaces in place (preserves IDs & all parameters): {}\n"
            "- Remove unmatched default 'Space'-named spaces: {}\n"
            "- Keep unmatched custom-named spaces untouched: {}\n"
            "- Linked rooms currently without a space: {}{}\n\n"
            "Proceed with model changes?".format(
                mode, ", ".join(name(level) for level in selected), height * 304.8,
                counts["update"] + counts["relocate"],
                counts["delete"],
                counts["orphan_keep"],
                len(missing),
                " (will place new spaces)" if place_new else " (will NOT create new spaces)")
        )
        if not forms.alert(action_summary, title="Confirm Sync Linked Spaces", yes=True, no=True):
            raise Cancelled()

        synchronize(doc, rooms, phase, selected, height, link_ids, report, replacements,
                    operations, room_index, place_new=place_new)
        issues = sum(1 for row in report if "FAILED" in row[0]
                     or row[0] in ("AMBIGUOUS", "LINK SKIPPED"))
        forms.alert("Finished with {} reported issues/skips. Review the output window for details.".format(issues),
                    title="Sync Linked Spaces")
    except Cancelled:
        report.append(["CANCELLED", "-", "Stopped; earlier committed steps are retained."])
        forms.alert("Cancelled. Earlier committed steps are retained.", title="Sync Linked Spaces")
    except Exception as error:
        logger.error("Linked space synchronization failed:\n{}".format(traceback.format_exc()))
        report.append(["STOPPED", "-", str(error)])
        forms.alert("Stopped: {}\n\nReview the output window for details.".format(error),
                    title="Sync Linked Spaces")
    finally:
        if report:
            output.print_table(table_data=report, columns=["Result", "Level / Space ID", "Detail"])


if __name__ == "__main__":
    main()
