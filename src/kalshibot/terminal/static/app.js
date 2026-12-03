'use strict';
// The terminal's page. It polls the local server (server.py) and renders what comes back.
// Units are the server's integers: price 1 = $0.0001, size 1 = 0.01 contract, money 1 = $0.000001.
// Text from Kalshi (titles, labels) only ever reaches the DOM as text nodes.

const PRICE = 10000, SIZE = 100, MICROS = 1e6, POLL_MS = 2000;
const $ = (id) => document.getElementById(id);
const color = (name) => getComputedStyle(document.body).getPropertyValue(name).trim();

const stored = (key, fallback) => {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
};
const store = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode */ } };

// What lasts for this tab only: the session token, and the account (a new launch starts on PAPER).
const session = (key, value) => {
  try {
    if (value === undefined) return sessionStorage.getItem(key);
    sessionStorage.setItem(key, value);
  } catch { /* private mode */ }
  return null;
};

// The launch URL carries the session token in its fragment; keep it for reloads, hide it.
const TOKEN = (() => {
  const found = location.hash.match(/token=([\w-]+)/);
  if (found) session('token', found[1]);
  history.replaceState(null, '', location.pathname);
  return session('token') || (found ? found[1] : '');
})();

const S = {
  account: session('account') === 'live' ? 'live' : 'paper',
  tab: stored('tab', 'positions'), watch: stored('watch', []),
  ticker: stored('ticker', null), hours: stored('hours', 24),
  status: null, state: null, market: null, candles: [], results: null, error: '',
  action: 'buy', contract: 'yes', updated: 0, busy: false,
};

// ---- helpers -------------------------------------------------------------------------

// A poll must not replace a button between its press and its release, or the click is
// lost: renders that follow a fetch wait until the pointer is up and the click has fired.
let pressing = false;
document.addEventListener('pointerdown', () => { pressing = true; }, true);
for (const name of ['pointerup', 'pointercancel']) {
  document.addEventListener(name, () => { pressing = false; }, true);
}
const released = () => (pressing ? new Promise((resolve) => {
  const done = () => setTimeout(resolve, 50);
  document.addEventListener('pointerup', done, { once: true, capture: true });
  document.addEventListener('pointercancel', done, { once: true, capture: true });
}) : null);

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key === 'on') for (const [name, fn] of Object.entries(value)) el.addEventListener(name, fn);
    else el.setAttribute(key, value === true ? '' : value);
  }
  el.append(...kids.flat().filter((kid) => kid != null && kid !== false));
  return el;
}

/** Call the server. An error from a write carries `unknown` when the write may still have
 *  happened: the server said so, or never answered. */
