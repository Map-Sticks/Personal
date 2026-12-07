"""Synchronize host MEP spaces with rooms in explicitly selected Revit links."""

__persistentengine__ = True

import traceback

import System
from pyrevit import DB, forms, revit, script
from Autodesk.Revit.DB.ExtensibleStorage import AccessLevel, Entity, Schema, SchemaBuilder
from Autodesk.Revit.Exceptions import RegenerationFailedException

import space_sync_logic as logic


SCHEMA_ID = "8e232ef0-e6da-40df-9dd1-5c3f9f2dba19"
SCHEMA_NAME = "MapSticksLinkedSpaceSource"
FIELD = "Payload"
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
                                      button_name="Select", width=750)
    if not result:
        raise Cancelled()
    return result


def tick(progress, index, total):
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
        raise UserError("The space source schema has no Payload field.")
    tracking = logic.decode_tracking(entity.Get[System.String](field))
    if tracking["phase"] != phase:
        raise UserError("Space {} tracking phase differs from its Revit phase. "
                        "Resolve copied/modified tracking before synchronization.".format(id_text(space.Id)))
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
        ["Auto place / name / cleanup", "Check only (no changes)"],
        message="Synchronize linked architectural rooms with host MEP spaces")
    if mode is None:
        raise Cancelled()
    all_links = list(DB.FilteredElementCollector(doc).OfClass(DB.RevitLinkInstance))
    loaded = [link for link in all_links if link.GetLinkDocument() is not None]
    if not loaded:
        raise UserError("No loaded Revit links. Load the architectural models first.")
    links = pick([Choice(link, u"{} | instance ID {}".format(
        name(link), id_text(link.Id))) for link in loaded],
        "Select architectural link INSTANCES (unselected/unloaded links are protected)", True)
    phase = pick([Choice(item, name(item)) for item in doc.Phases], "Select host phase")
    levels = sorted(list(DB.FilteredElementCollector(doc).OfClass(DB.Level)),
                    key=lambda level: (level.ProjectElevation, name(level)))
    if not levels:
        raise UserError("The host model has no levels.")
    method = forms.CommandSwitchWindow.show(
        ["Active view level", "One level", "Selected levels", "All levels"],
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


def scan_rooms(doc, links, phase, levels, selected_levels, output):
    rooms, mapping_rows, ignored = [], [], []
    level_records = [{"id": id_text(level.Id), "elevation": level.ProjectElevation}
                     for level in levels]
    level_by_id = dict((id_text(level.Id), level) for level in levels)
    host_phase = logic.text_type(phase.UniqueId)
    for link in links:
        linked_doc = link.GetLinkDocument()
        if linked_doc is None:
            raise UserError("Selected link {} became unloaded. No cleanup is safe.".format(name(link)))
        link_type = doc.GetElement(link.GetTypeId())
        bounding = link_type.get_Parameter(DB.BuiltInParameter.WALL_ATTR_ROOM_BOUNDING)
        if bounding is None or bounding.AsInteger() != 1:
            raise UserError("Enable Room Bounding on link type {} before running. "
                            "The button never changes link settings.".format(name(link_type)))
        phase_map = link_type.GetPhaseMap()
        if not phase_map.ContainsKey(phase.Id):
            raise UserError("Link {} has no mapping for host phase {}.".format(name(link), name(phase)))
        linked_phase = linked_doc.GetElement(phase_map[phase.Id])
        if linked_phase is None:
            raise UserError("Link {} has an invalid phase map.".format(name(link)))
        transform = link.GetTotalTransform()
        if (abs(transform.BasisX.Z) > 1e-9 or abs(transform.BasisY.Z) > 1e-9
                or abs(transform.BasisZ.Z - 1.0) > 1e-9):
            raise UserError("Link {} is tilted or vertically inverted; horizontal level "
                            "mapping is unsupported.".format(name(link)))
        source_rooms = list(DB.FilteredElementCollector(linked_doc)
                            .OfCategory(DB.BuiltInCategory.OST_Rooms).WhereElementIsNotElementType())
        linked_levels, records = {}, []
        with forms.ProgressBar(title="Read rooms: " + name(link), cancellable=True) as progress:
            for index, room in enumerate(source_rooms):
                tick(progress, index + 1, len(source_rooms))
                record = {"key": (logic.text_type(link.UniqueId), logic.text_type(room.UniqueId),
                                  host_phase), "valid": False, "protected": False, "level": None,
                          "name": "", "number": "", "point": None, "element": room,
                          "link": link, "transform": transform, "linked_level": None,
                          "source_doc": linked_doc, "source_phase": linked_phase}
                try:
                    if id_text(phase_id(room)) != id_text(linked_phase.Id):
                        continue
                    record["name"] = parameter_text(room, DB.BuiltInParameter.ROOM_NAME)
                    record["number"] = parameter_text(room, DB.BuiltInParameter.ROOM_NUMBER)
                    location = room.Location
                    level = linked_doc.GetElement(room.LevelId)
                    if level is not None:
                        record["source_level"] = level
                        record["linked_level"] = id_text(level.Id)
                    record["valid"] = room.Area > 0 and isinstance(location, DB.LocationPoint)
                    if record["valid"] and (not record["name"].strip() or not record["number"].strip()):
                        record["valid"] = False
                        record["exclusion"] = "Architectural room has no name or number"
                    if record["valid"]:
                        if level is None or room.UnboundedHeight <= 0:
                            raise UserError("Placed room has an invalid level or height.")
                        point = transform.OfPoint(location.Point)
                        record["point"] = (point.X, point.Y, point.Z)
                        record["source_base"] = level.ProjectElevation + room.BaseOffset
                        record["source_height"] = room.UnboundedHeight
                        linked_levels[id_text(level.Id)] = level
                except RegenerationFailedException:
                    raise
                except Exception as error:
                    record.update(valid=False, protected=True)
                    ignored.append([name(link), record["number"], record["name"],
                                    "READ FAILED; cleanup withheld: {}".format(error)])
                    logger.error("Linked room {} read failed:\n{}".format(
                        id_text(room.Id), traceback.format_exc()))
                records.append(record)
        mapping = {}
        skipped = set()
        for identifier, level in sorted(linked_levels.items(),
                                        key=lambda item: item[1].ProjectElevation):
            elevation = transform.OfPoint(DB.XYZ(0, 0, level.ProjectElevation)).Z
            target = logic.matching_level(elevation, level_records)
            if target is None:
                all_matches = [item for item in level_records
                               if abs(item["elevation"] - elevation) <= logic.TOLERANCE_FT]
                selected_matches = [item for item in all_matches if item["id"] in selected_levels]
                if len(selected_matches) == 1:
                    target = selected_matches[0]["id"]
                elif all_matches and not selected_matches:
                    # Ambiguity on another level is irrelevant to this placement scope.
                    mapping[identifier] = None
                    continue
            if target is None:
                skip = "skip"
                choices = [Choice(skip, "SKIP (protect existing managed spaces on this linked level)")]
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
                                     "In scope" if target in selected_levels else "Protected"])
        for record in records:
            identifier = record["linked_level"]
            if identifier in mapping:
                target = mapping[identifier]
                record["level"] = target
                if identifier in skipped:
                    record["protected"] = True
                if record["valid"] and target is not None:
                    point = record["point"]
                    record["point"] = (point[0], point[1], level_by_id[target].ProjectElevation)
            elif "source_level" in record:
                elevation = transform.OfPoint(
                    DB.XYZ(0, 0, record["source_level"].ProjectElevation)).Z
                record["level"] = logic.matching_level(
                    elevation, [item for item in level_records if item["id"] in selected_levels])
            if not record["valid"] and not record["protected"] and record["level"] in selected_levels:
                ignored.append([name(link), record["number"], record["name"],
                                record.get("exclusion", "Unplaced, unenclosed or redundant on selected level")])
            rooms.append(record)
    output.print_table(table_data=mapping_rows,
                       columns=["Link", "Mapped link phase", "Linked level", "Host Z mm",
                                "Host level", "Scope"])
    if ignored:
        output.print_table(table_data=ignored,
                           columns=["Link", "Room number", "Room name", "Excluded source"])
    output.print_table(table_data=[
        [name(link), name(level),
         sum(1 for room in rooms if room["key"][0] == logic.text_type(link.UniqueId)
             and room["valid"] and room["level"] == id_text(level.Id))]
        for link in links for level in levels if id_text(level.Id) in selected_levels],
        columns=["Selected link", "Selected host level", "Placed/enclosed source rooms"])
    return rooms


