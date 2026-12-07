# Custom pyRevit Buttons

This repository is a starter workspace for writing custom pyRevit buttons. The
button scripts are in `CustomPyRevit.extension`; edit them in VS Code or
Codespaces, then load and test them in Revit on Windows.

> A Codespace is useful for editing and reviewing Python, but it cannot run
> Revit or the pyRevit/Revit API. Run and verify model-changing commands in a
> Revit installation.

## Included buttons

### Room Regions (Stage 1)

`Room Regions` (**ETC PyTools > Spaces > Room Regions**) creates one view-specific
filled region per ticked host Space, host Room or linked Room, using one selected
filled-region type in the active plan. The modeless window has source and link
choices, search, sortable columns, visible-row All/None/Invert and Shift-click
range ticking. Highlight several rows and click one of their checkboxes to tick
or untick all highlighted visible rows; a checkbox outside that selection affects
only its own row. It remembers its settings with pyRevit's configuration helper.
Link instances are listed separately, and linked boundaries are transformed
into the host model. Default filters are the active view's level and phase; linked
levels match by transformed elevation within 1 mm, and linked phases use Revit's
host-to-link phase map. Sources with an unreadable or unmapped phase are hidden
while **Follow view phase** is on. **Show all levels** only changes the list:
creation still skips sources outside the active view's level.

Stage 1 supports floor, ceiling, area and engineering plans with a generating level;
other views and templates are blocked. The window shows the project and view from
the last refresh. After switching either, click **Refresh active view**; a stale
request is rejected. Re-clicking the ribbon button should activate the existing
window. **Opening and Refresh read metadata only: no Rooms, Spaces or linked-model
contents are scanned.** In the **Sources** tab, choose host source categories and/or
specific link instances, then click **Load selected sources**. Only those sources
are scanned. New configurations select no links; saved link choices can be
restored, but never trigger automatic scanning. Changing source/link choices
requires another explicit load. Refresh clears the list; loading resets ticks.
**Sources** is a navigation tab, not a creation action; the explicit
**Create filled regions** button creates one region per ticked visible source.

The boundary options are Finish, Center, Core Boundary and Core Center, with
optional islands and collinear simplification. Lines and horizontal arcs are
reconstructed on the view level; other curves are tessellated when possible, and
unbounded non-cyclic curves are rejected. Short segments and small gaps can be
repaired, and rejected islands or other smaller loops can be omitted. If Revit
rejects the full boundary, the tool can fall back to the largest
outer loop or a tessellated outer loop. These repairs and fallbacks are reported in
the run log and can change the outline: **inspect warnings and the resulting
regions rather than assuming exact geometry**.

**Safety and limitations:**

- Confirm before creating. Stage 1 does **not** track, detect, replace or sync
  existing regions. Running it again can create overlapping duplicates.
- Explicit source loading and creation show cancellable progress. Cancelling loading
  keeps the previous list. Cancelling creation keeps
  completed regions and reports the rest as skipped; Undo removes the completed
  regions together. A failed region is reported without normally stopping others.
- As approved for Stage 1, each region has its own transaction inside one
  assimilated transaction group instead of subtransactions inside a view
  transaction. This permits commit-time failures to be isolated while retaining
  one Undo. Revit warnings are logged and cleared; errors roll back the affected
  transaction. A regeneration or document-corruption failure aborts the run.
- Failure handling is forced modal. If Revit nevertheless returns `Pending`, the
  run stops, controls wait for failure handling, and an `ITransactionFinalizer`
  attempts to roll back the entire group afterward. This documented recovery
  callback is an exception to ordinary handler-only model work and still needs
  live Revit testing; any cleanup failure is reported.
- Click/pick selection, offsets, line-style selection, multiple target views,
  existing-region policies, combined regions/union, parameter mapping, storage,
  editing, Shift-click quick add, sync and the full report are deferred to later
  stages. Masking-region creation is also deferred; opaque filled-region types
  are not the same thing as masking regions.

**First installation from the button ZIP:** extract its `RoomRegions.pushbutton`
folder into `CustomPyRevit.extension/ETC PyTools.tab/Spaces.panel/`. The ZIP does
not replace the panel's sibling `bundle.yaml`; on an older installation, add
`'RoomRegions[title:Room\nRegions]'` to its existing `layout` list without
removing the other entries. This repository already includes that entry. Close an
old Room Regions window and reload pyRevit after updating.

**Revit test:** in a disposable project, reload pyRevit, open a plan with enclosed
Rooms or Spaces, click **ETC PyTools > Spaces > Room Regions**, and verify the
empty list appears without a source-scan progress dialog. Choose host sources or
one link instance, click **Load selected sources**, and choose a filled-region
type. Highlight several rows; tick and untick one checkbox and verify all
highlighted rows follow both changes. Also test Shift-range ticking and keyboard
Space on a focused checkbox. Tick a few visible rows, then click
**Create filled regions** and confirm. Expect one editable filled region per valid source,
with counts and any warnings in the status/log. Check the boundaries, use
**Select created**, and verify a single Undo removes the run. Repeat with a
rotated/moved linked model, cancellation, a different plan, and a view switch
before refreshing. Test only in a disposable project until the checks below pass.

