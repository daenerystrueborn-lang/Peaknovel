const API_URL = 'https://graphql.anilist.co';
const STORAGE_KEY = 'anilog-watched-v2';
const GENRES = ['Action','Adventure','Comedy','Drama','Ecchi','Fantasy','Hentai','Horror','Mahou Shoujo','Mecha','Music','Mystery','Psychological','Romance','Sci-Fi','Slice of Life','Sports','Supernatural','Thriller'];
const QUERY = `query ($page:Int, $perPage:Int, $search:String, $genre_in:[String], $format_in:[MediaFormat], $seasonYear:Int, $status:MediaStatus, $sort:[MediaSort], $isAdult:Boolean) {
  Page(page:$page, perPage:$perPage) {
    pageInfo { hasNextPage currentPage }
    media(type:ANIME, search:$search, genre_in:$genre_in, format_in:$format_in, seasonYear:$seasonYear, status:$status, sort:$sort, isAdult:$isAdult) {
      id title { romaji english native userPreferred } relations { edges { relationType node { id type } } } coverImage { large } genres format episodes status seasonYear averageScore isAdult siteUrl
    }
  }
}`;

const BANNER_QUERY = `query ($page:Int, $perPage:Int, $sort:[MediaSort]) {
  Page(page:$page, perPage:$perPage) {
    media(type:ANIME, sort:$sort, isAdult:false) { id bannerImage title { romaji english } }
  }
}`;
const $ = (selector) => document.querySelector(selector);
const ui = {
  searchForm: $('#search-form'), search: $('#search-input'), genre: $('#genre-filter'), format: $('#format-filter'), year: $('#year-filter'), status: $('#status-filter'), sort: $('#sort-filter'), adult: $('#adult-filter'),
  grid: $('#anime-grid'), line: $('#status-line'), count: $('#result-count'), title: $('#results-title'), kicker: $('#results-kicker'), empty: $('#empty-state'), emptyTitle: $('#empty-title'), emptyCopy: $('#empty-copy'), loadMore: $('#load-more'), toast: $('#toast')
};
let watched = [];
let results = [];
const selectedAnime = new Set();
let page = 1;
let hasNextPage = false;
let busy = false;
let currentView = 'browse';
let requestNumber = 0;
let activeController = null;
let toastTimer;