def scan_spaces(doc, phase, report):
    schema = Schema.Lookup(System.Guid(SCHEMA_ID))
    spaces = []
    elements = list(DB.FilteredElementCollector(doc)
                    .OfCategory(DB.BuiltInCategory.OST_MEPSpaces).WhereElementIsNotElementType())
    with forms.ProgressBar(title="Read existing host spaces", cancellable=True) as progress:
        for index, space in enumerate(elements):
            tick(progress, index + 1, len(elements))
            try:
                if id_text(phase_id(space)) != id_text(phase.Id):
                    continue
                tracking = source_tracking(space, schema, logic.text_type(phase.UniqueId))
                if tracking is None:
                    continue
                location = space.Location
                point = location.Point if isinstance(location, DB.LocationPoint) else None
                upper = space.UpperLimit
                spaces.append({"id": id_text(space.Id), "uid": logic.text_type(space.UniqueId),
                               "tracking": tracking, "level": id_text(space.LevelId), "element": space,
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
    groups = {}
    for room in rooms:
        if not room["valid"] or room["level"] is None:
            continue
        key = (room["key"][0], room["level"], room["linked_level"])
        if key not in groups:
            groups[key] = {"doc": room["source_doc"], "phase": room["source_phase"],
                           "inverse": room["transform"].Inverse,
                           "heights": [], "rooms": {}, "probes": []}
        group = groups[key]
        z = room["source_base"] + room["source_height"] / 2.0
        group["heights"].append(z)
        box = room["element"].get_BoundingBox(None)
        heights = [room["source_base"] + room["source_height"] * fraction
                   for fraction in (0.5, 0.25, 0.75)]
        if box is not None:
            minimum, maximum = box.Min, box.Max
            heights.extend(minimum.Z + (maximum.Z - minimum.Z) * fraction
                           for fraction in (0.5, 0.25, 0.75))
            bounds = (minimum.X, maximum.X, minimum.Y, maximum.Y)
        else:
            bounds = None
        group["probes"].append((bounds, heights))
        group["rooms"][room["key"][1]] = room
    by_level = {}
    for key, group in groups.items():
        group["heights"].sort()
        group["probe_z"] = group["heights"][len(group["heights"]) // 2]
        by_level.setdefault(key[1], []).append(group)
    return by_level


def matching_rooms(space, index, check_cancel):
    if space["point"] is None or space["area"] <= 0:
        return []
    matches = []
    for group in index.get(space["level"], []):
        point = group["inverse"].OfPoint(DB.XYZ(*space["point"]))
        # Usually one native indexed lookup per link/level. Atypical floor/ceiling
        # heights use cached XY bounds only to choose probes, never to prove a match.
        candidates = [group["probe_z"]]
        tried = set()
        found_match = False
        for bounds, heights in [(None, candidates)] + group["probes"]:
            if bounds is not None and not (bounds[0] <= point.X <= bounds[1]
                                           and bounds[2] <= point.Y <= bounds[3]):
                continue
            for z in heights:
                if z in tried:
                    continue
                tried.add(z)
                check_cancel()
                found = group["doc"].GetRoomAtPoint(DB.XYZ(point.X, point.Y, z), group["phase"])
                if found is not None:
                    room = group["rooms"].get(logic.text_type(found.UniqueId))
                    if room is not None and room not in matches:
                        matches.append(room)
                        found_match = True
                        break
            if found_match:
                break
    return matches


def cleanup_blocked(rooms, levels):
    """Only unreadable/skipped rooms that may belong to the selected levels block cleanup."""
    return any(room.get("protected") and (room["level"] is None or room["level"] in levels)
               for room in rooms)


def audit_spaces(spaces, rooms, links, levels, phase, report):
    operations = []
    room_index = room_query_index(rooms)
    cleanup_safe = not cleanup_blocked(rooms, levels)
    with forms.ProgressBar(title="Check automatic spaces against architectural rooms",
                           cancellable=True) as progress:
        for index, space in enumerate(spaces):
            tick(progress, index + 1, len(spaces))
            try:
                tracking = space.get("tracking")
                if (tracking is None or space["level"] not in levels
                        or tracking["phase"] != phase
                        or not set(tracking["links"]).issubset(set(links))):
                    operations.append({"action": "protected", "space": space, "room": None,
                                       "detail": "Manual/untracked or outside selected scope"})
                    continue
                matches = matching_rooms(space, room_index,
                                         lambda: tick(progress, index + 1, len(spaces)))
                action, room, detail = logic.classify_space(
                    space, rooms, matches, links, levels, phase, cleanup_safe)
                operations.append({"action": action, "space": space, "room": room, "detail": detail})
            except (Cancelled, RegenerationFailedException):
                raise
            except Exception as error:
                report.append(["MATCH FAILED", space["id"], str(error)])
                logger.error("Architectural match failed:\n{}".format(traceback.format_exc()))
    return operations


def set_text(space, built_in, value):
    parameter = space.get_Parameter(built_in)
    if parameter is None or parameter.IsReadOnly or not parameter.Set(value):
        raise UserError("Cannot set {} on space {}.".format(built_in, id_text(space.Id)))


def update_space(space, room, level, schema, relocate=False, check_cancel=None):
    if space.Pinned:
        raise UserError("Space {} became pinned.".format(id_text(space.Id)))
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


OCCUPIED_PROBES_FT = (1.0, 4.0)


def circuit_place(doc, level, phase, links, schema, check_cancel):
    """Spaces-only equivalent of Place Spaces Automatically; no tag family or view needed."""
    # PlanTopology needs a modifiable document, so this runs inside the level transaction.
    circuits = list(doc.get_PlanTopology(level, phase).Circuits)
    phase_uid = logic.text_type(phase.UniqueId)
    created, occupied = [], 0
    for circuit in circuits:
        check_cancel()
        uv = circuit.GetPointInside()
        if any(doc.GetSpaceAtPoint(DB.XYZ(uv.U, uv.V, level.ProjectElevation + dz), phase)
               is not None for dz in OCCUPIED_PROBES_FT):
            occupied += 1
            continue
        space = doc.Create.NewSpace(level, phase, uv)
        if space is None:
            raise UserError("Revit did not create a space in an enclosed area.")
        write_tracking(space, schema, links, phase_uid)
        if source_tracking(space, schema, phase_uid) is None:
            raise UserError("New space tracking did not persist.")
        created.append(logic.text_type(space.UniqueId))
    return created, occupied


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


def process_operations(doc, operations, levels, schema, report, successful,
                       replacements=False):
    rows, matched = [], []
    cancelled = [False]
    def unchanged(op):
        return (op["action"] == "update" and op["space"]["tracking"]["key"] == op["room"]["key"]
                and op["space"]["name"] == op["room"]["name"]
                and op["space"]["number"] == op["room"]["number"])
    def batch():
        with forms.ProgressBar(title="Batch naming / cleanup (Cancel keeps completed items)",
                               cancellable=True) as progress:
            for index, op in enumerate(operations):
                progress.update_progress(index + 1, max(1, len(operations)))
                if progress.cancelled:
                    cancelled[0] = True
                    break
                action, space, room = op["action"], op["space"], op["room"]
                if action in ("protected", "ambiguous"):
                    rows.append([action.upper(), space["id"], op["detail"]])
                    continue
                if unchanged(op):
                    rows.append(["UNCHANGED", space["id"], "Name/number/source already match"])
                    matched.append((room["key"], space["uid"]))
                    continue
                if action == "replace":
                    if not replacements or room["key"] not in successful:
                        rows.append(["PROTECTED", space["id"], "Destination not completed; old ID retained"])
                        continue
                    action = "delete"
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
                                     lambda: tick(progress, index + 1, len(operations)))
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
            writes = any(op["action"] not in ("protected", "ambiguous") and not unchanged(op)
                         and (op["action"] != "replace" or
                              (replacements and op["room"]["key"] in successful))
                         for op in operations)
            result, warnings = (run_transaction(doc, "Batch space naming / cleanup", batch)
                                if writes else (batch(), []))
        except Exception as error:
            # Never label subtransactions committed if their containing stage failed.
            label = "STAGE NOT CONFIRMED" if isinstance(error, BatchStop) else "STAGE ROLLED BACK"
            report.extend([[label, row[1], row[2]] if "COMMITTED" in row[0] else row
                           for row in rows])
            raise
        report.extend(rows)
        for warning in warnings:
            report.append(["REVIT WARNING", "-", warning])
        successful.update(key for key, uid in result)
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


def height_measurement(space, doc, height):
    base = doc.GetElement(space.LevelId)
    upper_param = space.get_Parameter(DB.BuiltInParameter.ROOM_UPPER_LEVEL)
    upper = doc.GetElement(upper_param.AsElementId()) if upper_param else None
    lower_param = space.get_Parameter(DB.BuiltInParameter.ROOM_LOWER_OFFSET)
    offset_param = space.get_Parameter(DB.BuiltInParameter.ROOM_UPPER_OFFSET)
    if base is None or upper is None or lower_param is None or offset_param is None:
        raise UserError("Cannot read actual height limits.")
    lower, offset = lower_param.AsDouble(), offset_param.AsDouble()
    actual = upper.ProjectElevation + offset - base.ProjectElevation - lower
    detail = ("Requested {:.2f} mm; actual {:.2f} mm; base offset {:.2f} mm; "
              "upper {} (elevation {:.2f} mm) / offset {:.2f} mm; "
              "property LimitOffset {:.2f} mm").format(
                  height * 304.8, actual * 304.8, lower * 304.8,
                  name(upper), upper.ProjectElevation * 304.8, offset * 304.8,
                  space.LimitOffset * 304.8)
    return abs(actual - height) <= 0.1 / 304.8 and abs(lower) <= 0.1 / 304.8, detail


def batch_heights(doc, matched, levels, height, report):
    rows, applied = [], []
    cancelled = [False]
    def batch():
        with forms.ProgressBar(title="Batch space height settings", cancellable=True) as progress:
            for index, (key, uid) in enumerate(matched):
                progress.update_progress(index + 1, max(1, len(matched)))
                if progress.cancelled:
                    cancelled[0] = True
                    break
                try:
                    def operation():
                        space = doc.GetElement(uid)
                        if space is None or space.Pinned:
                            raise UserError("Space missing or pinned.")
                        height_parameters(space, levels[id_text(space.LevelId)], height)
                    isolated_item(doc, operation)
                    applied.append(uid)
                except (BatchStop, RegenerationFailedException):
                    raise
                except Exception as error:
                    rows.append(["HEIGHT FAILED", uid, str(error)])
        return applied
    if matched:
        try:
            applied, warnings = run_transaction(doc, "Batch space heights", batch)
        except (BatchStop, Cancelled):
            raise
        except Exception as error:
            report.append(["HEIGHT STAGE FAILED", "-", str(error)])
            report.extend(rows)
            return
        report.extend(rows)
        report.extend(["REVIT WARNING", "-", warning] for warning in warnings)
        # Read once after the stage's single regeneration/commit; never undo naming/cleanup.
        with forms.ProgressBar(title="Read back space heights", cancellable=True) as progress:
            for index, uid in enumerate(applied):
                tick(progress, index + 1, len(applied))
                try:
                    space = doc.GetElement(uid)
                    ok, detail = height_measurement(space, doc, height)
                    if not ok:
                        logger.warning("Space {}: {}".format(uid, detail))
                        report.append(["HEIGHT MISMATCH", id_text(space.Id), detail])
                except RegenerationFailedException:
                    raise BatchStop("Regeneration failure during height read-back; stop and review Revit.")
                except Exception as error:
                    report.append(["HEIGHT READ FAILED", uid, str(error)])
        report.append(["HEIGHT SUMMARY", "-", "{} settings committed; mismatches listed separately".format(
            len(applied))])
    if cancelled[0]:
        raise Cancelled()


def synchronize(doc, rooms, phase, selected, height, link_ids, report, replacements,
                existing_operations=None):
    levels = dict((id_text(level.Id), level) for level in selected)
    phase_uid = logic.text_type(phase.UniqueId)
    schema = ensure_schema()
    successful = set()
    # Only relocations precede placement. Naming occurs once, after placement.
    existing = (existing_operations if existing_operations is not None else
                audit_spaces(scan_spaces(doc, phase, report), rooms, link_ids, levels, phase_uid, report))
    process_operations(doc, [op for op in existing if op["action"] == "relocate"],
                       levels, schema, report, successful)
    with forms.ProgressBar(title="Auto place spaces in enclosed areas - one commit per level",
                           cancellable=True) as progress:
        for index, level in enumerate(selected):
            tick(progress, index + 1, len(selected))
            try:
                (created, occupied), warnings = run_transaction(
                    doc, "Auto place spaces - " + name(level),
                    lambda: circuit_place(doc, level, phase, link_ids, schema,
                                          lambda: tick(progress, index + 1, len(selected))))
                report.append(["PLACE COMMITTED", name(level),
                               "{} new spaces; {} enclosed areas already had a space".format(
                                   len(created), occupied)])
                report.extend(["REVIT WARNING", name(level), warning] for warning in warnings)
            except (Cancelled, BatchStop):
                raise
            except Exception as error:
                report.append(["PLACE FAILED", name(level), str(error)])
                logger.error("Auto place spaces: {}".format(error))
    final = audit_spaces(scan_spaces(doc, phase, report), rooms, link_ids, levels, phase_uid, report)
    named = process_operations(doc, [op for op in final if op["action"] in ("update", "relocate")],
                               levels, schema, report, successful)
    process_operations(doc, [op for op in final if op["action"] not in ("update", "relocate")],
                       levels, schema, report, successful, replacements)
    batch_heights(doc, named, levels, height, report)


def main():
    output = script.get_output()
    doc = revit.doc
    if doc is None or doc.IsFamilyDocument:
        forms.alert("Open the host Revit project first.", title="Sync Linked Spaces")
        return
    report = []
    try:
        mode, links, phase, all_levels, selected, height = choose_scope(doc)
        if doc.IsReadOnly and not mode.startswith("Check only"):
            raise UserError("The host project is read-only. Use Check only or open an editable project.")
        selected_ids = set(id_text(level.Id) for level in selected)
        output.print_md("## Linked space synchronization preview")
        output.print_md(u"Host phase: **{}** | Height: **{:.0f} mm** | Levels: **{}**".format(
            name(phase), height * 304.8, ", ".join(name(level) for level in selected)))
        rooms = scan_rooms(doc, links, phase, all_levels, selected_ids, output)
        link_ids = [logic.text_type(link.UniqueId) for link in links]
        operations = audit_spaces(scan_spaces(doc, phase, report), rooms, link_ids,
                                  selected_ids, logic.text_type(phase.UniqueId), report)
        output.print_table(table_data=[
            [op["action"].upper(), op["space"]["id"],
             u"{} / {}".format(op["room"]["number"], op["room"]["name"]) if op["room"] else "-",
             op["detail"]] for op in operations],
            columns=["Existing automatic space action", "Space ID", "Architectural room", "Reason"])
        if cleanup_blocked(rooms, selected_ids):
            report.append(["CLEANUP WITHHELD", "-", "At least one source room is unreadable or skipped; "
                           "other matched spaces can still be updated."])
        if mode.startswith("Check only"):
            output.print_md("Apply fills every empty enclosed area per selected level (like Place "
                            "Spaces Automatically, without tags), then "
                            "copies room names/numbers and removes unmatched tool-generated spaces. "
                            "Manual spaces remain untouched. Creation counts require Revit placement.")
            forms.alert("Check complete. No model changes made. Review the output preview.",
                        title="Sync Linked Spaces")
            return
        replacements = any(op["action"] == "replace" for op in operations)
        if replacements and not forms.alert(
                "Some architectural rooms changed base level. Permit replacement of their "
                "automatic spaces? IDs/tags/space-specific data are lost, but old spaces will "
                "be removed only after destination spaces succeed. Include both levels.",
                title="Confirm level-change replacements", yes=True, no=True):
            raise Cancelled()
        if not forms.alert("Place spaces in every empty enclosed area of each selected level "
                           "(no tags, no Space Tag family needed), then copy matching "
                           "architectural names/numbers and set {:.0f} mm height?\n\n"
                           "Remove only automatically generated/tracked spaces with no matching "
                           "architectural room. Manual/untracked spaces are never updated or deleted. "
                           "Deletion removes dependent tags/elements.\n\n"
                           "Placement commits per level; names/cleanup/heights commit in batches. "
                           "Errors/Cancel keep completed batches/items; "
                           "unfinished automatic spaces may remain for the next run to finish. "
                           "Review the preview first.".format(height * 304.8),
                           title="Confirm space synchronization", yes=True, no=True):
            raise Cancelled()
        synchronize(doc, rooms, phase, selected, height, link_ids, report, replacements,
                    operations)
        issues = sum(1 for row in report if "FAILED" in row[0]
                     or row[0] in ("AMBIGUOUS", "HEIGHT MISMATCH", "CLEANUP WITHHELD"))
        forms.alert("Finished with {} reported issues/skips. Successful steps are retained. "
                    "See the output for each committed, skipped or failed step. Save/sync the host "
                    "RVT and inspect spaces in Revit.".format(issues),
                    title="Sync Linked Spaces")
    except Cancelled:
        report.append(["CANCELLED", "-", "Stopped; completed levels/batches/items retained. "
                       "Unfinished work can be completed on the next run."])
        forms.alert("Cancelled. Earlier committed spaces/updates are retained. Rerun to finish "
                    "matching and cleanup; manual spaces remain untouched.",
                    title="Sync Linked Spaces")
    except Exception as error:
        logger.error("Linked space synchronization failed:\n{}".format(traceback.format_exc()))
        report.append(["STOPPED", "-", str(error)])
        forms.alert("Stopped: {}\n\nEarlier committed steps are retained; review the output and "
                    "Revit model. Rerun Check only before continuing.".format(error),
            title="Sync Linked Spaces")
    finally:
        if report:
            output.print_table(table_data=report, columns=["Result", "Level / Space ID", "Detail"])


if __name__ == "__main__":
    main()
