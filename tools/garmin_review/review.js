// Review mode: step through the crosswalk, compare points, and save a decision per course.
// Uses map, satellite, labels, street and markers from index.html.
(() => {
  const $ = id => document.getElementById(id);
  const reviewLayer = L.layerGroup();
  let rows = [], queue = [], at = 0, found = [], chosen = null, placed = null, request = 0;

  const FILTERS = {
    open: r => r.question && r.status !== 'decided' && r.status !== 'carry_over',
    review: r => r.status === 'review',
    missing: r => r.status === 'missing',
    far: r => r.status === 'matched' && r.km_apart > 1,
    decided: r => r.status === 'decided' || r.status === 'carry_over',
    all: () => true,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;   // names are data: never HTML
    return node;
  }

  async function api(url, options) {
    const res = await fetch(url, options);
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`);
    }
    return res.json();
  }

  const current = () => queue[at];
  const say = text => { $('message').textContent = text; };

  function buildQueue() {
    const keep = FILTERS[$('filter').value];
    // A snapshot: a course stays in place after you decide it, so you can go back to it.
    queue = rows.filter(r => keep(r) && (!$('playedOnly').checked || r.played));
    at = 0;
    show();
  }

  async function show() {
    const row = current();
    const mine = ++request;
    reviewLayer.clearLayers();
    $('candidates').replaceChildren();
    $('subject').replaceChildren();
    $('search').value = '';
    found = [];
    chosen = null;
    placed = null;
    say('');
    $('position').textContent = row ? `${at + 1} of ${queue.length}` : 'Nothing in this list';
    buttons();
    if (!row) return;

    const name = row.current_course === row.current_club ? row.current_club : `${row.current_club} - ${row.current_course}`;
    const tags = [`#${row.current_id}`, row.played ? 'played' : null, row.ranked ? 'ranked' : null, row.manual ? 'manual' : null];
    $('subject').append(
      el('div', 'name', name),
      el('div', 'meta', [row.state, row.country].filter(Boolean).join(', ')),
      el('div', 'meta', tags.filter(Boolean).join(' · ')),
      el('div', 'badge', describe(row)),
    );
    if (row.question) $('subject').append(el('div', 'question', row.question), el('div', 'meta', row.evidence));
    if (row.keep_point === 'other') placed = [row.other_lat, row.other_lon];
    $('note').value = row.note || '';
    await search('', mine);
  }

  function describe(row) {
    const which = { new: 'Garmin', current: 'current', other: 'placed' }[row.keep_point];
    if (row.status === 'decided') return `Decided: matched, keeping the ${which} point`;
    if (row.status === 'carry_over') return 'Decided: not in the new data';
    return { matched: 'Matched automatically', review: `Review: ${row.reason}`, missing: `Not found: ${row.reason}` }[row.status];
  }

  async function search(text, mine = ++request) {
    const row = current();
    try {
      const result = await api(`/api/review/${row.current_id}?q=${encodeURIComponent(text)}`);
      if (mine !== request) return;   // moved on to another course meanwhile
      found = result;
      // Preselect the suggestion, except where the matcher found nothing convincing.
      chosen = found.find(c => c.id === row.new_id && row.status !== 'missing') || null;
      list();
      draw(true);
    } catch (err) {
      if (mine === request) say(err.message);
    }
  }

  function list() {
    $('candidates').replaceChildren(...found.map((c, i) => {
      const item = el('li', c === chosen ? 'chosen' : '');
      const button = el('button');
      button.type = 'button';
      button.append(
        el('div', 'name', `${i + 1}. ${c.name}`),
        el('div', 'meta', [c.city, `${c.km} km`, c.holes ? `${c.holes} holes` : null].filter(Boolean).join(' · ')),
      );
      if (c.shared > 1) button.append(el('div', 'meta', `${c.shared} courses share this point`));
      if (c.used_by) button.append(el('div', 'meta', `already matched to #${c.used_by}`));
      button.addEventListener('click', () => pick(c));
      item.append(button);
      return item;
    }));
    if (!found.length) $('candidates').append(el('li', 'meta', 'No candidates. Try a name search.'));
    buttons();
  }

  function pick(candidate) {
    chosen = candidate;
    list();
    draw(false);
  }

  function pin(point, text, className, onTop) {
    const icon = L.divIcon({ className: `pin ${className}`, html: String(text), iconSize: [24, 24] });
    return L.marker(point, { icon, zIndexOffset: onTop }).addTo(reviewLayer);
  }

  function draw(fit) {
    const row = current();
    reviewLayer.clearLayers();
    const mine = row.current_lat === null ? null : [row.current_lat, row.current_lon];
    found.forEach((c, i) => {
      pin([c.lat, c.lon], i + 1, c === chosen ? 'chosen' : 'other', c === chosen ? 500 : 0).on('click', () => pick(c));
    });
    if (mine) pin(mine, '★', 'mine', 1000).bindTooltip('Current point');
    if (placed) pin(placed, '+', 'placed', 900).bindTooltip('Placed point');
    if (mine && chosen) L.polyline([mine, [chosen.lat, chosen.lon]], { color: '#f76707', weight: 3 }).addTo(reviewLayer);
    if (!fit) return;
    const focus = chosen || found[0];
    const bounds = [mine, focus && [focus.lat, focus.lon]].filter(Boolean);
    if (bounds.length) map.fitBounds(bounds, { padding: [80, 80], maxZoom: 16 });
  }

  function buttons() {
    const row = current();
    $('keepMine').disabled = !chosen;
    $('useGarmin').disabled = !chosen;
    $('carry').disabled = !row;
    $('undo').disabled = !row || !['decided', 'carry_over'].includes(row.status);
    $('prev').disabled = at <= 0;
    $('next').disabled = at >= queue.length - 1;
  }

  // Save (or undo) the current course, then move on.
  async function save(method, body, advance) {
    const row = current();
    try {
      const saved = await api(`/api/decisions/${row.current_id}`, {
        method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body),
      });
      rows[rows.indexOf(row)] = saved;
      queue[queue.indexOf(row)] = saved;
      if (advance && at < queue.length - 1) at += 1;
      await show();
      say(method === 'PUT' ? `Saved #${row.current_id}` : `Removed the decision for #${row.current_id}`);
    } catch (err) {
      say(err.message);
    }
  }

  // A placed point replaces "my point"; choosing Garmin's point ignores it.
  const decide = (newId, point) => {
    const other = point === 'current' && placed;
    save('PUT', { new_id: newId, point: other ? 'other' : point, lat: other ? placed[0] : null, lon: other ? placed[1] : null, note: $('note').value }, true);
  };
  map.on('contextmenu', e => {
    if (!document.body.classList.contains('reviewing') || !current()) return;
    placed = [Number(e.latlng.lat.toFixed(6)), Number(e.latlng.wrap().lng.toFixed(6))];
    draw(false);
    say('Point placed: "keep my point" or "not in Garmin" will save it.');
  });
  $('keepMine').addEventListener('click', () => decide(chosen.id, 'current'));
  $('useGarmin').addEventListener('click', () => decide(chosen.id, 'new'));
  $('carry').addEventListener('click', () => decide(null, 'current'));
  $('undo').addEventListener('click', () => save('DELETE', undefined, false));
  $('prev').addEventListener('click', () => { at -= 1; show(); });
  $('next').addEventListener('click', () => { at += 1; show(); });
  $('filter').addEventListener('change', buildQueue);
  $('playedOnly').addEventListener('change', buildQueue);
  $('searchForm').addEventListener('submit', e => { e.preventDefault(); if (current()) search($('search').value); });

  $('mode').addEventListener('change', async () => {
    const reviewing = $('mode').value === 'review';
    document.body.classList.toggle('reviewing', reviewing);
    map.invalidateSize();
    map.closePopup();
    if (!reviewing) {
      reviewLayer.remove();
      markers.addTo(map);
      return;
    }
    markers.remove();
    reviewLayer.addTo(map);
    // Judging a point needs imagery.
    street.remove();
    satellite.addTo(map);
    labels.addTo(map);
    if (rows.length) return show();
    $('position').textContent = 'Building the crosswalk…';
    try {
      rows = await api('/api/review');
      buildQueue();
    } catch (err) {
      $('position').textContent = err.message;
    }
  });
})();