function titleString(value) {
  if (typeof value === 'string') return value;
  if (value && typeof value === 'object') return value.english || value.userPreferred || value.romaji || value.native || '';
  return '';
}
function normalizeTitle(value) {
  return titleString(value).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
}
function franchiseTitle(value) {
  return seriesKey(normalizeTitle(value)
    .replace(/\b(the )?final season\b/g, '')
    .replace(/\b(season|series) (\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b/g, '')
    .replace(/\b\d+(st|nd|rd|th) season\b/g, '')
    .replace(/\bs\d+\b/g, '')
    .replace(/\b(part|cour) (\d+|one|two|three|four)\b/g, '')
    .replace(/\b(sequel|second season|third season|fourth season)\b/g, '')
    .replace(/\s+/g, ' ').trim());
}
function titlesFor(anime) {
  const titleObj = anime?.title && typeof anime.title === 'object' ? anime.title : null;
  const legacy = anime?.titles && typeof anime.titles === 'object' ? anime.titles : null;
  const candidates = [
    titleString(anime?.title),
    titleObj?.english, titleObj?.romaji, titleObj?.userPreferred, titleObj?.native,
    titleString(anime?.titles),
    legacy?.english, legacy?.romaji, legacy?.userPreferred, legacy?.native
  ];
  return [...new Set(candidates.filter((value) => typeof value === 'string' && value))];
}
const SERIES_DECORATION = /^(season|part|cour|final|movie|film|special|ova|oad|stage|act|chapter|volume|vol|series|run|episode|ep|extra|compilation|recap|the)s?\d*$/;
function seriesKey(normalized) {
  if (!normalized) return '';
  const tokens = normalized.split(' ').filter(Boolean);
  let decorated = false;
  let versionDigit = false;
  while (tokens.length > 1) {
    const last = tokens[tokens.length - 1];
    const prev = tokens[tokens.length - 2];
    if (SERIES_DECORATION.test(last)) {
      tokens.pop();
      decorated = true;
      continue;
    }
    if (/^\d+(st|nd|rd|th)?$/.test(last)) {
      const ordinal = /(st|nd|rd|th)$/.test(last);
      const prevIsDecoration = SERIES_DECORATION.test(prev);
      const prevIsDigit = /^\d+$/.test(prev);
      if (prevIsDecoration || prevIsDigit || versionDigit || (ordinal && decorated)) {
        tokens.pop();
        if (prevIsDigit) versionDigit = true;
        continue;
      }
      break;
    }
    if (/^(ii|iii|iv|v|vi|vii|viii|ix|x|i)$/.test(last)) {
      tokens.pop();
      continue;
    }
    break;
  }
  return tokens.join(' ');
}
function seriesKeysFor(titles) {
  const keys = new Set();
  for (const title of titles || []) {
    const key = franchiseTitle(title);
    if (key) keys.add(key);
  }
  return keys;
}
function matchingWatched(anime) {
  const keys = seriesKeysFor(titlesFor(anime));
  return watched.find((entry) => [...seriesKeysFor(entry.aliases || [entry.title])].some((key) => keys.has(key))) || null;
}
function uniqueAnime(items) {
  const parent = new Map();
  const find = (id) => {
    if (!parent.has(id)) parent.set(id, id);
    if (parent.get(id) !== id) parent.set(id, find(parent.get(id)));
    return parent.get(id);
  };
  const join = (left, right) => {
    const leftRoot = find(String(left));
    const rightRoot = find(String(right));
    if (leftRoot !== rightRoot) parent.set(rightRoot, leftRoot);
  };
  const franchiseRelations = new Set(['PREQUEL', 'SEQUEL', 'PARENT', 'SPIN_OFF', 'SIDE_STORY']);
  items.forEach((anime) => {
    (anime.relations?.edges || []).forEach(({ relationType, node }) => {
      if (node?.id && franchiseRelations.has(relationType)) join(anime.id, node.id);
    });
  });

  const seenIds = new Set();
  const seenKeys = new Set();
  return items.filter((anime) => {
    const id = anime?.id;
    const hasId = id !== null && id !== undefined;
    const root = hasId ? find(String(id)) : '';
    const keys = seriesKeysFor(titlesFor(anime));
    const duplicate = (hasId && seenIds.has(root)) || [...keys].some((key) => seenKeys.has(key));
    if (hasId) seenIds.add(root);
    keys.forEach((key) => seenKeys.add(key));
    return !duplicate;
  });
}
function collapseWatched(list) {
  const kept = [];
  const byKey = new Map();
  const seenIds = new Set();
  for (const entry of list) {
    const id = entry.id;
    const hasId = id !== null && id !== undefined;
    const keys = [...seriesKeysFor(entry.aliases || [entry.title])];
    const mate = keys.map((key) => byKey.get(key)).find(Boolean) || null;
    const duplicate = (hasId && seenIds.has(id)) || mate !== null;
    if (hasId) seenIds.add(id);
    if (duplicate) {
      if (mate) {
        mate.aliases = [...new Set([...(mate.aliases || []), ...(entry.aliases || []), entry.title].filter(Boolean))];
      }
      keys.forEach((key) => { if (!byKey.has(key)) byKey.set(key, mate); });
      continue;
    }
    keys.forEach((key) => byKey.set(key, entry));
    kept.push(entry);
  }
  return kept;
}
function saveWatched() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(watched));
  updateCount();
}
function updateCount() {
  $('#watched-count').textContent = watched.length.toLocaleString();
  $('#nav-count').textContent = watched.length.toLocaleString();
}
function notify(message) {
  ui.toast.textContent = message;
  ui.toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ui.toast.classList.remove('show'), 2600);
}
function titleOf(anime) {
  return titleString(anime?.titles) || titleString(anime?.title) || 'Untitled anime';
}
function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}
function fillFilters() {
  GENRES.forEach((genre) => ui.genre.add(new Option(genre, genre)));
  const year = new Date().getFullYear();
  for (let value = year; value >= 1960; value--) ui.year.add(new Option(value, value));
}
function setView(view) {
  currentView = view;
  document.querySelectorAll('[data-view]').forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle('active', active);
    if (button.getAttribute('role') === 'tab') button.setAttribute('aria-selected', String(active));
  });
  if (view === 'shelf') {
    ui.kicker.textContent = 'YOUR WATCHED ANIME';
    ui.title.innerHTML = `My list <span class="results-count">${watched.length.toLocaleString()} titles</span>`;
    ui.line.textContent = '';
    ui.count.textContent = '';
    ui.loadMore.hidden = true;
    renderShelf();
  } else {
    ui.kicker.textContent = 'FIND YOUR NEXT WATCH';
    updateResultsHeading();
    renderResults();
    if (!results.length) searchAnime(1);
  }
}
function updateResultsHeading() {
  const query = ui.search.value.trim();
  const count = results.length ? `${results.length} shown` : '';
  const selected = selectedAnime.size ? ` · ${selectedAnime.size} selected` : '';
  ui.title.innerHTML = `${esc(query ? `Results for “${query}”` : 'Popular right now')} <span class="results-count">${count}${selected}</span>`;
}
function selectionKey(anime) {
  return `anime-${anime.id}`;
}
function bindSelectionButtons() {
  ui.grid.querySelectorAll('.select-anime').forEach((button) => button.addEventListener('click', () => {
    const key = button.dataset.selectionKey;
    const wasSelected = selectedAnime.has(key);
    if (wasSelected) selectedAnime.delete(key);
    else selectedAnime.add(key);
    const selected = !wasSelected;
    button.textContent = selected ? '✓ Selected' : 'Select';
    button.setAttribute('aria-pressed', String(selected));
    button.closest('.poster-card')?.classList.toggle('selected', selected);

    // Selecting from Discover also logs the anime so the watched counter reflects the action.
    if (selected && key.startsWith('anime-')) {
      const anime = results.find((item) => selectionKey(item) === key);
      if (anime && !matchingWatched(anime)) {
        watched.push({
          key: `anilist-${anime.id}`, id: anime.id, title: titleOf(anime), aliases: titlesFor(anime),
          coverImage: anime.coverImage?.large || '', year: anime.seasonYear || null,
          format: anime.format || '', episodes: anime.episodes || null,
          genres: anime.genres || [], score: anime.averageScore || null
        });
        saveWatched();
        notify('Added to your watched list');
      }
    }
    if (currentView === 'browse') updateResultsHeading();
    else ui.title.innerHTML = `My list <span class="results-count">${selectedAnime.size} selected</span>`;
  }));
}
function makeVariables(nextPage) {
  const selectedGenre = ui.genre.value;
  const adult = ui.adult.checked || selectedGenre === 'Hentai';
  if (selectedGenre === 'Hentai' && !ui.adult.checked) ui.adult.checked = true;
  return {
    page: nextPage, perPage: 50, search: ui.search.value.trim() || undefined,
    genre_in: selectedGenre && selectedGenre !== 'Hentai' ? [selectedGenre] : undefined,
    format_in: ui.format.value ? [ui.format.value] : undefined,
    seasonYear: ui.year.value ? Number(ui.year.value) : undefined,
    status: ui.status.value || undefined,
    sort: [ui.sort.value || 'POPULARITY_DESC'], isAdult: adult
  };
}
async function searchAnime(nextPage = 1) {
  if (busy && nextPage !== 1) return;
  const thisRequest = ++requestNumber;
  activeController?.abort();
  busy = true;
  ui.line.classList.remove('error');
  ui.line.innerHTML = '<span class="mini-spinner"></span> Loading 100 anime from AniList';
  ui.empty.hidden = true;
  if (nextPage === 1) {
    results = [];
    page = 1;
    hasNextPage = false;
    ui.grid.innerHTML = '';
    updateResultsHeading();
  }
  ui.loadMore.hidden = true;
  const controller = new AbortController();
  activeController = controller;
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const pagesToLoad = nextPage === 1 ? [1, 2] : [nextPage, nextPage + 1];
    const pagePayloads = await Promise.all(pagesToLoad.map(async (targetPage) => {
      const response = await fetch(API_URL, {
        method: 'POST', headers: {'Content-Type':'application/json','Accept':'application/json'},
        body: JSON.stringify({ query: QUERY, variables: makeVariables(targetPage) }), signal: controller.signal
      });
      if (!response.ok) throw new Error(response.status === 429 ? 'AniList is getting a lot of requests Try again in a moment' : `AniList returned an error (${response.status})`);
      const payload = await response.json();
      if (payload.errors?.length) throw new Error(payload.errors[0].message || 'AniList could not complete that search');
      return payload;
    }));
    if (thisRequest !== requestNumber) return;
    const pageData = pagePayloads.map((payload) => payload.data.Page);
    const loadedAnime = pageData.flatMap((data) => data.media);
    results = uniqueAnime(nextPage === 1 ? loadedAnime : results.concat(loadedAnime));
    page = pageData[pageData.length - 1].pageInfo.currentPage;
    hasNextPage = pageData[pageData.length - 1].pageInfo.hasNextPage;
    if (currentView === 'browse') {
      ui.line.textContent = results.length ? '' : 'No anime matched those filters';
      updateResultsHeading();
      renderResults();
      ui.loadMore.hidden = !hasNextPage;
    }
  } catch (error) {
    if (thisRequest !== requestNumber) return;
    if (currentView === 'browse') {
      const timedOut = error.name === 'AbortError';
      const offline = error.message.includes('Failed to fetch') || timedOut;
      ui.line.textContent = offline ? `${timedOut ? 'AniList took too long' : 'AniList is offline'} Showing your saved titles below` : error.message;
      ui.line.classList.add('error');
      if (!results.length) renderOfflineFallback();
    }
  } finally {
    clearTimeout(timeout);
    if (thisRequest === requestNumber) {
      activeController = null;
      busy = false;
    }
  }
}
function renderOfflineFallback() {
  const term = normalizeTitle(ui.search.value);
  const localItems = watched.filter((entry) => !term || normalizeTitle(entry.title).includes(term)).slice(0, 20);
  ui.grid.innerHTML = localItems.map((entry) => {
    const entryTitle = titleString(entry.title) || 'Untitled anime';
    const first = esc(entryTitle.trim().charAt(0).toUpperCase() || 'A');
    return `<article class="anime-card local-card"><div class="poster-wrap"><span class="poster-placeholder">${first}</span><span class="poster-shade"></span><span class="score-tag">ON YOUR LIST</span><span class="format-tag">SAVED</span></div><div class="card-body"><h3 class="card-title" title="${esc(entryTitle)}">${esc(entryTitle)}</h3><div class="card-meta">Saved on this device</div><div class="card-genres"><span class="genre-tag">Offline list</span></div><div class="card-actions"><span class="watched-button is-watched">✓ Watched</span><span class="details-link">AniList unavailable</span></div></div></article>`;
  }).join('');
  ui.empty.hidden = localItems.length > 0;
  if (!localItems.length) {
    ui.emptyTitle.textContent = term ? 'No saved title matches' : 'No saved titles yet';
    ui.emptyCopy.textContent = term ? 'Try another title or reconnect to search the full AniList catalog' : 'Reconnect to AniList to find and track anime';
  }
  ui.loadMore.hidden = true;
}
function renderResults() {
  ui.grid.innerHTML = results.map((anime) => {
    const displayTitle = titleOf(anime);
    const image = anime.coverImage?.large;
    const first = esc(displayTitle.trim().charAt(0).toUpperCase() || 'A');
    const key = selectionKey(anime);
    const selected = selectedAnime.has(key);
    return `<article class="anime-card poster-card${selected ? ' selected' : ''}"><div class="poster-wrap">${image ? `<img class="poster" src="${esc(image)}" alt="${esc(displayTitle)} cover art" loading="lazy" onload="this.nextElementSibling.style.display='none'" onerror="this.style.display='none'">` : ''}<span class="poster-placeholder">${first}</span></div><div class="anime-card-title" title="${esc(displayTitle)}">${esc(displayTitle)}</div><button class="select-anime" type="button" data-selection-key="${esc(key)}" aria-pressed="${selected}">${selected ? '✓ Selected' : 'Select'}</button></article>`;
  }).join('');
  ui.empty.hidden = results.length > 0;
  if (!results.length && !ui.line.classList.contains('error')) {
    ui.emptyTitle.textContent = 'No anime found';
    ui.emptyCopy.textContent = 'Try a different title or loosen up the filters';
  }
  bindSelectionButtons();
}
function renderShelf() {
  const term = normalizeTitle(ui.search.value);
  const filtered = watched.filter((entry) => !term || normalizeTitle(entry.title).includes(term) || (entry.aliases || []).some((title) => normalizeTitle(title).includes(term)));
  ui.title.innerHTML = `My list <span class="results-count">${filtered.length.toLocaleString()} of ${watched.length.toLocaleString()} titles</span>`;
  ui.grid.innerHTML = filtered.map((entry) => {
    const shelfTitle = titleString(entry.title) || 'Untitled anime';
    const image = entry.coverImage;
    const placeholder = esc(shelfTitle.trim().charAt(0).toUpperCase() || 'A');
    const key = entry.id ? `anime-${entry.id}` : `title-${normalizeTitle(shelfTitle)}`;
    const selected = selectedAnime.has(key);
    return `<article class="anime-card poster-card${selected ? ' selected' : ''}"><div class="poster-wrap">${image ? `<img class="poster" src="${esc(image)}" alt="${esc(shelfTitle)} cover art" loading="lazy" onload="this.nextElementSibling.style.display='none'" onerror="this.style.display='none'">` : ''}<span class="poster-placeholder">${placeholder}</span></div><div class="anime-card-title" title="${esc(shelfTitle)}">${esc(shelfTitle)}</div><button class="select-anime" type="button" data-selection-key="${esc(key)}" aria-pressed="${selected}">${selected ? '✓ Selected' : 'Select'}</button></article>`;
  }).join('');
  ui.empty.hidden = filtered.length > 0;
  ui.emptyTitle.textContent = 'Your shelf is empty';
  ui.emptyCopy.textContent = 'Search for anime and tap “Mark watched” to start your list';
  ui.line.textContent = '';
  bindSelectionButtons();
}
function toggleWatched(id) {
  const anime = results.find((item) => item.id === id);
  if (!anime) return;
  const existing = matchingWatched(anime);
  if (existing) {
    watched = watched.filter((item) => item !== existing);
    notify('Removed from your list');
  } else {
    watched.push({
      key: `anilist-${anime.id}`, id: anime.id, title: titleOf(anime), aliases: titlesFor(anime),
      coverImage: anime.coverImage?.large || '', year: anime.seasonYear || null,
      format: anime.format || '', episodes: anime.episodes || null,
      genres: anime.genres || [], score: anime.averageScore || null
    });
    notify('Added to your list');
  }
  saveWatched();
  renderResults();
}
function extractEntries(data) {
  if (Array.isArray(data)) return data;
  if (Array.isArray(data?.watched)) return data.watched;
  if (Array.isArray(data?.anime)) return data.anime;
  if (Array.isArray(data?.entries)) return data.entries;
  const lists = data?.data?.MediaListCollection?.lists || data?.MediaListCollection?.lists || [];
  if (lists.length) return lists.flatMap((list) => list.entries || []);
  if (Array.isArray(data?.data)) return data.data;
  return [];
}
function titleFromImported(entry) {
  const source = entry?.media || entry;
  const candidate = source?.title;
  if (typeof candidate === 'string') return candidate;
  return candidate?.english || candidate?.userPreferred || candidate?.romaji || candidate?.native || source?.name || source?.anime_title || source?.series_title || '';
}
function initializeList() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    watched = saved ? JSON.parse(saved) : [];
    if (!Array.isArray(watched)) watched = [];
  } catch {
    watched = [];
  }
  watched = watched
    .filter((entry) => entry && typeof entry === 'object')
    .map((entry) => {
      const title = titleString(entry.title) || 'Untitled anime';
      const aliases = [...new Set([title, ...(Array.isArray(entry.aliases) ? entry.aliases : [entry.title]).map(titleString)])].filter(Boolean);
      return { ...entry, title, aliases };
    });
  watched = collapseWatched(watched);
  saveWatched();
  updateCount();
  if (currentView === 'shelf') renderShelf();
  else if (results.length) renderResults();
}
function exportList() {
  const data = {
    source: 'AniLog', exported_at: new Date().toISOString(), total_watched: watched.length,
    watched: watched.map((entry) => ({
      id: entry.id || null, title: entry.title, aliases: entry.aliases || [entry.title],
      year: entry.year || null, format: entry.format || null, episodes: entry.episodes || null,
      genres: entry.genres || [], score: entry.score || null
    }))
  };
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type:'application/json'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = `anilog-watched-${new Date().toISOString().slice(0,10)}.json`;
  document.body.append(link); link.click(); link.remove(); URL.revokeObjectURL(url);
  notify(`Exported ${watched.length} anime`);
}
async function importList(file) {
  try {
    const data = JSON.parse(await file.text());
    const entries = extractEntries(data);
    if (!entries.length) throw new Error('Could not find anime titles in that JSON file');
    let added = 0;
    for (const entry of entries) {
      const media = entry?.media || entry;
      const title = titleFromImported(entry);
      if (!title) continue;
      const titles = typeof media.title === 'object' && media.title ? Object.values(media.title).filter((v) => typeof v === 'string' && v) : [title];
      const incomingKeys = seriesKeysFor([title, ...titles]);
      const alreadyListed = watched.some((item) => normalizeTitle(item.title) === normalizeTitle(title) || [...seriesKeysFor(item.aliases || [item.title])].some((key) => incomingKeys.has(key)));
      if (alreadyListed) continue;
      const cover = media.coverImage;
      watched.push({
        key: media.id ? `anilist-${media.id}` : `imported-${normalizeTitle(title)}`,
        id: media.id || null, title, aliases: [...new Set([title, ...titles])],
        coverImage: typeof cover === 'string' ? cover : (cover?.large || ''),
        year: media.year || media.seasonYear || null, format: media.format || '',
        episodes: media.episodes || null, genres: media.genres || [], score: media.score || media.averageScore || null
      });
      added++;
    }
    saveWatched();
    if (currentView === 'shelf') renderShelf();
    notify(added ? `Added ${added} anime to your list` : 'Those titles are already on your list');
  } catch (error) {
    notify(error.message || 'That file could not be imported');
  }
}

