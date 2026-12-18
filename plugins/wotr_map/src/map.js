'use strict';

const byId = id => document.getElementById(id);
byId('privacy-link').onclick = () => byId('privacy').showModal();

// First-party counts only. An iframe may have no persistent storage. In that
// case keep counting page loads without presenting each load as a new user.
function setupUsage() {
  const optOut = byId('opt-out');
  const preference = 'wotr-opt-out';
  const key = 'wotr-browser';
  const privateMode = navigator.globalPrivacyControl || navigator.doNotTrack === '1';
  const page = crypto.randomUUID();
  let seq = 0;
  optOut.disabled = Boolean(privateMode);
  optOut.checked = optOut.disabled;
  try {
    if (localStorage.getItem(preference)) optOut.checked = true;
  } catch { /* The switch still applies to this page. */ }
  optOut.onchange = () => {
    try {
      if (optOut.checked) {
        localStorage.setItem(preference, '1');
        localStorage.removeItem(key);
      } else localStorage.removeItem(preference);
    } catch { /* Storage is optional. */ }
    if (!optOut.checked && !seq) track('view');
  };

  const calendar = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', year: 'numeric', month: '2-digit',
  });
  function browserId() {
    try {
      const month = calendar.format(new Date());
      const id = localStorage.getItem(key);
      if (id?.startsWith(month + ':')) return id.slice(month.length + 1);
      const next = crypto.randomUUID();
      localStorage.setItem(key, month + ':' + next);
      return next;
    } catch { return null; }
  }

  function track(event, fields = {}) {
    if (optOut.checked || navigator.webdriver) return;
    try {
      const body = JSON.stringify({
        event, page_id: page, seq: seq++, browser_id: browserId(),
        is_embed: self !== top, ...fields,
      });
      fetch('/wotr/usage', {
        method: 'POST', body, keepalive: true, credentials: 'omit',
        headers: {'Content-Type': 'application/json'},
      }).catch(() => {});
    } catch { /* A measurement failure must never block the map. */ }
  }
  track('view');
  return track;
}
let track = () => {};
try { track = setupUsage(); } catch { /* Browser lacks required APIs. */ }

function trackRoad(event, road) {
  track(event, {road: road.name, owner: ownerName(road)});
}

const legend = byId('legend');
const card = byId('card');
const info = byId('info');
const params = new URLSearchParams(location.search);
const enabled = (key, fallback = true) => params.has(key) ? params.get(key) === '1' : fallback;
const compact = matchMedia('(max-width: 540px), (max-height: 490px)');
legend.open = enabled('legend') && !compact.matches;

const roads = {
  State: '#c48b18',
  County: '#838890',
  Municipal: '#67921f',
  Private: '#507db3',
};
const areas = {
  'Greenville County': '#ffffff',
  'Fountain Inn': '#f2da3a',
  Greenville: '#a3cf1f',
  Greer: '#eb9360',
  Mauldin: '#44b6ca',
  Simpsonville: '#ababab',
  'Travelers Rest': '#9b6088',
};
const bounds = [-82.78, 34.47, -82.13, 35.23];
const mapBounds = [[-83.2, 34.15], [-81.7, 35.55]];
const [lat, lon, zoom] = (params.get('loc') || '').replace(/z$/, '').split(',').map(Number);
const validView = lon >= bounds[0] && lon <= bounds[2] && lat >= bounds[1] && lat <= bounds[3]
  && zoom >= 9 && zoom <= 19;

function notice(message) {
  byId('notice').textContent = message;
  byId('notice').hidden = false;
  byId('notice').onclick = () => location.reload();
}

