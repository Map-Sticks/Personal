# -*- coding: utf-8 -*-
"""Revit-free logic for the Parameter Browser 'Picked Spaces' tab (IronPython 2.7 and CPython 3).

One modeled family instance counts as one item. Host instances use Revit's own Space assignment
(FamilyInstance.get_Space(phase)); linked instances are tested against the host Space volumes.
Nothing is snapped, flattened or assigned to the nearest Space: anything that is not inside exactly
one Space volume is reported separately and never counted.
"""

import parameter_browser_logic as base

to_text = base.to_text

HOST = u"Host"
LINKED = u"Linked"

STATUS_COUNTED = u"Counted"
STATUS_OUTSIDE = u"Not inside any Space volume"
STATUS_AMBIGUOUS = u"Inside more than one Space"
STATUS_NO_POINT = u"No location point"
STATUS_DEMOLISHED = u"Demolished in link"

# Categories the picked-space scan reads; extra categories are off by default in the filters.
EXTRA_CATEGORIES = [
    ("Generic Models", "OST_GenericModel"),
    ("Specialty Equipment", "OST_SpecialityEquipment"),
]
PICK_CATEGORIES = list(base.CONTENT_CATEGORIES) + EXTRA_CATEGORIES
PICK_LABELS = [label for label, _ in PICK_CATEGORIES]
DEFAULT_FILTER_CATEGORIES = list(base.CONTENT_LABELS)
INDEX_CELL = 10.0  # Revit internal feet
try:
    NUMBER_TYPES = (int, long, float)  # noqa: F821  (IronPython 2.7: Int64 ids are long)
except NameError:
    NUMBER_TYPES = (int, float)


def unique(values):
    seen = set()
    result = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def add_ids(current, new):
    return unique(list(current) + list(new))


def remove_ids(current, removed):
    removed = set(removed)
    return [i for i in current if i not in removed]


def replace_visible(current, visible, picked):
    """Result of a pick that started with the visible part of `current` preselected.

    Spaces not visible in the active view could not be shown or deselected, so they are kept.
    """
    visible = set(visible)
    return unique([i for i in current if i not in visible] + list(picked))


# --- filters -------------------------------------------------------------------------------------
def default_filter():
    return {"categories": list(DEFAULT_FILTER_CATEGORIES), "text": u""}


def normalize_filter(value):
    if not isinstance(value, dict):
        return default_filter()
    categories = value.get("categories")
    if isinstance(categories, list):
        categories = [c for c in PICK_LABELS if c in categories]
    else:
        categories = list(DEFAULT_FILTER_CATEGORIES)
    return {"categories": categories, "text": to_text(value.get("text")).strip()}


def normalize_pick_settings(data):
    """(host_filter, link_filter) from the settings file."""
    pick = data.get("picked_spaces") if isinstance(data, dict) else None
    if not isinstance(pick, dict):
        pick = {}
    return normalize_filter(pick.get("host_filter")), normalize_filter(pick.get("link_filter"))


def filter_tokens(text):
    return [t for t in to_text(text).lower().split() if t]


def matches_filter(item, flt):
    if item.get("category") not in flt["categories"]:
        return False
    haystack = u" ".join([to_text(item.get(k)) for k in ("category", "family", "type", "mark")]).lower()
    for token in filter_tokens(flt.get("text")):
        if token not in haystack:
            return False
    return True


def describe_filter(flt):
    cats = flt["categories"]
    if cats == DEFAULT_FILTER_CATEGORIES:
        cat_text = u"default categories"
    elif not cats:
        cat_text = u"no categories"
    else:
        cat_text = u", ".join(cats)
    text = flt.get("text")
    return cat_text + (u"; family/type/mark contains '{}'".format(text) if text else u"")


# --- geometry ------------------------------------------------------------------------------------
def box_contains(box, point, margin=0.0):
    return (box[0] - margin <= point[0] <= box[3] + margin and
            box[1] - margin <= point[1] <= box[4] + margin and
            box[2] - margin <= point[2] <= box[5] + margin)


