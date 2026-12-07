PARAMETER BROWSER 2.3 (modeless WPF window, read-only)

Files:
- script.py                        window + ExternalEvent handler (all Revit access)
- UI.xaml                          window layout (handler names must match script.py methods)
- lib/parameter_browser_logic.py   Revit-free logic, unit tested in tests/test_parameter_browser.py
                                   (must stay identical to the WebView bundle's copy)
- lib/picked_spaces_logic.py       Revit-free logic for the Picked Spaces tab and Excel export

How it works:
- __persistentengine__ = True (and engine: persistent in bundle.yaml) keeps the handlers alive.
- The window opens with only the project's level names loaded. All Space/Room and content-element
  reads run on demand through IExternalEventHandler.Execute via ExternalEvent.Raise().
- Source, scope, level, search and column order work on cached plain-Python data
  (System.Data.DataTable + DataView.RowFilter).
- Refresh Selected reads the active source (Spaces or Rooms) and selected scope. Level scans use
  ElementLevelFilter; Current view scans use the active view's collector. Related content elements
  are prefiltered by one multicategory and bounding-box filter around the refreshed spaces/rooms,
  plus elements previously assigned to those spaces so moved elements can be rechecked. A 1-foot
  bounding-box margin catches nearby hosted content. Cached rows outside a refreshed level remain.
- Refresh All re-reads both Spaces and Rooms, all content categories, and whole-project unassigned
  results. Use it to restore a complete snapshot after broad changes or when switching projects.
- Scan Unassigned separately scans content elements in the whole project; Refresh Selected does not
  update this whole-project result. The UI indicates when unassigned data is stale/unscanned.
- Parameter names are gathered from the first 20 spaces/rooms in a scan to avoid walking every
  parameter on every element. Selected values load on demand for the cached records.
- Select/Show only run when the project read is active; Refresh All loads the currently active project.
- Clicking the ribbon button again closes the old window and opens a fresh one.
- Contents: family instances of Lighting/Electrical Fixtures, Electrical Equipment, Lighting/Fire
  Alarm/Communication/Data/Security/Nurse Call Devices. Association uses FamilyInstance.get_Space(phase) /
  get_Room(phase) with explicit phases. The phase-less .Space/.Room properties are not used.
- "Not in any Space/Room" is a whole-project result and can include ceiling devices above spatial
  boundaries. Categories... only changes which categories are displayed.
- "Count: <category>" columns show the cached content counts for each spatial element.
- Not included in the Browse tab: linear elements (conduit, tray, duct, pipe), elements in linked
  models (see Picked Spaces), and Rooms that live in a linked model.
- Settings: %APPDATA%\pyRevit\ParameterBrowser.settings.json

Picked Spaces tab (read-only, no transactions):
- Pick Spaces... hides the window and runs PickObjects with the current visible set preselected:
  drag a box or click Spaces, Finish to accept. Esc keeps the previous set. Spaces outside the active
  view stay in the set. Add Revit Selection adds Spaces already selected in Revit.
  Spaces must be pickable in the view (Visibility/Graphics: Spaces > Interior or Reference on).
- Counts modelled family instances only (one instance = 1), in Electrical/Lighting/low-voltage
  device categories plus Generic Models and Specialty Equipment.
- Host fixtures: FamilyInstance.get_Space(phase) using the picked Spaces' phases. Fixtures that land
  within 1 ft of a picked Space but in no Space are flagged "outside" and not counted.
- Linked fixtures (Linked Models... to choose links): calculation point, else location point,
  transformed by the link's total transform and tested with Space.IsPointInSpace against all host
  Spaces. Exactly one picked Space = counted; several Spaces = ambiguous; none near a picked Space =
  outside; demolished or no point = flagged. Flagged rows are listed but never counted.
  Unloaded links are reported as unavailable.
- Host and linked filters (categories + text matched on category/family/type/mark) apply to the
  cached result instantly; Rescan re-reads the model. "Highlighted only" limits totals to the
  highlighted Spaces.
- In Summary and Instances, use Columns... to show or hide built-in fields and add Revit
  parameters from the filtered scan. Search for "Instance: " or "Type: " in the picker. Each
  tab remembers its choices independently. An instance without the parameter shows a blank;
  Summary shows "Varies" when counted instances in a category/family/type group disagree
  (including blank versus filled). Text columns start auto-sized, and manual widths stay
  in place as you switch tabs or Spaces in the same window.
- The last column layout is restored when the browser reopens. Use Column Presets... to save,
  load or delete named layouts for both tabs together. Presets store visible fields, not widths,
  filters or picked Spaces. Loading a preset makes it the last-used layout.
- Export to Excel writes Summary, Per Space, Instances and Settings sheets with pyRevit's bundled
  xlsxwriter. The Summary and Instances tables export only their visible columns; the overall
  totals, Per Space and Settings are unaffected by column choices.
