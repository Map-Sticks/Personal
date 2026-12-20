# -*- coding: utf-8 -*-
"""Circuit Hub - explore equipment and circuits, edit loads and manage connections."""
__title__ = "Circuit\nHub"
__author__ = "Jacques-Michael"
__persistentengine__ = True

import os
import re
import json
import traceback
from contextlib import closing
from functools import wraps
from circuit_hub_logic import load_rename_plan
from circuit_hub_logic import element_id_value, panel_rename_plan, bulk_panel_name, text_type
from circuit_hub_logic import (ALL_FAMILIES, ALL_TYPES, family_type_options, family_type_filter_active,
                               matches_family_type, panel_row_text)

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import Int32, Int64
from System.Collections.Generic import List
from System.Windows import MessageBox, MessageBoxButton, MessageBoxImage, Thickness, FontWeights, VerticalAlignment, DragDrop, DragDropEffects, DataObject
from System.Windows.Controls import ListBoxItem, StackPanel, Button, TextBlock, ItemsControl
from System.Windows import Controls
from System.Windows.Input import Keyboard, Key, ModifierKeys, MouseButtonState
from System.Windows.Media import Brushes, VisualTreeHelper

from pyrevit import revit, forms, script, HOST_APP
from Autodesk.Revit.DB import ElementId, ElementSet, TransactionStatus, StorageType, FilteredElementCollector, BuiltInCategory, BuiltInParameter, Level
from Autodesk.Revit.DB.Electrical import ElectricalSystem, ElectricalSystemType, PanelScheduleView, PanelScheduleTemplate
from Autodesk.Revit.UI import IExternalEventHandler, ExternalEvent, ExternalEventRequest, RevitCommandId, PostableCommand
from Autodesk.Revit.Exceptions import OperationCanceledException
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

doc = revit.doc
uidoc = revit.uidoc
APP = globals().get("APP")
DOC_CHANGED_HANDLER = globals().get("DOC_CHANGED_HANDLER")
ELEMENT_LEVEL_CACHE = {}
PROJECT_LEVELS_CACHE = []
LOGGER = script.get_logger()
USE_64_BIT_IDS = int(HOST_APP.version) >= 2024

DEFAULT_ALLOWED_CATEGORIES = [
    "Electrical Fixtures",
    "Lighting Fixtures",
    "Electrical Equipment",
    "Mechanical Equipment",
    "Specialty Equipment"
]


def settings_file_path():
    try:
        root = os.environ.get("APPDATA") or os.path.expanduser("~")
        folder = os.path.join(root, "CircuitHub")
        if not os.path.exists(folder):
            os.makedirs(folder)
        return os.path.join(folder, "circuit_hub_settings.json")
    except Exception as error:
        fallback = os.path.join(os.path.dirname(__file__), "circuit_hub_settings.json")
        LOGGER.warning("CircuitHub settings folder unavailable ({}); using {}.".format(error, fallback))
        return fallback

SETTINGS_FILE = settings_file_path()


def previous_bundle_settings_file():
    return os.path.abspath(os.path.join(
        os.path.dirname(__file__), os.pardir, os.pardir, os.pardir,
        "Custom Tools.tab", "Electrical.panel", "CircuitHub.pushbutton",
        "circuit_hub_settings.json"))


def settings_read_path():
    local_file = os.path.join(os.path.dirname(__file__), "circuit_hub_settings.json")
    for path in (SETTINGS_FILE, local_file, previous_bundle_settings_file()):
        if os.path.exists(path):
            return path
    return None


def default_settings():
    return {
        "level_filter": "<All Levels>",
        "category_filter_enabled": True,
        "allowed_categories": list(DEFAULT_ALLOWED_CATEGORIES),
        "show_empty_panels": False,
        "auto_refresh_enabled": False,
        "family_filter": ALL_FAMILIES,
        "type_filter": ALL_TYPES
    }


def load_settings():
    data = default_settings()
    source = settings_read_path()
    if source is None:
        return data
    try:
        with open(source, "r") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            raise ValueError("CircuitHub settings must be a JSON object.")
        data.update(loaded)
        if source != SETTINGS_FILE:
            LOGGER.info("Reading CircuitHub settings from {}; future saves go to {}.".format(
                source, SETTINGS_FILE))
    except Exception as error:
        LOGGER.error("Could not load CircuitHub settings from {}: {}".format(source, error))
        raise
    return data


def save_settings(data):
    try:
        current = load_settings()
        current.update(data)
        folder = os.path.dirname(SETTINGS_FILE)
        if folder and not os.path.exists(folder):
            os.makedirs(folder)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(current, f, indent=2, sort_keys=True)
        if os.path.exists(SETTINGS_FILE):
            try:
                os.remove(SETTINGS_FILE)
            except Exception:
                pass
        os.rename(tmp, SETTINGS_FILE)
        return True
    except Exception:
        print("CircuitHub settings save failed")
        print(traceback.format_exc())
        return False


def show_error(title, msg):
    try:
        MessageBox.Show(text_type(msg), title, MessageBoxButton.OK, MessageBoxImage.Error)
    except Exception:
        print(title)
        print(msg)


def show_warning(title, msg):
    try:
        MessageBox.Show(text_type(msg), title, MessageBoxButton.OK, MessageBoxImage.Warning)
    except Exception:
        print(title)
        print(msg)


class UserFacingError(Exception):
    pass


def api_callback(method):
    """Defer the entire callback, including reads and preflight validation."""
    @wraps(method)
    def queued(self, *args):
        if self.building or self.closed:
            return
        if self.executing:
            return method(self, *args)
        self.run_direct(method.__name__, lambda: method(self, *args),
                        refresh=False, transaction=False)
    return queued


def clean_revit_validation_message(msg):
    text = str(msg or "")
    lower = text.lower()
    if "circular connection" in lower:
        return "Revit blocked this panel assignment because it would create a circular electrical connection.\n\nNo circuits were moved.\n\nChoose a different target panel."
    if "there should be at least one component that can create the specified circuit type" in lower:
        return "Revit could not create a power circuit from the selected element(s).\n\nThe selection may include a tag, annotation, linked item, non-electrical family, or a family without a valid power connector."
    if "cannot create the specified circuit type" in lower:
        return "Revit could not create the requested circuit type from the selected element(s)."
    return None


def as_eid(x):
    if isinstance(x, ElementId):
        return x
    return ElementId(Int64(x) if USE_64_BIT_IDS else Int32(x))


def id_list(items):
    result = List[ElementId]()
    for x in items:
        result.Add(as_eid(x))
    return result


def element_set_from_ids(items):
    result = ElementSet()
    count = 0
    for x in items:
        el = doc.GetElement(as_eid(x))
        if el is not None:
            result.Insert(el)
            count += 1
    return result, count


def safe_name(el, fallback=""):
    if el is None:
        return fallback
    try:
        n = el.Name
        if n:
            return n
    except Exception:
        pass
    try:
        return str(element_id_value(el.Id))
    except Exception:
        return fallback


def category_name(el):
    try:
        if el is not None and el.Category:
            return el.Category.Name
    except Exception:
        pass
    return "<No Category>"


def element_label(el):
    return "{0}: {1} ({2})".format(category_name(el), safe_name(el), element_id_value(el.Id))


def checked_add(circuit, elements):
    if not circuit.AddToCircuit(elements):
        raise UserFacingError("Revit refused the circuit connection. All changes rolled back.")


def batch_rows(rows, title):
    if len(rows) <= 1:
        for row in rows:
            yield row
        return
    with forms.ProgressBar(title=title + " {value}/{max_value}", cancellable=True) as progress:
        for index, row in enumerate(rows, 1):
            yield row
            progress.update_progress(index, len(rows))
            if progress.cancelled:
                raise UserFacingError(title + " cancelled. All changes rolled back.")


def get_load_name(circuit):
    try:
        p = circuit.get_Parameter(BuiltInParameter.RBS_ELEC_CIRCUIT_NAME)
        return (p.AsString() or "") if p else ""
    except Exception:
        return ""


def get_panel_name(panel, fallback="<Unnamed panel>"):
    if panel is None:
        return fallback
    param = panel.get_Parameter(BuiltInParameter.RBS_ELEC_PANEL_NAME)
    return (param.AsString() or fallback) if param else safe_name(panel, fallback)


def panel_name_parameter(panel):
    if panel is None:
        raise UserFacingError("A selected panel no longer exists. Refresh and retry.")
    param = panel.get_Parameter(BuiltInParameter.RBS_ELEC_PANEL_NAME)
    if param is None or param.IsReadOnly or param.StorageType != StorageType.String:
        raise UserFacingError(
            "Panel '{0}' has no writable Panel Name parameter. Nothing was renamed."
            .format(get_panel_name(panel)))
    return param


def load_name_parameter(circuit):
    if circuit is None:
        raise UserFacingError("A selected circuit no longer exists. Refresh and retry.")
    param = circuit.get_Parameter(BuiltInParameter.RBS_ELEC_CIRCUIT_NAME)
    if param is None or param.IsReadOnly or param.StorageType != StorageType.String:
        raise UserFacingError("Circuit id {0} has no writable Load Name parameter."
                              .format(element_id_value(circuit.Id)))
    return param


def apply_load_renames(changes, progress=None):
    for index, (cid, old, new) in enumerate(changes, 1):
        param = load_name_parameter(doc.GetElement(as_eid(cid)))
        if (param.AsString() or "") != old:
            raise UserFacingError("Load Name changed after preview. Refresh and retry.")
        if not param.Set(new) or param.AsString() != new:
            raise UserFacingError("Revit refused Load Name for circuit id {0}. "
                                  "All changes rolled back.".format(cid))
        if progress is not None:
            progress.update_progress(index, len(changes))
            if progress.cancelled:
                raise UserFacingError("Load rename cancelled. All changes rolled back.")


def circuit_number(circuit):
    try:
        return circuit.CircuitNumber or "?"
    except Exception:
        return "?"


def panel_id_of(circuit):
    try:
        panel = circuit.BaseEquipment
        return element_id_value(panel.Id) if panel else None
    except Exception:
        return None


def circuit_is_on_panel(circuit, panel_id_value):
    try:
        return panel_id_of(circuit) == panel_id_value
    except Exception:
        return False


def circuit_label(circuit):
    ln = get_load_name(circuit)
    return "[{0}] {1}".format(circuit_number(circuit), ln) if ln else "[{0}]".format(circuit_number(circuit))


def circuit_sort_key(circuit):
    """Natural circuit-number sort: 1, 2, 10 instead of 1, 10, 2."""
    try:
        num = circuit_number(circuit) or ""
    except Exception:
        num = ""
    parts = re.findall(r"\d+|\D+", str(num))
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.lower()))
    return (key, circuit_label(circuit).lower())


def nearest_level_name_from_bbox(el):
    try:
        bb = el.get_BoundingBox(None)
        if bb is None:
            return None
        z = (bb.Min.Z + bb.Max.Z) / 2.0
        levels = PROJECT_LEVELS_CACHE
        if not levels:
            return None
        nearest = None
        best = None
        for lvl in levels:
            try:
                d = abs(float(lvl.Elevation) - float(z))
                if best is None or d < best:
                    best = d
                    nearest = lvl
            except Exception:
                pass
        if nearest is not None:
            return safe_name(nearest, "<No Level>")
    except Exception:
        pass
    return None