def union_box(boxes, margin=0.0):
    boxes = list(boxes)
    if not boxes:
        return None
    return (min([b[0] for b in boxes]) - margin, min([b[1] for b in boxes]) - margin,
            min([b[2] for b in boxes]) - margin, max([b[3] for b in boxes]) + margin,
            max([b[4] for b in boxes]) + margin, max([b[5] for b in boxes]) + margin)


def box_from_points(points):
    points = list(points)
    return (min([p[0] for p in points]), min([p[1] for p in points]), min([p[2] for p in points]),
            max([p[0] for p in points]), max([p[1] for p in points]), max([p[2] for p in points]))


def box_corners(box):
    return [(x, y, z) for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])]


class BoxIndex(object):
    """Uniform XY grid of axis-aligned boxes: which keys' boxes may contain a point."""

    def __init__(self, cell=INDEX_CELL):
        self.cell = float(cell)
        self.cells = {}
        self.boxes = {}

    def _span(self, low, high):
        return range(int(low // self.cell), int(high // self.cell) + 1)

    def add(self, key, box):
        self.boxes[key] = box
        for ix in self._span(box[0], box[3]):
            for iy in self._span(box[1], box[4]):
                self.cells.setdefault((ix, iy), []).append(key)

    def containing(self, point, margin=0.0):
        found = []
        for ix in self._span(point[0] - margin, point[0] + margin):
            for iy in self._span(point[1] - margin, point[1] + margin):
                for key in self.cells.get((ix, iy), ()):
                    if key not in found and box_contains(self.boxes[key], point, margin):
                        found.append(key)
        return found


def classify_point(point, space_index, contains, picked, margin):
    """(status, space_id, near_ids) for a linked instance point in host coordinates.

    `contains(space_id, point)` is the exact Space volume test. The result is None when the point
    is unrelated to the picked set (inside a Space that was not picked, or not near any picked one).
    """
    hits = [k for k in space_index.containing(point) if contains(k, point)]
    picked_hits = [k for k in hits if k in picked]
    if len(hits) == 1:
        return (STATUS_COUNTED, hits[0], []) if picked_hits else None
    if len(hits) > 1:
        return (STATUS_AMBIGUOUS, None, picked_hits) if picked_hits else None
    near = [k for k in space_index.containing(point, margin) if k in picked]
    return (STATUS_OUTSIDE, None, near) if near else None


def item_key(item):
    return (item.get("link_id"), item["id"])


def dedupe_items(items):
    seen = set()
    result = []
    for item in items:
        key = item_key(item)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


# --- aggregation ---------------------------------------------------------------------------------
def empty_snapshot():
    return {"space_ids": [], "spaces": {}, "items": [], "links": [], "scanned_at": None,
            "phases": [], "notes": []}


def drop_spaces(snapshot, removed):
    """Snapshot without `removed` spaces; no model read is needed because items keep their ids."""
    removed = set(removed)
    result = dict(snapshot)
    result["space_ids"] = remove_ids(snapshot["space_ids"], removed)
    result["spaces"] = dict((k, v) for k, v in snapshot["spaces"].items() if k not in removed)
    items = []
    for item in snapshot["items"]:
        if item["status"] == STATUS_COUNTED:
            if item["space"] not in removed:
                items.append(item)
            continue
        near = [k for k in item.get("near", []) if k not in removed]
        if near:
            copy = dict(item)
            copy["near"] = near
            items.append(copy)
    result["items"] = items
    return result


def has_links(snapshot):
    return bool(snapshot.get("links"))


def unavailable_links(snapshot):
    return [link for link in snapshot.get("links", []) if not link.get("loaded")]


def _sort_key(category, family, type_name):
    rank = PICK_LABELS.index(category) if category in PICK_LABELS else len(PICK_LABELS)
    return (rank, to_text(family).lower(), to_text(type_name).lower())


def aggregate(snapshot, host_filter, link_filter, subset=None):
    """Counts for the picked set (or `subset` of its space ids), with each source's own filter."""
    space_ids = [i for i in snapshot["space_ids"] if subset is None or i in subset]
    wanted = set(space_ids)
    per_space = dict((i, [0, 0]) for i in space_ids)
    summary = {}
    flagged = {HOST: 0, LINKED: 0}
    instances = []
    for item in snapshot["items"]:
        linked = item["source"] == LINKED
        if not matches_filter(item, link_filter if linked else host_filter):
            continue
        if item["status"] == STATUS_COUNTED:
            if item["space"] not in wanted:
                continue
            per_space[item["space"]][1 if linked else 0] += 1
            key = (item["category"], item.get("family") or u"", item.get("type") or u"")
            summary.setdefault(key, [0, 0])[1 if linked else 0] += 1
        else:
            if not [k for k in item.get("near", []) if k in wanted]:
                continue
            flagged[item["source"]] += 1
        instances.append(item)
    summary_rows = [(k[0], k[1], k[2], v[0], v[1]) for k, v in summary.items()]
    summary_rows.sort(key=lambda r: _sort_key(r[0], r[1], r[2]))
    space_rows = [(snapshot["spaces"][i], per_space[i][0], per_space[i][1]) for i in space_ids]
    instances.sort(key=lambda i: (i["status"] != STATUS_COUNTED, i["source"] != HOST,
                                  _space_sort(snapshot, i), _sort_key(i["category"], i.get("family"), i.get("type")),
                                  to_text(i.get("mark")).lower(), i["id"]))
    return {
        "spaces": space_rows,
        "summary": summary_rows,
        "host_total": sum([r[1] for r in space_rows]),
        "linked_total": sum([r[2] for r in space_rows]),
        "flagged": flagged,
        "instances": instances,
    }


def _space_sort(snapshot, item):
    rec = snapshot["spaces"].get(item.get("space"))
    return to_text(rec["number"]).lower() if rec else u""


def space_text(snapshot, item):
    """(number, name) for an instance row; flagged rows name the picked Space(s) they are near."""
    if item.get("space") is not None:
        rec = snapshot["spaces"].get(item["space"])
        return (rec["number"], rec["name"]) if rec else (u"", u"")
    near = [snapshot["spaces"][k]["number"] for k in item.get("near", []) if k in snapshot["spaces"]]
    return (u"", u"near " + u", ".join(near) if near else u"")


def instance_row(snapshot, item):
    number, name = space_text(snapshot, item)
    return [item["model"], item["status"], number, name, item["category"], item.get("family") or u"",
            item.get("type") or u"", item.get("mark") or u"", item.get("level") or u"", item["id"]]


INSTANCE_HEADERS = ["Model", "Status", "Space Number", "Space Name", "Category", "Family", "Type",
                    "Mark", "Level", "Element Id"]
INSTANCE_PARAM_PREFIX = u"Instance: "
TYPE_PARAM_PREFIX = u"Type: "
VARIES = u"Varies"


def instance_parameter_cells(item, columns):
    instance = item.get("instance_parameters", {})
    type_values = item.get("type_parameters", {})
    return [instance.get(h, type_values.get(h, u"")) for h in columns]


def summary_parameter_values(result, columns):
    """Compare display values of counted members without changing the grouping."""
    groups = {}
    if columns:
        for item in result["instances"]:
            if item["status"] != STATUS_COUNTED:
                continue
            key = (item["category"], item.get("family") or u"", item.get("type") or u"")
            values = instance_parameter_cells(item, columns)
            if key not in groups:
                groups[key] = values
            else:
                groups[key] = [old if old == new else VARIES for old, new in zip(groups[key], values)]
    return groups


def available_parameters(tab, result):
    names = set()
    instances = result["instances"] if result is not None else ()
    for item in instances:
        if tab != "summary" or item["status"] == STATUS_COUNTED:
            names.update(item.get("instance_parameters", {}))
            names.update(item.get("type_parameters", {}))
    return names


def space_headers(include_links):
    headers = ["Number", "Name", "Level", "Host"]
    if include_links:
        headers += ["Linked", "Host - Linked"]
    return headers


def space_row(rec, host, linked, include_links):
    row = [rec["number"], rec["name"], rec["level"], host]
    if include_links:
        row += [linked, host - linked]
    return row


def summary_headers(include_links):
    headers = ["Category", "Family", "Type", "Host"]
    if include_links:
        headers += ["Linked", "Host - Linked"]
    return headers


def summary_row(row, include_links):
    values = list(row[:4])
    if include_links:
        values += [row[4], row[3] - row[4]]
    return values


def detail_headers(tab, include_links):
    return summary_headers(include_links) if tab == "summary" else INSTANCE_HEADERS


def normalize_hidden_columns(data):
    settings = data.get("picked_spaces") if isinstance(data, dict) else None
    hidden = settings.get("hidden_columns") if isinstance(settings, dict) else None
    result = {}
    for tab in ("summary", "instances"):
        names = hidden.get(tab) if isinstance(hidden, dict) else None
        result[tab] = [h for h in detail_headers(tab, True) if isinstance(names, list) and h in names]
    return result


def normalize_custom_columns(data):
    settings = data.get("picked_spaces") if isinstance(data, dict) else None
    custom = settings.get("custom_columns") if isinstance(settings, dict) else None
    result = {}
    for tab in ("summary", "instances"):
        names = custom.get(tab) if isinstance(custom, dict) else None
        names = [to_text(name) for name in names] if isinstance(names, list) else []
        result[tab] = unique([name for name in names if name.startswith((INSTANCE_PARAM_PREFIX, TYPE_PARAM_PREFIX))])
    return result


def normalize_column_presets(data):
    settings = data.get("picked_spaces") if isinstance(data, dict) else None
    raw = settings.get("column_presets") if isinstance(settings, dict) else None
    presets = {}
    if isinstance(raw, dict):
        used = set()
        for key in sorted(raw):
            name = to_text(key).strip()
            if not name or name.lower() in used or not isinstance(raw[key], dict):
                continue
            wrapped = {"picked_spaces": raw[key]}
            presets[name] = {"hidden_columns": normalize_hidden_columns(wrapped),
                             "custom_columns": normalize_custom_columns(wrapped)}
            used.add(name.lower())
    return presets


def visible_detail_headers(tab, include_links, hidden_columns, custom_columns=None):
    headers = detail_headers(tab, include_links)
    hidden = hidden_columns.get(tab, []) if hidden_columns is not None else []
    custom = custom_columns.get(tab, []) if custom_columns is not None else []
    # A linked-only Summary layout still needs a usable view when links are removed.
    return [h for h in headers if h not in hidden] + custom or headers


def totals_text(result, snapshot):
    count = len(result["spaces"])
    text = u"{} space(s): host {}".format(count, result["host_total"])
    if has_links(snapshot):
        text += u", linked {}, difference {}".format(
            result["linked_total"], result["host_total"] - result["linked_total"])
    flagged = result["flagged"]
    if flagged[HOST] or flagged[LINKED]:
        text += u". Not counted (see Instances): host {}, linked {}".format(flagged[HOST], flagged[LINKED])
    missing = unavailable_links(snapshot)
    if missing:
        text += u". UNAVAILABLE link(s), not counted: " + u", ".join([l["name"] for l in missing])
    return text


# --- Excel export --------------------------------------------------------------------------------
def default_export_name(doc_title, stamp):
    safe = u"".join([c if (c.isalnum() or c in u" -_") else u"_" for c in to_text(doc_title)]).strip()
    return u"{} - Picked Spaces {}.xlsx".format(safe or u"Project", stamp)


def write_workbook(xlsxwriter, path, snapshot, result, meta, hidden_columns=None, custom_columns=None):
    """Write the cached result to an .xlsx file. Space numbers stay text; counts are numbers."""
    include_links = has_links(snapshot)
    book = xlsxwriter.Workbook(path)
    try:
        bold = book.add_format({"bold": True})

        def write_row(sheet, row, values, fmt=None):
            for col, value in enumerate(values):
                if isinstance(value, bool):
                    value = to_text(value)
                if isinstance(value, NUMBER_TYPES):
                    sheet.write_number(row, col, value, fmt)
                else:
                    sheet.write_string(row, col, to_text(value), fmt)

        def detail_columns(tab):
            headers = detail_headers(tab, include_links)
            shown = visible_detail_headers(tab, include_links, hidden_columns, custom_columns)
            indices = [i for i, header in enumerate(headers) if header in shown]
            return shown, indices, [h for h in shown if h not in headers]

        sheet = book.add_worksheet("Summary")
        write_row(sheet, 0, ["Picked spaces", len(result["spaces"])], bold)
        write_row(sheet, 1, ["Host total", result["host_total"]])
        row = 2
        if include_links:
            write_row(sheet, 2, ["Linked total", result["linked_total"]])
            write_row(sheet, 3, ["Host - Linked", result["host_total"] - result["linked_total"]])
            row = 4
        write_row(sheet, row, ["Not counted (host)", result["flagged"][HOST]])
        write_row(sheet, row + 1, ["Not counted (linked)", result["flagged"][LINKED]])
        row += 3
        headers, indices, parameters = detail_columns("summary")
        group_values = summary_parameter_values(result, parameters)
        write_row(sheet, row, headers, bold)
        for group in result["summary"]:
            row += 1
            values = summary_row(group, include_links)
            write_row(sheet, row, [values[i] for i in indices] + group_values.get(group[:3], []))
        total = ["", "", "", result["host_total"]]
        if include_links:
            total += [result["linked_total"], result["host_total"] - result["linked_total"]]
        text_columns = [i for i in indices if i < 3]
        if text_columns:
            total[text_columns[0]] = "Total"
        write_row(sheet, row + 1, [total[i] for i in indices], bold)
        sheet.set_column(0, 2, 28)
        if parameters:
            sheet.set_column(len(indices), len(headers) - 1, 28)

        sheet = book.add_worksheet("Per Space")
        write_row(sheet, 0, space_headers(include_links) + ["Element Id"], bold)
        for i, (rec, host, linked) in enumerate(result["spaces"]):
            write_row(sheet, i + 1, space_row(rec, host, linked, include_links) + [rec["id"]])
        total = ["Total", "", "", result["host_total"]]
        if include_links:
            total += [result["linked_total"], result["host_total"] - result["linked_total"]]
        write_row(sheet, len(result["spaces"]) + 1, total, bold)
        sheet.set_column(0, 2, 22)

        sheet = book.add_worksheet("Instances")
        headers, indices, parameters = detail_columns("instances")
        write_row(sheet, 0, headers, bold)
        for i, item in enumerate(result["instances"]):
            values = instance_row(snapshot, item)
            write_row(sheet, i + 1, [values[j] for j in indices] + instance_parameter_cells(item, parameters))
        sheet.set_column(0, 8, 20)
        if parameters:
            sheet.set_column(len(indices), len(headers) - 1, 28)

        sheet = book.add_worksheet("Settings")
        for i, (key, value) in enumerate(meta):
            write_row(sheet, i, [key, value])
        sheet.set_column(0, 0, 24)
        sheet.set_column(1, 1, 100)
    finally:
        book.close()


def export_meta(snapshot, host_filter, link_filter, doc_title, exported_at, subset_note):
    meta = [
        ("Project", doc_title),
        ("Scanned", snapshot.get("scanned_at") or u""),
        ("Exported", exported_at),
        ("Spaces", subset_note),
        ("Host filter", describe_filter(host_filter)),
        ("Counting", u"One modeled family instance = one item"),
        ("Host assignment", u"Revit Space of each host instance (get_Space for the picked Spaces' phases)"),
    ]
    if has_links(snapshot):
        meta.append(("Linked filter", describe_filter(link_filter)))
        meta.append(("Linked assignment", u"Calculation/insertion point, transformed to host coordinates, "
                                          u"inside exactly one host Space volume; no tolerance"))
        for link in snapshot["links"]:
            meta.append(("Link", u"{} ({})".format(link["name"], u"loaded" if link.get("loaded") else u"UNAVAILABLE")))
    meta.append(("Phases", u", ".join(snapshot.get("phases") or []) or u"-"))
    for note in snapshot.get("notes") or []:
        meta.append(("Note", note))
    meta.append(("Picked Space Ids", u", ".join([to_text(i) for i in snapshot["space_ids"]])))
    return meta
