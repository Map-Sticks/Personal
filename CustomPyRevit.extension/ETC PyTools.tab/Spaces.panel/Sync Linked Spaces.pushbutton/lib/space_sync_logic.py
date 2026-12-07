"""Pure planning for linked-room/host-space synchronization (IronPython 2.7)."""

import json
import math

try:
    text_type = unicode
except NameError:
    text_type = str

TOLERANCE_FT = 1.0 / 304.8
NEAR_LEVEL_TOLERANCE_FT = 500.0 / 304.8
COPYABLE_STORAGE_TYPES = ("String", "Integer", "Double", "ElementId")


def height_feet(value):
    try:
        height = float(value)
    except (ValueError, TypeError):
        raise ValueError("Enter a positive space height in millimetres.")
    if math.isnan(height) or math.isinf(height) or height <= 0:
        raise ValueError("Space height must be finite and greater than zero.")
    return height / 304.8


def is_default_space_name(value):
    if value is None:
        return True
    cleaned = text_type(value).strip().lower()
    return not cleaned or cleaned == u"space"


def should_copy_parameter(is_read_only, has_value, is_builtin, storage_type):
    if is_read_only or not has_value or is_builtin:
        return False
    return str(storage_type) in COPYABLE_STORAGE_TYPES


def source_payload(key):
    return json.dumps({"version": 1, "link": key[0], "room": key[1],
                       "phase": key[2]}, ensure_ascii=True, sort_keys=True)


def decode_source(payload):
    data = json.loads(payload)
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported or damaged space tracking data.")
    values = [data.get(field) for field in ("link", "room", "phase")]
    if any(not isinstance(value, text_type) or not value for value in values):
        raise ValueError("Space tracking must contain link, room and phase identifiers.")
    return tuple(values)


def tracking_payload(links, phase, key=None):
    return json.dumps({"version": 2, "links": sorted(links), "phase": phase,
                       "source": list(key) if key is not None else None},
                      ensure_ascii=True, sort_keys=True)


def decode_tracking(payload):
    data = json.loads(payload)
    if isinstance(data, dict) and data.get("version") == 1:
        key = decode_source(payload)
        return {"links": [key[0]], "phase": key[2], "key": key}
    if not isinstance(data, dict) or data.get("version") != 2:
        raise ValueError("Unsupported or damaged automatic-space tracking.")
    links, phase, source = data.get("links"), data.get("phase"), data.get("source")
    if (not isinstance(links, list) or not links
            or any(not isinstance(link, text_type) or not link for link in links)
            or not isinstance(phase, text_type) or not phase):
        raise ValueError("Automatic-space tracking needs link and phase identifiers.")
    if source is not None:
        if (not isinstance(source, list) or len(source) != 3
                or any(not isinstance(value, text_type) or not value for value in source)
                or source[0] not in links or source[2] != phase):
            raise ValueError("Automatic-space source identity is invalid.")
    return {"links": links, "phase": phase, "key": tuple(source) if source else None}


def matching_level(elevation, levels):
    matches = [level["id"] for level in levels
               if abs(level["elevation"] - elevation) <= TOLERANCE_FT]
    return matches[0] if len(matches) == 1 else None


def match_linked_level(elevation, all_levels, selected_level_ids):
    """Resolve a linked level elevation against selected host levels without unneeded prompts."""
    selected = [level for level in all_levels if level["id"] in selected_level_ids]
    exact_selected = [level["id"] for level in selected
                      if abs(level["elevation"] - elevation) <= TOLERANCE_FT]
    if len(exact_selected) == 1:
        return "matched", exact_selected[0]
    if len(exact_selected) > 1:
        return "prompt", None
    near_selected = [level["id"] for level in selected
                     if abs(level["elevation"] - elevation) <= NEAR_LEVEL_TOLERANCE_FT]
    if near_selected:
        return "prompt", None
    return "ignore", None


def space_needs_update(space, room, desired_height_ft=None):
    """Compare a host space's name/number (and optional height) against its matched room."""
    changes = []
    if space.get("name", u"") != room.get("name", u""):
        changes.append(u"Name: '{}' -> '{}'".format(space.get("name", u""), room.get("name", u"")))
    if space.get("number", u"") != room.get("number", u""):
        changes.append(u"Number: '{}' -> '{}'".format(space.get("number", u""), room.get("number", u"")))
    needs_meta = bool(changes)
    needs_height = False
    if desired_height_ft is not None:
        same_upper = space.get("upper_level") == space.get("level")
        same_base = abs(space.get("base_offset", 0.0)) <= 0.1 / 304.8
        same_limit = abs(space.get("limit_offset", 0.0) - desired_height_ft) <= 0.1 / 304.8
        if not (same_upper and same_base and same_limit):
            needs_height = True
            changes.append(u"Height -> {:.0f} mm".format(desired_height_ft * 304.8))
    return needs_meta, needs_height, u"; ".join(changes)


def missing_rooms(rooms, matched_room_keys, selected_levels):
    """Return valid linked rooms on selected levels that have no matched host space."""
    return [room for room in rooms
            if room.get("valid") and room.get("level") in selected_levels
            and room["key"] not in matched_room_keys]


def classify_space(space, rooms, matches, links, levels, phase, cleanup_safe=True,
                   manage_all=True, cleanup_mode="default_named_only"):
    tracking = space.get("tracking")
    if space["level"] not in levels:
        return "protected", None, "Outside selected level scope"
    if not manage_all:
        if tracking is None:
            return "protected", None, "Manual/untracked space; never modified"
        if tracking["phase"] != phase or not set(tracking["links"]).issubset(set(links)):
            return "protected", None, "Outside selected link/level/phase scope"
    elif tracking is not None:
        if tracking["phase"] != phase or not set(tracking["links"]).issubset(set(links)):
            return "protected", None, "Space belongs to another phase or unselected link"

    source = None
    if tracking is not None and tracking.get("key") is not None:
        source = next((room for room in rooms if room["key"] == tracking["key"]), None)

    if len(matches) > 1:
        return "ambiguous", None, "Several architectural rooms match; keep and report"

    if len(matches) == 1:
        matched_room = matches[0]
        if space.get("pinned"):
            return "pinned", matched_room, "Space is pinned; cannot update automatically"
        return "update", matched_room, "Matches architectural room"

    if source is not None:
        if source.get("protected") or (source["valid"] and source["level"] not in levels):
            return "protected", source, "Source room skipped/unreadable or on an unselected level"
        if source["valid"] and source["level"] != space["level"]:
            return "replace", source, "Base level changed; replace and transfer custom parameters"
        if source["valid"]:
            if space["point"] is None:
                return "protected", source, "Unplaced space; manual placement required to preserve its ID"
            if space.get("pinned"):
                return "pinned", source, "Space is pinned; cannot relocate automatically"
            return "relocate", source, "Move existing space to its tracked architectural room"

    if space.get("pinned"):
        return "pinned", None, "Unmatched space is pinned; kept"
    if not cleanup_safe:
        return "protected", None, "Incomplete architectural scan; cleanup withheld"
    if cleanup_mode == "default_named_only":
        if is_default_space_name(space.get("name")):
            return "delete", None, "Unmatched default 'Space' with no linked architectural room"
        return "orphan_keep", None, "Unmatched custom-named space; kept for review"
    return "delete", None, "Unmatched space has no corresponding architectural room"