def element_level_name(el):
    """Best effort level for fixtures on unassigned circuits.
    Uses direct LevelId, common level parameters, host level, then nearest project level by bounding box.
    Cached per Cache.build() to avoid repeated parameter/bounding-box scans.
    """
    if el is None:
        return "<No Level>"
    try:
        eid_int = element_id_value(el.Id)
        if eid_int in ELEMENT_LEVEL_CACHE:
            return ELEMENT_LEVEL_CACHE[eid_int]
    except Exception:
        eid_int = None
    def remember_level_name(value):
        try:
            if eid_int is not None:
                ELEMENT_LEVEL_CACHE[eid_int] = value
        except Exception:
            pass
        return value
    try:
        level_id = el.LevelId
        if level_id and element_id_value(level_id) > 0:
            level = doc.GetElement(level_id)
            if level:
                return remember_level_name(safe_name(level, "<No Level>"))
    except Exception:
        pass
    param_names = [
        "Level", "Schedule Level", "Reference Level", "Associated Level", "Host Level",
        "FAMILY_LEVEL_PARAM", "SCHEDULE_LEVEL_PARAM", "INSTANCE_SCHEDULE_ONLY_LEVEL_PARAM",
        "RBS_START_LEVEL_PARAM", "INSTANCE_REFERENCE_LEVEL_PARAM"
    ]
    for name in param_names:
        try:
            if name.isupper():
                p = el.get_Parameter(getattr(BuiltInParameter, name))
            else:
                p = el.LookupParameter(name)
            if p and p.HasValue:
                try:
                    eid = p.AsElementId()
                    if eid and element_id_value(eid) > 0:
                        level = doc.GetElement(eid)
                        if level:
                            return remember_level_name(safe_name(level, "<No Level>"))
                except Exception:
                    pass
                try:
                    txt = p.AsValueString() or p.AsString()
                    if txt:
                        return remember_level_name(txt)
                except Exception:
                    pass
        except Exception:
            pass
    try:
        host = el.Host
        lvl = element_level_name(host)
        if lvl and lvl != "<No Level>":
            return remember_level_name(lvl)
    except Exception:
        pass
    bbox_level = nearest_level_name_from_bbox(el)
    if bbox_level:
        return remember_level_name(bbox_level)
    return remember_level_name("<No Level>")


def circuit_level_name(circuit):
    levels = []
    try:
        for el in circuit.Elements:
            lvl = element_level_name(el)
            if lvl:
                levels.append(lvl)
    except Exception:
        pass
    # Prefer a real level over <No Level>. If multiple levels exist, use the first sorted value.
    real = sorted(list(set([x for x in levels if x and x != "<No Level>"])))
    if real:
        return real[0]
    return "<No Level>"


def unassigned_key_for_circuit(circuit):
    return ("unassigned", circuit_level_name(circuit))


def is_unassigned_panel_key(key):
    try:
        return isinstance(key, tuple) and len(key) == 2 and key[0] == "unassigned"
    except Exception:
        return False


def unassigned_panel_label(key):
    try:
        return "UNASSIGNED / NO PANEL - {0}".format(key[1])
    except Exception:
        return "UNASSIGNED / NO PANEL - <No Level>"


def panel_level_name(panel):
    if panel is None:
        return "<No Level>"
    try:
        level_id = panel.LevelId
        if level_id and element_id_value(level_id) > 0:
            level = doc.GetElement(level_id)
            if level:
                return safe_name(level, "<No Level>")
    except Exception:
        pass
    for bip_name in ["FAMILY_LEVEL_PARAM", "SCHEDULE_LEVEL_PARAM", "INSTANCE_SCHEDULE_ONLY_LEVEL_PARAM", "RBS_START_LEVEL_PARAM"]:
        try:
            bip = getattr(BuiltInParameter, bip_name)
            p = panel.get_Parameter(bip)
            if p and p.HasValue:
                try:
                    eid = p.AsElementId()
                    if eid and element_id_value(eid) > 0:
                        level = doc.GetElement(eid)
                        if level:
                            return safe_name(level, "<No Level>")
                except Exception:
                    pass
                try:
                    txt = p.AsValueString() or p.AsString()
                    if txt:
                        return txt
                except Exception:
                    pass
        except Exception:
            pass
    return "<No Level>"


class CheckedTransaction(revit.Transaction):
    """Check Commit before newer pyRevit wrappers dispose the native transaction."""

    def __exit__(self, exc_type, exc_value, exc_traceback):
        try:
            if exc_type is not None:
                self._rvtxn.RollBack()
            else:
                status = self._rvtxn.Commit()
                if status != TransactionStatus.Committed:
                    raise UserFacingError(
                        "Revit did not commit the action (status: {0}).".format(status))
        except Exception:
            if self._rvtxn.GetStatus() == TransactionStatus.Started:
                self._rvtxn.RollBack()
            raise
        finally:
            self._rvtxn.Dispose()
        return False


def run_transaction(name, work):
    try:
        with CheckedTransaction("CircuitHub: " + name, doc=doc,
                                show_error_dialog=True):
            return work()
    finally:
        CACHE.dirty = True


# ---------------- Selection filters ----------------
class ElectricalEquipmentSelectionFilter(ISelectionFilter):
    def AllowElement(self, element):
        try:
            return element is not None and element.Category is not None and element_id_value(element.Category.Id) == int(BuiltInCategory.OST_ElectricalEquipment)
        except Exception:
            return False

    def AllowReference(self, reference, point):
        return False


# ---------------- Phase helpers ----------------
def lookup_param(el, names):
    if el is None:
        return None
    for name in names:
        try:
            p = el.LookupParameter(name)
            if p and p.HasValue:
                return p
        except Exception:
            pass
    return None


def param_number(el, names):
    p = lookup_param(el, names)
    if p is None:
        return None
    try:
        v = p.AsInteger()
        if v not in (None, 0):
            return float(v)
    except Exception:
        pass
    try:
        txt = p.AsValueString() or p.AsString() or ""
        m = re.search(r"[-+]?\d+(?:\.\d+)?", txt)
        if m:
            return float(m.group(0))
    except Exception:
        pass
    try:
        v = p.AsDouble()
        if v not in (None, 0):
            return float(v)
    except Exception:
        pass
    return None


def element_type(el):
    try:
        return doc.GetElement(el.GetTypeId())
    except Exception:
        return None


def poles_of(el):
    names = ["Number of Poles", "No. of Poles", "Poles", "Pole", "Number Of Poles"]
    value = param_number(el, names)
    if value is None:
        value = param_number(element_type(el), names)
    return int(round(value)) if value is not None else None


def explicit_phase_value(el):
    names = ["Number of Phases", "No. of Phases", "Phases", "Phase", "Phase Count", "Number Of Phases"]
    p = lookup_param(el, names)
    if p is None:
        p = lookup_param(element_type(el), names)
    if p is None:
        return None
    try:
        v = p.AsInteger()
        if v in (1, 2, 3):
            return int(v)
    except Exception:
        pass
    try:
        txt = (p.AsValueString() or p.AsString() or "").lower()
        if "single" in txt or "1ph" in txt or "1 phase" in txt:
            return 1
        if "two" in txt or "2ph" in txt or "2 phase" in txt:
            return 2
        if "three" in txt or "3ph" in txt or "3 phase" in txt:
            return 3
        m = re.search(r"\d+", txt)
        if m:
            v = int(m.group(0))
            if v in (1, 2, 3):
                return v
    except Exception:
        pass
    return None


def phase_class_direct(el):
    explicit = explicit_phase_value(el)
    if explicit is not None:
        return explicit
    poles = poles_of(el)
    if poles is not None:
        if poles <= 1:
            return 1
        if poles == 2:
            return 2
        if poles >= 3:
            return 3
    return None


def phase_class(el):
    direct = phase_class_direct(el)
    if direct is not None:
        return direct
    try:
        phases = []
        for sub in el.Elements:
            sub_phase = phase_class_direct(sub)
            if sub_phase is not None:
                phases.append(sub_phase)
        unique = sorted(list(set(phases)))
        if len(unique) == 1:
            return unique[0]
    except Exception:
        pass
    return None


def element_type_name(el_type):
    """Type name of an ElementType. IronPython often cannot read ElementType.Name, so use the
    Type Name parameters first and never fall back to the element id."""
    for bip_name in ("SYMBOL_NAME_PARAM", "ALL_MODEL_TYPE_NAME"):
        try:
            p = el_type.get_Parameter(getattr(BuiltInParameter, bip_name))
            txt = (p.AsString() or "") if p else ""
            if txt:
                return txt
        except Exception:
            pass
    try:
        return el_type.Name or ""
    except Exception:
        return ""


def panel_family_and_type(panel):
    """Return (family name, type name) for an equipment instance, with readable fallbacks."""
    family = ""
    type_name = ""
    el_type = element_type(panel)
    if el_type is not None:
        try:
            family = el_type.FamilyName or ""
        except Exception:
            family = ""
        type_name = element_type_name(el_type)
    if not family or not type_name:
        for bip_name, is_family in (("ELEM_FAMILY_PARAM", True), ("ELEM_TYPE_PARAM", False)):
            if (family if is_family else type_name):
                continue
            try:
                p = panel.get_Parameter(getattr(BuiltInParameter, bip_name))
                txt = (p.AsValueString() or "") if p else ""
            except Exception:
                txt = ""
            if is_family:
                family = txt
            else:
                type_name = txt
    return (family or "<No Family>", type_name or "<No Type>")


def phase_text(value):
    if value == 1:
        return "single-phase"
    if value == 2:
        return "two-phase"
    if value == 3:
        return "three-phase"
    return "unknown phase"


class Cache(object):
    def __init__(self):
        self.panels = {}
        self.panel_family_types = {}
        self.circuits = []
        self.templates = {}
        self.level_names = []
        self.category_names = []
        self.memberships = {}
        self.fixtures = {}
        self.circuit_details = {}
        self.dirty = True

    def build(self):
        global ELEMENT_LEVEL_CACHE
        global PROJECT_LEVELS_CACHE
        self.dirty = True
        ELEMENT_LEVEL_CACHE = {}
        try:
            PROJECT_LEVELS_CACHE = list(FilteredElementCollector(doc).OfClass(Level))
        except Exception:
            PROJECT_LEVELS_CACHE = []
        self.panels = {}
        self.panel_family_types = {}
        self.circuits = []
        self.templates = {}
        self.memberships = {}
        self.fixtures = {}
        self.circuit_details = {}
        cat_set = set()
        for panel in FilteredElementCollector(doc).OfCategory(BuiltInCategory.OST_ElectricalEquipment).WhereElementIsNotElementType():
            self.panels[element_id_value(panel.Id)] = panel
            self.panel_family_types[element_id_value(panel.Id)] = panel_family_and_type(panel)
            cat_set.add(category_name(panel))
        level_set = set([panel_level_name(p) for p in self.panels.values()])
        for es in FilteredElementCollector(doc).OfClass(ElectricalSystem):
            try:
                is_power = es.SystemType == ElectricalSystemType.PowerCircuit
            except Exception as ex:
                LOGGER.warning("Skipping unreadable circuit system type: {0}".format(ex))
                continue
            if not is_power:
                continue
            self.circuits.append(es)
            self.circuit_details[element_id_value(es.Id)] = (
                get_panel_name(es.BaseEquipment, "<Unassigned>"),
                circuit_number(es), get_load_name(es) or "-")
            try:
                seen = set()
                fixtures = []
                for el in es.Elements:
                    cat_set.add(category_name(el))
                    eid = element_id_value(el.Id)
                    if eid not in seen:
                        self.memberships.setdefault(eid, []).append(es)
                        fixtures.append((eid, element_label(el)))
                        seen.add(eid)
                self.fixtures[element_id_value(es.Id)] = fixtures
            except Exception as ex:
                raise UserFacingError(
                    "Could not read circuit membership. No action was run. "
                    "Refresh and retry.\n{0}".format(ex))
        # Include levels from unassigned circuit fixtures so level filter can find dummy groups.
        # Only inspect unassigned circuits; scanning every assigned circuit is expensive in large models.
        for c in self.circuits:
            try:
                if panel_id_of(c) is None:
                    lvl = circuit_level_name(c)
                    if lvl:
                        level_set.add(lvl)
            except Exception:
                pass
        self.level_names = sorted(list(level_set))
        for name in DEFAULT_ALLOWED_CATEGORIES:
            cat_set.add(name)
        self.category_names = sorted([x for x in cat_set if x])
        for tpl in FilteredElementCollector(doc).OfClass(PanelScheduleTemplate):
            self.templates[safe_name(tpl)] = tpl
        self.dirty = False

    def family_type_of(self, panel_id):
        found = self.panel_family_types.get(panel_id)
        if found is None:
            panel = self.panels.get(panel_id)
            found = panel_family_and_type(panel) if panel is not None else ("<No Family>", "<No Type>")
            self.panel_family_types[panel_id] = found
        return found

    def grouped(self):
        groups = {}
        # Add all real panels so empty panels can be shown/hidden by the checkbox.
        for pid in self.panels.keys():
            groups.setdefault(pid, [])
        for c in self.circuits:
            pid = panel_id_of(c)
            if pid is None:
                key = unassigned_key_for_circuit(c)
            else:
                key = pid
            groups.setdefault(key, []).append(c)
        return groups

    def web_data(self):
        groups = []
        for pid, circuits in self.grouped().items():
            if is_unassigned_panel_key(pid):
                row = dict(id="", name=unassigned_panel_label(pid), level=pid[1],
                           family="", type="", circuits=[])
            else:
                panel = self.panels[pid]
                family, kind = self.family_type_of(pid)
                row = dict(id=str(pid), name=get_panel_name(panel), panelName=get_panel_name(panel, ""),
                           level=panel_level_name(panel),
                           family=family, type=kind, circuits=[])
            for circuit in sorted(circuits, key=circuit_sort_key):
                cid = element_id_value(circuit.Id)
                row["circuits"].append(dict(
                    id=str(cid), number=circuit_number(circuit), load=get_load_name(circuit),
                    fixtures=[dict(id=str(eid), label=label) for eid, label in self.fixtures[cid]]))
            groups.append(row)
        groups.sort(key=lambda group: (not group["id"], group["name"].lower()))
        return dict(document=doc.Title, groups=groups)

