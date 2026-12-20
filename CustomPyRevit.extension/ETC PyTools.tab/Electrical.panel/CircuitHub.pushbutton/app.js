;(function () {
    'use strict';

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function button(label, action, className, hint) {
        const node = element('button', className, label);
        node.type = 'button';
        node.addEventListener('click', action);
        if (hint) node.title = hint;
        return node;
    }

    function named(tag, label, className) {
        const node = element(tag, className);
        node.setAttribute('aria-label', label);
        return node;
    }

    const count = (n, noun) => `${n} ${noun}${n === 1 ? '' : 's'}`;
    const panelName = group => group.name || (group.id ? 'Unnamed panel' : 'Unassigned');
    const groupKey = group => group.id || JSON.stringify([group.level, group.name]);
    const circuitName = circuit => circuit.number || 'No number';
    const selected = new Set();
    let data, kind = '', currentKey, expandedId;

    const root = named('div', 'Circuit Hub', 'etc-hub');
    const header = element('div', 'hub-header');
    const project = element('div', 'hub-project');
    const model = element('div', 'hub-sub');
    project.append(element('h1', '', 'Circuit Hub'), model);
    header.append(project,
        button('Locate selection', () => send('locate'), '', 'Locate the Revit selection'),
        button('Refresh', () => send('refresh')),
        button('Advanced editor', () => send('editor'), 'hub-primary', 'Open the full editor with checked rows'));

    const filters = element('div', 'hub-filters');
    const search = named('input', 'Search panels, circuits and fixtures by name or ID');
    search.type = 'search';
    search.autocomplete = 'off';
    search.spellcheck = false;
    search.placeholder = 'Search panels, loads, fixtures or IDs';
    const level = named('select', 'Level');
    const scope = named('select', 'Panel filter');
    scope.add(new Option('All groups', 'all'));
    scope.add(new Option('With circuits', 'populated'));
    scope.add(new Option('Empty panels', 'empty'));
    scope.add(new Option('Unassigned only', 'unassigned'));
    filters.append(search, level, scope, button('Reset filters', () => {
        search.value = level.value = '';
        scope.value = 'all';
        render();
        search.focus();
    }, 'hub-link'));
    search.addEventListener('input', render);
    level.addEventListener('change', render);
    scope.addEventListener('change', render);

    const workspace = element('div', 'hub-workspace');
    const navigation = named('nav', 'Panel groups', 'hub-card');
    const panelHeading = element('h2', 'hub-heading');
    const panels = element('div', 'hub-scroll hub-panels');
    navigation.append(panelHeading, panels);
    const details = named('section', 'Circuit details', 'hub-card');
    const heading = element('div', 'hub-heading');
    const content = element('div', 'hub-scroll');
    details.append(heading, content);
    workspace.append(navigation, details);

    const actions = element('div', 'hub-actions');
    const summary = element('span', 'hub-summary');
    summary.setAttribute('aria-live', 'polite');
    const clear = button('Clear', () => {
        selected.clear();
        updateActions();
    }, 'hub-link');
    const select = button('Select in Revit', () => send('select'), 'hub-primary');
    const show = button('Show', () => send('show'));
    const rename = button('Rename…', editNames);
    const move = button('Move…', () => send('move'), '', 'Move checked circuits to another panel');
    actions.append(summary, clear, select, show, rename, move);
    const status = element('div', 'hub-status', 'Check rows to act on them. Checking another kind starts a new selection.');
    status.setAttribute('role', 'status');
    root.append(header, filters, workspace, actions, status);
    document.body.append(root);

    window.hubStatus = message => { status.textContent = message; };

    function send(action, changes) {
        const global = action === 'refresh' || action === 'locate';
        const payload = { token: data.token, action, changes, kind: global ? '' : kind, ids: global ? [] : [...selected] };
        try {
            window.chrome.webview.postMessage(JSON.stringify(payload));
        } catch (error) {
            window.hubStatus('Revit connection unavailable. Reopen Circuit Hub in pyRevit.');
        }
    }

    function editNames() {
        const panel = kind === 'panel';
        const names = new Map();
        for (const group of data.groups) {
            if (panel) names.set(group.id, [group.panelName, group.level]);
            else for (const c of group.circuits) names.set(c.id, [c.load, `${panelName(group)} · ${c.number}`]);
        }
        const dialog = element('dialog', 'hub-rename');
        const heading = panel ? 'Rename panels' : 'Rename circuit loads';
        dialog.setAttribute('aria-label', heading);
        dialog.append(element('h2', '', heading),
            element('p', 'hub-sub', 'Edit proposed names below. Revit will ask for confirmation before applying any changes.'));
        const list = element('div', 'hub-proposals');
        const rows = [...selected].map(id => {
            const [old, context] = names.get(id);
            const label = element('label');
            const caption = element('span', '', old || 'Unnamed');
            caption.append(element('small', 'hub-sub', `${context} · ID ${id}`));
            const input = named('input', `New name for ID ${id}`);
            input.value = old;
            label.append(caption, input);
            list.append(label);
            return { old, input };
        });
        if (rows.length > 1) {
            const fields = element('div', 'hub-transform');
            const [find, replace, prefix, suffix] = ['Find', 'Replace with', 'Prefix', 'Suffix'].map(title => {
                const input = named('input', title);
                input.placeholder = title;
                fields.append(input);
                return input;
            });
            fields.append(button('Fill from originals', () => {
                for (const { old, input } of rows) {
                    const body = find.value ? old.split(find.value).join(replace.value) : old;
                    input.value = prefix.value + body + suffix.value;
                }
            }, '', 'Case-sensitive, literal replacement. Replaces any manual proposals.'));
            dialog.append(fields);
        }
        const footer = element('div', 'hub-actions');
        const error = element('span', 'hub-summary');
        error.setAttribute('role', 'alert');
        footer.append(error, button('Cancel', () => dialog.close()), button('Review in Revit', () => {
            const changes = rows.map(({ old, input }) => [old, input.value.trim()]);
            const blank = changes.findIndex(([old, value]) => old !== value && !value);
            if (blank >= 0) {
                error.textContent = 'Enter a nonempty name.';
                rows[blank].input.focus();
                return;
            }
            if (!changes.some(([old, value]) => old !== value)) {
                error.textContent = 'No names changed.';
                return;
            }
            dialog.close();
            send('rename', changes);
        }, 'hub-primary'));
        dialog.append(list, footer);
        dialog.addEventListener('close', () => dialog.remove(), {once: true});
        root.append(dialog);
        dialog.showModal();
        if (rows.length === 1) rows[0].input.select();
    }

    function checkbox(rowKind, ids, label) {
        const box = named('input', label);
        box.type = 'checkbox';
        box.title = label;
        box.sync = visible => {
            const checked = rowKind === kind ? ids.filter(id => selected.has(id)) : [];
            checked.forEach(id => visible.add(id));
            box.checked = checked.length === ids.length;
            box.indeterminate = checked.length > 0 && !box.checked;
        };
        box.addEventListener('change', () => {
            if (kind !== rowKind) selected.clear();
            kind = rowKind;
            ids.forEach(id => box.checked ? selected.add(id) : selected.delete(id));
            updateActions();
        });
        return box;
    }

    function updateActions() {
        if (!selected.size) kind = '';
        const visible = new Set();
        root.querySelectorAll('input[type=checkbox]').forEach(box => box.sync(visible));
        const hidden = selected.size - visible.size;
        summary.textContent = kind ? `${count(selected.size, kind)} checked` +
            (hidden ? ` (${hidden} out of view)` : '') : 'No rows checked';
        clear.disabled = select.disabled = show.disabled = !kind;
        show.textContent = kind === 'circuit' ? 'Show members' : 'Show';
        rename.disabled = kind !== 'panel' && kind !== 'circuit';
        rename.textContent = kind === 'circuit' ? 'Rename load…' : 'Rename…';
        move.disabled = kind !== 'circuit';
    }

    // A parent match keeps its entire branch. A fixture match keeps its circuit and panel.
    function filteredGroups() {
        const query = search.value.trim().toLowerCase();
        const matches = (...values) => values.join(' ').toLowerCase().includes(query);
        const results = [];
        for (const group of data.groups) {
            if (level.value && group.level !== level.value) continue;
            if (scope.value === 'empty' && (!group.id || group.circuits.length)) continue;
            if (scope.value === 'populated' && !group.circuits.length) continue;
            if (scope.value === 'unassigned' && group.id) continue;
            if (!query || matches(panelName(group), group.id, group.level, group.family, group.type)) {
                results.push(group);
                continue;
            }
            const circuits = [];
            for (const circuit of group.circuits) {
                if (matches(circuit.number, circuit.load, circuit.id)) {
                    circuits.push(circuit);
                } else {
                    const fixtures = circuit.fixtures.filter(f => matches(f.label, f.id));
                    if (fixtures.length) circuits.push({ ...circuit, fixtures, fixtureMatch: true, total: circuit.fixtures.length });
                }
            }
            if (circuits.length) results.push({ ...group, circuits });
        }
        return results;
    }

    function panelRow(group) {
        const row = element('div', 'hub-panel');
        const name = panelName(group);
        if (group.id) row.append(checkbox('panel', [group.id], `Check panel ${name}, ID ${group.id}`));
        const open = button('', () => {
            if (currentKey === groupKey(group)) return;
            currentKey = groupKey(group);
            expandedId = null;
            panels.querySelector('[aria-current]')?.removeAttribute('aria-current');
            open.setAttribute('aria-current', 'true');
            renderCircuits(group);
            content.scrollTop = 0;
        }, 'hub-open');
        if (groupKey(group) === currentKey) open.setAttribute('aria-current', 'true');
        const caption = element('span');
        caption.append(element('strong', '', name),
            element('span', 'hub-sub', [group.level, group.id && `ID ${group.id}`].filter(Boolean).join(' · ')));
        open.append(caption, element('span', 'hub-badge', group.circuits.length));
        row.append(open);
        return row;
    }

    function fixtureList(circuit) {
        const list = named('div', `Fixtures on ${circuitName(circuit)}`, 'hub-fixtures');
        for (const fixture of circuit.fixtures) {
            const label = element('label');
            label.append(checkbox('fixture', [fixture.id], `Check fixture ${fixture.label}, ID ${fixture.id}`),
                element('span', '', fixture.label || 'Unnamed fixture'), element('span', 'hub-id', `ID ${fixture.id}`));
            list.append(label);
        }
        return list;
    }

    function circuitRows(tableBody, circuit) {
        const row = tableBody.insertRow();
        const name = circuitName(circuit);
        row.insertCell().append(checkbox('circuit', [circuit.id], `Check circuit ${name}, ID ${circuit.id}`));
        row.insertCell().append(element('strong', '', name), element('div', 'hub-id', `ID ${circuit.id}`));
        row.insertCell().textContent = circuit.load || '—';
        const cell = row.insertCell();
        if (!circuit.fixtures.length) {
            cell.textContent = '0';
            return;
        }
        const toggle = button(circuit.fixtureMatch ? `${circuit.fixtures.length}/${circuit.total}` : `${circuit.fixtures.length}`, () => {
            expandedId = expandedId === circuit.id ? null : circuit.id;
            tableBody.querySelector('[aria-expanded=true]')?.setAttribute('aria-expanded', 'false');
            tableBody.querySelector('.hub-detail')?.remove();
            if (expandedId) expand();
            updateActions();
            toggle.scrollIntoView({ block: 'nearest' });
        }, 'hub-toggle', `View fixtures for circuit ${name}`);
        toggle.setAttribute('aria-label', `${count(circuit.fixtures.length, 'fixture')} on circuit ${name}`);
        toggle.setAttribute('aria-expanded', 'false');
        cell.append(toggle);
        function expand() {
            toggle.setAttribute('aria-expanded', 'true');
            const detail = element('tr', 'hub-detail');
            const container = detail.insertCell();
            container.colSpan = 4;
            container.append(fixtureList(circuit));
            row.after(detail);
        }
        if (circuit.id === expandedId) expand();
    }

    function renderCircuits(group) {
        content.replaceChildren();
        heading.replaceChildren();
        if (!group) {
            content.append(element('div', 'hub-empty', data.groups.length ?
                'No results. Try another search or reset the filters.' : 'No panels or circuits in this model.'));
        } else {
            const description = [group.family, group.type].filter(Boolean).join(' : ');
            heading.append(element('h2', '', panelName(group)),
                element('div', 'hub-sub', [description, count(group.circuits.length, 'circuit')].filter(Boolean).join(' · ')));
            if (!group.circuits.length) {
                content.append(element('div', 'hub-empty', 'This panel has no circuits.'));
            } else {
                const table = named('table', `Circuits in ${panelName(group)}`);
                const head = table.createTHead().insertRow();
                const check = element('th');
                check.append(checkbox('circuit', group.circuits.map(c => c.id), 'Check all listed circuits'));
                head.append(check, element('th', '', 'Circuit'), element('th', '', 'Load name'), element('th', '', 'Fixtures'));
                const body = table.createTBody();
                if (!group.circuits.some(c => c.id === expandedId)) {
                    expandedId = group.circuits.find(c => c.fixtureMatch)?.id;
                }
                group.circuits.forEach(circuit => circuitRows(body, circuit));
                content.append(table);
            }
        }
        updateActions();
    }

    function render() {
        const groups = filteredGroups();
        const active = groups.find(g => groupKey(g) === currentKey) || groups[0];
        if (active) currentKey = groupKey(active);
        panelHeading.textContent = `Panel groups · ${groups.length}`;
        panels.replaceChildren(...groups.map(panelRow));
        panels.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' });
        renderCircuits(active);
    }

    window.hubUpdate = next => {
        const editing = root.querySelector('dialog[open]');
        if (editing) {
            editing.close();
            window.hubStatus('The model refreshed. Reopen Rename to review the latest values.');
        }
        data = next;
        model.title = model.textContent = data.document;
        const previousLevel = level.value;
        const levels = new Set();
        const valid = new Set();
        for (const group of data.groups) {
            if (group.level) levels.add(group.level);
            if (kind === 'panel' && group.id) valid.add(group.id);
            if (kind === 'circuit') group.circuits.forEach(c => valid.add(c.id));
            if (kind === 'fixture') group.circuits.forEach(c => c.fixtures.forEach(f => valid.add(f.id)));
        }
        selected.forEach(id => { if (!valid.has(id)) selected.delete(id); });
        level.replaceChildren(new Option('All levels', ''));
        [...levels].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))
            .forEach(name => level.add(new Option(name, name)));
        if (levels.has(previousLevel)) level.value = previousLevel;
        render();
    };
    window.hubUpdate(window.hubData);
})();