**Acceptance status:** the user confirmed that the individual-region creation
action produced filled regions in live Revit. Geometry cases, the revised loading
workflow and WPF multi-row checkbox input still need explicit live verification.
Revit and pyRevit-hosted IronPython checks cannot run in this workspace.
The originally delivered scripts compiled in an isolated IronPython 2.7.12
runtime, and cross-runtime tests exercised the pure logic and a real .NET
`DataView` outside Revit. Those checks and the mock-based Python tests do not
establish Revit behavior or certification for any release.
The standalone upstream IronPython 2.7.12 runtime used for this check failed
to initialize its standard library on the available .NET 9 runtime; the isolated
test passed on .NET 6. pyRevit uses patched engines, so this is not evidence that
pyRevit fails, but it does not verify its .NET 8/10-based Revit hosts either.

| Acceptance case | Status |
| --- | --- |
| Basic individual filled-region creation | User confirmed in Revit; detailed geometry cases below remain unverified |
| Metadata-only startup/Refresh, selected-source loading, highlighted-row tick/untick | Offline regressions passed; revised WPF workflow not yet tested in Revit |
| Rectangular, L-shaped, curved-wall and circular rooms | Stage 1: not run |
| Column/shaft islands, room-separation lines and tiny segments | Stage 1: not run |
| Unenclosed, unplaced and redundant rooms | Stage 1: not run |
| Moved/rotated linked model, same link placed twice, link unloaded mid-session | Stage 1: not run |
| Space/view phase mismatch, reflected ceiling plan and dependent view | Stage 1: not run |
| Single Undo, progress cancellation, document/view switching and re-click | Stage 1: not run |
| Large batch of 300+ rooms and performance | Stage 1: not run; full acceptance in Stage 4 |
| Multiple views; Replace/Skip/Add another; disjoint rooms and adjacent rooms with Center-boundary union | Deferred: Stage 2 |
| Click-inside, pick-in-view and Esc during picks | Deferred: Stage 2 |
| Add/remove a room, manual region, island plus new room, Shift-click quick add | Deferred: Stage 3 |
| Owned-by-another-user checks when editing or replacing regions | Deferred: Stages 2-3 |
| Sync after linked-room edits and partial sync | Deferred: Stage 4 |