async function start() {
  // A basemap outage should still leave ownership lines and contacts available.
  let style;
  try {
    const response = await fetch('https://tiles.openfreemap.org/styles/positron', {
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw new Error();
    style = await response.json();
  } catch {
    style = {version: 8, sources: {}, layers: []};
  }

  const map = new maplibregl.Map({
    container: 'map', style,
    center: validView ? [lon, lat] : [-82.33282, 34.80697],
    zoom: validView ? zoom : 12.27,
    minZoom: 9, maxZoom: 19,
    maxBounds: mapBounds,
    cooperativeGestures: enabled('cooperativeGestures', window.self !== window.top),
    dragRotate: false, pitchWithRotate: false, touchPitch: false,
    attributionControl: false,
  });
  map.touchZoomRotate.disableRotation();
  if (enabled('zoomControls')) map.addControl(new maplibregl.NavigationControl({showCompass: false}));
  if (enabled('geolocation')) map.addControl(new maplibregl.GeolocateControl({fitBoundsOptions: {maxZoom: 16}}));
  map.addControl(new maplibregl.FullscreenControl({container: document.body}));
  if (enabled('scaleBar')) map.addControl(new maplibregl.ScaleControl({unit: 'imperial'}));
  map.addControl(new maplibregl.AttributionControl({compact: true}));
  map.on('error', e => {
    if (['roads', 'boundaries'].includes(e.sourceId)) {
      notice('Some map data could not load. Tap to retry.');
    }
  });
  map.once('load', () => layers(map));
}

// Suggestions carry names only. Fetch geometry and public contacts once a
// name is chosen, including sections outside the current tile viewport.
function setupSearch(select, reset) {
  const form = byId('search');
  const input = byId('query');
  const list = byId('results');
  const clear = byId('clear');
  const feedback = byId('feedback');
  let timer, pending, active = -1;

  function dismiss() {
    clearTimeout(timer);
    pending?.abort();
    list.replaceChildren();
    list.hidden = true;
    active = -1;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    feedback.textContent = '';
  }

  function choose(name) {
    dismiss();
    track('search', {query: input.value.trim(), road: name});
    input.value = name;
    input.blur();
    select(name);
  }

  async function suggest(submit = false) {
    dismiss();
    const q = input.value.trim();
    if (q.replace(/[^a-z0-9]/gi, '').length < 3) {
      if (q || submit) feedback.textContent = 'Type at least 3 letters or numbers.';
      return;
    }
    const {signal} = pending = new AbortController();
    feedback.textContent = 'Searching…';
    try {
      const response = await fetch('/wotr/search?q=' + encodeURIComponent(q), {signal});
      if (!response.ok) throw new Error();
      const names = await response.json();
      if (signal.aborted) return;
      if (!names.length) {
        if (submit) track('no_results', {query: q});
        feedback.textContent = 'No matching roads. Try a shorter name.';
        return;
      }
      if (submit) return choose(names[0]);
      feedback.textContent = '';
      for (const name of names) {
        const option = document.createElement('div');
        option.id = 'result-' + list.childElementCount;
        option.setAttribute('role', 'option');
        option.setAttribute('aria-selected', 'false');
        option.textContent = name;
        option.onclick = () => choose(name);
        list.append(option);
      }
      list.hidden = false;
      input.setAttribute('aria-expanded', 'true');
    } catch {
      if (!signal.aborted) feedback.textContent = 'Search unavailable. Press Search to retry.';
    }
  }

  function update() {
    dismiss();
    clear.hidden = !input.value;
    if (input.value) timer = setTimeout(suggest, 200);
  }
  input.disabled = false;
  input.oninput = () => { reset(); update(); };
  input.onfocus = () => { input.select(); update(); };
  input.onkeydown = e => {
    if (e.key === 'Escape') {
      e.preventDefault();
      dismiss();
      input.blur();
    }
    const n = list.childElementCount;
    if (!n || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    if (active >= 0) list.children[active].setAttribute('aria-selected', 'false');
    active = e.key === 'ArrowDown' ? (active + 1) % n : (active <= 0 ? n : active) - 1;
    const option = list.children[active];
    option.setAttribute('aria-selected', 'true');
    input.setAttribute('aria-activedescendant', option.id);
    option.scrollIntoView({block: 'nearest'});
  };
  form.onsubmit = e => {
    e.preventDefault();
    if (list.childElementCount) choose(list.children[Math.max(0, active)].textContent);
    else suggest(true);
  };
  clear.onclick = () => {
    reset();
    input.value = '';
    update();
    input.focus();
  };
  document.addEventListener('pointerdown', e => { if (!form.contains(e.target)) dismiss(); });
  form.addEventListener('focusout', e => { if (e.relatedTarget && !form.contains(e.relatedTarget)) dismiss(); });
}

function layers(map) {
  const labels = map.getStyle().layers.find(l => l.type === 'symbol')?.id;
  for (const source of ['boundaries', 'roads']) {
    map.addSource(source, {
      type: 'vector', bounds, minzoom: 9, maxzoom: source === 'roads' ? 15 : 12,
      tiles: [location.origin + '/wotr/' + source + '/{z}/{x}/{y}.mvt'],
      attribution: 'Bike Walk Greenville · Greenville County GIS',
    });
  }
  function add(source, id, type, filter, paint) {
    map.addLayer({id, source, 'source-layer': source, type, filter, paint,
      layout: type === 'line' ? {'line-cap': 'round', 'line-join': 'round'} : {},
    }, labels);
  }

  function toggle(group, name, color, ids) {
    const label = document.createElement('label');
    const swatch = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.setProperty('--color', color);
    const item = document.createElement('span');
    if (group === 'roads') {
      item.style.setProperty('--color', color);
      item.textContent = name;
      byId('key').append(item);
    }
    const check = document.createElement('input');
    check.type = 'checkbox';
    check.checked = true;
    check.onchange = () => {
      for (const id of ids) map.setLayoutProperty(id, 'visibility', check.checked ? 'visible' : 'none');
      if (group === 'roads') {
        item.classList.toggle('off', !check.checked);
        close();
      }
    };
    label.append(swatch, name, check);
    byId(group).append(label);
  }

  for (const [name, color] of Object.entries(areas)) {
    const filter = ['==', ['get', 'name'], name];
    const county = name === 'Greenville County';
    const ids = [name];
    if (!county) {
      ids.push(name + '-fill');
      add('boundaries', name + '-fill', 'fill', filter, {'fill-color': color, 'fill-opacity': 0.22});
    }
    add('boundaries', name, 'line', filter, {
      'line-color': '#31404a', 'line-width': county ? 2 : 1.2, 'line-opacity': county ? 0.9 : 0.55,
    });
    toggle('boundaries', name, color, ids);
  }

  const roadIds = Object.keys(roads);
  for (const kind of [...roadIds].reverse()) {
    const state = kind === 'State';
    add('roads', kind, 'line', ['==', ['get', 'kind'], kind], {
      'line-color': roads[kind],
      'line-width': ['interpolate', ['linear'], ['zoom'],
        9, 0.65, 12, state ? 2.35 : 1.25, 15, state ? 5 : 3.5, 18, 8],
    });
  }
  for (const kind of roadIds) toggle('roads', kind, roads[kind], [kind]);
  add('roads', 'selected', 'line', ['==', ['get', 'id'], ''], {
    'line-color': '#0a373a', 'line-width': 8,
  });

  let activeName, activeSections = [];
  const empty = {type: 'FeatureCollection', features: []};
  // PostGIS already simplifies these lines. Keep short connectors at overview zoom.
  map.addSource('matches', {type: 'geojson', data: empty, tolerance: 0});
  for (const [id, width, color] of [
    ['match-border', 10, '#113738'], ['match-color', 6, ['get', 'color']],
  ]) {
    map.addLayer({
      id, type: 'line', source: 'matches',
      layout: {'line-cap': 'round', 'line-join': 'round'},
      paint: {'line-color': color, 'line-width': width},
    }, labels);
  }

  function highlight(sections) {
    const bounds = new maplibregl.LngLatBounds();
    const features = sections.map(section => {
      const {kind, geometry} = section;
      const lines = geometry.type === 'LineString' ? [geometry.coordinates] : geometry.coordinates;
      for (const line of lines) for (const point of line) bounds.extend(point);
      return {type: 'Feature', properties: {color: roads[kind], section: activeSections.indexOf(section)}, geometry};
    });
    map.getSource('matches').setData({type: 'FeatureCollection', features});
    info.scrollTop = 0;
    // Reserve space for the card beside the road on desktop and below it on phones.
    const side = innerWidth > 720 && innerHeight > 540;
    const padding = side
      ? {left: card.offsetWidth + 42, right: 78, top: 50, bottom: 50}
      : {left: 24, right: 70, top: 82, bottom: Math.min(innerHeight - 120, innerHeight - card.offsetTop + 20)};
    // A long trail can span more than a phone's visible area at tile zoom 9.
    // Fit the independent GeoJSON layer, then restore county limits on close.
    const camera = map.cameraForBounds(bounds, {padding, maxZoom: 17});
    if (!camera) return;
    if (camera.zoom < 9 || activeName !== sections[0].name) {
      map.setMaxBounds(null);
      map.setMinZoom(Math.min(map.getMinZoom(), camera.zoom));
    }
    map.flyTo({...camera, duration: 450});
  }

  function showSections(sections, selected = null) {
    activeSections = sections;
    const road = selected || (sections.length === 1 ? sections[0] : null);
    if (road) {
      showRoad(road, road.kind);
      if (sections.length > 1) {
        const back = document.createElement('button');
        back.className = 'back';
        back.textContent = '← All sections of ' + activeName;
        back.onclick = () => showSections(sections);
        info.prepend(back);
      }
      highlight([road]);
      return;
    }
    const title = document.createElement('h2');
    title.textContent = activeName;
    const overview = activeName !== sections[0].name;
    const help = document.createElement('p');
    help.textContent = overview
      ? `All ${sections.length} sections shown. Select one for contact details.`
      : 'Select an owner to see their sections and contact details.';
    info.replaceChildren(title, help);
    for (const section of sections) {
      const button = document.createElement('button');
      button.className = 'owner';
      button.style.setProperty('--color', roads[section.kind]);
      button.textContent = overview ? section.name.split(' | ')[0] : ownerName(section);
      const detail = document.createElement('span');
      detail.textContent = overview ? ownerName(section) : section.type;
      button.append(detail);
      button.onclick = () => {
        trackRoad('owner', section);
        showSections(sections, section);
      };
      info.append(button);
    }
    highlight(sections);
  }

  setupSearch(async name => {
    close();
    activeName = name;
    card.hidden = false;
    hint();
    info.textContent = 'Looking up road…';
    const {signal} = request = new AbortController();
    try {
      const response = await fetch('/wotr/owners?name=' + encodeURIComponent(name), {signal});
      if (!response.ok) throw new Error();
      const sections = await response.json();
      if (!signal.aborted) showSections(sections);
    } catch {
      if (!signal.aborted) info.textContent = 'Road details unavailable. Search again to retry.';
    }
  }, close);

  let request;
  function hint() {
    byId('hint').hidden = map.getZoom() >= 11 || !card.hidden;
  }
  function close() {
    if (card.hidden) return;
    request?.abort();
    if (!map.getMaxBounds()) {
      map.setMinZoom(9);
      map.setMaxBounds(mapBounds);
    }
    activeSections = [];
    card.hidden = true;
    map.getSource('matches').setData(empty);
    map.setFilter('selected', ['==', ['get', 'id'], '']);
    hint();
  }
  hint();
  map.on('zoom', hint);
  byId('close').onclick = close;
  document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  legend.addEventListener('toggle', () => { if (legend.open && !card.hidden) close(); });
  const clickable = ['match-border', ...roadIds];
  map.on('mousemove', e => {
    map.getCanvas().style.cursor = map.queryRenderedFeatures(e.point, {layers: clickable}).length ? 'pointer' : '';
  });
  map.on('click', async e => {
    const {x, y} = e.point;
    // Expand the hit target gradually so a nearby major road doesn't steal a tap.
    let hit;
    for (const r of [1, 4, 8, 12]) {
      [hit] = map.queryRenderedFeatures([[x-r, y-r], [x+r, y+r]], {layers: clickable});
      if (hit) break;
    }
    if (hit?.source === 'matches' && activeSections[hit.properties.section]) {
      trackRoad('road', activeSections[hit.properties.section]);
      showSections(activeSections, activeSections[hit.properties.section]);
      return;
    }
    close();
    if (!hit || hit.source !== 'roads') return;
    const {id, kind} = hit.properties;
    legend.open = false;
    map.setFilter('selected', ['==', ['get', 'id'], id]);
    card.hidden = false;
    hint();
    info.textContent = 'Looking up road…';
    const {signal} = request = new AbortController();
    try {
      const response = await fetch('/wotr/road?id=' + encodeURIComponent(id), {signal});
      if (!response.ok) throw new Error();
      const road = await response.json();
      if (!signal.aborted) {
        trackRoad('road', road);
        showRoad(road, kind);
      }
    } catch {
      if (!signal.aborted) info.textContent = 'Road details unavailable. Tap the road to retry.';
    }
  });
}

function ownerName(road) {
  return road.owner && road.owner !== 'N/A' ? road.owner :
    road.type === 'Private' ? 'Privately maintained' : 'Owner unavailable';
}

function showRoad(road, kind) {
  info.replaceChildren();
  info.style.setProperty('--color', roads[kind]);
  const present = value => value && value !== 'N/A';
  function field(tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    if (tag === 'a') el.addEventListener('click', () => {
      const event = {'tel:': 'phone', 'mailto:': 'email'}[el.protocol] || 'report';
      trackRoad(event, road);
    });
    info.append(el);
    return el;
  }
  field('small', road.type);
  field('h2', road.name || 'Unnamed road');
  field('div', ownerName(road));
  if (road.district) field('div', 'County Council district ' + road.district);
  if (present(road.phone)) field('a', road.phone).href = 'tel:' + road.phone.replace(/[^+0-9]/g, '');
  if (present(road.email)) field('a', road.email).href = 'mailto:' + road.email;
  if (/^https?:\/\//i.test(road.url)) {
    const link = field('a', 'Report a problem ↗');
    link.href = road.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.className = 'report';
  }
}

start().catch(() => notice('Map unavailable. Tap to reload.'));
