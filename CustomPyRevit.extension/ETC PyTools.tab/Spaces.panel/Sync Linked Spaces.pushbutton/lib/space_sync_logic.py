"""Pure planning for linked-room/host-space synchronization (IronPython 2.7)."""

import json
import math

try:
    text_type = unicode
except NameError:
    text_type = str

TOLERANCE_FT = 1.0 / 304.8


def height_feet(value):
    try:
        height = float(value)
    except (ValueError, TypeError):
        raise ValueError("Enter a positive space height in millimetres.")
    if math.isnan(height) or math.isinf(height) or height <= 0:
        raise ValueError("Space height must be finite and greater than zero.")
    return height / 304.8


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


def classify_space(space, rooms, matches, links, levels, phase, cleanup_safe=True):
    tracking = space.get("tracking")
    if tracking is None:
        return "protected", None, "Manual/untracked space; never modified"
    if (space["level"] not in levels or tracking["phase"] != phase
            or not set(tracking["links"]).issubset(set(links))):
        return "protected", None, "Outside selected link/level/phase scope"
    source = next((room for room in rooms if room["key"] == tracking["key"]), None)
    if source is not None:
        if source.get("protected") or (source["valid"] and source["level"] not in levels):
            return "protected", source, "Source room skipped/unreadable or on an unselected level"
        if source["valid"] and source["level"] != space["level"]:
            return "replace", source, "Base level changed; replace only after destination succeeds"
    if len(matches) > 1:
        return "ambiguous", None, "Several architectural rooms match; keep and report"
    if source is not None and source["valid"]:
        if space["point"] is None:
            return "protected", source, "Unplaced space; manual placement required to preserve its ID"
        if source["key"] not in [room["key"] for room in matches]:
            return "relocate", source, "Move existing automatic space to its source room"
    if len(matches) == 1:
        return "update", matches[0], "Copy architectural name/number and requested height"
    if not cleanup_safe:
        return "protected", None, "Incomplete architectural scan; cleanup withheld"
    return "delete", None, "Automatic space has no corresponding architectural room"