**API review and remaining verification:** key Stage 1 calls were checked against
Autodesk's references for [spatial boundaries](https://help.autodesk.com/cloudhelp/2026/ENU/Revit-API-MainReference/files/html/8e0919af-6172-9d16-26d2-268e42f7e936.htm),
[link phase mapping](https://help.autodesk.com/cloudhelp/2026/ENU/Revit-API-MainReference/files/html/4d322c11-c2b3-a096-4f10-3b23c9112308.htm),
[boundary validation](https://help.autodesk.com/cloudhelp/2026/ENU/Revit-API-MainReference/files/html/35ee6236-a777-c509-f53a-f169eb5ecee8.htm),
[filled-region creation](https://help.autodesk.com/cloudhelp/2026/ENU/Revit-API-MainReference/files/html/ca304caa-7f95-4638-67d9-a138be609b9f.htm),
[external events](https://help.autodesk.com/cloudhelp/2026/ENU/Revit-API/files/Revit_API_Developers_Guide/Advanced_Topics/Revit_API_Revit_API_Developers_Guide_Advanced_Topics_External_Events_html.html)
and [transaction-group rollback](https://help.autodesk.com/cloudhelp/2026/ENU/Revit-API-MainReference/files/html/2efcf628-bb40-bf36-a2e4-eaeca4cca461.htm),
plus pyRevit's window/configuration documentation and older-version source.
Local Revit API XML files were unavailable here; some 2023/2024 signatures were
checked against a third-party mirror. A complete official per-member, per-year
2023-2027 audit has **not** been completed. Validate the installed API XML and
the button in each target Revit/pyRevit version, including window lifetime,
document identity, phase mapping, geometry and transaction/finalizer behavior.

`Detail Line Fillets` (**ETC PyTools > Model Tools > Detail Line Fillets**) fillets
straight detail-line corners in the active view. Enter the radius once in **model
millimetres**, then either click near a detail-line corner endpoint for a
**single-click fillet**, or click farther along the first line and then select
the second adjoining line **anywhere along it**. A pending first line takes
priority over automatic corner detection on the second click. Both methods trim
the source lines and draw the tangent arc **immediately in the Revit view**.
Each arc uses the style of the first line clicked.
Click more corners to repeat the operation; a line can participate in multiple
fillets as long as it is not consumed by an earlier trim.

The pending first line is highlighted (selected) until the second pick.
**Esc** with a first line pending only clears it, like a native tool. **Esc**
with nothing pending shows native **Finish / Continue / Cancel** controls. Finish
commits all fillets in one transaction and one Undo step, without an extra
success popup. Continue resumes picking with the same radius. If nothing has
been drawn yet, Esc exits the tool. Cancel rolls back every fillet from the run.

Automatic corner detection requires exactly two straight detail lines meeting
at an endpoint and a click within **4 mm on paper** of that endpoint (scaled by
the view scale, e.g. 200 mm model at 1:50), capped at a quarter of the picked
line's length so a mid-line click is always a two-line pick. Native corner-snap
glyphs are not shown during this pick. A click outside that tolerance starts
two-line selection instead. If automatic detection is ambiguous or finds no
usable neighbour, the clicked line becomes the first line and you can choose
the second explicitly. Rejected picks show their reason in the next native
status-bar selection prompt, never a popup. An invalid second pick preserves
the first line so you can retry. Crossings, gaps, line extensions, model lines,
existing arcs, pinned/grouped lines, excessive radii and sub-tolerance arcs
are rejected without changing the model for that attempt.
Primary-owned detail lines can be picked in dependent views. An API/model
failure rolls back all uncommitted fillets.

**Revit test / shortcut:** reload pyRevit, open a drafting view with two joined
detail lines, run the button, enter a radius smaller than both lines, and click
the shared endpoint. Verify the trimmed lines and arc appear immediately in the
view. Add another corner, press Esc, then choose **Finish**. Check the radius,
line styles, tangent joins and one-step Undo. Also click midway along two
adjoining lines to test two-line mode, and make invalid picks between those
clicks: the first line should remain pending and no popup should interrupt you.
Test **Continue**, **Cancel**, a too-large radius, explicit selection at an
ambiguous corner, and a detail line in a dependent view.
Assign a shortcut in Revit's **Keyboard Shortcuts** (`KS`) by searching for
**Detail Line Fillets**. Target: Revit 2023–2025, IronPython 2.7,
pyRevit 4.8.x–6.x. Point picking, API transaction behavior, joins, worksharing
and shortcut registration require live Revit validation.

`Document Info` is a read-only pushbutton that reports the active document name
and the number of selected elements in the pyRevit output window.

`Sync Linked Spaces` (Spaces panel) does what **Place Spaces Automatically**
does, **once per selected level** in one transaction: it reads Revit's enclosed
plan areas (`Document.PlanTopology[level, phase].Circuits`) and creates a space
(`NewSpace(level, phase, circuit.GetPointInside())`) in every area that has no
space yet. **No Space Tag family, plan view or tags are needed** (Revit's bulk
`NewSpaces2` API always tags and fails without a loaded Space Tag family). Choose architectural link instances, a host phase,
active-view/one/selected/all host levels, and a positive height in millimetres.
Revit's link phase map determines the source phase. Linked levels match transformed
project elevations within 1 mm; unresolved/ambiguous levels require explicit host
mapping or Skip. Selected link types must already have **Room Bounding** enabled.
The button does not modify links or manufacture space separation boundaries.
The mapping and excluded-room tables show the selected
host levels only; elevation ambiguity on an unrelated level does not trigger a
mapping prompt. Source-room counts are listed for each selected link/host level.

The workflow is **relocate existing automatic spaces if needed → auto place
per level → batch match/name/number → remove unmatched automatic spaces →
separate height batch**.
Existing tracked spaces update in place; failed updates do not delete their IDs.
Enclosed areas that already contain a space (checked with `GetSpaceAtPoint`
300 mm and 1200 mm above the level) are skipped, including manual spaces. Matching uses
the linked document's phase-aware `GetRoomAtPoint` in transformed coordinates,
usually one indexed lookup per link/level/space. Cached bounding boxes select
additional interior-height probes when required; they never prove containment.
Only placed/enclosed rooms with **both a nonblank name and number** qualify.
Unique matches get the architectural name/number. A moved room's
tracked space keeps its ID during same-level relocation. Geometry recovery is
used when placement or relocation needs an interior source-room point, with API
containment verification rather than assuming a bounding-box centre is valid.
Overlapping/ambiguous rooms are reported and their spaces are retained.

**Manually placed/untracked spaces are never updated, adopted or deleted.**
Automatic spaces created by this button are stamped in RVT Extensible Storage
before native placement commits, including those awaiting matching/cleanup after
Cancel. Earlier versions' tracked spaces remain recognized. The native Revit API
does not identify the creation origin of older untracked spaces, so those are also
protected. Assigned tracking uses link-instance, room and host-phase UniqueIds,
not mutable names/numbers. Save/sync the host RVT to persist it.
Only automatically generated/tracked spaces in the selected link/phase/level
scope with no matching placed, enclosed architectural room are deleted.
Unselected/unloaded links, other phases and unselected levels are protected.
A skipped or unreadable source room withholds cleanup, while other valid matches
can still be updated.

Placement has one checked transaction per level. Naming, cleanup and heights use
**batch transactions**, with item subtransactions for ordinary failures.
There is **no per-space regeneration or outer transaction commit**. Ordinary item
failures are reported and other items continue. Cancel within a batch commits
completed items; Cancel during placement rolls back only the current level.
A failure at batch commit rolls back that batch and is reported truthfully.
Previously committed stages remain, including when height handling fails.
Rerun to finish pending automatic-space matching/cleanup. Undo is per batch/level.
Commit status is checked using native transactions
instead of wrappers that can swallow commit failures. Regeneration/corruption or
pending failure handling stops further work safely; previously committed steps
remain. Pending transactions are disposed only after Revit finishes its failure
handling.

Height is set through `ROOM_UPPER_LEVEL`, `ROOM_LOWER_OFFSET` and
`ROOM_UPPER_OFFSET` in its own batch. After one regeneration/commit, the tool
checks the actual vertical interval to **0.1 mm**, allowing equivalent upper-level
representations. Height mismatches list requested/actual height and offsets;
they never undo completed naming/cleanup. Revit's `LimitOffset` property is also
reported to help diagnose discrepancies. The previous live error did not include
measured values, so its exact runtime cause remains unverified.

The native Space Naming UI command is interactive and not a synchronous scoped
API. This tool copies the same name/number parameters in a batch instead of
posting that global command, preserving selected-link scope and manual spaces.
Earlier versions were slow because they used per-room creation, per-space
transactions/regeneration, and repeated full room-containment scans.

A base-level change requires separately confirmed replacement, losing the old
ID/tags/space-specific data; the old space is removed **only after a corresponding
destination space succeeds**. Include both levels. Unplaced correlated spaces
require manual placement to preserve their IDs. All model work requires confirmation;
deleting automatic spaces also removes dependent tags/elements. Room and space
boundary outlines are not guaranteed identical: native Revit uses the host and
linked room-bounding geometry.

**Revit acceptance test:** reload pyRevit, then click **ETC PyTools > Spaces >
Sync Linked Spaces** in a disposable host-model copy. Select one architectural
link/phase/level and 3000 mm; check the preview, apply, and inspect space
name/number, level, upper offset and boundaries. Run again: unchanged rooms must
not get additional spaces. Rename/renumber/move a linked room, reload the link,
and update: the host space ID and tags must survive same-level changes. Add and
delete linked rooms; confirm only corresponding managed spaces are added/removed,
not manual void spaces or spaces from unselected links/levels/phases. Move a room
between levels; include both levels and test declining/accepting replacement.
Test placement with **no Space Tag family loaded** (no prompt; no tags are
created), that linked room-bounding walls split the enclosed areas exactly as the
native button does, manual-space protection, blank room names/numbers,
skipped mappings, overlapping links, unenclosed geometry,
raised floors and rooms with reference points outside their actual volume,
pinned/workshared spaces, a failed update after successful placement, Cancel
mid-application (completed batches/items must remain), batch Undo, and save/reopen tracking.
On LEVEL 4 at 3400 mm, time the run, inspect actual upper/base offsets and verify
one `PLACE COMMITTED` result per level. Repeat on multiple levels. No 30-second runtime claim is made without live timing.
Target: IronPython 2.7, pyRevit 4.8.x–6.x, Revit 2023–2025. Actual space movement,
geometry/phase mapping, transaction commits, worksharing, dependency deletion and
RVT persistence require live Revit validation.

`List Sheets` is a read-only pushbutton that lists every sheet in the active
project, sorted alphabetically by sheet number (case-insensitive). Its output
table contains the sheet number, sheet name, and placeholder status, with a
total sheet count. Placeholder sheets and sheets not shown in the sheet list
are included; linked projects are not queried. It reports a clear message if
there is no open project, the active document is a family, or there are no sheets.

`Normalise Sheet Origins` (shown as **Sheet Origin Align** in the Views and Sheets panel) audits and
aligns sheets to a reference sheet. Pick the reference; every sheet is audited and misaligned
ones are listed with their offset. Align all, choose some, or audit only, and optionally save a
CSV record. Each moved sheet's title block and all its content (viewports, schedules, text,
lines, etc.) move by one shift so the title block's bottom-left corner matches the reference.
Elements inside the title block family follow it automatically. Each sheet is checked after the
move and rolled back if the corner did not land; the output window lists each sheet's offset and
the action taken. See [docs/normalise-sheet-origins.md](docs/normalise-sheet-origins.md).

`Place Ceiling Devices` is a **scaffold only**, hidden from the ribbon: it shows a "not implemented"
alert. Requirements and lessons learned are in its `CONTEXT.md`.

`Snap Fire Pairs` (Electrical panel) snaps the selected surface smoke detectors and EWIS speakers
in one room or corridor into the ceiling tiles, in X and Y only. The user clicks two opposite
corners of one tile to give the grid. Each detector + speaker pair then shares one tile (the
centre +/- a quarter of the long side), keeping which device is on which side. The tool shows a
preview in the output window and asks Yes/No before one undoable transaction. Its house rules,
the reasons behind the design and the roadmap are in
[its CONTEXT.md](CustomPyRevit.extension/ETC%20PyTools.tab/Electrical.panel/Snap%20Fire%20Pairs.pushbutton/CONTEXT.md).

`Fire & EWS Layout` (Electrical panel) is a read-only review for smoke detectors and EWS
speakers, independently or together. Pick rooms, MEP spaces or ceilings directly in the
model, or use the department/level scope. Select devices in the model once to tell the
tool which types to review. A picked ceiling is not picked again: confirm its finish once
per type. The tool saves device types, confirmed ceiling finishes, review criteria and
tile dimensions locally per project. Choose **Use saved criteria and reconfirm types** to
change the mappings. Use **Edit criteria** for definitions of the move limits and optional
spacing checks. Leave the design reference blank for measurement only. A preview of
existing-device moves lists the target wall and T-bar distances and explains why a device
was kept or blocked. The report also shows a plan map, nearest same-system spacing
and distances to modeled walls and T-bars. Ceiling scope ignores room separators and uses
the ceiling footprint plus physical wall sections from the host and selected link; it
doesn't treat the ceiling edge as a wall or propose additional devices from that scope.
Native grid proposals require **Revit 2025.3+** and confirmed lay-in types. The tool does not
move, place or delete anything, certify coverage or audibility, check other trade links,
or verify family hosting.

Choose **Preview detector + speaker pairs** to keep existing counts and try a coordinated
position. In a tiled review area with one detector and one speaker, up to 25 m2 and 6 m
across, it tries the most central valid tile first. Otherwise, it starts nearest the
current pair. It considers one-to-one matches within 1,500 mm on the
same ceiling and leaves ambiguous pairs alone. On verified 1,200 x 600 lay-in panels the
targets are the two half-centres (600 mm apart); on confirmed flush ceilings the targets
follow the horizontal or vertical long centreline of the review area. It checks both
targets against the saved limits and reports blocked pairs instead of moving one device alone.

For new work, pick **one empty ceiling, room, or MEP space** on the active plan level and
choose **Place new detectors** or **Place new detector + speaker pairs**. Pick a ceiling
when room separators split a continuous area: placement uses the ceiling footprint
and modeled wall sections from the host and selected link, not room boundaries.
Select one supported
type per system and confirm the ceiling finish first. The tool proposes locations using
the approved wall/fixture clearances and detector interior/wall reach limits; no move
limit is required. It refuses an incomplete sampled layout and requires confirmation
before creating all devices in one undoable transaction. This is not a compliance,
trade-clash or acoustics check; it does not wire, circuit, or address the new devices.
The [button handoff](<./CustomPyRevit.extension/ETC PyTools.tab/Electrical.panel/Fire EWS Layout.pushbutton/CONTEXT.md>)
records the current limits and the next mixed-ceiling and wall-search validation steps.

`Route Cable Along Tray` is also a **scaffold only**, hidden from the ribbon; it will route a
circuit path along cable trays and report cable length. See its `CONTEXT.md`.

`Find Linked Fixtures` (Electrical panel) scans point-based elements inside a selected host MEP
Space. **Linked Scan Categories...** offers all top-level categories exposed by the selected
linked document, including Nurse Call Devices; **Host Family Categories...** offers categories
with loaded host family types. Both selectors are searchable and support multiple selections.
Existing scan choices, mappings and rules are retained, and placement targets default to
Electrical Fixtures. Wall/Ceiling modes require non-hosted, one-level-based families; Ceiling
(Face) requires work-plane-based families and a horizontal host reference plane. This is not a
general-purpose system-element copier or a true wall-hosting tool. Space search matches number,
actual Space name and level; results include all three plus an ID. Scanning checks Space volume
and inner voids; tolerance is horizontal and outside outer boundaries only. **Linked h. mm**
shows two transformed heights above the selected Space's level: **Ins** (family insertion point)
and **3D** (bottom / top of the visible geometry, which includes any offset built into the family,
e.g. a device placed at 0 whose 3D is pushed up 700 mm by a family parameter). Both are
independent of editable placement heights. Placement uses that Space level, not the active view's level. Legacy level-name
filter settings migrate to transformed-level-elevation matching; **Space volume only** also
supports devices without a usable linked level. Automatic updates and host-duplicate prevention
remain deferred. **Save to RVT** writes settings into project Extensible Storage via an
ExternalEvent transaction and verifies the stored payload; **save/sync the Revit project afterward**
to persist them to disk/central. Scan, placement and close do not silently save settings.
Closing with edits offers Save/Discard/Cancel. **Reload RVT** recovers from another window/user
changing the stored settings; export your edits before reloading if needed.
**Import Settings...** reads a previous JSON and confirms its mapping/rule counts;
**Export Settings...** creates a separately chosen JSON backup. Import is a window draft until saved
to RVT. Existing RVT settings always take precedence, even when empty. Without RVT settings, the
bundle JSON is offered as a read-only migration draft, never overwritten automatically. If both
the previous Custom Tools and current ETC PyTools JSON files exist and differ, choose which draft
to load.
The footer identifies the source, counts mappings/rules and reports how many target IDs exist in
this host project. IDs are still project-specific; imported missing targets require remapping.
IDs travel as exact decimal strings for IronPython JSON compatibility; legacy numeric IDs also load.
Review the
[detailed assessment and Revit acceptance checks](docs/find-linked-fixtures-review.md)
before production use.

`CircuitHub` (Electrical panel) manages circuits and panels in a modeless window. Its **Panels** tab
supports single-panel rename and bulk literal find/replace with prefixes/suffixes, a confirmation
preview, duplicate-name checks, and one undoable transaction. It also includes category filtering,
row-specific add/remove actions, unassigned circuits grouped by fixture level, and panel picking.
Panel rows show the panel family and type, can be filtered by level, family and type, and can be
selected in the model (for the Properties palette) or shown in Revit directly from the list.
Model-access actions are routed through ExternalEvent with document guards and indexed circuit
memberships. Settings are stored in `%APPDATA%/CircuitHub/circuit_hub_settings.json`; if absent,
settings from an older bundle location are read and written to the current location on the next save.
Virtual panels, panel creation, and level editing remain future work. See
[CircuitHub context and Revit acceptance checks](CustomPyRevit.extension/ETC%20PyTools.tab/Electrical.panel/CircuitHub.pushbutton/CONTEXT.md);
actual Revit validation is still required.

`Draw Switchlines` (Electrical panel) is a drafting aid that works only in the active plan or RCP.
A run is a session of one or more switch groups. For each group, select its switches and sensors
(Lighting Devices) and the light fittings (Lighting Fixtures) they switch. You can preselect the first
group or pick it after starting the tool. A group starts as "all fittings together". In the window you
can change it to every second fitting on two outputs, A and B. Each group can be one switch to one
light, a 2-way pair, a sensor plus a switch, or a corridor row. Add a dual-output sensor to two groups
to switch two sets of fittings. The tool plans all groups together and draws orthogonal
`!ETC_Switch line` detail lines that:

- stop short of fittings and route around fittings that belong to other groups;
- leave wall switches from their front face, one lane per switch, with each bank's lanes ordered to
  avoid crossings;
- skip lanes already used by existing switchlines;
- tee a 2-way switch into the first switch's route instead of drawing a second parallel run;
- connect ceiling sensors such as a dual-output motion sensor to both outputs;
- place `Joint Symbol` annotations at tees;
- draw a hop at every crossing, merging crossings that are close together into one hop and shrinking
  a hop where a line is too short for a full one.

The whole session is previewed in the view, with each group in its own colour, alongside one small
Draw Switchlines window. The window lists the groups with matching colour swatches. Changing a group's
switching mode or layout, flipping it or removing it updates the preview straight away.
`+ Add group...` and `Re-pick...` hide the window while you pick in the view. Tick
`Detail group per switch group` if you want groups; the tick is remembered. `Draw` commits; `Cancel`,
Esc or closing the window leaves the model unchanged.

Preview colours are removed on accept. Sizes are paper millimetres scaled by the view scale
(3 mm fitting gap = 150 mm at 1:50). Logic tests:
`python -m unittest discover -s tests -p test_draw_switchlines.py -v`. Revit validation of each
drafting case is ongoing.

`Parameter Browser` (Electrical panel) is a read-only, modeless window that lists Spaces or Rooms
with chosen parameter columns. It filters by whole project, current view (as of the last refresh) or
level, searches across the visible columns, and can select or show the highlighted rows in Revit.
A side panel lists the electrical/low-voltage family instances inside the selected Spaces or Rooms
(grouped by category and family type, with a "not in any space" view), and optional `Count:` columns
give per-category quantities per row, replacing separate per-category schedules. All
Revit reads and selection changes run through ExternalEvent; the window itself only uses cached data.
The **Picked Spaces** tab lets you drag or click Spaces in the active view (Finish to accept, Esc to
keep the previous set), then totals the modelled fixtures in them per Space and per family/type, with
separate host and linked-model filters side by side for comparison. Linked fixtures are assigned
strictly by the host Space volume, and anything outside, ambiguous or demolished is flagged instead
of counted. Use **Columns...** in Summary and Instances to show or hide built-in fields and add
instance or type parameters from the filtered scan. The same columns appear in the Excel tables.
Summary shows **Varies** when counted instances in a group disagree. Manual widths stay in place
as you switch Spaces or tabs within the window.
The last-used columns return when you reopen Parameter Browser. **Column Presets...** saves or
loads named layouts for both tabs without changing the filters or picked Spaces.
Excel also includes unchanged overall totals, Per Space and Settings.
Settings are stored in `%APPDATA%/pyRevit/ParameterBrowser.settings.json`.

`Cable Tray Coordinator` (shown as **Tray Coordinator** in the Electrical panel) is a modeless
window that re-routes a straight cable tray past an obstacle in the ceiling void. Pick a method
(Auto, rise over, drop under, offset left/right, 90/60/45/30 degree bends, manual offset such as
"drop 300 mm", or saved user presets), pick the tray and the obstacle (host or linked), and
review the live preview before Apply.
**Detour** mode cuts the tray, moves the middle and re-joins it with fittings; **Bridge** mode fills
a gap between two cut tray ends, straight or around the obstacle. Auto mode works out the smallest
clear offset from the obstacle geometry. The rest of the run is not moved, parameters are copied,
and everything happens in one undoable transaction. Bridges also support parallel/perpendicular
horizontal trays at different elevations via obstacle-checked routes with 90-degree turns,
30/45/60-degree slopes and 30/45/60-degree sideways steps (e.g. a 45-degree offset round a wall
corner), pulling free tray ends back when the fittings need more room. Optional individual
obstacle avoidance makes separate detours along a long segment, merging nearby obstacles when
needed to prevent short connecting pieces. Minimum segment lengths are remembered in settings
and user presets; the real fitting take-up is measured per tray type/size and added to them, and
short bend legs are repaired in the preview or rejected if they cannot fit. When the standard
elbows do not fit, the route is re-planned with shorter elbow legs and smaller bend radii (never
below the remembered **Min. bend radius**) and those sizes are set on the placed elbows.
Bend angles include 22.5 and 15 degrees; with **Allow shallower bends to keep the clearance**
the tool uses a shallower bend when the chosen angle would push the route further from the
obstacle than the clearance, and the summary reports the actual gap to the obstacle.
A clash at a free tray end moves that end sideways/over/under (e.g. past a wall); a clash at a
connected end re-routes the connected run (up to 7 straights). In Bridge mode, clicking along the
side of the second tray (or a free end pointing at its side) tees into it instead of joining its end.
Bridge cut points ("Cut back A/B" in mm, or **Pick cut points**) pull each free end back before
routing; Auto may pull further when the fittings need room, also for in-line bridges. Optionally,
**Allow cutting back past fittings** lets a too-short tray be replaced by the next straight of its
run: the preview shows what is deleted, and Apply lists it and asks before deleting anything.
**Regenerate options** re-reads the picks, tries every direction and bend angle with your clearance
and minimum settings, test-builds the best routes (always undone) and lists up to 5 to pick from.
Only if nothing fits your settings does it offer **RELAXED** options (shorter elbow legs, bend
radius down to 150 mm, half the Min. straight; never less clearance). These name the limits they
break, ask for confirmation before Apply and are never saved as your settings.
**Revert last route** restores the original geometry/connections and retains the selections for
another attempt; subsequent model edits disable it for safety. Before commit the new route is
solid-intersected with the selected obstacles and rolled back on a real clash. See
[Cable Tray Coordinator context and Revit acceptance checks](CustomPyRevit.extension/ETC%20PyTools.tab/Electrical.panel/CableTrayCoordinator.pushbutton/CONTEXT.md);
actual Revit validation is still required.

**Resource safeguards:** planning uses conservative obstacle bounding envelopes rather than
tessellating detailed families. This may leave extra space around irregular objects. Select at most
64 nearby obstacles; oversized selections are rejected, never silently truncated. Typing is
debounced, live planning has a 0.75 s budget, and each queued operation shares a 25 s work budget
across fitting probes, searches and test builds, with additional search/memory/geometry limits.
Apply and Regenerate ask before temporary/model changes and show cancellable progress. Probes are
rolled back individually; cancellation or an incomplete clash check cannot leave an applied route.
Limits are cooperative: a single native Revit call and rollback cannot be interrupted, so they can
exceed the budget. Crash-free operation still needs validation with your Revit families and models.

`Parameter Browser WebView` (shown as **Parameter WebView** in the Electrical panel, **pyRevit 7+**)
is the same read-only browser rendered as HTML in pyRevit 7's WebView2 output window, following
the pattern of the working WebView example: the command reads the model once and injects the data
plus `app.js`/`app.css`; no custom window,
persistent engine or ExternalEvent is involved. Search, sorting, source/scope/level, the column chooser
(with order, drag-to-reorder and resizable columns), `Count:` columns, the "Elements in selection" tree,
Copy and CSV export all run in the browser. **Select / Show** use pyRevit's `revit://outputhelpers`
select links, and **Refresh model** re-runs the button. Settings live in the WebView2 profile's
localStorage (seeded from the classic button's settings file).

`Browser & Scheduler` (`RevitBrowserScheduler`, Electrical panel) is a full modeless Revit browser
and multi-category scheduler. It searches across any combination of Revit model categories, special
sources (Views, Sheets, Levels, Grids, Worksets, Links, MEP Systems, Circuits), Family Types, and
read-only Linked Model elements with structured query operators (`=`, `!=`, `>`, `~`, `EMPTY`,
`DUPLICATE`, `OR`, `-exclude`), natural sorting, grouped takeoffs with totals, and a
**Selected Spaces / Rooms** combination scope. It includes user presets plus starter presets
(takeoffs/totals, specific spaces, selected-spaces combined takeoff, views/sheets, model QA),
an O(k) `DocumentChanged` active refresh scoped to listed elements, staged inline/bulk editing
(Bulk Set, Find/Replace, Auto-Number, clipboard paste) with Type blast-radius warnings,
cascade-aware safe deletion with a rolled-back preview, and protected `.xlsx` Excel export/import
with 3-way diffing and non-modifiable guardrails. See the
[implementation plan](docs/ultimate-revit-browser-scheduler-plan.md) and
[progress log](docs/ultimate-revit-browser-scheduler-progress.md).

## ETC PyTools toolbar

The 29 implemented commands are placed directly on the ribbon, in this order, under
`CustomPyRevit.extension/ETC PyTools.tab`:

- **Electrical:** Place Fixtures; Manual Wall Placement; Find Linked Fixtures; Draw Switchlines;
  Snap Fire Pairs; Circuit Hub; Tray Coordinator; Parameter Browser; Parameter WebView (pyRevit 7+); Browser & Scheduler.
- **Model Tools:** Focus Select; Align Section Box; Flip Workplane; Color Scheme Editor; Detail Line Fillets.
- **Family Tools:** Offset Setup; Middle Family Params; Switch Colour Setup.
- **Spaces:** Space Plans Stage 3.6; Align Elev. Rows; Room Regions.
- **Views and Sheets:** Legend Builder; Number Viewports; Sheet Origin Align.
- **Revisions:** Revision Setup; Apply Revisions; Remove Revisions.
- **Asset Management:** NWB Asset ID.
- **Getting Started:** Document Info; List Sheets.

Each command has its own icon, and short ribbon labels retain their full tooltips. The two
unfinished Electrical scaffolds, **Place Ceiling Devices** and **Route Cable Along Tray**, and the
**Modeless Window** template are hidden from the ribbon but retained in their existing folders.
Existing button and panel paths are unchanged by this toolbar layout, preserving their pyRevit
identities and shortcuts. The classic and WebView Parameter Browsers remain separate; the WebView
button requires pyRevit 7 to run. Existing Revit version and document-context restrictions still
apply, and Revit may collapse panels when screen space is limited. The older Space Plans v1,
single-purpose NWB Asset ID variants and redundant selection-only Legend Builder remain excluded.

### Upgrading from Custom Tools

Close old modeless windows and back up any JSON settings in the old button folders before updating
or replacing the extension. Project-stored Find Linked Fixtures settings take priority. If no RVT
settings exist, the button can recover the old bundle JSON while it remains in its previous
location; if old and new copies differ, it asks which draft to use. Save to RVT and save/sync the
project to retain the selected settings.

Circuit Hub prefers its existing AppData settings; if that file is absent, it reads a current or
previous bundle-local settings file and saves to AppData on the next settings save. When AppData is
unavailable, it saves in the current bundle instead. Keep the old JSON backup until the new settings
have been checked.

After transferring the settings and keeping backups outside the extension, move the obsolete
`Custom Tools.tab` folder out of the extension. A leftover settings-only pushbutton folder can
still be detected by pyRevit. Retain the old Find Linked Fixtures JSON backup for **Import
Settings...** if other projects still need it. Moving commands changes their pyRevit identities, so
any previous shortcuts or favorites may need to be assigned again.

## AI-assisted development kit

- `.github/copilot-instructions.md` - rules every AI assistant should follow in this repo.
- `docs/pyrevit-patterns.md` - transactions, modeless WPF + ExternalEvent, XAML, debugging.
- `docs/pyrevit-versions.md` - pyRevit release to Python engine matrix and IronPython 2.7 rules.
- `docs/revit-api-references.md` - local and online API sources.
- `tools/revit_api_lookup.py` - search the installed Revit's `RevitAPI.xml` (e.g.
  `python tools/revit_api_lookup.py ExternalEvent --ui --year 2025`).
- `docs/pyrevit-mcp.md` - pyRevit MCP connector setup (`.vscode/mcp.json` registers the server).
- `Templates.panel/Modeless Window.pushbutton` - working modeless window template (sets Comments on the
  selection). Copy it for every new window-based tool. Modeless windows must not close on Esc
  (`handle_esc=False`, no `IsCancel` buttons); `tests/test_extension_layout.py` enforces this.

## Load the extension in Revit

1. Install pyRevit in a supported Revit environment.
2. In Revit, open pyRevit Settings and add this repository's root directory to
   **Custom Extension Directories**. That directory contains
   `CustomPyRevit.extension`.
3. Reload pyRevit from its ribbon tab. The **ETC PyTools** tab should appear,
   with the implemented buttons grouped in the panels listed above. Restart Revit
   if an old ribbon tab remains visible after reloading.
4. After editing a script or its bundle metadata, reload pyRevit to see the
   changes. Test model-changing tools in a disposable project first.

## Add a button

1. Create a folder ending in `.pushbutton` inside an existing `.panel` folder.
   The folder path determines the command identity; metadata can set its displayed title.
2. Add `script.py` as the command entry point and `bundle.yaml` with the
   button title and tooltip.
3. Add a unique, purpose-made `icon.png` for every button (96x96 recommended);
   do not reuse a generic icon from another bundle. Shared Python modules can
   live in a `lib/` folder at the button, panel, tab, or extension level.
4. Add its folder name without `.pushbutton` to the panel's `bundle.yaml` layout; otherwise
   pyRevit will not show it. A short two-line label can be set with a single-quoted directive such
   as `'My Button[title:My\nButton]'`. Add a new panel's name without `.panel` to the tab's
   `bundle.yaml` layout as well.
5. Reload pyRevit and test the button in Revit.

The same folder-suffix convention applies when adding tabs (`.tab`) and panels
(`.panel`). See the [pyRevit extension documentation](https://docs.pyrevitlabs.io/extensions/)
for bundle types, metadata, script engines, and the Revit API environment.

## Check the toolbar

The layout and PNG checks run without Revit or third-party Python packages:

```sh
python -m unittest discover -s tests -p test_extension_layout.py -v
```

In Revit 2023-2025, close any old modeless tool windows and reload pyRevit. Verify the eight
panels, their button order, readable short labels and distinct icons against the list above.
All 27 implemented commands should be directly on the ribbon; the two scaffolds and the
Modeless Window template should not appear. Some commands may be disabled by their normal
context rules, **Parameter WebView** requires pyRevit 7 or newer, and Revit may collapse panels
if the window is too narrow.

Open a project, click **ETC PyTools > Getting Started > Document Info**, and confirm the output
reports the document name and selection count. Click **List Sheets** and confirm the sheet list
and total; neither button should change the model. Check any model-changing commands in a
disposable project. Ribbon rendering, shortcuts and Revit API behavior still require testing
inside Revit.

## Check List Sheets

The automated checks use a mock pyRevit API and can run in Codespaces without
installing Revit or third-party Python packages:

```sh
python -m unittest discover -s tests -p test_list_sheets.py -v
```

These checks cover sorting, placeholder inclusion, the output table and total,
and empty or invalid document states. They do not replace testing inside Revit.

Before merging this button's pull request:

1. Get this branch's files onto your Windows machine and load the extension
   using the steps above.
2. Open a project with sheets and click **ETC PyTools > Getting Started >
   List Sheets**.
3. Compare the output against a sheet schedule that includes all sheets,
   including placeholders. Check the numbers, names, placeholder status, and total.
4. Try a project without sheets and a family document; both should show an
   explanatory message instead of a table.
5. Confirm that clicking the button does not change the model.

## Check CircuitHub

```sh
python -m unittest discover -s tests -p test_circuit_hub.py -v
```

These tests use mock Revit/WPF objects to check rename validation, cancellation, rollback,
document guards, deferred callbacks, membership indexing, row-specific removal, and XAML control
wiring. They do not run Revit or IronPython. Run all repository checks with
`python -m unittest discover -s tests -v`, then follow the
[CircuitHub acceptance checks](CustomPyRevit.extension/ETC%20PyTools.tab/Electrical.panel/CircuitHub.pushbutton/CONTEXT.md#revit-acceptance-checks-disposable-project)
in a disposable Revit project.

## Check Parameter Browser

```sh
python -m unittest discover -s tests -p test_parameter_browser.py -v
```

These tests cover settings, column resolution, scope and search filtering, value formatting,
element-in-space indexing, grouping and count columns, picked-space set editing, strict
point-in-space classification, host/link filters and aggregation, the Excel workbook, XAML
handler wiring, and that selection and parameter reads only happen inside the ExternalEvent handler
(with document and closed-window guards). Revit must still confirm the WPF window and API behaviour.

## Check Cable Tray Coordinator

```sh
python -m unittest discover -s tests -p test_cable_tray_coordinator.py -v
```

These tests cover obstacle clipping and required offsets, auto direction choice, route and segment
normal geometry for each bend angle, detour/bridge validation, presets and parameter parsing,
preview primitives, XAML handler wiring, and `build_route` against fake Revit objects (far-end
reconnection, fitting-failure rollback). Revit must still confirm fitting creation and picking; follow the
[acceptance checks](CustomPyRevit.extension/ETC%20PyTools.tab/Electrical.panel/CableTrayCoordinator.pushbutton/CONTEXT.md#6-revit-acceptance-checks-disposable-project).

## Check Parameter Browser WebView

```sh
python -m unittest discover -s tests -p test_parameter_browser_webview.py -v
```

These cover the WebView payload (exact string element ids, JSON safety), the script's model read and
injection with mock Revit objects, and, when `node` is installed, `app.js` helpers checked against the
Python logic (fields, scope, search, sorting, contents grouping, `revit://` links, CSV, settings).
Revit must still confirm the output window, the select/show links and Refresh model.