async function api(path, body) {
  let response;
  try {
    response = await fetch(path, {
      method: body ? 'POST' : 'GET',
      headers: { 'X-Terminal-Token': TOKEN, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw Object.assign(new Error('no answer from the terminal (is it still running?)'), { unknown: Boolean(body) });
  }
  const data = await response.json().catch(() => null);  // null: an answer cut off or not ours
  if (!response.ok || data === null) {
    throw Object.assign(new Error((data && data.error) || response.statusText || 'unreadable answer'),
      { unknown: data ? data.unknown : Boolean(body) });
  }
  return data;
}

const failed = (what, error) => say(
  `${what} ${error.unknown ? 'OUTCOME UNKNOWN, check ORDERS before sending again' : 'refused'}: ${error.message}`, 'error');

const cents = (u) => (u == null ? '–' : (u / 100).toFixed(u % 100 ? (u % 10 ? 2 : 1) : 0) + '¢');
const qty = (u) => (u / SIZE).toLocaleString('en-US', { maximumFractionDigits: 2 });
const usd = (m, digits = 2) => (m < 0 ? '−$' : '$') + (Math.abs(m) / MICROS).toLocaleString(
  'en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
const signed = (m) => (m > 0 ? '+' : '') + usd(m);
const pct = (x) => (x == null ? '–' : (x > 0 ? '+' : x < 0 ? '−' : '') + Math.abs(x * 100).toFixed(1) + '%');
const tone = (m) => (m > 0 ? 'up' : m < 0 ? 'down' : '');
const clock = (iso) => new Date(iso).toLocaleTimeString('en-US', { hour12: false });
const stamp = (iso) => new Date(iso).toLocaleString('en-US', {
  month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
const money = (m, cls = tone(m)) => h('span', { class: cls }, signed(m));
const item = (name, value, cls) => h('div', null, h('dt', null, name), h('dd', { class: cls }, value));
const held = (count, yes) => (yes == null ? null : count > 0 ? yes : PRICE - yes);  // price of the contract held

function span(ms) {
  const minutes = Math.round(Math.abs(ms) / 60000);
  if (minutes < 60) return minutes + 'm';
  if (minutes < 48 * 60) return (minutes / 60).toFixed(1) + 'h';
  return Math.round(minutes / 1440) + 'd';
}

function say(text, kind = '') {
  $('msg').textContent = text;
  $('msg').className = kind;
}

// A fill or order in words. An ask sells YES, which is buying NO at the complement.
const phrase = (side, price) => (side === 'bid'
  ? `BUY YES ${cents(price)}` : `SELL YES ${cents(price)} · BUY NO ${cents(PRICE - price)}`);

function table(heads, rows, empty) {
  if (!rows.length) return h('div', { class: 'empty' }, empty);
  return h('table', null,
    h('thead', null, h('tr', null, heads.map((head) => (typeof head === 'string'
      ? h('th', null, head) : h('th', { class: 'text' }, head.text))))),
    h('tbody', null, rows));
}

/** Rebuild `el` only when `value` changed, so rows keep their hover and scroll and a
 *  button isn't swapped for an identical one mid-click. */
const built = new WeakMap();
function keyed(el, value, build) {
  const key = JSON.stringify(value);
  if (built.get(el) === key) return;
  built.set(el, key);
  el.replaceChildren(...[build()].flat().filter(Boolean));
}

const canTrade = () => S.account === 'paper' || Boolean(S.status && S.status.live_can_trade);

const marketCell = (row) => h('td', { class: 'text' },
  h('button', { class: 'link', type: 'button', on: { click: () => openMarket(row.ticker) } }, row.ticker),
  row.yes ? h('span', { class: 'muted' }, '  ' + row.yes) : null);

function confirmed(title, lines, yes) {
  $('dialog-title').textContent = title;
  $('dialog-body').replaceChildren(...lines.map((line) => (typeof line === 'string' ? h('div', null, line) : line)));
  $('dialog-yes').textContent = yes;
  const dialog = $('dialog');
  dialog.returnValue = 'cancel';
  dialog.showModal();
  $('dialog-no').focus();
  return new Promise((resolve) => dialog.addEventListener(
    'close', () => resolve(dialog.returnValue === 'ok'), { once: true }));
}

// ---- layout --------------------------------------------------------------------------

// A .split bar sizes the pane its data-size names, and a [data-fold] button folds a pane to
// its header; style.css lays both out from one CSS variable per pane. localStorage keeps it.
const MIN_PANE = 80, MIN_REST = 160;  // px: the least a drag leaves its pane, and the others
const saved = stored('layout', {});
const layout = { sizes: { ...saved.sizes }, folded: Array.isArray(saved.folded) ? saved.folded : [] };

function renderLayout() {
  for (const bar of document.querySelectorAll('.split')) {
    const name = bar.dataset.size, folded = layout.folded.includes(name), size = layout.sizes[name];
    $(name).classList.toggle('folded', folded);
    bar.title = folded ? 'Restore' : 'Drag to resize · double-click to reset';
    if (folded || size > 0) document.documentElement.style.setProperty(`--${name}`, folded ? 'auto' : `${size}px`);
    else document.documentElement.style.removeProperty(`--${name}`);
  }
  for (const button of document.querySelectorAll('[data-fold]')) {
    const open = !layout.folded.includes(button.dataset.fold);
    button.setAttribute('aria-expanded', String(open));
    button.title = open ? 'Minimize' : 'Restore';
  }
  store('layout', layout);
}

// A click that folds a pane or resets a bar moves panes under the pointer, so for a moment after
// one, presses and clicks are dropped: a double-click's next click must not land on what arrived
// (SEND, say), nor its press focus it.
let settling = 0;  // performance.now() until which they are dropped
for (const type of ['mousedown', 'click']) {
  document.addEventListener(type, (event) => {
    if (performance.now() >= settling) return;
    event.stopPropagation();
    event.preventDefault();
  }, true);
}
const settle = () => { settling = performance.now() + 500; };

function fold(name, on = !layout.folded.includes(name)) {
  if (on === layout.folded.includes(name)) return;
  layout.folded = layout.folded.filter((other) => other !== name).concat(on ? [name] : []);
  renderLayout();
  settle();
}

/** A press on a bar: restore its pane if folded, else size the pane as the pointer moves. */
function dragBar(event) {
  const bar = event.target.closest('.split');
  if (!bar || event.button) return;
  event.preventDefault();
  const name = bar.dataset.size, pane = $(name);
  if (layout.folded.includes(name)) return fold(name, false);
  const [along, at] = bar.dataset.axis === 'x' ? ['width', 'clientX'] : ['height', 'clientY'];
  const size = pane.getBoundingClientRect()[along], from = event[at];
  const most = bar.parentElement.getBoundingClientRect()[along] - MIN_REST;
  const grow = bar.previousElementSibling === pane ? 1 : -1;  // moving a bar away from its pane grows it
  bar.setPointerCapture(event.pointerId);
  bar.classList.add('dragging');
  bar.onpointermove = (move) => {
    layout.sizes[name] = Math.round(Math.max(MIN_PANE, Math.min(most, size + grow * (move[at] - from))));
    renderLayout();
  };
  bar.onlostpointercapture = () => {
    bar.onpointermove = null;
    bar.classList.remove('dragging');
  };
}

// ---- top bar -------------------------------------------------------------------------

function renderTop() {
  document.body.dataset.account = S.account;
  for (const button of $('mode').children) {
    button.setAttribute('aria-pressed', String(button.dataset.account === S.account));
  }
  const status = S.status || {};
  $('mode').children[1].disabled = !status.live;
  $('mode').children[1].title = status.live ? 'Your Kalshi account' : status.live_note || '';
  $('banner').textContent = S.account === 'paper'
    ? 'PAPER TRADING · simulated fills · nothing is sent to Kalshi'
    : status.live_can_trade ? `LIVE · REAL MONEY · up to ${usd(status.max_order)} an order` : 'LIVE · READ ONLY';
  const sum = S.state && S.state.account === S.account ? S.state.summary : null;
  $('summary').replaceChildren(...(sum ? [
    item('CASH', usd(sum.cash)),
    sum.available !== sum.cash ? item('FREE', usd(sum.available)) : null,
    item('POSITIONS', usd(sum.value)),
    item('EQUITY', usd(sum.equity)),
    item('UNRL', signed(sum.unrealized), tone(sum.unrealized)),
    item('REAL', signed(sum.realized), tone(sum.realized)),
    item('TODAY', signed(sum.today), tone(sum.today)),
  ].filter(Boolean) : []));
}

function renderClock() {
  const age = S.updated ? Math.round((Date.now() - S.updated) / 1000) : null;
  $('clock').textContent = clock(Date.now())
    + (age == null ? '' : age > 5 ? ` · data ${age}s old` : ' · live data');
  $('clock').className = age != null && age > 5 ? 'stale' : '';
}

// ---- watchlist and finding markets ---------------------------------------------------

function star(ticker) {
  const on = S.watch.includes(ticker);
  return h('button', {
    class: 'star' + (on ? ' on' : ''), type: 'button', title: on ? 'Remove from watchlist' : 'Add to watchlist',
    'aria-label': on ? 'Remove from watchlist' : 'Add to watchlist',
    on: { click: (event) => {
      event.stopPropagation();
      S.watch = on ? S.watch.filter((t) => t !== ticker) : [...S.watch, ticker];
      store('watch', S.watch);
      renderWatch(); renderResults(); refresh();
    } },
  }, on ? '★' : '☆');
}

const pickRow = (onPick, ...cells) => h('tr', { class: 'pick', on: { click: onPick } }, cells);

function renderWatch() {
  const quotes = (S.state && S.state.watch) || {};
  keyed($('watch'), [S.watch, S.watch.map((t) => quotes[t])], () => table(
    [{ text: 'MARKET' }, 'BID', 'ASK'], S.watch.map((ticker) => {
      const q = quotes[ticker] || {};
      return pickRow(() => openMarket(ticker),
        h('td', { class: 'text', title: q.title || '' }, star(ticker), ' ' + ticker,
          q.yes ? h('span', { class: 'muted' }, ' ' + q.yes) : null),
        h('td', null, cents(q.bid)), h('td', null, cents(q.ask)));
    }), 'Star a market (☆) to keep its quote here.'));
}

const HELP = [
  ['KXHIGHNY', 'a series: lists its open markets'],
  ['KXHIGHNY-26DEC02-T55', 'a market: opens it'],
  ['bitcoin price', 'any words: searches series'],
  ['POS · ORD · FILLS · TRADES · PERF', 'switch the bottom panel'],
  ['PAPER · LIVE', 'switch account'],
  ['RESET', 'start the paper account over'],
  ['LAYOUT', 'put every panel back'],
  ['/', 'jump to the command line; Esc leaves it'],
];

function renderResults() {
  const box = $('results'), found = S.results;
  if (!found || found.kind === 'help') {
    $('results-title').textContent = 'FIND MARKETS';
    box.replaceChildren(h('dl', { class: 'help' },
      HELP.flatMap(([what, does]) => [h('dt', null, what), h('dd', null, does)])));
  } else if (found.kind === 'search') {
    $('results-title').textContent = `SERIES · ${found.series.length} FOUND`;
    box.replaceChildren(table([{ text: 'SERIES' }, { text: 'TITLE' }], found.series.map((s) => pickRow(
      () => lookup(s.ticker),
      h('td', { class: 'text' }, s.ticker), h('td', { class: 'text wrap', title: s.category || '' }, s.title || ''))),
      'Nothing matched. Try a series ticker such as KXHIGHNY.'));
  } else {
    $('results-title').textContent = `OPEN MARKETS · ${found.events.length} EVENT${found.events.length === 1 ? '' : 'S'}`;
    box.replaceChildren(...found.events.flatMap((event) => [
      h('div', { class: 'row-title', title: event.title }, `${event.title} ${event.sub_title}`),
      table([{ text: 'MARKET' }, 'BID', 'ASK', 'LAST'], event.markets.map((m) => pickRow(() => openMarket(m.ticker),
        h('td', { class: 'text', title: m.ticker }, star(m.ticker), ' ' + m.label),
        h('td', null, cents(m.bid)), h('td', null, cents(m.ask)), h('td', null, cents(m.last)))),
        'No markets.'),
    ]));
  }
}

async function lookup(query) {
  say(`Looking up ${query}…`);
  try {
    const found = await api('/api/lookup?q=' + encodeURIComponent(query));
    if (found.kind === 'market') return openMarket(found.ticker);
    S.results = found;
    renderResults();
    say('');
  } catch (error) { say(error.message, 'error'); }
}

// ---- market: book, chart, tape -------------------------------------------------------

async function openMarket(ticker) {
  if (ticker !== S.ticker) $('price').value = '';  // a price belongs to the market it was read from
  S.ticker = ticker;
  S.market = null;
  S.candles = [];
  store('ticker', ticker);
  renderMarket();
  await Promise.all([refreshMarket(), refreshCandles()]);
  say('');
}

async function refreshMarket() {
  if (!S.ticker) return;
  const ticker = S.ticker;
  try {
    const market = await api('/api/market?ticker=' + encodeURIComponent(ticker));
    await released();
    if (ticker !== S.ticker) return;
    S.market = market;
    renderMarket();
  } catch (error) { say(error.message, 'error'); }
}

async function refreshCandles() {
  if (!S.ticker) return;
  const ticker = S.ticker;
  try {
    const candles = await api(`/api/candles?ticker=${encodeURIComponent(ticker)}&hours=${S.hours}`);
    if (ticker !== S.ticker) return;
    S.candles = candles;
    drawPrice();
  } catch { /* the chart keeps its last frame */ }
}

function level(kind, yesPrice, size, most) {
  const bar = h('i');
  bar.style.width = Math.max(2, 100 * size / most) + '%';
  return h('div', {
    class: 'level ' + kind, title: 'Use this price',
    on: { click: () => setPrice(S.contract === 'yes' ? yesPrice : PRICE - yesPrice) },
  }, bar, h('span', null, cents(yesPrice)), h('span', null, qty(size)));
}

function renderMarket() {
  const data = S.market;
  for (const button of $('range').children) {
    button.setAttribute('aria-pressed', String(Number(button.dataset.hours) === S.hours));
  }
  if (!data) {
    $('market-title').textContent = S.ticker ? `MARKET · ${S.ticker}` : 'MARKET';
    $('market-meta').replaceChildren(h('span', { class: 'muted' },
      S.ticker ? 'Loading…' : 'Type a series or market ticker above, or pick one on the left.'));
    $('book').replaceChildren();
    $('tape').replaceChildren();
    renderTicket();
    return;
  }
  const m = data.market;
  $('market-title').textContent = `${m.ticker} · ${m.title}`;
  $('market-title').title = m.rules_primary || '';
  const fact = (name, value) => h('span', null, h('span', { class: 'muted' }, name + ' '), h('b', null, value));
  const closes = new Date(m.close_time) - Date.now();
  $('market-meta').replaceChildren(...[
    fact('YES =', m.yes_sub_title || 'yes'),
    fact('STATUS', (m.status || '').toUpperCase() + (m.result ? ` (${m.result.toUpperCase()})` : '')),
    fact('CLOSES', (closes > 0 ? 'in ' : '') + span(closes) + (closes > 0 ? '' : ' ago')),
    fact('VOL', qty(m.volume)), fact('OPEN INT', qty(m.open_interest)),
    fact('TAKER FEE @50¢', (data.fees.taker * 25).toFixed(2) + '¢'),
    data.fees.maker ? fact('MAKER', (data.fees.maker * 25).toFixed(2) + '¢') : null].filter(Boolean));

  // Kalshi lists bids on both sides: a NO bid at n is a YES ask at 1 − n.
  const asks = data.book.no.map(([price, size]) => [PRICE - price, size]).reverse();
  const bids = data.book.yes;
  const most = Math.max(1, ...asks.map((l) => l[1]), ...bids.map((l) => l[1]));
  const { bid, ask } = data.book;
  $('book').replaceChildren(
    ...asks.map(([price, size]) => level('ask', price, size, most)),
    h('div', { class: 'spread' }, bid != null && ask != null
      ? `spread ${cents(ask - bid)} · mid ${cents((bid + ask) / 2)}` : 'one-sided book'),
    ...bids.map(([price, size]) => level('bid', price, size, most)));

  $('tape').replaceChildren(table([{ text: 'TIME' }, 'YES', 'SIZE', 'TAKER'], data.trades.map((t) => h('tr', null,
    h('td', { class: 'text muted' }, clock(t.time)), h('td', null, cents(t.price)),
    h('td', null, qty(t.count)),
    h('td', { class: 'muted' }, t.taker === 'bid' ? 'bought' : t.taker === 'ask' ? 'sold' : ''))),
    'No trades yet.'));
  renderTicket();
  drawPrice();
}

function drawPrice() {
  const rows = S.candles;
  const quote = S.market ? S.market.book : {};
  const column = (i) => rows.filter((r) => r[i] != null).map((r) => [r[0] * 1000, r[i]]);
  const series = [
    { name: 'BID', color: color('--bid'), step: true, points: column(1) },
    { name: 'ASK', color: color('--ask'), step: true, points: column(2) },
    { name: 'LAST', color: color('--last'), points: column(3) },
  ];
  const latest = { BID: quote.bid, ASK: quote.ask, LAST: series[2].points.length ? series[2].points.at(-1)[1] : null };
  $('legend').replaceChildren(...series.map((s) => {
    const key = h('span', { class: 'key' }, `${s.name} `, h('b', null, cents(latest[s.name])));
    key.style.setProperty('--key', s.color);
    return key;
  }));
  lineChart($('price-chart'), { series, format: cents, empty: S.ticker ? 'No quotes in this range.' : '' });
}

// ---- order ticket --------------------------------------------------------------------

function setPrice(units) {
  $('price').value = units == null ? '' : String(units / 100);  // no quote: no price
  renderTicket();
}

function position() {
  const rows = (S.state && S.state.account === S.account && S.state.positions) || [];
  return rows.find((p) => p.ticker === S.ticker) || null;
}

/** The ticket as an order on the YES book, or null while it is incomplete. */
function ticketOrder() {
  const text = $('qty').value.trim(), price = Number($('price').value);
  if (!S.market || !/^\d+$/.test(text) || !(Number(text) > 0) || !(price > 0 && price < 100)) return null;
  const units = Math.round(price * 100);
  const yes = S.contract === 'yes' ? units : PRICE - units;
  return {
    body: {
      ticker: S.market.market.ticker, side: (S.action === 'buy') === (S.contract === 'yes') ? 'bid' : 'ask',
      price: (yes / PRICE).toFixed(4), count: `${text}.00`, time_in_force: $('tif').value,
      post_only: $('post').checked,
    },
    yes, n: Number(text),
    words: `${S.action.toUpperCase()} ${text} ${S.contract.toUpperCase()} @ ${cents(units)}`,
  };
}

function renderTicket() {
  for (const button of document.querySelectorAll('#order [data-action]')) {
    button.setAttribute('aria-pressed', String(button.dataset.action === S.action));
  }
  for (const button of document.querySelectorAll('#order [data-contract]')) {
    button.setAttribute('aria-pressed', String(button.dataset.contract === S.contract));
  }
  $('post').disabled = $('tif').value !== 'good_till_canceled';
  if ($('post').disabled) $('post').checked = false;
  $('ticket-title').textContent = `ORDER TICKET · ${S.account.toUpperCase()}`;
  const m = S.market && S.market.market;
  $('ticket-market').replaceChildren(...(m ? [h('b', null, m.ticker), h('div', { class: 'muted' }, 'YES = ' + (m.yes_sub_title || 'yes'))]
    : ['Open a market to trade it.']));

  const order = ticketOrder(), pos = position(), lines = [];
  if (order) {
    const direction = order.body.side === 'bid' ? 1 : -1, count = order.n * SIZE, have = pos ? pos.count : 0;
    const closing = have * direction < 0 ? Math.min(count, Math.abs(have)) : 0, opening = count - closing;
    const buys = held(direction, order.yes), p = order.yes / PRICE;
    const fee = S.market.fees.taker * order.n * p * (1 - p) * MICROS;
    if (closing) lines.push(['Closes', `${qty(closing)} ${have > 0 ? 'YES' : 'NO'} for ${usd(closing * held(have, order.yes))}`]);
    if (opening) {
      if (S.action === 'sell') lines.push(['Opens', `${qty(opening)} ${direction > 0 ? 'YES' : 'NO'} @ ${cents(buys)}`]);
      lines.push(['Cost', usd(opening * buys)], ['Pays if right', usd(opening * PRICE)],
        ['Profit if right', usd(opening * (PRICE - buys) - fee)]);
    }
    lines.push(['Fee if taken', '≈ ' + usd(fee, 4)]);
  }
  $('preview').replaceChildren(...lines.flatMap(([name, value]) => [h('dt', null, name), h('dd', null, value)]));
  $('send').disabled = !order || !canTrade() || S.busy;
  $('send').textContent = !canTrade() ? 'LIVE ORDERS ARE OFF' : order ? `${S.account.toUpperCase()} · ${order.words}` : 'SEND';
  $('send').title = canTrade() ? '' : (S.status && S.status.live_note) || '';

  keyed($('held'), pos && [pos.ticker, pos.count, pos.cost], () => {
    if (!pos || !pos.count) return [];
    const side = pos.count > 0 ? 'yes' : 'no';
    return [
      `You hold ${qty(Math.abs(pos.count))} ${side.toUpperCase()} @ ${cents(Math.round(pos.cost / Math.abs(pos.count)))}  `,
      h('button', { type: 'button', on: { click: () => {
        const now = position() || pos;  // quotes move while the button stands
        S.action = 'sell'; S.contract = side;
        $('qty').value = String(Math.floor(Math.abs(now.count) / SIZE));
        $('tif').value = 'immediate_or_cancel';
        setPrice(held(now.count, now.count > 0 ? now.bid : now.ask));
      } } }, 'CLOSE AT BID')];
  });
}

async function sendOrder(event) {
  event.preventDefault();
  const order = ticketOrder();
  if (!order || S.busy) return;
  const account = S.account, { body, words, n } = order;
  if (account === 'live') {
    const ok = await confirmed('LIVE ORDER · REAL MONEY', [
      h('b', null, words), body.ticker,
      $('tif').selectedOptions[0].textContent + (body.post_only ? ' · post only' : ''),
      h('div', { class: 'muted' }, `Sent to Kalshi as ${phrase(body.side, order.yes)}.`),
    ], 'SEND LIVE ORDER');
    if (!ok) return say('Live order not sent.');
  }
  S.busy = true;
  renderTicket();
  say(`Sending ${words}…`);
  try {
    const placed = await api('/api/orders', { account, ...body });
    const rest = placed.remaining ? `, ${qty(placed.remaining)} resting` : placed.filled < n * SIZE ? ', rest dropped' : '';
    say(`${account.toUpperCase()} ${words}: ${qty(placed.filled)} filled${rest}.`, 'ok');
  } catch (error) {
    failed(`${account.toUpperCase()} order`, error);
  }
  S.busy = false;
  await Promise.all([refresh(), refreshMarket()]);
}

async function cancelOrder(order) {
  if (S.account === 'live' && !(await confirmed('CANCEL LIVE ORDER', [phrase(order.side, order.price), order.ticker], 'CANCEL ORDER'))) return;
  try {
    await api('/api/cancel', { account: S.account, order_id: order.order_id, ticker: order.ticker });
    say('Order canceled.', 'ok');
  } catch (error) {
    failed('Cancel', error);
  }
  refresh();
}

async function resetPaper() {
  const input = h('input', { value: S.state ? String(S.state.summary.start_cash / MICROS) : '', inputmode: 'decimal' });
  const ok = await confirmed('RESET PAPER ACCOUNT', [
    'Start over with fresh cash. The current paper account is kept in a dated file beside the new one.',
    h('label', null, 'Starting cash ($)', input)], 'RESET');
  if (!ok) return;
  try {
    const done = await api('/api/paper/reset', { start_cash: input.value.trim() });
    say(`Paper account reset. Old account kept as ${done.archived}.`, 'ok');
  } catch (error) { say(error.message, 'error'); }
  refresh();
}

// ---- bottom panel --------------------------------------------------------------------

const TABS = {
  positions(state) {
    return table([{ text: 'MARKET' }, 'HOLD', 'QTY', 'AVG', 'BID', 'ASK', 'VALUE', 'COST', 'UNRL P&L', 'UNRL %', 'REALIZED', 'FEES', { text: 'STATUS' }],
      state.positions.map((p) => {
        const size = Math.abs(p.count);
        // quotes for the contract held: a NO holder sells at 1 − the YES ask
        const bid = held(p.count, p.count > 0 ? p.bid : p.ask), ask = held(p.count, p.count > 0 ? p.ask : p.bid);
        return h('tr', null, marketCell(p),
          h('td', null, p.count > 0 ? 'YES' : 'NO'), h('td', null, qty(size)),
          h('td', null, cents(Math.round(p.cost / size))), h('td', null, cents(bid)), h('td', null, cents(ask)),
          h('td', null, usd(p.value)), h('td', null, usd(p.cost)),
          h('td', null, money(p.unrealized)),
          h('td', { class: tone(p.unrealized) }, pct(p.cost ? p.unrealized / p.cost : null)),
          h('td', null, money(p.realized)), h('td', null, usd(p.fees)),
          h('td', { class: 'text muted' }, p.status));
      }), 'No open positions. Value and P&L are marked at the bid: what selling now would fetch.');
  },
  orders(state) {
    return table([{ text: 'PLACED' }, { text: 'MARKET' }, { text: 'ORDER' }, 'QTY', 'FILLED', 'LEFT', 'MKT BID', 'MKT ASK', ''],
      state.orders.map((o) => h('tr', null,
        h('td', { class: 'text muted' }, stamp(o.created)), marketCell(o),
        h('td', { class: 'text' }, phrase(o.side, o.price)),
        h('td', null, qty(o.count)), h('td', null, qty(o.filled)), h('td', null, qty(o.remaining)),
        h('td', null, cents(o.bid)), h('td', null, cents(o.ask)),
        h('td', null, h('button', { type: 'button', disabled: !canTrade(), on: { click: () => cancelOrder(o) } }, 'CANCEL')))),
      'No resting orders.');
  },
  fills(state) {
    return table([{ text: 'TIME' }, { text: 'MARKET' }, { text: 'FILL' }, 'QTY', 'VALUE', 'FEE', { text: 'AS' }],
      state.fills.map((f) => h('tr', null,
        h('td', { class: 'text muted' }, stamp(f.time)), marketCell(f),
        h('td', { class: 'text' }, phrase(f.side, f.price)), h('td', null, qty(f.count)),
        h('td', null, usd(f.count * held(f.side === 'bid' ? 1 : -1, f.price))), h('td', null, usd(f.fee, 4)),
        h('td', { class: 'text muted' }, f.taker ? 'taker' : 'maker'))),
      'No fills yet.');
  },
  trades(state) {
    return table([{ text: 'CLOSED' }, { text: 'MARKET' }, 'HELD', 'QTY', 'COST', 'NET P&L', 'RETURN', 'FEES', 'FOR', { text: 'EXIT' }],
      state.trips.map((t) => h('tr', null,
        h('td', { class: 'text muted' }, stamp(t.closed)), marketCell(t),
        h('td', null, t.side.toUpperCase()), h('td', null, qty(t.count)), h('td', null, usd(t.cost)),
        h('td', null, money(t.pnl)), h('td', { class: tone(t.pnl) }, pct(t.cost ? t.pnl / t.cost : null)),
        h('td', null, usd(t.fees, 4)), h('td', null, span(new Date(t.closed) - new Date(t.opened))),
        h('td', { class: 'text muted' }, t.settled ? 'settled' : 'sold'))),
      'No closed trades yet. A trade is one market held from flat back to flat, net of fees.');
  },
  perf(state) {
    const s = state.stats;
    const maybe = (m) => (m == null ? '–' : signed(Math.round(m)));
    const equity = h('canvas', { role: 'img', 'aria-label': 'Cumulative net P&L of closed trades' });
    const daily = h('canvas', { role: 'img', 'aria-label': 'Net P&L by day' });
    const box = h('div', { class: 'perf' },
      h('dl', { class: 'tiles scroll' },
        item('NET P&L, CLOSED TRADES', signed(s.pnl), tone(s.pnl)),
        item('OPEN P&L AT BID', signed(state.summary.unrealized), tone(state.summary.unrealized)),
        item('WIN RATE', s.win_rate == null ? '–' : `${(s.win_rate * 100).toFixed(0)}%  (${s.wins}W ${s.losses}L)`),
        item('PROFIT FACTOR', s.profit_factor == null ? '–' : s.profit_factor.toFixed(2)),
        item('AVG WIN', maybe(s.avg_win), 'up'), item('AVG LOSS', maybe(s.avg_loss), 'down'),
        item('BEST TRADE', maybe(s.best), tone(s.best)), item('WORST TRADE', maybe(s.worst), tone(s.worst)),
        item('PER TRADE', maybe(s.expectancy), tone(s.expectancy)),
        item('RETURN ON COST', pct(s.return_on_cost), tone(s.return_on_cost)),
        item('MAX DRAWDOWN', usd(s.drawdown)), item('FEES PAID', usd(state.summary.fees)),
        item('CLOSED TRADES', String(s.trips)),
        item('FILLS', `${s.fills}  (${s.fills ? Math.round(100 * s.taker_fills / s.fills) : 0}% taker)`)),
      h('div', { class: 'charts' },
        h('figure', null, h('figcaption', null, 'CUMULATIVE NET P&L · closed trades'), h('div', { class: 'plot' }, equity)),
        h('figure', null, h('figcaption', null, 'NET P&L BY DAY'), h('div', { class: 'plot' }, daily))),
      h('div', { class: 'scroll' }, table([{ text: 'SERIES' }, 'TRADES', 'NET P&L'], s.series.map(([name, pnl, count]) => pickRow(
        () => lookup(name),
        h('td', { class: 'text' }, name), h('td', null, String(count)), h('td', null, money(pnl)))), 'No closed trades yet.')));
    requestAnimationFrame(() => {
      lineChart(equity, {
        series: [{ name: 'NET P&L', color: color('--amber'), step: true,
          points: s.curve.map(([t, v]) => [new Date(t).getTime(), v]) }],
        format: (v) => signed(Math.round(v)), zero: true, empty: 'No closed trades yet.' });
      barChart(daily, s.days, 'No closed trades yet.');
    });
    return box;
  },
};

// What each tab draws from: the panel is rebuilt only when this changes, so rows keep
// their hover and scroll, and a chart under the pointer keeps its crosshair.
const SHOWN = {
  positions: (s) => s.positions, orders: (s) => s.orders, fills: (s) => s.fills,
  trades: (s) => s.trips, perf: (s) => [s.stats, s.summary.unrealized, s.summary.fees],
};

function renderTab() {
  const state = S.state && S.state.account === S.account ? S.state : null;
  for (const button of $('tabs').children) {
    const count = state && { positions: state.positions.length, orders: state.orders.length }[button.dataset.tab];
    button.setAttribute('aria-selected', String(button.dataset.tab === S.tab));
    button.textContent = button.dataset.label + (count ? ` ${count}` : '');
  }
  keyed($('tab'), [S.account, S.tab, state ? SHOWN[S.tab](state) : S.error],
    () => (state ? TABS[S.tab](state) : h('div', { class: 'empty' }, S.error || 'Loading…')));
}

// ---- charts (canvas) -----------------------------------------------------------------

function surface(canvas) {
  const box = canvas.getBoundingClientRect(), ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(box.width * ratio);
  canvas.height = Math.round(box.height * ratio);
  const g = canvas.getContext('2d');
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
  g.font = '11px ui-monospace, Menlo, monospace';
  return [g, box.width, box.height];
}

function tip(event, rows) {
  const box = $('tip');
  box.hidden = !rows;
  if (!rows) return;
  box.replaceChildren(...rows.map(([value, label, key]) => {
    const row = h('div', null, h('b', null, value), h('span', { class: 'muted' }, label));
    if (key) { row.firstChild.className = 'key'; row.firstChild.style.setProperty('--key', key); }
    return row;
  }));
  const wide = box.offsetWidth, x = event.clientX + 14;
  box.style.left = (x + wide > window.innerWidth ? event.clientX - wide - 14 : x) + 'px';
  box.style.top = Math.max(4, event.clientY - box.offsetHeight - 10) + 'px';
}

const PAD = { l: 8, r: 58, t: 8, b: 18 };  // plot margins; the right one holds the axis labels
const axisTime = (ms, wide) => new Date(ms).toLocaleString('en-US', wide
  ? { month: 'short', day: 'numeric' } : { hour: '2-digit', minute: '2-digit', hour12: false });

/** Lines over time with a crosshair that reads every series at the pointer's time. */
function lineChart(canvas, { series, format, zero = false, empty = '' }) {
  const draw = (hoverX) => {
    const [g, w, hgt] = surface(canvas), pad = PAD;
    const all = series.flatMap((s) => s.points);
    g.fillStyle = color('--muted');
    if (!all.length) { g.textAlign = 'center'; g.fillText(empty, w / 2, hgt / 2); return null; }
    let x0 = Math.min(...all.map((p) => p[0])), x1 = Math.max(...all.map((p) => p[0]));
    let y0 = Math.min(...all.map((p) => p[1]), zero ? 0 : Infinity), y1 = Math.max(...all.map((p) => p[1]), zero ? 0 : -Infinity);
    if (x0 === x1) x1 = x0 + 1;
    const room = (y1 - y0 || Math.abs(y1) || 1) * 0.1;
    y0 -= room; y1 += room;
    const X = (x) => pad.l + (x - x0) / (x1 - x0) * (w - pad.l - pad.r);
    const Y = (y) => pad.t + (y1 - y) / (y1 - y0) * (hgt - pad.t - pad.b);
    g.lineWidth = 1; g.strokeStyle = color('--line'); g.textAlign = 'left'; g.textBaseline = 'middle';
    for (let i = 0; i <= 4; i++) {
      const y = y0 + (y1 - y0) * i / 4;
      g.beginPath(); g.moveTo(pad.l, Y(y)); g.lineTo(w - pad.r, Y(y)); g.stroke();
      g.fillText(format(y), w - pad.r + 5, Y(y));
    }
    if (zero && y0 < 0 && y1 > 0) {
      g.strokeStyle = color('--muted'); g.beginPath(); g.moveTo(pad.l, Y(0)); g.lineTo(w - pad.r, Y(0)); g.stroke();
    }
    g.textBaseline = 'alphabetic';
    const wide = x1 - x0 > 36 * 3600e3;
    g.fillText(axisTime(x0, wide), pad.l, hgt - 4);
    g.textAlign = 'right'; g.fillText(axisTime(x1, wide), w - pad.r, hgt - 4);
    g.lineWidth = 2; g.lineJoin = 'round';
    for (const s of series) {
      if (!s.points.length) continue;
      g.strokeStyle = s.color; g.beginPath();
      s.points.forEach(([x, y], i) => {
        if (!i) g.moveTo(X(x), Y(y));
        else { if (s.step) g.lineTo(X(x), Y(s.points[i - 1][1])); g.lineTo(X(x), Y(y)); }
      });
      if (s.step) g.lineTo(X(x1), Y(s.points.at(-1)[1]));
      g.stroke();
    }
    if (hoverX != null) {
      g.lineWidth = 1; g.strokeStyle = color('--muted');
      g.beginPath(); g.moveTo(X(hoverX), pad.t); g.lineTo(X(hoverX), hgt - pad.b); g.stroke();
    }
    return { x0, x1, pad, w };
  };
  const frame = draw(null);
  canvas.onpointerleave = () => { draw(null); tip(null, null); };
  canvas.onpointermove = (event) => {
    if (!frame) return;
    const box = canvas.getBoundingClientRect(), { x0, x1, pad, w } = frame;
    const at = x0 + (event.clientX - box.left - pad.l) / (w - pad.l - pad.r) * (x1 - x0);
    const times = [...new Set(series.flatMap((s) => s.points.map((p) => p[0])))];
    const x = times.reduce((best, t) => (Math.abs(t - at) < Math.abs(best - at) ? t : best), times[0]);
    draw(x);
    tip(event, [[stamp(x), ''],
      ...series.map((s) => {
        const before = s.points.filter((p) => p[0] <= x).at(-1);
        return [before ? format(before[1]) : '–', s.name, s.color];
      })]);
  };
}

/** One bar per day around a zero line; the bar under the pointer reports its day. */
function barChart(canvas, days, empty) {
  const draw = (hover) => {
    const [g, w, hgt] = surface(canvas), pad = PAD;
    g.fillStyle = color('--muted');
    if (!days.length) { g.textAlign = 'center'; g.fillText(empty, w / 2, hgt / 2); return null; }
    const top = Math.max(0, ...days.map((d) => d[1])) || 0, low = Math.min(0, ...days.map((d) => d[1]));
    const range = (top - low) || 1, slot = (w - pad.l - pad.r) / days.length, thick = Math.min(28, Math.max(2, slot - 2));
    const Y = (v) => pad.t + (top - v) / range * (hgt - pad.t - pad.b);
    g.textAlign = 'left'; g.textBaseline = 'middle';
    for (const v of new Set([top, 0, low])) g.fillText(signed(v), w - pad.r + 5, Y(v));
    g.textBaseline = 'alphabetic';
    g.fillText(days[0][0], pad.l, hgt - 4);
    if (days.length > 1) { g.textAlign = 'right'; g.fillText(days.at(-1)[0], w - pad.r, hgt - 4); }
    days.forEach(([, value], i) => {
      const x = pad.l + slot * i + (slot - thick) / 2, y = Math.min(Y(value), Y(0)), tall = Math.max(1, Math.abs(Y(value) - Y(0)));
      g.fillStyle = color(value >= 0 ? '--up' : '--down');
      g.globalAlpha = hover === i ? 1 : 0.8;
      g.beginPath(); g.roundRect(x, y, thick, tall, value >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3]); g.fill();
    });
    g.globalAlpha = 1; g.strokeStyle = color('--muted'); g.lineWidth = 1;
    g.beginPath(); g.moveTo(pad.l, Y(0)); g.lineTo(w - pad.r, Y(0)); g.stroke();
    return { slot, pad };
  };
  const frame = draw(null);
  canvas.onpointerleave = () => { draw(null); tip(null, null); };
  canvas.onpointermove = (event) => {
    if (!frame) return;
    const i = Math.floor((event.clientX - canvas.getBoundingClientRect().left - frame.pad.l) / frame.slot);
    if (i < 0 || i >= days.length) { draw(null); return tip(null, null); }
    draw(i);
    tip(event, [[signed(days[i][1]), days[i][0]]]);
  };
}

// ---- wiring --------------------------------------------------------------------------

async function refresh() {
  const account = S.account;
  try {
    const state = await api(`/api/state?account=${account}&watch=${encodeURIComponent(S.watch.join(','))}`);
    if (account !== S.account) return;
    S.state = state;
    S.error = '';
    S.updated = Date.now();
    if (state.engine_error) say(`Paper matching is retrying: ${state.engine_error}`, 'error');
  } catch (error) {
    S.error = error.message;
    if (S.state && S.state.account !== account) S.state = null;
  }
  await released();
  renderTop(); renderWatch(); renderTicket(); renderTab();
}

function setAccount(name) {
  if (name === 'live' && !(S.status && S.status.live)) return say((S.status && S.status.live_note) || 'No live account.', 'error');
  S.account = name;
  S.state = null;
  session('account', name);
  renderTop(); renderTab(); renderTicket();
  say(name === 'paper' ? 'Paper trading on: orders are simulated.' : 'Showing your live Kalshi account.');
  refresh();
}

function setTab(name) {
  S.tab = name;
  store('tab', name);
  fold('blotter', false);
  renderTab();
}

const COMMANDS = {
  POS: 'positions', PORT: 'positions', POSITIONS: 'positions', ORD: 'orders', ORDERS: 'orders', FILLS: 'fills',
  TRADES: 'trades', CLOSED: 'trades', PERF: 'perf', STATS: 'perf', STAT: 'perf',
};

function command(text) {
  const word = text.trim().toUpperCase();
  if (!word) return;
  if (COMMANDS[word]) setTab(COMMANDS[word]);
  else if (word === 'PAPER' || word === 'LIVE') setAccount(word.toLowerCase());
  else if (word === 'RESET') resetPaper();
  else if (word === 'LAYOUT') { layout.sizes = {}; layout.folded = []; renderLayout(); }
  else if (word === 'HELP') { S.results = { kind: 'help' }; renderResults(); }
  else lookup(text.trim());
}

async function start() {
  for (const button of $('tabs').children) button.dataset.label = button.textContent;
  if (!TOKEN) {
    document.querySelector('main').replaceChildren(h('div', { class: 'empty' },
      'This page needs the link that `kalshibot terminal` printed when it started: it carries the session key.'));
    return;
  }
  renderLayout();
  document.addEventListener('pointerdown', dragBar);
  document.addEventListener('dblclick', (event) => {
    const bar = event.target.closest('.split');
    if (!bar) return;
    delete layout.sizes[bar.dataset.size];
    renderLayout();
    settle();
  });
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-fold]'), head = event.target.closest('.folded > .head');
    if (button) fold(button.dataset.fold);
    else if (head) fold(head.parentElement.id, false);
  });
  $('cmd').addEventListener('submit', (event) => {
    event.preventDefault();
    command($('command').value);
    $('command').select();
  });
  $('mode').addEventListener('click', (event) => event.target.dataset.account && setAccount(event.target.dataset.account));
  $('tabs').addEventListener('click', (event) => event.target.dataset.tab && setTab(event.target.dataset.tab));
  $('range').addEventListener('click', (event) => {
    if (!event.target.dataset.hours) return;
    S.hours = Number(event.target.dataset.hours);
    store('hours', S.hours);
    renderMarket();
    refreshCandles();
  });
  $('order').addEventListener('submit', sendOrder);
  $('order').addEventListener('input', renderTicket);
  $('order').addEventListener('click', (event) => {
    const { action, contract, quick } = event.target.dataset;
    if (action) S.action = action;
    if (contract) S.contract = contract;
    if (quick && S.market) {
      const { bid, ask } = S.market.book, yes = S.contract === 'yes';
      const low = yes ? bid : ask == null ? null : PRICE - ask, high = yes ? ask : bid == null ? null : PRICE - bid;
      setPrice(quick === 'bid' ? low : quick === 'ask' ? high
        : low == null || high == null ? null : Math.round((low + high) / 200) * 100);
    }
    if (action || contract) renderTicket();
  });
  document.addEventListener('keydown', (event) => {
    const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName);
    if (event.key === '/' && !typing) { event.preventDefault(); $('command').focus(); }
    if (event.key === 'Escape' && typing) document.activeElement.blur();
  });
  // Charts are drawn to their boxes: redraw when the window, a bar or a fold resizes one.
  new ResizeObserver(drawPrice).observe($('price-chart'));
  new ResizeObserver(() => {
    if (S.tab === 'perf') { built.delete($('tab')); renderTab(); }
  }).observe($('tab'));

  try {
    S.status = await api('/api/status');
  } catch (error) { say(error.message, 'error'); }
  if (S.account === 'live' && !(S.status && S.status.live)) S.account = 'paper';
  renderTop(); renderWatch(); renderResults(); renderMarket(); renderTab();
  await refresh();
  if (S.ticker) openMarket(S.ticker);
  let ticks = 0;
  setInterval(() => {
    renderClock();
    if (document.hidden) return;
    refresh();
    refreshMarket();
    if (++ticks % 15 === 0) refreshCandles();
  }, POLL_MS);
  setInterval(renderClock, 1000);
}

start();