async function loadHeroBanner() {
  const host = document.getElementById('hero-banner');
  const intro = document.querySelector('.intro');
  if (!host || !intro) return;
  try {
    const sorts = [['POPULARITY_DESC'], ['TRENDING_DESC'], ['SCORE_DESC']];
    const response = await fetch(API_URL, {
      method: 'POST', headers: {'Content-Type':'application/json','Accept':'application/json'},
      body: JSON.stringify({ query: BANNER_QUERY, variables: { page: 1, perPage: 30, sort: sorts[Math.floor(Math.random() * sorts.length)] } })
    });
    if (!response.ok) return;
    const payload = await response.json();
    if (payload.errors?.length) return;
    const banners = (payload.data?.Page?.media || []).filter((item) => typeof item.bannerImage === 'string' && item.bannerImage);
    if (!banners.length) return;
    const pick = banners[Math.floor(Math.random() * banners.length)];
    const img = new Image();
    img.alt = '';
    img.decoding = 'async';
    img.onload = () => {
      host.append(img);
      intro.classList.add('banner-on');
    };
    img.onerror = () => {};
    img.src = pick.bannerImage;
  } catch {
    /* Offline or blocked: keep the plain background. */
  }
}

fillFilters();
ui.searchForm.addEventListener('submit', (event) => {
  event.preventDefault();
  if (currentView === 'shelf') renderShelf(); else searchAnime(1);
});
[ui.genre,ui.format,ui.year,ui.status,ui.sort,ui.adult].forEach((control) => control.addEventListener('change', () => {
  if (control === ui.genre && control.value === 'Hentai') ui.adult.checked = true;
  if (currentView === 'browse') searchAnime(1);
}));
$('#clear-filters').addEventListener('click', () => {
  ui.genre.value = ''; ui.format.value = ''; ui.year.value = ''; ui.status.value = ''; ui.sort.value = 'POPULARITY_DESC'; ui.adult.checked = false; ui.search.value = '';
  if (currentView === 'browse') searchAnime(1); else renderShelf();
});
$('#load-more').addEventListener('click', () => { if (!busy && hasNextPage) searchAnime(page + 1); });
document.querySelectorAll('[data-view]').forEach((button) => button.addEventListener('click', () => setView(button.dataset.view)));
$('#export-button').addEventListener('click', exportList);
$('#import-button').addEventListener('click', () => $('#import-file').click());
$('#import-file').addEventListener('change', (event) => {
  const file = event.target.files?.[0];
  if (file) importList(file);
  event.target.value = '';
});
initializeList();
searchAnime(1);
loadHeroBanner();