CACHE = Cache()


def find_circuits_containing(eid_int):
    return list(CACHE.memberships.get(eid_int, []))


def elements_with_existing_circuits(element_ids):
    result = []
    for eid in element_ids:
        circuits = find_circuits_containing(eid)
        if circuits:
            result.append((eid, circuits))
    return result


def describe_existing_memberships(existing):
    lines = []
    for eid, circuits in existing:
        el = doc.GetElement(as_eid(eid))
        cn = ", ".join([circuit_number(c) for c in circuits])
        lines.append("- {0} is already on circuit(s): {1}".format(element_label(el) if el else eid, cn))
    return "\n".join(lines)


def phase_class_from_existing_membership(eid):
    phases = []
    for c in find_circuits_containing(eid):
        p = phase_class(c)
        if p is not None:
            phases.append(p)
    unique = sorted(list(set(phases)))
    return unique[0] if len(unique) == 1 else None


def validate_phase_compatibility(target_circuit, element_ids):
    target_phase = phase_class(target_circuit)
    conflicts = []
    for eid in element_ids:
        el = doc.GetElement(as_eid(eid))
        if el is None:
            continue
        el_phase = phase_class(el)
        if el_phase is None:
            el_phase = phase_class_from_existing_membership(eid)
        if target_phase is None or el_phase is None:
            continue
        if target_phase != el_phase:
            conflicts.append((element_label(el), el_phase, target_phase))
    if conflicts:
        lines = ["Phase conflict detected before transaction:"]
        for label, el_phase, target_phase in conflicts:
            lines.append("- {0}: fixture is {1}, target circuit is {2}".format(label, phase_text(el_phase), phase_text(target_phase)))
        raise UserFacingError("\n".join(lines))


class CircuitHubExternalEventHandler(IExternalEventHandler):
    def __init__(self, window):
        self.window = window

    def Execute(self, app):
        try:
            self.window.execute_pending_external_event(app)
        except Exception:
            print(traceback.format_exc())

    def GetName(self):
        return "CircuitHub External Event"


