"""Revit-independent CircuitHub validation (IronPython 2.7 compatible)."""

try:
    text_type = unicode
except NameError:
    text_type = str


def element_id_value(element_id):
    try:
        return element_id.Value
    except AttributeError:
        return element_id.IntegerValue


def load_rename_plan(proposals):
    """Validate (circuit id, old, proposed) rows. Load names need not be unique."""
    changes = []
    seen = set()
    for cid, old, proposed in proposals:
        if cid in seen:
            raise ValueError("A circuit was included more than once.")
        seen.add(cid)
        name = (proposed or "").strip()
        if not name or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in proposed):
            raise ValueError("Circuit id {0}: Load Name must be nonempty and contain "
                             "no control characters.".format(cid))
        if name != old:
            changes.append((cid, old, name))
    return changes


def panel_rename_plan(existing_names, proposed_names):
    """Return (id, old name, new name) changes, or reject the entire request."""
    changes = []
    seen_ids = set()
    destinations = set()
    occupied = {}
    for panel_id, name in existing_names.items():
        occupied.setdefault((name or "").strip().lower(), set()).add(panel_id)
    for panel_id, proposed in proposed_names:
        if panel_id in seen_ids:
            raise ValueError("A panel was included more than once.")
        seen_ids.add(panel_id)
        if panel_id not in existing_names:
            raise ValueError("A selected panel no longer exists. Refresh and retry.")
        name = (proposed or "").strip()
        if not name or any(ord(char) < 32 for char in name):
            raise ValueError("Panel names must be nonempty and contain no control characters.")
        key = name.lower()
        if key in destinations:
            raise ValueError("Multiple selected panels would be named '{0}'.".format(name))
        destinations.add(key)
        if occupied.get(key, set()) - set([panel_id]):
            raise ValueError(
                "Panel name '{0}' is already used by another panel. "
                "Use an unused intermediate name for swaps.".format(name))
        old_name = existing_names[panel_id] or ""
        if old_name != name:
            changes.append((panel_id, old_name, name))
    return changes


def bulk_panel_name(name, find="", replace="", prefix="", suffix=""):
    if find:
        name = name.replace(find, replace)
    return prefix + name + suffix


ALL_FAMILIES = "<All Families>"
ALL_TYPES = "<All Types>"


def family_type_options(family_types, family_filter=ALL_FAMILIES):
    """Return sorted (families, types); types are limited to the chosen family."""
    families = set()
    types = set()
    for family, type_name in family_types:
        families.add(family)
        if family_filter in (None, "", ALL_FAMILIES) or family == family_filter:
            types.add(type_name)
    return (sorted(families, key=lambda x: x.lower()),
            sorted(types, key=lambda x: x.lower()))


def family_type_filter_active(family_filter, type_filter):
    return (family_filter not in (None, "", ALL_FAMILIES)
            or type_filter not in (None, "", ALL_TYPES))


def matches_family_type(family, type_name, family_filter, type_filter):
    if family_filter not in (None, "", ALL_FAMILIES) and family != family_filter:
        return False
    if type_filter not in (None, "", ALL_TYPES) and type_name != type_filter:
        return False
    return True


def panel_row_text(icon, panel_name, circuit_count, family, type_name):
    return u"{0} PANEL  {1} ({2})   |   {3} : {4}".format(
        icon, panel_name, circuit_count, family, type_name)