class CircuitHub(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, script.get_bundle_file("ui.xaml"), handle_esc=False)
        self.settings = load_settings()
        self.target_circuit_id = None
        self.expanded_panel_ids = set()
        self.expanded_circuit_ids = set()
        self.pending_select_tags = []
        self.doc_refresh_pending = False
        self.drag_tags = []
        self.drag_hover_item = None
        self.alt_drag_preserved_tags = []
        self.pending_external_action = None
        self.executing = False
        self.closed = False
        self.web = None
        self.output = None
        self.document = doc
        self.application = uidoc.Application.Application
        self.document_change_subscribed = False
        self.external_event_handler = CircuitHubExternalEventHandler(self)
        self.external_event = ExternalEvent.Create(self.external_event_handler)
        self.level_filter = self.settings.get("level_filter", "<All Levels>")
        self.family_filter = self.settings.get("family_filter", ALL_FAMILIES) or ALL_FAMILIES
        self.type_filter = self.settings.get("type_filter", ALL_TYPES) or ALL_TYPES
        self.category_filter_enabled = bool(self.settings.get("category_filter_enabled", True))
        self.allowed_categories = list(self.settings.get("allowed_categories", DEFAULT_ALLOWED_CATEGORIES))
        self.show_empty_panels = bool(self.settings.get("show_empty_panels", False))
        self.auto_refresh_enabled = bool(self.settings.get("auto_refresh_enabled", False))
        self.building = True
        self.wire_events()
        self.Closed += self.on_closed
        self.PreviewKeyDown += self.on_preview_key_down
        CACHE.build()
        self.populate_level_filter()
        self.populate_family_type_filters()
        self.sync_category_filter_ui()
        self.build_list()
        self.log("Circuit Hub ready. Category filter is {0}. Empty panels are {1}. Auto-refresh is {2}. Loaded categories: {3}. Settings file: {4}".format(
            "ON" if self.category_filter_enabled else "OFF",
            "shown" if self.show_empty_panels else "hidden",
            "ON" if self.auto_refresh_enabled else "OFF",
            ", ".join(self.allowed_categories) if self.allowed_categories else "<none>", SETTINGS_FILE))

    def wire_events(self):
        self.btnWeb.Click += self.on_web
        self.btnCopyIds.Click += self.on_copy_ids
        self.btnSelectSystems.Click += self.on_select_systems
        self.btnBulkLoads.Click += self.on_bulk_rename_loads
        self.btnRefresh.Click += self.on_refresh
        self.btnUndoLast.Click += self.on_undo_last
        self.btnLocateRevitSelection.Click += self.on_locate_revit_selection
        self.btnShowAllPanels.Click += self.on_show_all_panels
        self.btnShowTargetOnly.Click += self.on_show_target_only
        self.btnExpandSelected.Click += self.on_expand_selected
        self.btnCollapseSelected.Click += self.on_collapse_selected
        self.btnClose.Click += self.on_close
        self.tbSearch.TextChanged += self.on_search_changed
        self.cmbLevelFilter.SelectionChanged += self.on_level_filter_changed
        self.cmbFamilyFilter.SelectionChanged += self.on_family_filter_changed
        self.cmbTypeFilter.SelectionChanged += self.on_type_filter_changed
        self.btnClearPanelFilters.Click += self.on_clear_panel_filters
        self.chkShowEmptyPanels.Checked += self.on_show_empty_panels_changed
        self.chkShowEmptyPanels.Unchecked += self.on_show_empty_panels_changed
        self.chkAutoRefresh.Checked += self.on_auto_refresh_changed
        self.chkAutoRefresh.Unchecked += self.on_auto_refresh_changed
        self.chkCategoryFilter.Checked += self.on_category_filter_checked_changed
        self.chkCategoryFilter.Unchecked += self.on_category_filter_checked_changed
        self.btnCategoryFilter.Click += self.on_category_filter_settings
        self.btnApplyCategoryFilter.Click += self.on_apply_category_filter_to_selection
        self.lbItems.SelectionChanged += self.on_list_selection_changed
        self.lbItems.PreviewMouseLeftButtonDown += self.on_preview_mouse_left_button_down
        self.lbItems.PreviewMouseMove += self.on_preview_mouse_move
        self.lbItems.Drop += self.on_drop
        self.lbItems.DragOver += self.on_drag_over
        self.lbItems.DragLeave += self.on_drag_leave
        self.lbItems.MouseDoubleClick += self.on_list_double_click
        self.btnSelectRowsInView.Click += self.on_select_rows_in_view
        self.btnSelectPanelsInModel.Click += self.on_select_panels_in_model
        self.btnShowPanelsInView.Click += self.on_show_panels_in_view
        self.btnMoveSelectedCircuits.Click += self.on_move_selected_circuits
        self.btnRemoveSelectedFixtureRows.Click += self.on_remove_selected_fixture_rows
        self.btnRenameLoad.Click += self.on_rename_load
        self.btnRenamePanel.Click += self.on_rename_panel
        self.btnBulkRenamePanels.Click += self.on_bulk_rename_panels
        self.btnMoveTargetPanel.Click += self.on_move_target_panel
        self.btnPickPanelInView.Click += self.on_pick_panel_in_view_for_selected_fixture_circuits
        self.btnAddRevitSelection.Click += self.on_add_revit_selection
        self.btnReassignRevitSelection.Click += self.on_reassign_revit_selection
        self.btnMoveCircuitsToPanel.Click += self.on_move_existing_circuits_to_panel
        self.btnRemoveRevitSelection.Click += self.on_remove_revit_selection
        self.btnRemoveSelectionFromAllCircuits.Click += self.on_remove_revit_selection_from_all_circuits
        self.btnCreateCircuit.Click += self.on_create_circuit
        self.btnCreateSchedule.Click += self.on_create_schedule

    # ---------------- settings / filter ----------------
    def save_current_settings(self):
        saved = save_settings({
            "level_filter": self.level_filter or "<All Levels>",
            "family_filter": self.family_filter or ALL_FAMILIES,
            "type_filter": self.type_filter or ALL_TYPES,
            "category_filter_enabled": bool(self.category_filter_enabled),
            "allowed_categories": list(self.allowed_categories or []),
            "show_empty_panels": bool(self.show_empty_panels),
            "auto_refresh_enabled": bool(self.auto_refresh_enabled)
        })
        if not saved:
            self.log("WARNING: CircuitHub settings could not be saved to {}.".format(SETTINGS_FILE))
        return saved

    def sync_category_filter_ui(self):
        try:
            self.chkCategoryFilter.IsChecked = bool(self.category_filter_enabled)
            self.chkShowEmptyPanels.IsChecked = bool(self.show_empty_panels)
            self.chkAutoRefresh.IsChecked = bool(self.auto_refresh_enabled)
            self.txtCategoryFilterSummary.Text = self.category_filter_summary()
        except Exception:
            pass

    def category_filter_summary(self):
        if not self.category_filter_enabled:
            return "Category filter: OFF"
        if not self.allowed_categories:
            return "Category filter: ON, no categories allowed"
        return "Category filter: ON ({0})".format(", ".join(self.allowed_categories))

    def on_category_filter_checked_changed(self, sender, args):
        if self.building:
            return
        try:
            self.category_filter_enabled = bool(self.chkCategoryFilter.IsChecked)
        except Exception:
            self.category_filter_enabled = True
        self.save_current_settings()
        self.sync_category_filter_ui()
        self.log(self.category_filter_summary())

    def on_category_filter_settings(self, sender, args):
        choices = list(CACHE.category_names)
        for name in list(self.allowed_categories or []):
            if name not in choices:
                choices.append(name)
        choices = sorted(choices)
        class CategoryOption(forms.TemplateListItem):
            @property
            def name(self):
                return str(self.item)
        try:
            options = [CategoryOption(x, checked=(x in (self.allowed_categories or []))) for x in choices]
            picked = forms.SelectFromList.show(options, title="Circuit Hub Category Filter", button_name="Save filter", multiselect=True)
            if picked is None:
                self.log("Category filter edit cancelled.")
                return
            selected = []
            for item in picked:
                try:
                    selected.append(str(item.item))
                except Exception:
                    selected.append(str(item))
        except Exception:
            picked = forms.SelectFromList.show(choices, title="Circuit Hub Category Filter", button_name="Save filter", multiselect=True)
            if picked is None:
                self.log("Category filter edit cancelled.")
                return
            selected = [str(x) for x in picked]
        self.allowed_categories = list(selected)
        self.category_filter_enabled = True
        saved = self.save_current_settings()
        self.sync_category_filter_ui()
        self.log("Saved category filter: {0}. Settings file: {1}.{2}".format(
            ", ".join(self.allowed_categories) if self.allowed_categories else "<none>", SETTINGS_FILE, "" if saved else " WARNING: settings did not save"))

    @api_callback
    def on_apply_category_filter_to_selection(self, sender, args):
        try:
            self.filtered_revit_selection_ids("manual filter", require_nonempty=False)
        except UserFacingError as ex:
            show_warning("Circuit Hub", str(ex))

    def filtered_revit_selection_ids(self, action_name, require_nonempty=True):
        selected = list(uidoc.Selection.GetElementIds())
        selected_ids = [element_id_value(x) for x in selected]
        if not selected_ids:
            if require_nonempty:
                raise UserFacingError("Select element(s) in Revit first.")
            self.log("No Revit selection to filter.")
            return []
        if not self.category_filter_enabled:
            return selected_ids
        allowed = set([str(x) for x in (self.allowed_categories or [])])
        allowed_ids = []
        rejected = []
        for eid in selected_ids:
            el = doc.GetElement(as_eid(eid))
            cname = category_name(el)
            if cname in allowed:
                allowed_ids.append(eid)
            else:
                rejected.append((eid, cname))
        uidoc.Selection.SetElementIds(id_list(allowed_ids))
        if rejected:
            summary = {}
            for eid, cname in rejected:
                summary[cname] = summary.get(cname, 0) + 1
            parts = ["{0}: {1}".format(k, summary[k]) for k in sorted(summary.keys())]
            self.log("Category filter removed {0} item(s) before {1}: {2}".format(len(rejected), action_name, "; ".join(parts)))
        else:
            self.log("Category filter: all {0} selected item(s) allowed for {1}.".format(len(allowed_ids), action_name))
        if require_nonempty and not allowed_ids:
            raise UserFacingError("The category filter removed every selected item. Use Category filter... to enable the required Revit categories.")
        return allowed_ids

    # ---------------- UI list ----------------
    def populate_level_filter(self):
        try:
            current = self.level_filter or "<All Levels>"
            self.cmbLevelFilter.Items.Clear()
            self.cmbLevelFilter.Items.Add("<All Levels>")
            self.cmbLevelFilter.Items.Add("<No Level>")
            for name in CACHE.level_names:
                if name != "<No Level>":
                    self.cmbLevelFilter.Items.Add(name)
            selected_index = 0
            for i in range(self.cmbLevelFilter.Items.Count):
                if str(self.cmbLevelFilter.Items[i]) == current:
                    selected_index = i
                    break
            self.cmbLevelFilter.SelectedIndex = selected_index
            self.level_filter = str(self.cmbLevelFilter.SelectedItem)
        except Exception:
            pass

    @api_callback
    def on_level_filter_changed(self, sender, args):
        if self.building:
            return
        try:
            self.level_filter = str(self.cmbLevelFilter.SelectedItem) if self.cmbLevelFilter.SelectedItem else "<All Levels>"
        except Exception:
            self.level_filter = "<All Levels>"
        self.save_current_settings()
        self.build_list()

    def fill_combo(self, combo, first, values, current):
        combo.Items.Clear()
        combo.Items.Add(first)
        selected_index = 0
        for value in values:
            combo.Items.Add(value)
            if value == current:
                selected_index = combo.Items.Count - 1
        combo.SelectedIndex = selected_index
        return str(combo.SelectedItem)

    def populate_family_type_filters(self, types_only=False):
        """Fill Family/Type combos; a saved choice missing from this model falls back to All."""
        was_building = self.building
        self.building = True
        try:
            if not types_only:
                families, _ = family_type_options(CACHE.panel_family_types.values())
                self.family_filter = self.fill_combo(
                    self.cmbFamilyFilter, ALL_FAMILIES, families, self.family_filter or ALL_FAMILIES)
            _, types = family_type_options(CACHE.panel_family_types.values(), self.family_filter)
            self.type_filter = self.fill_combo(
                self.cmbTypeFilter, ALL_TYPES, types, self.type_filter or ALL_TYPES)
        except Exception:
            LOGGER.warning("Family/type filter population failed:\n" + traceback.format_exc())
        finally:
            self.building = was_building

    def family_type_filter_summary(self):
        if not family_type_filter_active(self.family_filter, self.type_filter):
            return "Family/type filter: off"
        return "Family: {0}; Type: {1}".format(self.family_filter or ALL_FAMILIES, self.type_filter or ALL_TYPES)

    @api_callback
    def on_family_filter_changed(self, sender, args):
        if self.building:
            return
        try:
            self.family_filter = str(self.cmbFamilyFilter.SelectedItem) if self.cmbFamilyFilter.SelectedItem else ALL_FAMILIES
        except Exception:
            self.family_filter = ALL_FAMILIES
        self.populate_family_type_filters(types_only=True)
        self.save_current_settings()
        self.build_list()

    @api_callback
    def on_type_filter_changed(self, sender, args):
        if self.building:
            return
        try:
            self.type_filter = str(self.cmbTypeFilter.SelectedItem) if self.cmbTypeFilter.SelectedItem else ALL_TYPES
        except Exception:
            self.type_filter = ALL_TYPES
        self.save_current_settings()
        self.build_list()

    @api_callback
    def on_clear_panel_filters(self, sender, args):
        self.reset_filters()
        self.save_current_settings()
        self.build_list()

    def reset_filters(self):
        self.level_filter = "<All Levels>"
        self.family_filter = ALL_FAMILIES
        self.type_filter = ALL_TYPES
        was_building = self.building
        self.building = True
        try:
            self.tbSearch.Text = ""
            self.populate_level_filter()
        finally:
            self.building = was_building
        self.populate_family_type_filters()

    @api_callback
    def on_show_empty_panels_changed(self, sender, args):
        if self.building:
            return
        try:
            self.show_empty_panels = bool(self.chkShowEmptyPanels.IsChecked)
        except Exception:
            self.show_empty_panels = False
        self.save_current_settings()
        self.build_list()
        self.log("Empty panels are {0}.".format("shown" if self.show_empty_panels else "hidden"))

    def on_auto_refresh_changed(self, sender, args):
        if self.building:
            return
        try:
            self.auto_refresh_enabled = bool(self.chkAutoRefresh.IsChecked)
        except Exception:
            self.auto_refresh_enabled = False
        self.save_current_settings()
        self.log("Auto-refresh after Revit model changes is {0}.".format("ON" if self.auto_refresh_enabled else "OFF"))

    def log(self, msg):
        try:
            self.txtStatus.Text = text_type(msg)
            self.lbLog.Items.Insert(0, text_type(msg))
            if self.lbLog.Items.Count > 150:
                self.lbLog.Items.RemoveAt(150)
            if self.web:
                self.web.status(text_type(msg))
        except Exception:
            LOGGER.warning("Circuit Hub status failed:\n" + traceback.format_exc())

    def on_closed(self, sender, args):
        global DOC_CHANGED_HANDLER
        self.closed = True
        self.pending_external_action = None
        if getattr(self, "web", None):
            self.web.window.Close()
        self.save_current_settings()
        try:
            if DOC_CHANGED_HANDLER is not None:
                self.application.DocumentChanged -= DOC_CHANGED_HANDLER
                DOC_CHANGED_HANDLER = None
        except Exception:
            LOGGER.error("Document change unsubscribe failed:\n" + traceback.format_exc())

    def on_preview_key_down(self, sender, args):
        try:
            if isinstance(Keyboard.FocusedElement, Controls.TextBox):
                return
            if args.Key == Key.Z and (Keyboard.Modifiers & ModifierKeys.Control) == ModifierKeys.Control:
                args.Handled = True
                self.on_undo_last(None, None)
        except Exception:
            pass

    def queue_refresh_from_doc_changed(self):
        CACHE.dirty = True
        if not self.auto_refresh_enabled and not self.executing and not self.closed:
            self.log("Model changed. Refresh to see the latest circuits and equipment.")
        if (self.closed or self.executing or not self.auto_refresh_enabled
                or self.pending_external_action is not None):
            return
        self.run_direct("auto_refresh", lambda: self.render_cache(),
                        refresh=False, transaction=False)

    @api_callback
    def on_undo_last(self, sender, args):
        try:
            cmd_id = RevitCommandId.LookupPostableCommandId(PostableCommand.Undo)
            uidoc.Application.PostCommand(cmd_id)
            if self.auto_refresh_enabled:
                self.log("Undo requested. The list will refresh when Revit reports the document change.")
            else:
                self.log("Undo requested. Auto-refresh is OFF; click Refresh after Revit completes the undo if the tree is stale.")
        except Exception:
            show_error("Circuit Hub Undo Error", traceback.format_exc())

    def on_close(self, sender, args): self.Close()
    @api_callback
    def on_refresh(self, sender, args): self.refresh()
    def on_search_changed(self, sender, args):
        if self.closed or self.building:
            return
        if self.pending_external_action is None:
            self.run_direct("search", self.build_list, False, False)
        elif self.pending_external_action[0] != "search":
            self.search_pending = True

    def refresh(self):
        self.pending_select_tags = self.selected_tags()
        CACHE.build()
        self.render_cache()

    def render_cache(self):
        self.building = True
        self.populate_level_filter()
        self.populate_family_type_filters()
        self.sync_category_filter_ui()
        self.build_list()
        if self.web:
            self.web.update(CACHE.web_data())

    def make_text(self, text, bold=False, fg=None):
        tb = TextBlock()
        tb.Text = text
        tb.VerticalAlignment = VerticalAlignment.Center
        tb.Margin = Thickness(4, 0, 0, 0)
        if bold: tb.FontWeight = FontWeights.Bold
        if fg is not None: tb.Foreground = fg
        return tb

    def make_small_button(self, text, width, tag, handler):
        b = Button(); b.Content = text; b.Width = width; b.Height = 22; b.Margin = Thickness(0, 0, 4, 0); b.Tag = tag; b.Click += handler
        b.Padding = Thickness(0)
        b.MinHeight = 0
        b.ToolTip = ("Remove only this fixture link" if text == "-" else
                     "Add or reassign the Revit selection to this circuit")
        return b

    def style_item(self, item, tag, hover=False, invalid=False):
        try:
            item.Padding = Thickness(4, 2, 4, 2); item.Margin = Thickness(0, 1, 0, 1)
            item.Foreground = Brushes.Black
            if tag[0] == "panel": item.Background = Brushes.Gainsboro
            elif tag[0] == "unassigned_panel": item.Background = Brushes.LemonChiffon; item.Foreground = Brushes.DarkOrange
            elif tag[0] in ("circuit", "addrow"): item.Background = Brushes.AliceBlue
            elif tag[0] == "element": item.Background = Brushes.White; item.Foreground = Brushes.DimGray
            if invalid:
                item.Background = Brushes.MistyRose; item.Foreground = Brushes.DarkRed; item.FontWeight = FontWeights.Bold
            elif hover:
                item.Background = Brushes.LightGreen; item.Foreground = Brushes.Black; item.FontWeight = FontWeights.Bold
            else:
                item.FontWeight = FontWeights.Normal
        except Exception: pass

    def make_item(self, text, tag):
        item = ListBoxItem(); item.Tag = tag; self.style_item(item, tag)
        if tag[0] in ("panel", "circuit", "element"):
            item.ToolTip = u"{0}\nRevit ID: {1}".format(text, tag[1])
        sp = StackPanel(); sp.Orientation = Controls.Orientation.Horizontal
        if tag[0] == "circuit":
            sp.Children.Add(self.make_small_button("+", 26, tag, self.on_inline_add_to_circuit)); sp.Children.Add(self.make_text(text, True, None))
        elif tag[0] == "element":
            sp.Children.Add(self.make_small_button("-", 26, tag, self.on_inline_remove_fixture)); sp.Children.Add(self.make_text(text, False, Brushes.DimGray))
        elif tag[0] == "addrow":
            sp.Children.Add(self.make_small_button("+", 26, tag, self.on_inline_add_to_circuit)); sp.Children.Add(self.make_text(text, False, Brushes.DimGray))
        else:
            sp.Children.Add(self.make_text(text, True, None))
        item.Content = sp
        return item

    def build_list(self):
        self.building = True
        flt = (self.tbSearch.Text or "").strip().lower()
        if not self.pending_select_tags:
            self.pending_select_tags = self.selected_tags()
        self.lbItems.Items.Clear()
        groups = CACHE.grouped()
        panel_keys = [x for x in groups.keys() if x is not None]
        def panel_sort_key(x):
            if is_unassigned_panel_key(x):
                return (1, x[1].lower())
            return (0, get_panel_name(CACHE.panels.get(x)).lower())
        panel_keys.sort(key=panel_sort_key)
        if None in groups: panel_keys.append(None)
        active_level = self.level_filter or "<All Levels>"
        family_filter = self.family_filter or ALL_FAMILIES
        type_filter = self.type_filter or ALL_TYPES
        family_type_active = family_type_filter_active(family_filter, type_filter)
        row_count = 0; visible_panel_count = 0
        circuit_count = 0
        fixture_matches = set()
        if flt.isdigit():
            fixture_matches = set(element_id_value(c.Id) for c in CACHE.memberships.get(int(flt), []))
        for pid in panel_keys:
            is_unassigned = is_unassigned_panel_key(pid)
            # Unassigned groups have no family/type, so a family/type filter hides them.
            if family_type_active and (is_unassigned or pid is None):
                continue
            if family_type_active:
                pfamily, ptype = CACHE.family_type_of(pid)
                if not matches_family_type(pfamily, ptype, family_filter, type_filter):
                    continue
            if active_level != "<All Levels>":
                if is_unassigned:
                    if pid[1] != active_level:
                        continue
                elif pid is None:
                    if active_level != "<No Level>": continue
                elif panel_level_name(CACHE.panels.get(pid)) != active_level:
                    continue
            if is_unassigned:
                pname = unassigned_panel_label(pid)
            else:
                pname = get_panel_name(CACHE.panels.get(pid), "<Unassigned>") if pid is not None else "<Unassigned>"
            circuits = groups.get(pid, [])
            if not is_unassigned and not self.show_empty_panels and len(circuits) == 0:
                continue
            circuits.sort(key=circuit_sort_key)
            visible = []
            if is_unassigned or pid is None:
                pfamily = ptype = None
                panel_search_text = pname
            else:
                pfamily, ptype = CACHE.family_type_of(pid)
                panel_search_text = u"{0} {1} {2}".format(pname, pfamily, ptype)
            panel_match = not flt or flt in panel_search_text.lower() or flt == str(pid)
            for c in circuits:
                cid = element_id_value(c.Id)
                if panel_match or flt == str(cid) or cid in fixture_matches or flt in circuit_label(c).lower():
                    visible.append(c)
            if flt and not panel_match and not visible: continue
            visible_panel_count += 1
            circuit_count += len(visible)
            panel_is_open = (pid in self.expanded_panel_ids) or bool(flt)
            picon = "-" if panel_is_open else "+"
            panel_tag = ("unassigned_panel", pid) if is_unassigned else ("panel", pid)
            if pfamily is None:
                panel_text = "{0} PANEL  {1} ({2})".format(picon, pname, len(visible))
            else:
                panel_text = panel_row_text(picon, pname, len(visible), pfamily, ptype)
            self.lbItems.Items.Add(self.make_item(panel_text, panel_tag)); row_count += 1
            if panel_is_open:
                for c in visible:
                    cid = element_id_value(c.Id)
                    expanded = cid in self.expanded_circuit_ids or cid in fixture_matches
                    icon = "-" if expanded else "+"
                    self.lbItems.Items.Add(self.make_item("  {0} CIRCUIT  {1}".format(icon, circuit_label(c)), ("circuit", cid))); row_count += 1
                    if expanded:
                        for eid, label in CACHE.fixtures[cid]:
                            if cid in fixture_matches and str(eid) != flt:
                                continue
                            self.lbItems.Items.Add(self.make_item("      FIXTURE  {0}".format(label), ("element", eid, cid))); row_count += 1
                        self.lbItems.Items.Add(self.make_item("      Add selected fixture(s) from Revit view to this circuit", ("addrow", cid))); row_count += 1
        self.txtSummary.Text = ("{0} groups   |   {1} circuits".format(visible_panel_count, circuit_count)
                                if row_count else "No matches. Clear filters or show empty panels.")
        self.restore_pending_selection(); self.update_target_from_selection(); self.update_details()
        self.building = False
        self.log("Loaded {0} rows across {1} visible panel(s). Level filter: {2}. {3}.".format(
            row_count, visible_panel_count, active_level, self.family_type_filter_summary()))

    def selected_tags(self):
        tags = []
        for item in self.lbItems.SelectedItems:
            try:
                if item.Tag: tags.append(item.Tag)
            except Exception: pass
        return tags

    def selected_circuit_ids(self):
        ids = []
        for tag in self.selected_tags():
            if tag[0] == "circuit": ids.append(tag[1])
            elif tag[0] == "element": ids.append(tag[2])
        result = []
        for x in ids:
            if x not in result: result.append(x)
        return result

    def selected_element_ids(self):
        result = []
        for tag in self.selected_tags():
            if tag[0] == "element" and tag[1] not in result: result.append(tag[1])
        return result

    def selected_panel_id_from_tool(self):
        ids = self.selected_real_panel_ids()
        if len(ids) > 1:
            raise UserFacingError("Highlight only one destination panel.")
        return ids[0] if ids else None

    def restore_pending_selection(self):
        if not self.pending_select_tags: return
        wanted = set(self.pending_select_tags); self.pending_select_tags = []
        for item in self.lbItems.Items:
            if item.Tag in wanted:
                item.IsSelected = True
        if self.lbItems.SelectedItem is not None:
            self.lbItems.ScrollIntoView(self.lbItems.SelectedItem)

    def on_list_selection_changed(self, sender, args):
        if self.building: return
        self.update_target_from_selection(); self.update_details()

    def update_target_from_selection(self):
        for tag in self.selected_tags():
            if tag[0] == "circuit": self.target_circuit_id = tag[1]; return
            if tag[0] == "element": self.target_circuit_id = tag[2]; return
            if tag[0] == "addrow": self.target_circuit_id = tag[1]; return

    def target_circuit(self):
        if self.target_circuit_id is None:
            self.log("Click a circuit/fixture row first to set the TARGET circuit."); return None
        c = doc.GetElement(as_eid(self.target_circuit_id))
        if c is None: self.log("Target circuit no longer exists. Refresh.")
        return c

    def update_details(self):
        details = CACHE.circuit_details.get(self.target_circuit_id)
        if details is None:
            self.txtPanel.Text = "Target panel: -"; self.txtCircuit.Text = "Target circuit: -"; self.txtLoad.Text = "Target load: -"
        else:
            panel_name, number, load = details
            self.txtPanel.Text = "Target panel: " + panel_name
            self.txtCircuit.Text = "Target circuit: " + number
            self.txtLoad.Text = "Target load: " + load
        tags = [t for t in self.selected_tags() if t[0] in ("panel", "circuit", "element")]
        if not tags:
            self.txtSelectedSummary.Text = "No rows highlighted."
        elif len(tags) == 1:
            self.txtSelectedSummary.Text = "{0}  |  Revit ID {1}".format(tags[0][0].title(), tags[0][1])
        else:
            self.txtSelectedSummary.Text = "{0} panels, {1} circuits, {2} fixtures".format(
                *[sum(t[0] == kind for t in tags) for kind in ("panel", "circuit", "element")])

    @api_callback
    def on_list_double_click(self, sender, args): self.toggle_expand_selected()

    @api_callback
    def on_expand_selected(self, sender, args):
        for tag in self.selected_tags():
            if tag[0] == "panel": self.expanded_panel_ids.add(tag[1])
            elif tag[0] == "unassigned_panel": self.expanded_panel_ids.add(tag[1])
            elif tag[0] == "circuit": self.expanded_circuit_ids.add(tag[1])
            elif tag[0] == "element": self.expanded_circuit_ids.add(tag[2])
            elif tag[0] == "addrow": self.expanded_circuit_ids.add(tag[1])
        self.build_list()

    @api_callback
    def on_collapse_selected(self, sender, args):
        for tag in self.selected_tags():
            if tag[0] == "panel" and tag[1] in self.expanded_panel_ids: self.expanded_panel_ids.remove(tag[1])
            elif tag[0] == "unassigned_panel" and tag[1] in self.expanded_panel_ids: self.expanded_panel_ids.remove(tag[1])
            elif tag[0] == "circuit" and tag[1] in self.expanded_circuit_ids: self.expanded_circuit_ids.remove(tag[1])
            elif tag[0] == "element" and tag[2] in self.expanded_circuit_ids: self.expanded_circuit_ids.remove(tag[2])
            elif tag[0] == "addrow" and tag[1] in self.expanded_circuit_ids: self.expanded_circuit_ids.remove(tag[1])
        self.build_list()

    def toggle_expand_selected(self):
        changed = False
        for tag in self.selected_tags():
            if tag[0] == "panel" or tag[0] == "unassigned_panel":
                if tag[1] in self.expanded_panel_ids: self.expanded_panel_ids.remove(tag[1])
                else: self.expanded_panel_ids.add(tag[1])
                changed = True
            elif tag[0] == "circuit":
                if tag[1] in self.expanded_circuit_ids: self.expanded_circuit_ids.remove(tag[1])
                else: self.expanded_circuit_ids.add(tag[1])
                changed = True
        if changed: self.build_list()

    @api_callback
    def on_show_all_panels(self, sender, args):
        for pid in CACHE.grouped().keys(): self.expanded_panel_ids.add(pid)
        self.build_list()

    @api_callback
    def on_show_target_only(self, sender, args):
        if self.target_circuit_id is None: self.log("Click a target circuit first."); return
        if self.tbSearch.Text or self.level_filter != "<All Levels>" or family_type_filter_active(self.family_filter, self.type_filter):
            self.reset_filters()
        self.expanded_panel_ids.clear(); self.expanded_circuit_ids.clear()
        c = doc.GetElement(as_eid(self.target_circuit_id))
        if c:
            pid = panel_id_of(c)
            self.expanded_panel_ids.add(unassigned_key_for_circuit(c) if pid is None else pid)
            self.expanded_circuit_ids.add(self.target_circuit_id); self.pending_select_tags = [("circuit", self.target_circuit_id)]
        self.build_list()

    @api_callback
    def on_locate_revit_selection(self, sender, args):
        selected = self.current_revit_selection_ids(False)
        if not selected: self.log("Select equipment, circuits or fixtures in Revit first."); return
        tags = []
        for eid in selected:
            if eid in CACHE.panels:
                tags.append(("panel", eid))
            if eid in CACHE.circuit_details:
                tags.append(("circuit", eid))
            for c in find_circuits_containing(eid):
                tags.append(("element", eid, element_id_value(c.Id)))
        if not tags:
            self.log("No selected equipment or power circuit links found.")
            return
        self.reveal_tags(tags)
        self.log("Located {0} matching row(s) in the editor.".format(len(tags)))

    def reveal_tags(self, tags):
        self.reset_filters()
        self.expanded_panel_ids.clear()
        self.expanded_circuit_ids.clear()
        self.pending_select_tags = tags
        groups = CACHE.grouped()
        parents = dict((element_id_value(c.Id), pid) for pid, systems in groups.items() for c in systems)
        for tag in tags:
            if tag[0] == "panel":
                if not groups.get(tag[1]):
                    self.show_empty_panels = True
                self.expanded_panel_ids.add(tag[1])
            else:
                cid = tag[-1]
                self.expanded_panel_ids.add(parents[cid])
                if tag[0] == "element":
                    self.expanded_circuit_ids.add(cid)
        self.building = True
        self.sync_category_filter_ui()
        self.build_list()
        if set(tags) != set(self.selected_tags()):
            raise UserFacingError("Not all requested rows are available. Refresh and retry.")

    def on_copy_ids(self, sender, args):
        from System.Windows import Clipboard
        ids = sorted(set(t[1] for t in self.selected_tags() if t[0] in ("panel", "circuit", "element")))
        if not ids:
            self.log("Highlight real equipment, circuit or fixture rows first.")
            return
        try:
            Clipboard.SetText(", ".join(str(value) for value in ids))
            self.log("Copied {0} Revit ID(s).".format(len(ids)))
        except Exception as ex:
            show_warning("Copy IDs", text_type(ex))

    @api_callback
    def on_select_systems(self, sender, args):
        ids = self.selected_circuit_ids()
        if not ids or any(cid not in CACHE.circuit_details for cid in ids):
            raise UserFacingError("Highlight current circuit or fixture rows first.")
        uidoc.Selection.SetElementIds(id_list(ids))
        self.log("Selected {0} circuit object(s) in Revit.".format(len(ids)))

    def open_web(self):
        if self.web:
            self.web.window.Activate()
            return
        if self.output is None:
            self.log("Reopen Circuit Hub with pyRevit 7 to use Web explorer.")
            return
        try:
            from circuit_hub_web import Explorer
            explorer = Explorer(self.output, self)
            explorer.open(CACHE.web_data())
            self.web = explorer
        except Exception as ex:
            LOGGER.warning("Web explorer unavailable:\n" + traceback.format_exc())
            self.Show()
            self.log("Using the native editor. Web explorer unavailable: {0}".format(ex))

    @api_callback
    def on_web(self, sender, args):
        self.open_web()

    def queue_web_command(self, action, kind, ids, changes=None):
        if self.executing or self.pending_external_action is not None:
            self.log("Revit is busy. Wait for the current action to finish, then retry.")
            return
        name = "on_refresh" if action == "refresh" else "web_" + action
        self.run_direct(name, lambda: self.web_command(action, kind, ids, changes), False, False)

    def web_command(self, action, kind, ids, changes=None):
        if not self.web:
            return
        if action == "refresh":
            self.refresh()
            self.log("Explorer refreshed.")
            return
        if action == "locate":
            self.Show()
            self.Activate()
            self.on_locate_revit_selection(None, None)
            return
        index = {"panel": CACHE.panels, "circuit": CACHE.circuit_details,
                 "fixture": CACHE.memberships}
        if any(value not in index[kind] for value in ids):
            raise UserFacingError("These rows have changed. Refresh Circuit Hub and try again.")
        if action == "rename":
            parameter = panel_name_parameter if kind == "panel" else load_name_parameter
            proposals = []
            for eid, (old, new) in zip(ids, changes):
                if old == new:
                    continue
                if (parameter(doc.GetElement(as_eid(eid))).AsString() or "") != old:
                    raise UserFacingError("A name has changed. Refresh and review the new names.")
                proposals.append((eid, old, new))
            if kind == "panel":
                self.rename_panels([(eid, new) for eid, old, new in proposals])
            else:
                self.rename_loads(proposals)
            return
        if action in ("select", "show"):
            if kind == "circuit" and action == "show":
                ids = sorted(set(eid for cid in ids for eid, label in CACHE.fixtures[cid]))
            self.select_objects(ids, action == "show")
            return
        if action == "move":
            pid = self.pick_panel_id()
            if pid is not None:
                self.move_circuit_ids_to_panel(ids, pid, "Move circuits")
            else:
                self.log("Move cancelled.")
            return
        if ids:
            if kind == "fixture":
                tags = [("element", eid, element_id_value(c.Id))
                        for eid in ids for c in CACHE.memberships[eid]]
            else:
                tags = [(kind, value) for value in ids]
            self.reveal_tags(tags)
        self.workspaceTabs.SelectedIndex = 1 if kind == "panel" else 0
        self.Show()
        self.Activate()
        self.log("Review the highlighted rows in the editor.")

    # ---------------- Alt-drag/drop support ----------------
    def item_from_original_source(self, source):
        try:
            item = ItemsControl.ContainerFromElement(self.lbItems, source)
            if isinstance(item, ListBoxItem):
                return item
        except Exception:
            pass
        current = source
        for i in range(40):
            if current is None:
                return None
            if isinstance(current, ListBoxItem):
                return current
            try:
                parent = VisualTreeHelper.GetParent(current)
                if parent is not None:
                    current = parent
                    continue
            except Exception:
                pass
            try:
                current = current.Parent
                continue
            except Exception:
                pass
            try:
                current = current.TemplatedParent
                continue
            except Exception:
                return None
        return None

    def is_valid_drag_target(self, target_tag, dragged_tags):
        if not target_tag or not dragged_tags:
            return False
        has_circuit = any(t[0] == "circuit" for t in dragged_tags)
        has_fixture = any(t[0] == "element" for t in dragged_tags)
        if target_tag[0] == "panel" and has_circuit:
            return True
        if target_tag[0] == "circuit" and has_fixture:
            return True
        return False

    def clear_drag_highlight(self):
        try:
            if self.drag_hover_item is not None and self.drag_hover_item.Tag:
                self.style_item(self.drag_hover_item, self.drag_hover_item.Tag, False, False)
        except Exception:
            pass
        self.drag_hover_item = None

    def set_drag_highlight(self, item, valid):
        if item is self.drag_hover_item:
            return
        self.clear_drag_highlight()
        self.drag_hover_item = item
        try:
            if item is not None and item.Tag:
                self.style_item(item, item.Tag, valid, not valid)
        except Exception:
            pass

    def on_drag_over(self, sender, args):
        try:
            target_item = self.item_from_original_source(args.OriginalSource)
            valid = False
            if target_item is not None and target_item.Tag:
                valid = self.is_valid_drag_target(target_item.Tag, list(self.drag_tags))
                self.set_drag_highlight(target_item, valid)
            else:
                self.clear_drag_highlight()
            args.Effects = DragDropEffects.Move if valid else getattr(DragDropEffects, "None")
            args.Handled = True
        except Exception:
            self.clear_drag_highlight()

    def on_drag_leave(self, sender, args):
        self.clear_drag_highlight()

    def on_preview_mouse_left_button_down(self, sender, args):
        try:
            if not (Keyboard.IsKeyDown(Key.LeftAlt) or Keyboard.IsKeyDown(Key.RightAlt)):
                self.alt_drag_preserved_tags = []
                return
            item = self.item_from_original_source(args.OriginalSource)
            if item is None or not item.Tag:
                self.alt_drag_preserved_tags = []
                return
            if item.IsSelected:
                tags = self.selected_tags()
                movable = [t for t in tags if t[0] in ("circuit", "element")]
                if movable:
                    self.alt_drag_preserved_tags = movable
                    self.drag_tags = movable
                    args.Handled = True
                    self.log("Alt-drag armed with {0} highlighted row(s).".format(len(movable)))
            else:
                self.alt_drag_preserved_tags = []
        except Exception:
            self.alt_drag_preserved_tags = []

    def on_preview_mouse_move(self, sender, args):
        try:
            if Keyboard.IsKeyDown(Key.LeftAlt) or Keyboard.IsKeyDown(Key.RightAlt):
                if args.LeftButton == MouseButtonState.Pressed:
                    if self.alt_drag_preserved_tags:
                        movable = list(self.alt_drag_preserved_tags)
                    else:
                        movable = [t for t in self.selected_tags() if t[0] in ("circuit", "element")]
                    if movable:
                        self.drag_tags = movable
                        data = DataObject("CircuitHubRows", "move")
                        DragDrop.DoDragDrop(self.lbItems, data, DragDropEffects.Move)
                        self.alt_drag_preserved_tags = []
        except Exception:
            self.log("Drag start failed. Use the buttons instead.")

    def on_drop(self, sender, args):
        try:
            self.clear_drag_highlight()
            if not (Keyboard.IsKeyDown(Key.LeftAlt) or Keyboard.IsKeyDown(Key.RightAlt)):
                self.log("Hold Alt while dropping to move/reassign rows.")
                return
            target_item = self.item_from_original_source(args.OriginalSource)
            if target_item is None or not target_item.Tag:
                self.log("Drop directly onto a panel or circuit row while holding Alt.")
                return
            target = target_item.Tag
            dragged = list(self.drag_tags)
            self.drag_tags = []
            self.alt_drag_preserved_tags = []
            if not dragged:
                self.log("Nothing was dragged.")
                return
            self.process_drop(target, dragged)
        except Exception:
            show_error("Circuit Hub Drag Error", traceback.format_exc())

    @api_callback
    def process_drop(self, target, dragged):
        try:
            circuit_ids = [t[1] for t in dragged if t[0] == "circuit"]
            fixture_ids = [t[1] for t in dragged if t[0] == "element"]

            if target[0] == "panel" and circuit_ids:
                ignored = len(fixture_ids)
                if ignored:
                    self.log("Alt-drag to panel: moving circuit row(s), ignoring {0} fixture row(s).".format(ignored))
                self.move_circuit_ids_to_panel(circuit_ids, target[1], "Alt-drag Circuit Move")
                return

            if target[0] == "circuit" and fixture_ids:
                target_cid = target[1]
                ignored = len(circuit_ids)
                msg = "Reassign {0} dragged fixture row(s) to this circuit?".format(len(fixture_ids))
                if ignored:
                    msg += "\n\nNote: {0} dragged circuit row(s) will be ignored.".format(ignored)
                if str(MessageBox.Show(msg, "Alt-drag Fixture Reassign", MessageBoxButton.YesNo, MessageBoxImage.Warning)) != "Yes":
                    self.log("Alt-drag reassign cancelled.")
                    return
                def work():
                    target_circuit = doc.GetElement(as_eid(target_cid))
                    validate_phase_compatibility(target_circuit, fixture_ids)
                    removed = 0
                    added = 0
                    for eid in fixture_ids:
                        fixture = doc.GetElement(as_eid(eid))
                        if fixture is None:
                            continue
                        for old_circuit in find_circuits_containing(eid):
                            if element_id_value(old_circuit.Id) == target_cid:
                                continue
                            es_old = ElementSet(); es_old.Insert(fixture)
                            old_circuit.RemoveFromCircuit(es_old)
                            removed += 1
                        es_new = ElementSet(); es_new.Insert(fixture)
                        checked_add(target_circuit, es_new)
                        added += 1
                    return "Alt-drag reassigned {0} fixture row(s) to circuit {1}. Removed {2} old link(s).".format(added, circuit_number(target_circuit), removed)
                self.run_direct("alt_drag_reassign_fixtures", work, True)
                return

            self.log("Alt-drag supports circuit rows onto panel rows, or fixture rows onto circuit rows.")
        except Exception:
            show_error("Circuit Hub Drag Error", traceback.format_exc())

    # ---------------- ExternalEvent action engine ----------------
    def run_direct(self, name, work, refresh=True, transaction=True):
        if self.closed:
            return
        if self.executing:
            msg = run_transaction(name, work) if transaction else work()
            if refresh:
                self.refresh()
            if msg:
                self.log(msg)
            return
        try:
            if self.pending_external_action is not None:
                show_warning("Circuit Hub", "Another Circuit Hub action is already queued."); return
            self.pending_external_action = (name, work, refresh, transaction)
            result = self.external_event.Raise()
            if result not in (ExternalEventRequest.Accepted, ExternalEventRequest.Pending):
                raise UserFacingError("Revit could not queue the action: {0}".format(result))
            self.log("Queued: " + name)
        except Exception:
            self.pending_external_action = None; show_error("Circuit Hub Error", traceback.format_exc())

    def execute_pending_external_event(self, app):
        global uidoc
        action = self.pending_external_action; self.pending_external_action = None
        if action is None or self.closed: return
        name, work, refresh, use_transaction = action
        try:
            active = app.ActiveUIDocument
            if not self.document.IsValidObject:
                raise UserFacingError("The original project was closed. Close CircuitHub and reopen it in the desired project.")
            if active is None or not self.document.Equals(active.Document):
                raise UserFacingError("Switch back to the project where CircuitHub was opened, or close and reopen CircuitHub in this project.")
            uidoc = active
            self.executing = True
            if name != "on_refresh" and (CACHE.dirty or not self.document_change_subscribed):
                CACHE.build()
            msg = run_transaction(name, work) if use_transaction else work()
            if refresh: self.refresh()
            if getattr(self, "search_pending", False):
                self.search_pending = False
                self.build_list()
            if msg: self.log(msg)
        except OperationCanceledException:
            self.log("Cancelled: " + name)
        except UserFacingError as ex:
            show_warning("Circuit Hub", text_type(ex)); self.log("Blocked: " + name)
        except Exception as ex:
            clean_msg = clean_revit_validation_message(str(ex))
            if clean_msg: show_warning("Circuit Hub", clean_msg); self.log("Blocked by Revit validation: " + name); return
            err = traceback.format_exc(); print(err); show_error("Circuit Hub Error", err); self.log("FAILED: " + name)
        finally:
            self.executing = False
            self.building = False

    def pick_panel_id(self):
        names = []; lookup = {}
        for pid in sorted(CACHE.panels.keys(), key=lambda x: get_panel_name(CACHE.panels[x]).lower()):
            name = "{0} (id {1})".format(get_panel_name(CACHE.panels[pid]), pid)
            names.append(name); lookup[name] = pid
        if not names: self.log("No electrical equipment found."); return None
        picked = forms.SelectFromList.show(names, title="Select panel", button_name="Select", multiselect=False)
        return lookup.get(picked) if picked else None

    def choose_target_panel_id(self):
        pid = self.selected_panel_id_from_tool()
        if pid is not None: return pid, True
        picked = self.pick_panel_id(); return picked, False

    def current_revit_selection_ids(self, apply_filter=True, action_name="action"):
        if apply_filter: return self.filtered_revit_selection_ids(action_name, True)
        return [element_id_value(x) for x in list(uidoc.Selection.GetElementIds())]

    # ---------------- Button handlers ----------------
    def panels_for_rename(self, single=False):
        ids = sorted(set(tag[1] for tag in self.selected_tags()
                         if tag[0] == "panel" and tag[1] is not None))
        if not ids or (single and len(ids) != 1):
            raise UserFacingError(
                "Highlight {0} real PANEL row(s), not circuit, fixture, or unassigned rows. "
                "Enable Show empty panels if needed.".format("exactly one" if single else "one or more"))
        panels = [doc.GetElement(as_eid(pid)) for pid in ids]
        for panel in panels:
            panel_name_parameter(panel)
        return panels

    @api_callback
    def on_rename_panel(self, sender, args):
        panel = self.panels_for_rename(single=True)[0]
        current = panel_name_parameter(panel).AsString() or ""
        name = forms.ask_for_string(default=current, prompt="New Panel Name",
                                    title="Rename Panel")
        if name is None:
            self.log("Panel rename cancelled.")
            return
        self.rename_panels([(element_id_value(panel.Id), name)])

    @api_callback
    def on_bulk_rename_panels(self, sender, args):
        panels = self.panels_for_rename()
        proposals = []
        for panel in panels:
            current = panel_name_parameter(panel).AsString() or ""
            name = bulk_panel_name(current, self.tbPanelFind.Text or "",
                                   self.tbPanelReplace.Text or "",
                                   self.tbPanelPrefix.Text or "",
                                   self.tbPanelSuffix.Text or "")
            proposals.append((element_id_value(panel.Id), name))
        self.rename_panels(proposals)

    def rename_panels(self, proposals):
        names = {}
        for panel in CACHE.panels.values():
            param = panel.get_Parameter(BuiltInParameter.RBS_ELEC_PANEL_NAME)
            if param is not None and param.StorageType == StorageType.String:
                names[element_id_value(panel.Id)] = param.AsString() or ""
        try:
            changes = panel_rename_plan(names, proposals)
        except ValueError as ex:
            raise UserFacingError(text_type(ex))
        if not changes:
            self.log("Panel names are unchanged. No transaction was created.")
            return
        preview = "\n".join("{0} (id {1}) -> {2}".format(old or "<blank>", pid, new)
                            for pid, old, new in changes)
        if not forms.alert(
                "Rename {0} panel(s)?\nExpand the details to review all old and new names.\n"
                "All changes use one undoable transaction.".format(len(changes)),
                title="Confirm Panel Rename", expanded=preview, yes=True, no=True, ok=False):
            self.log("Panel rename cancelled.")
            return

        def work():
            parameters = [(panel_name_parameter(doc.GetElement(as_eid(pid))), old, new)
                          for pid, old, new in changes]
            for param, old, new in parameters:
                if (param.AsString() or "") != old:
                    raise UserFacingError("A panel name changed after preview. Refresh and retry.")
            with closing(batch_rows(parameters, "Renaming panels")) as rows:
                for param, old, new in rows:
                    if not param.Set(new) or param.AsString() != new:
                        raise UserFacingError(
                            "Revit refused Panel Name '{0}'. The rename action was rolled back.".format(new))
            return "Renamed {0} panel(s).".format(len(changes))
        self.run_direct("Rename Panels", work, True)

    @api_callback
    def on_inline_remove_fixture(self, sender, args):
        tag = sender.Tag
        if tag and tag[0] == "element":
            self.remove_fixture_rows([tag], "inline_remove_fixture")

    @api_callback
    def on_inline_add_to_circuit(self, sender, args):
        tag = sender.Tag
        if tag[0] == "circuit": cid = tag[1]
        elif tag[0] == "addrow": cid = tag[1]
        else: return
        self.add_or_reassign_selection_to_circuit(cid, "inline_add_to_circuit")

    def add_or_reassign_selection_to_circuit(self, target_cid, transaction_name):
        selected_ids = self.current_revit_selection_ids(True, "add/reassign selected fixture(s) to circuit")
        if target_cid not in CACHE.circuit_details:
            raise UserFacingError("This target circuit is no longer available. Refresh and retry.")
        selected_ids = [eid for eid in selected_ids if not any(
            element_id_value(c.Id) == target_cid for c in find_circuits_containing(eid))]
        if not selected_ids:
            self.log("All selected fixtures are already on this circuit.")
            return
        existing = elements_with_existing_circuits(selected_ids)
        if not forms.alert("Connect {0} fixture(s) to circuit ID {1}? Existing power links for "
                           "these fixtures will be removed.".format(len(selected_ids), target_cid),
                           expanded=describe_existing_memberships(existing) if existing else None,
                           yes=True, no=True, ok=False):
            self.log("Connection cancelled.")
            return
        def work():
            target_circuit = doc.GetElement(as_eid(target_cid)); validate_phase_compatibility(target_circuit, selected_ids)
            removed = 0; added = 0
            with closing(batch_rows(selected_ids, "Connecting fixtures")) as rows:
                for eid in rows:
                    fixture = doc.GetElement(as_eid(eid))
                    if fixture is None:
                        raise UserFacingError("A fixture was removed. Refresh and retry.")
                    elements = ElementSet()
                    elements.Insert(fixture)
                    for old_circuit in find_circuits_containing(eid):
                        old_circuit.RemoveFromCircuit(elements)
                        removed += 1
                    checked_add(target_circuit, elements)
                    added += 1
            self.target_circuit_id = target_cid
            return "Added/reassigned {0} selected fixture(s) to circuit {1}. Removed {2} old link(s).".format(added, circuit_number(target_circuit), removed)
        self.run_direct(transaction_name, work, True)

    def remove_fixture_ids_from_circuits(self, fixture_ids, transaction_name):
        tags = [("element", eid, element_id_value(c.Id)) for eid in fixture_ids
                for c in find_circuits_containing(eid)]
        self.remove_fixture_rows(tags, transaction_name)

    def remove_fixture_rows(self, tags, transaction_name):
        links = sorted(set((tag[1], tag[2]) for tag in tags if tag[0] == "element"))
        if not links:
            self.log("The selection has no matching power circuit links.")
            return
        if not forms.alert("Disconnect {0} fixture-circuit link(s)?".format(len(links)),
                           expanded="\n".join("Fixture {0} - circuit {1}".format(*link) for link in links),
                           yes=True, no=True, ok=False):
            self.log("Removal cancelled.")
            return
        def work():
            with closing(batch_rows(links, "Disconnecting fixtures")) as rows:
                for eid, cid in rows:
                    fixture = doc.GetElement(as_eid(eid))
                    circuit = doc.GetElement(as_eid(cid))
                    if fixture is None or circuit is None:
                        raise UserFacingError("A highlighted fixture or circuit no longer exists. Refresh and retry.")
                    if cid not in [element_id_value(c.Id) for c in find_circuits_containing(eid)]:
                        raise UserFacingError("A highlighted fixture is no longer on its displayed circuit. Refresh and retry.")
                    elements = ElementSet()
                    elements.Insert(fixture)
                    circuit.RemoveFromCircuit(elements)
            return "Removed {0} fixture-circuit link(s).".format(len(links))
        self.run_direct(transaction_name, work, True)

    @api_callback
    def on_remove_revit_selection_from_all_circuits(self, sender, args):
        selected_ids = self.current_revit_selection_ids(True, "remove selected fixture(s) from all circuits")
        self.remove_fixture_ids_from_circuits(selected_ids, "remove_selection_from_all_circuits")

    def selected_real_panel_ids(self):
        result = []
        for tag in self.selected_tags():
            if tag and tag[0] == "panel" and tag[1] is not None and tag[1] not in result:
                result.append(tag[1])
        return result

    def panel_ids_for_selection(self):
        pids = self.selected_real_panel_ids()
        if not pids:
            raise UserFacingError("Highlight one or more real PANEL rows first. Unassigned groups are not panels.")
        existing = [pid for pid in pids if doc.GetElement(as_eid(pid)) is not None]
        if not existing:
            raise UserFacingError("The highlighted panel(s) no longer exist. Refresh and retry.")
        return existing

    def panel_selection_label(self, pids):
        names = [get_panel_name(doc.GetElement(as_eid(pid))) for pid in pids]
        shown = ", ".join(names[:5])
        return shown + (" (+{0} more)".format(len(names) - 5) if len(names) > 5 else "")

    @api_callback
    def on_select_panels_in_model(self, sender, args):
        pids = self.panel_ids_for_selection()
        uidoc.Selection.SetElementIds(id_list(pids))
        self.log("Selected {0} panel(s) in Revit: {1}. Edit them in the Properties palette (the view was not changed).".format(
            len(pids), self.panel_selection_label(pids)))

    @api_callback
    def on_show_panels_in_view(self, sender, args):
        pids = self.panel_ids_for_selection()
        ids = id_list(pids)
        uidoc.Selection.SetElementIds(ids)
        try:
            uidoc.ShowElements(ids)
        except Exception as ex:
            self.log("Selected {0} panel(s), but Revit could not show them: {1}".format(len(pids), ex)); return
        self.log("Showing {0} panel(s) in Revit: {1}.".format(len(pids), self.panel_selection_label(pids)))

    @api_callback
    def on_select_rows_in_view(self, sender, args):
        values = set(self.selected_real_panel_ids() + self.selected_element_ids())
        for kind, cid in [t for t in self.selected_tags() if t[0] == "circuit"]:
            if cid not in CACHE.fixtures:
                raise UserFacingError("Circuit is no longer available. Refresh and retry.")
            values.update(eid for eid, label in CACHE.fixtures[cid])
        self.select_objects(sorted(values), True)

    def select_objects(self, values, show):
        if not values:
            self.log("No objects to select. Highlight a panel, fixture or populated circuit.")
            return
        if any(doc.GetElement(as_eid(value)) is None for value in values):
            raise UserFacingError("Some highlighted elements no longer exist. Refresh and retry.")
        ids = id_list(values)
        uidoc.Selection.SetElementIds(ids)
        if show:
            try:
                uidoc.ShowElements(ids)
            except Exception as ex:
                self.log("Selected {0} object(s), but Revit could not show them: {1}".format(len(values), ex))
                return
        self.log("Selected {0} object(s) in Revit.".format(len(values)))

    def move_circuit_ids_to_panel(self, circuit_ids, panel_id_value, title, note=""):
        unique = []
        for cid in circuit_ids:
            if cid not in unique: unique.append(cid)
        panel = doc.GetElement(as_eid(panel_id_value)); panel_name = get_panel_name(panel, "<selected panel>") if panel else "<selected panel>"
        to_move = []; already = []
        for cid in unique:
            c = doc.GetElement(as_eid(cid))
            if c is None: continue
            if circuit_is_on_panel(c, panel_id_value): already.append(cid)
            else: to_move.append(cid)
        if not to_move: show_warning("Circuit Hub", "All selected circuit(s) are already on panel: {0}.".format(panel_name)); return
        msg = "Move {0} circuit(s) to panel {1} (ID {2})?".format(len(to_move), panel_name, panel_id_value)
        if note: msg += "\n\n" + note
        if already: msg += "\n\nSkipped because already on target panel: {0}".format(len(already))
        preview = "\n".join("{0} | {1} | {2} (ID {3})".format(
            *(CACHE.circuit_details[cid] + (cid,))) for cid in to_move)
        if not forms.alert(msg, title=title, expanded=preview, yes=True, no=True, ok=False):
            self.log("Move cancelled.")
            return
        def work():
            panel = doc.GetElement(as_eid(panel_id_value))
            if panel is None: raise UserFacingError("Selected panel no longer exists.")
            with closing(batch_rows(to_move, "Moving circuits")) as rows:
                for cid in rows:
                    c = doc.GetElement(as_eid(cid))
                    if c is None:
                        raise UserFacingError("A circuit was removed. Refresh and retry.")
                    c.SelectPanel(panel)
            self.target_circuit_id = to_move[-1]
            return "Moved {0} circuit(s) to panel {1}. Skipped {2} already on target.".format(len(to_move), get_panel_name(panel), len(already))
        self.run_direct("move_circuits_to_panel", work, True)

    @api_callback
    def on_move_selected_circuits(self, sender, args):
        circuit_ids = self.selected_circuit_ids()
        if not circuit_ids: self.log("Highlight one or more circuit rows first."); return
        pid = self.pick_panel_id()
        if pid is None: return
        self.move_circuit_ids_to_panel(circuit_ids, pid, "Move Highlighted Circuits")

    @api_callback
    def on_remove_selected_fixture_rows(self, sender, args):
        eids = self.selected_element_ids()
        if not eids: self.log("Highlight one or more fixture rows first."); return
        self.remove_fixture_rows(self.selected_tags(), "remove_highlighted_fixture_rows")

    @api_callback
    def on_rename_load(self, sender, args):
        c = self.target_circuit()
        if c is None:
            return
        old = load_name_parameter(c).AsString() or ""
        new = forms.ask_for_string(default=old, prompt="New Load Name", title="Rename Load")
        if new is None:
            self.log("Load rename cancelled.")
            return
        self.rename_loads([(element_id_value(c.Id), old, new)])

    @api_callback
    def on_bulk_rename_loads(self, sender, args):
        ids = self.selected_circuit_ids()
        if not ids:
            raise UserFacingError("Highlight circuit or fixture rows to rename their loads.")
        rows = [(cid, load_name_parameter(doc.GetElement(as_eid(cid))).AsString() or "")
                for cid in ids]
        mode = forms.CommandSwitchWindow.show(
            ["Find and replace", "Add prefix", "Add suffix", "Set same name"],
            message="Edit Load Name on {0} circuit(s)".format(len(rows)))
        if not mode:
            self.log("Load rename cancelled.")
            return
        find = ""
        prompt = "New Load Name" if mode == "Set same name" else mode
        if mode == "Find and replace":
            find = forms.ask_for_string(prompt="Find (literal, case-sensitive)", title=mode)
            if find is None:
                self.log("Load rename cancelled.")
                return
            if not find:
                raise UserFacingError("Enter text to find.")
            prompt = "Replace with (blank removes matches)"
        value = forms.ask_for_string(prompt=prompt, title="Rename Loads")
        if value is None:
            self.log("Load rename cancelled.")
            return
        proposals = []
        for cid, old in rows:
            if mode == "Find and replace":
                new = old.replace(find, value)
            elif mode == "Add prefix":
                new = value + old
            elif mode == "Add suffix":
                new = old + value
            else:
                new = value
            proposals.append((cid, old, new))
        self.rename_loads(proposals)

    def rename_loads(self, proposals):
        try:
            changes = load_rename_plan(proposals)
        except ValueError as ex:
            raise UserFacingError(text_type(ex))
        if not changes:
            self.log("Load names are unchanged. No transaction was created.")
            return
        preview = u"\n".join(u"Circuit id {0}: {1} -> {2}".format(cid, old or "<blank>", new)
                             for cid, old, new in changes)
        if not forms.alert(
                "Rename {0} circuit load(s) in one Undo step?\n"
                "Expand the details to review all changes.".format(len(changes)),
                title="Confirm Load Rename", expanded=preview, yes=True, no=True, ok=False):
            self.log("Load rename cancelled.")
            return

        def work():
            if len(changes) == 1:
                apply_load_renames(changes)
            else:
                with forms.ProgressBar(title="Renaming loads {value}/{max_value}",
                                       cancellable=True) as progress:
                    apply_load_renames(changes, progress)
            return "Renamed {0} circuit load(s).".format(len(changes))
        self.run_direct("Rename Loads", work, True)

    @api_callback
    def on_move_target_panel(self, sender, args):
        c = self.target_circuit()
        if c is None: return
        pid = self.pick_panel_id()
        if pid is None: return
        self.move_circuit_ids_to_panel([element_id_value(c.Id)], pid, "Move Target Circuit")

    @api_callback
    def on_pick_panel_in_view_for_selected_fixture_circuits(self, sender, args):
        """Move circuits found from selected Revit fixtures to a panel picked in the model view."""
        selected_ids = self.current_revit_selection_ids(True, "move selected fixture circuits to picked panel")
        circuit_ids = []
        uncircuited_ids = []
        for eid in selected_ids:
            circuits = find_circuits_containing(eid)
            if circuits:
                for c in circuits:
                    cid = element_id_value(c.Id)
                    if cid not in circuit_ids:
                        circuit_ids.append(cid)
            else:
                uncircuited_ids.append(eid)
        if not circuit_ids:
            show_warning("Circuit Hub", "None of the allowed selected elements are currently on circuits. No circuits were moved.")
            self.log("Blocked: no existing circuits found in filtered Revit selection.")
            return

        def work_no_tx():
            self.Hide()
            try:
                picked = uidoc.Selection.PickObject(ObjectType.Element, ElectricalEquipmentSelectionFilter(), "Pick the panel to move the selected fixture circuit(s) to")
            finally:
                if not self.closed:
                    self.Show()
            if picked is None:
                return "Panel pick cancelled."
            panel = doc.GetElement(picked.ElementId)
            if panel is None:
                raise UserFacingError("The picked panel could not be resolved.")
            panel_id_value = element_id_value(panel.Id)
            panel_name = get_panel_name(panel, "<picked panel>")
            to_move = []
            already = []
            for cid in circuit_ids:
                c = doc.GetElement(as_eid(cid))
                if c is None:
                    continue
                if circuit_is_on_panel(c, panel_id_value):
                    already.append(cid)
                else:
                    to_move.append(cid)
            if not to_move:
                return "All selected fixture circuit(s) are already assigned to picked panel {0}. Skipped {1} selected item(s) with no existing circuit.".format(panel_name, len(uncircuited_ids))
            msg = (
                "Move selected fixture circuit(s) to picked panel: {0}\n\n"
                "This is the view-pick version of 'Move selected fixture circuits to panel'.\n"
                "It moves existing circuits only. It does not remove/reapply individual fixtures.\n\n"
                "Existing circuits to move: {1}\n"
                "Already on picked panel, skipped: {2}\n"
                "Selected elements with no existing circuit, skipped: {3}\n\n"
                "Proceed?"
            ).format(panel_name, len(to_move), len(already), len(uncircuited_ids))
            if str(MessageBox.Show(msg, "Move Selected Fixture Circuits To Picked Panel", MessageBoxButton.YesNo, MessageBoxImage.Warning)) != "Yes":
                return "Move to picked panel cancelled."
            def tx_work():
                moved = 0
                skipped_now = 0
                for cid in to_move:
                    c = doc.GetElement(as_eid(cid))
                    if c is None:
                        continue
                    if circuit_is_on_panel(c, panel_id_value):
                        skipped_now += 1
                        continue
                    c.SelectPanel(panel)
                    moved += 1
                    self.target_circuit_id = cid
                return "Moved {0} existing circuit(s) to picked panel {1}. Skipped {2} already on target and {3} selected item(s) with no existing circuit.".format(moved, panel_name, len(already) + skipped_now, len(uncircuited_ids))
            return run_transaction("move_selected_fixture_circuits_to_picked_panel", tx_work)
        self.run_direct("pick_panel_in_view_for_selected_fixture_circuits", work_no_tx, True, transaction=False)

    @api_callback
    def on_add_revit_selection(self, sender, args):
        target = self.target_circuit()
        if target is None: return
        selected_ids = self.current_revit_selection_ids(True, "add to circuit")
        target_cid = element_id_value(target.Id)
        def work():
            c = doc.GetElement(as_eid(target_cid)); validate_phase_compatibility(c, selected_ids)
            existing = elements_with_existing_circuits(selected_ids)
            if existing: raise UserFacingError("Add is only for uncircuited fixtures. Use Reassign for fixtures already on circuits.\n" + describe_existing_memberships(existing))
            es, count = element_set_from_ids(selected_ids)
            if count == 0: raise UserFacingError("No valid Revit-selected elements found.")
            checked_add(c, es)
            return "Added {0} uncircuited selected fixture(s) to target circuit {1}.".format(count, circuit_number(c))
        self.run_direct("add_uncircuited_revit_selection", work, True)

    @api_callback
    def on_reassign_revit_selection(self, sender, args):
        target = self.target_circuit()
        if target is None: return
        self.add_or_reassign_selection_to_circuit(element_id_value(target.Id), "reassign_revit_selection")

    @api_callback
    def on_move_existing_circuits_to_panel(self, sender, args):
        selected_ids = self.current_revit_selection_ids(True, "move existing circuits to panel")
        panel_id_value, used_tool_panel = self.choose_target_panel_id()
        if panel_id_value is None: return
        selected_existing_circuit_ids = []
        uncircuited_ids = []
        for eid in selected_ids:
            circuits = find_circuits_containing(eid)
            if circuits:
                for c in circuits:
                    cid = element_id_value(c.Id)
                    if cid not in selected_existing_circuit_ids: selected_existing_circuit_ids.append(cid)
            else: uncircuited_ids.append(eid)
        if not selected_existing_circuit_ids:
            show_warning("Circuit Hub", "None of the allowed selected elements are currently on circuits. No circuits were moved."); return
        source_text = "highlighted panel row" if used_tool_panel else "panel picker"
        note = "Destination from {0}. Skipping {1} uncircuited element(s).".format(source_text, len(uncircuited_ids))
        self.move_circuit_ids_to_panel(selected_existing_circuit_ids, panel_id_value, "Move Existing Circuits To Panel", note)

    @api_callback
    def on_remove_revit_selection(self, sender, args):
        target = self.target_circuit()
        if target is None: return
        selected_ids = self.current_revit_selection_ids(True, "remove from target circuit")
        target_cid = element_id_value(target.Id)
        members = set(eid for eid, label in CACHE.fixtures[target_cid])
        self.remove_fixture_rows([("element", eid, target_cid) for eid in selected_ids if eid in members],
                                 "remove_revit_selection_from_target")

    @api_callback
    def on_create_circuit(self, sender, args):
        selected_ids = self.current_revit_selection_ids(True, "new circuit")
        target_panel_id = self.selected_panel_id_from_tool()
        target_panel_name = None
        if target_panel_id is not None:
            panel = doc.GetElement(as_eid(target_panel_id)); target_panel_name = get_panel_name(panel, "<selected panel>") if panel else "<selected panel>"
        existing = elements_with_existing_circuits(selected_ids)
        remove_existing = False
        if existing:
            msg = "One or more selected fixtures already has a circuit. Remove from existing circuit(s) and create a new circuit?"
            if target_panel_name: msg += "\n\nThe new circuit will be assigned to panel: {0}".format(target_panel_name)
            msg += "\n\n" + describe_existing_memberships(existing)
            if str(MessageBox.Show(msg, "Create New Circuit", MessageBoxButton.YesNo, MessageBoxImage.Warning)) != "Yes": return
            remove_existing = True
        def work():
            removed = 0
            if remove_existing:
                for eid, circuits in existing:
                    fixture = doc.GetElement(as_eid(eid))
                    if fixture is None: continue
                    for old_circuit in circuits:
                        es_old = ElementSet(); es_old.Insert(fixture); old_circuit.RemoveFromCircuit(es_old); removed += 1
            c = ElectricalSystem.Create(doc, id_list(selected_ids), ElectricalSystemType.PowerCircuit)
            assigned = None
            if target_panel_id is not None:
                panel = doc.GetElement(as_eid(target_panel_id))
                if panel is None: raise UserFacingError("The highlighted target panel no longer exists.")
                c.SelectPanel(panel); assigned = get_panel_name(panel)
            self.target_circuit_id = element_id_value(c.Id)
            if assigned:
                return "Created circuit {0} with {1} selected element(s), assigned to panel {2}. Removed {3} old link(s).".format(circuit_number(c), len(selected_ids), assigned, removed)
            return "Created circuit {0} with {1} selected element(s). Removed {2} old link(s).".format(circuit_number(c), len(selected_ids), removed)
        self.run_direct("create_circuit", work, True)

    @api_callback
    def on_create_schedule(self, sender, args):
        pid = self.pick_panel_id()
        if pid is None: return
        def work():
            view = PanelScheduleView.CreateInstanceView(doc, as_eid(pid))
            return "Created panel schedule: {0}".format(safe_name(view))
        self.run_direct("create_schedule", work, False)


def on_revit_document_changed(sender, args):
    try:
        if APP is not None and not APP.closed and APP.document.Equals(args.GetDocument()):
            APP.queue_refresh_from_doc_changed()
    except Exception: print(traceback.format_exc())


def main():
    global APP, DOC_CHANGED_HANDLER
    if doc is None or doc.IsFamilyDocument:
        MessageBox.Show("Open a Revit project document before running Circuit Hub.", "Circuit Hub", MessageBoxButton.OK, MessageBoxImage.Warning); return
    if APP is not None and not APP.closed:
        APP.Close()
    APP = CircuitHub()
    try:
        DOC_CHANGED_HANDLER = on_revit_document_changed
        uidoc.Application.Application.DocumentChanged += DOC_CHANGED_HANDLER
        APP.document_change_subscribed = True
        APP.log("Document change listener active. Auto-refresh is controlled by the toolbar checkbox.")
    except Exception:
        APP.log("Auto-refresh subscription failed; use Refresh manually if needed.")
    import pyrevit
    if int(getattr(pyrevit, "VERSION_MAJOR", 0)) >= 7:
        APP.output = script.get_output()
        APP.open_web()
    else:
        APP.btnWeb.IsEnabled = False
        APP.Show()

if __name__ == "__main__":
    main()
