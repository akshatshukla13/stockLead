"use strict";
// Text from filings and news is only ever added as text, never as HTML.

const $ = (id) => document.getElementById(id);
const REFRESH = 30000;
const SVG = document.querySelector("svg").namespaceURI;
let options = { events: [], groups: [], themes: [] };
let status = { mine: [], bad_shares: [] };
let view = { old: null, part: "buy", find: "", base: "#overnight", mine: [], width: 0 };  // what is being drawn: the latest data, or an earlier version
const versions = new Map(); // earlier versions already loaded; they never change
const last = {};            // the latest answer for each page
const shown = {};           // what is drawn, so nothing is redrawn without a reason
const opened = new Set();   // which "more" parts are open, kept across refreshes
const known = new Set();    // feed items already seen, so new ones can be marked for a moment

function fill(node, props, children) {
  for (const [name, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat(3).filter((c) => c !== null && c !== undefined && c !== false && c !== ""));
  return node;
}
const el = (tag, props = {}, ...children) => fill(document.createElement(tag), props, children);
const svg = (tag, props = {}, ...children) => fill(document.createElementNS(SVG, tag), props, children);

// --- words and numbers -------------------------------------------------------
const zone = { timeZone: "Asia/Kolkata" };
const clock = new Intl.DateTimeFormat("en-GB", { ...zone, hour: "numeric", minute: "2-digit", hourCycle: "h12" });
const day = new Intl.DateTimeFormat("en-GB", { ...zone, weekday: "short", day: "numeric", month: "short" });
const brief = new Intl.DateTimeFormat("en-GB", { ...zone, day: "numeric", month: "short" });
const time = (iso) => clock.format(new Date(iso)).replace(/\s/, "\u00a0");  // 9:15 am, never split over two lines
const date = (iso) => day.format(new Date(iso));
const when = (iso) => (date(iso) === date(new Date()) ? time(iso) : `${date(iso)}, ${time(iso)}`);
const percent = (x) => {
  if (x === null || x === undefined) return "–";
  const size = Math.abs(x * 100).toFixed(1);
  return `${size === "0.0" ? "" : x > 0 ? "+" : "−"}${size}%`;
};
const span = (ms) => {
  const minutes = Math.max(0, Math.round(ms / 60000)), days = Math.floor(minutes / 1440), hours = Math.floor(minutes / 60) % 24;
  return days ? `${days} d ${hours} h` : hours ? `${hours} h ${minutes % 60} min` : `${minutes} min`;
};
const ago = (iso) => {
  const minutes = Math.floor((Date.now() - new Date(iso)) / 60000);
  return minutes < 0 || minutes >= 60 ? null : minutes < 1 ? "just now" : `${minutes} min ago`;
};
const capital = (text) => text[0].toUpperCase() + text.slice(1);
const crore = (x) => (x < 1e7 ? `₹${(x / 1e5).toFixed(1)} lakh` : `₹${(x / 1e7).toLocaleString("en-IN", { maximumFractionDigits: x < 1e8 ? 1 : 0 })} crore`);
const count = (n, one, many = one + "s") => `${n.toLocaleString("en-IN")} ${n === 1 ? one : many}`;
const safe = (link) => (/^https?:\/\//i.test(link || "") ? link : null);
// "RHI MAGNESITA INDIA LIMITED" reads better as "RHI Magnesita India".
function short(name) {
  const text = name.replace(/[\s,]+(limited|ltd\.?)$/i, "");
  return name !== name.toUpperCase() ? text : text.split(" ").map((w) => (/^(of|and|the)$/i.test(w) ? w.toLowerCase() : w.length > 3 ? w[0] + w.slice(1).toLowerCase() : w)).join(" ");
}

// --- small parts -------------------------------------------------------------
const outside = (url) => ({ href: url, target: "_blank", rel: "noopener noreferrer" });
const link = (url, ...children) => (safe(url) ? el("a", outside(url), ...children) : el("span", {}, ...children));
const chip = (tone, text, extra = {}) => el(safe(extra.url) ? "a" : "span", { class: `chip ${tone}`, title: extra.title, ...(safe(extra.url) ? outside(extra.url) : {}) }, text);
const notice = (tone, ...children) => el("p", { class: `notice ${tone}` }, ...children);
const quiet = (...children) => el("p", { class: "quiet" }, ...children);
const gaps = (missing) => missing.length > 0 && el("div", { class: "notice unsure" }, el("b", {}, "This list is not complete. "), missing.length === 1 ? missing[0] : el("ul", {}, missing.map((text) => el("li", {}, text))));
const rows = (items) => el("ul", { class: "rows" }, items);

function toggle(name, title, list) {
  const key = `${view.old || ""}${name}`;
  const button = el("button", { type: "button", class: "toggle", "aria-expanded": String(opened.has(key)), "data-key": key, onclick: () => {
    opened.has(key) ? opened.delete(key) : opened.add(key);
    list.hidden = !opened.has(key);
    button.setAttribute("aria-expanded", String(opened.has(key)));
  } }, title);
  list.hidden = !opened.has(key);
  return button;
}

const STANDING = { confirmed: ["", "Confirmed by filing"], denied: ["", "Denied by the company"], rumour: ["unsure", "Rumour: no filing seen"], unmatched: ["", "No matching filing"] };
const MOVED = { fell: ["", "Price already fell"], rose: ["", "Price already rose"] };
const BUY = { open: "Potential buy at market open", now: "Potential buy now", passed: "Too late to buy now" };

// What to do, and the reason or date under it.
function advice(action, owned) {
  if (!action) return null;
  if (action.do === "buy") return [chip(action.when === "passed" ? "strong" : "good strong", BUY[action.when], { title: action.why }), action.when === "passed" ? null : "Skip it if it is up more than 4%"];
  if (action.do === "later") return owned ? [chip("bad strong", "You own this: check it now"), "Don't buy more now"] : [chip("bad strong", "Don't buy now, buy later"), `Look again around ${brief.format(new Date(action.again))}`];
  return [chip("strong", action.do === "wait" ? "Wait" : "Skip"), action.why];
}
function doThis(action, owned) {
  const told = advice(action, owned);
  return el("div", { class: "do" }, told && [told[0], told[1] && el("small", {}, told[1])]);
}

function who(name, symbol) {
  const mine = symbol && view.mine.includes(symbol);
  return el("div", { class: "who" }, el("b", {}, short(name)),
    symbol && el("small", {}, symbol), mine && el("small", {}, " · you own this"),
    symbol && !mine && !view.old && el("button", { type: "button", class: "own", "data-key": `own:${symbol}`, "aria-label": `Add ${symbol} to My shares`, onclick: () => change("POST", symbol) }, "I own this"));
}

function story(item, key, { label = false, also = false, early = null, thin = null } = {}) {
  const main = item.reports.find((r) => r.title === item.title) || item.reports[0];
  const rest = item.reports.filter((r) => r !== main);
  const list = el("ul", { class: "reports" }, rest.map((r) => el("li", {}, link(r.link, r.title), ` ${r.publisher}, ${when(r.at)}`)));
  const told = item.standing && (item.event || main.kind === "news") ? item.standing : null;  // a plain filing needs no "confirmed"
  return el("div", { class: `story ${also ? "also" : ""}` },
    el("div", { class: "title" }, link(main.link, item.title)),
    el("div", { class: "meta" },
      item.amount && el("b", { class: "amount" }, crore(item.amount)),
      label && item.label && chip(item.section === "good" ? "good" : item.section === "other" ? "" : "bad", capital(item.label)),
      told && chip(...STANDING[told.label], { title: told.note, url: told.link }),
      item.moved && chip(...MOVED[item.moved], { title: "The price had already moved when this was written." }),
      early && chip("unsure", early),
      thin && chip("unsure", `Little trading: ${crore(thin)} a day`, { title: "Few people trade this share, so it can be hard to buy or sell at the price shown. The paper test leaves it out." }),
      item.new && chip("", "Came after 8:30 am"),
      el("span", {}, `${main.publisher}, ${when(main.at)}`),
      rest.length > 0 && toggle(`reports:${key}`, count(rest.length, "more report"), list)),
    rest.length > 0 && list);
}

// --- overnight list ------------------------------------------------------------
const PARTS = [["buy", "Potential buys", "good"], ["later", "Don't buy now", "bad"], ["wait", "Wait or skip", ""], ["ahead", "Ahead of the news", ""], ["other", "Everything else", ""]];
const PART_NOTES = {
  buy: "Good news confirmed by a company filing: an order of ₹100 crore or more, or news from a Nifty 500 company. Paper trades only for now: in past cases, buying good news at the next open lost 0.8% on average against the Nifty 500 by the close.",
  later: "In past cases, buying the next morning lost 3.0% against the Nifty 500 in 20 trading days. Waiting 20 trading days first roughly matched it.",
  wait: "Good news, but it is unconfirmed, small, or already in the price.",
  ahead: "Important filings that reached us before any of our news feeds had the story. Other sites may have had it.",
  other: "Everything that is not clearly good or bad. Routine filings are already left out.",
};
const EMPTY = { buy: "No potential buys so far.", later: "No bad news so far.", wait: "Nothing to wait for.", ahead: "Nothing so far.", other: "Nothing so far." };

function split(data) {
  const wanted = view.find;
  const fits = (e) => !wanted || [e.symbol, e.name, e.title, ...(e.developments || []).map((d) => d.title)].some((t) => (t || "").toLowerCase().includes(wanted));
  const parts = { buy: [], later: [], wait: [], ahead: data.ahead.filter(fits), other: [] };
  for (const entry of Object.values(data.sections).flat().filter(fits)) parts[{ buy: "buy", later: "later", wait: "wait", skip: "wait" }[entry.action?.do] || "other"].push(entry);
  return parts;
}

// One heading per kind of event, so its past record is said once.
function grouped(entries, early) {
  const groups = new Map();
  for (const entry of entries) {
    const first = entry.developments.find((d) => d.action && d.action.do === entry.action?.do) || entry.developments[0];
    const name = first.label ? capital(first.label) : "Other news";
    if (!groups.has(name)) groups.set(name, { history: first.history, items: [] });
    groups.get(name).items.push([entry, first]);
  }
  return [...groups].sort((a, b) => (a[0] === "Other news") - (b[0] === "Other news")).map(([name, { history, items }]) => el("section", { class: "group" },
    el("header", {}, el("h3", {}, name, el("span", {}, String(items.length))), history && el("p", {}, `Past record: ${history}`)),
    rows(items.map(([entry, first]) => {
      const key = entry.symbol || entry.name;
      return el("li", { class: `row ${entry.action ? "" : "plain"} ${entry.owned.length ? "mine" : ""}` }, who(entry.name, entry.symbol),
        el("div", { class: "what" }, story(first, `${key}:${first.event || 0}`, { early: early.get(key), thin: entry.thin }),
          entry.developments.filter((d) => d !== first).map((d, at) => story(d, `${key}:also${at}`, { label: true, also: true }))),
        entry.action && doThis(entry.action, entry.owned.length > 0));
    }))));
}

function aheadRows(items, entries) {
  const known = new Map(entries.map((e) => [e.symbol, e]));
  const row = (a) => el("li", { class: "row" }, who(a.name, a.symbol),
    el("div", { class: "what" }, el("div", { class: "title" }, link(a.link, a.title)),
      el("div", { class: "meta" }, a.news_minutes !== null && el("b", { class: "amount" }, `${span(a.news_minutes * 60000)} before the news`), chip(a.bad ? "bad" : "", a.reason),
        el("span", {}, `Filed ${when(a.at)}`), a.news_link && link(a.news_link, "First story"))),
    doThis(known.get(a.symbol)?.action, known.get(a.symbol)?.owned.length > 0));
  const part = (title, note, list) => list.length > 0 && el("section", { class: "group" }, el("header", {}, el("h3", {}, title, el("span", {}, String(list.length))), el("p", {}, note)), rows(list.map(row)));
  return [part("Not in the news yet", "None of our news feeds has a story about these.", items.filter((a) => a.news_minutes === null)),
    part("Reported later", "The filing came first, and a story followed.", items.filter((a) => a.news_minutes !== null))];
}

function timeline(data) {
  const [from, to, ready] = [data.from, data.to, data.ready_at].map((t) => +new Date(t)), at = view.old ? +new Date(data.made_at) : Date.now(), now = Math.min(at, to);
  const bar = el("i"), mark = el("b", { title: `List ready at ${when(data.ready_at)}` });
  bar.style.width = `${(100 * (now - from)) / (to - from)}%`;
  mark.style.left = `${(100 * (ready - from)) / (to - from)}%`;
  const news = `${count(data.counts.collected.filing || 0, "filing")} and ${count(data.counts.collected.news || 0, "news story", "news stories")} read ${view.old ? "by then" : "so far"}`;
  return el("div", { class: "window" },
    el("div", { class: "ends" }, el("span", {}, "Market closed ", el("strong", {}, `${date(data.from)}, ${time(data.from)}`)),
      el("span", {}, "Market opens ", el("strong", {}, when(data.to)))),
    el("div", { class: "track", "aria-hidden": "true" }, bar, mark),
    el("div", { class: "ends" }, el("span", {}, news),
      el("span", {}, view.old ? "" : at < ready ? `Final list at ${when(data.ready_at)}` : at < to ? `Opens in ${span(to - at)}` : "The market has opened")));
}

const draw = {
  overnight(data) {
    const parts = split(data), chosen = view.part, title = `Overnight list for ${date(data.to)}`;
    if (!view.old) $("overnight-title").textContent = title;
    const owned = [...data.sections.warnings, ...data.sections.bad].filter((e) => e.owned.length).map((e) => short(e.name));
    const buys = parts.buy[0]?.action.when;
    const notes = { buy: { now: "now", passed: "the time has passed" }[buys] || `at market open, ${time(data.to)}`, later: "buy later", wait: "good news, not ready", ahead: "filed first", other: "for information" };
    const early = new Map(data.ahead.map((a) => [a.symbol, a.news_minutes === null ? "Not in the news yet" : null]));
    return [
      view.old && el("h3", { class: "lead-in" }, title),
      timeline(data),
      owned.length > 0 && notice("bad", el("b", {}, "Check your shares: "), `bad news about ${owned.join(", ")}.`),
      gaps(data.missing),
      el("nav", { class: "parts", "aria-label": "Parts of the list" }, PARTS.map(([id, name, tone]) => el("a", { href: `${view.base}/${id}`, class: tone, "data-key": `part:${id}`, "aria-current": chosen === id ? "true" : null },
        el("span", { class: "n" }, String(parts[id].length)), el("b", {}, name), el("small", {}, notes[id])))),
      el("p", { class: "note" }, PART_NOTES[chosen], chosen === "buy" && !view.old && [" ", el("a", { href: "#paper" }, "See how the paper trades do")]),
      !parts[chosen].length ? notice("", view.find ? "No company here matches your search." : EMPTY[chosen]) : chosen === "ahead" ? aheadRows(parts.ahead, Object.values(data.sections).flat()) : grouped(parts[chosen], early),
      !view.mine.length && !view.old && quiet(el("a", { href: "#shares" }, "Add the shares you own"), ", and bad news about them shows at the top of this page."),
    ];
  },

  feed(data) {
    const fits = (i) => !view.find || [i.title, i.company, ...i.companies.flatMap((c) => [c.symbol, c.name])].some((t) => (t || "").toLowerCase().includes(view.find));
    const items = data.items.filter(fits), first = view.old || known.size === 0, days = new Map();
    if (!items.length) return [notice("", view.old ? "No item here matches your search." : "Nothing matches these filters.")];
    for (const item of items) days.set(date(item.at), [...(days.get(date(item.at)) || []), item]);
    const row = (item) => {
      const key = `${item.link}${item.title}`, fresh = !first && !known.has(key), one = item.companies.length === 1 ? item.companies[0] : null;
      if (!view.old) known.add(key);
      const about = item.companies.map((c) => c.symbol).join(", ") || item.company || [...item.groups.map((g) => `${g} group`), ...item.themes.map((t) => (t === "ai" ? "AI" : capital(t)))].join(", ") || "General news";
      const mine = item.companies.some((c) => view.mine.includes(c.symbol));
      return el("li", { class: `row timed ${fresh ? "fresh" : ""} ${mine ? "mine" : ""}` }, el("time", { class: "at", datetime: item.at }, time(item.at), !view.old && ago(item.at) && el("small", {}, ago(item.at))),
        one ? who(one.name, one.symbol) : el("div", { class: "who" }, el("b", {}, about)),
        el("div", { class: "what" }, el("div", { class: "title" }, link(item.link, item.title)),
          el("div", { class: "meta" },
            item.amount && el("b", { class: "amount" }, crore(item.amount)),
            item.label ? chip(item.mark === "good" ? "good" : "bad", capital(item.label), { title: item.history && `Past record: ${item.history}` }) : item.mark && chip(item.mark, item.mark === "bad" ? "Bad news" : "Good news"),
            item.standing && item.kind === "news" && chip(...STANDING[item.standing.label], { title: item.standing.note, url: item.standing.link }),
            item.moved && chip(...MOVED[item.moved], { title: "The price had already moved when this was written." }),
            el("span", {}, item.publisher), item.times > 1 && el("span", {}, `${item.times} reports`))),
        doThis(item.action, mine));
    };
    return [
      quiet(view.old ? count(items.length, "item") : data.total > data.items.length ? `Newest ${data.items.length} of ${data.total.toLocaleString("en-IN")}. Use the filters to narrow it down.` : count(data.total, "item")),
      [...days].map(([name, items]) => el("section", { class: "group" }, days.size > 1 && el("header", {}, el("h3", {}, name)), rows(items.map(row)))),
    ];
  },

  paper(data) {
    const { rupees_per_trade: each, costs_percent: costs, least_traded_crore: least, skip_above_percent: most } = data.rules, [trades, days] = data.needed;
    const money = (x) => `₹${Math.round(Math.abs(x)).toLocaleString("en-IN")}`, price = (x) => `₹${x.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    const went = (x) => (Math.round(Math.abs(x)) === 0 ? "came out even" : `${x > 0 ? "gained" : "lost"} ${money(x)}`);
    const later = (delay, kind) => (kind === "news" ? (delay ? `${delay} minutes later` : "At once") : `At ${time(+new Date("2026-01-01T09:15:00+05:30") + delay * 60000)}`);
    const sold = (n) => (n === 1 ? "Sold same day" : `Sold day\u00a0${n}`);
    const VERDICT = { early: "Too early to tell.", stop: "Not better than the Nifty 500. The plan says to end the project.", luck: "Ahead, but it could still be luck. The plan says to run another 100 trades.", promising: "Clearly ahead of the Nifty 500. Time to discuss a very small trial with real money." };

    const card = (kind, title, what) => {
      const t = data.tests[kind], bar = el("i");
      bar.style.width = `${Math.min(100, (100 * t.trades) / trades)}%`;
      return el("div", { class: "card" }, el("h3", {}, title), quiet(what),
        el("p", { class: `sum ${t.trades ? (t.own > 0 ? "good" : "bad") : ""}` }, t.trades ? `${capital(went(t.own * each * t.trades))}` : "No finished trade yet"),
        t.trades > 0 && el("p", {}, `${count(t.trades, "trade")} of ${money(each)} each, after costs. The same money in the Nifty 500 ${went(t.index * each * t.trades)}. ${t.won} of ${t.trades} did better than the index.`),
        el("div", { class: "track", "aria-hidden": "true" }, bar),
        quiet(`${t.trades} of ${trades} trades, on ${t.days} of ${days} days. ${VERDICT[t.verdict]}`),
        t.grid.some((g) => g.cells[0].n) && [el("h4", {}, "Which time is best?"), quiet("Average against the Nifty 500 after costs, for shares bought at all three times."),
          el("table", { class: "grid" }, el("thead", {}, el("tr", {}, el("th", {}, "Bought"), t.sold_on.map((n) => el("th", { class: "number" }, sold(n))))),
            el("tbody", {}, t.grid.map((g) => el("tr", {}, el("td", {}, later(g.delay, kind)), g.cells.map((c) => el("td", { class: "number" }, percent(c.beat)))))))]);
    };

    const row = (t) => {
      const first = t.buys[0], find = (delay, n) => t.outcomes.find((o) => o.delay === delay && o.day === n), sale = t.sells[0], done = find(0, sale.day), waiting = new Date(t.buy_from) > Date.now();
      const missed = first.seen && sale.price && t.closed ? sale.price / first.seen - 1 - costs / 100 : null;  // what the skip rule avoided, or missed
      const table = el("table", { class: "grid" }, el("thead", {}, el("tr", {}, el("th", {}, "Bought"), el("th", { class: "number" }, "Price"), t.sells.map((s) => el("th", { class: "number" }, sold(s.day))))),
        el("tbody", {}, t.buys.map((b) => el("tr", {}, el("td", {}, b.at ? time(b.at) : time(+new Date(t.buy_from) + b.delay * 60000)),
          b.skip ? el("td", { colspan: String(t.sells.length + 1) }, `Not bought. ${b.skip}.`) : [el("td", { class: "number" }, b.price ? price(b.price) : "–"), t.sells.map((s) => el("td", { class: "number" }, percent(find(b.delay, s.day)?.own)))]))));
      const story = done && (done.final ? `${done.own > 0 ? "Gained" : "Lost"} ${money(done.own * each)}` : `${done.own > 0 ? "Up" : "Down"} ${money(done.own * each)} so far`);
      return el("li", { class: "row" }, who(t.name, t.symbol),
        el("div", { class: "what" }, el("div", { class: "title" }, link(t.link, t.title)),
          el("div", { class: "meta" }, t.amount && el("b", { class: "amount" }, crore(t.amount)), t.label && chip(t.kind === "later" ? "bad" : "good", capital(t.label)), el("span", {}, `News ${when(t.news_at)}`), !t.practice && t.kind === "news" && el("span", {}, `chosen ${time(t.decided_at)}`)),
          el("div", { class: "deal" }, first.price ? [el("b", {}, `Bought ${time(first.at)}`), ` at ${price(first.price)}`, sale.price && (done?.final ? [", ", el("b", {}, `sold ${sale.day === 1 ? time(sale.at) : when(sale.at)}`), ` at ${price(sale.price)}`] : `, now ${price(sale.price)} (${time(sale.at)})`)]
            : first.skip ? `Not bought. ${first.skip}.` : waiting ? `Buys ${when(t.buy_from)}` : "Waiting for the first price"),
          t.buys.length > 1 && t.buys.some((b) => b.price || b.skip) && [el("div", { class: "meta" }, toggle(`paper:${t.kind}${t.day}${t.symbol}`, "Other times", table)), table]),
        el("div", { class: "do" }, t.left_out ? [chip("strong", "Left out"), el("small", {}, t.left_out, done && !done.final ? ` It would be ${done.own > 0 ? "up" : "down"} ${money(done.own * each)} so far.` : (done || missed !== null) && ` It would have ${went((done ? done.own : missed) * each)}.`)]
          : done ? [chip(`${done.own > 0 ? "good" : "bad"} strong`, story), el("small", {}, `${percent(done.own)} after costs. Nifty 500 ${percent(done.index)}`)]
          : first.skip ? [chip("strong", "Skipped"), missed !== null && el("small", {}, `It would have ${went(missed * each)}.`)] : first.price ? chip("strong", "Bought") : [chip("strong", "Waiting"), waiting && el("small", {}, `Buys ${when(t.buy_from)}`)]));
    };
    const coming = (c) => el("li", { class: "row" }, who(c.name, c.symbol),
      el("div", { class: "what" }, el("div", { class: "title" }, link(c.link, c.title)), el("div", { class: "meta" }, c.amount && el("b", { class: "amount" }, crore(c.amount)), c.label && chip("good", capital(c.label)), el("span", {}, `News ${when(c.news_at)}`))),
      el("div", { class: "do" }, c.thin ? [chip("strong", "Will be left out"), el("small", {}, `Too little trading: ${crore(c.thin)} a day. The rule is ₹${least} crore.`)] : [chip("good strong", "Will be bought"), el("small", {}, `Unless it opens more than ${most}% higher`)]));
    const part = (title, note, list, total = list.length) => list.length > 0 && el("section", { class: "group" }, el("header", {}, el("h3", {}, title, el("span", {}, String(total))), note && el("p", {}, note)), rows(list));
    const own = data.trades.filter((t) => !t.practice && t.kind !== "later"), waiting = data.trades.filter((t) => !t.practice && t.kind === "later"), practice = data.trades.filter((t) => t.practice);
    const dated = [...Map.groupBy(own, (t) => t.day)], more = el("div", {}, rows(waiting.slice(5).map(row)));
    return [
      el("p", { class: "note" }, `Would you have gained or lost by buying on the news? Every share the rules pick is bought here on paper, with real prices and ${money(each)} each. No real money is used, and nothing is picked by hand.`),
      el("div", { class: "columns" },
        card("open", "Buy when the market opens", "News that came overnight. Bought at 9:15 am, sold at that day's close. This test decides if the project goes on."),
        card("news", "Buy right after the news", "News that came during market hours. Bought in the next minute, sold at that day's close.")),
      data.next_open && (data.coming.length ? part(`Next, at ${when(data.next_open)}`, "Good news so far. The final choice is made from the 8:30 am list.", data.coming.map(coming))
        : !own.some((t) => new Date(t.buy_from) > Date.now()) && notice("", `Nothing to buy so far for ${when(data.next_open)}.`)),
      dated.map(([on, list]) => part(date(list[0].buy_from), null, list.map(row))),
      waiting.length > 0 && [part("Don't buy now, buy later", `Bad news, bought at the open 20 trading days after it and sold another 20 days later. A separate test: ${data.tests.later.trades ? `${went(data.tests.later.own * each * data.tests.later.trades)} so far` : "no result yet"}.`, waiting.slice(0, 5).map(row), waiting.length),
        waiting.length > 5 && [el("p", {}, toggle("paper:later", `Show ${waiting.length - 5} more`, more)), more]],
      part("Practice, not counted", "Worked out afterwards with the real prices of that day, to check this page.", practice.map(row)),
    ];
  },

  shares(data) {
    if (!data.shares.length) return [notice("", "You have not added any shares yet.")];
    const bad = data.shares.filter((s) => s.bad.length).map((s) => short(s.name));
    return [
      bad.length ? notice("bad", el("b", {}, "Check now: "), `bad news about ${bad.join(", ")}.`) : notice("good", `No bad news about ${data.shares.length === 1 ? "your share" : `your ${data.shares.length} shares`} since ${when(data.since)}.`),
      rows(data.shares.map((s) => {
        const rest = el("div", {}, s.rest.map((d, at) => story(d, `mine-rest:${s.symbol}:${at}`, { label: true, also: true })));
        return el("li", { class: "row" }, el("div", { class: "who" }, el("b", {}, short(s.name)), el("small", {}, view.old ? s.symbol : `${s.symbol} · `), !view.old && el("button", { type: "button", class: "toggle", onclick: () => change("DELETE", s.symbol), "aria-label": `Remove ${s.symbol}` }, "Remove")),
          el("div", { class: "what" }, s.bad.map((d, at) => story(d, `mine:${s.symbol}:${at}`, { label: true })), !s.bad.length && el("div", {}, "No bad news."),
            s.rest.length > 0 && el("div", { class: "meta" }, toggle(`rest:${s.symbol}`, count(s.rest.length, "other update"), rest)), s.rest.length > 0 && rest),
          s.bad.length ? doThis({ do: "later" }, true) : el("div", { class: "do" }, chip("good strong", "Nothing to do")));
      })),
    ];
  },

  market(data) {
    const NAMES = { "NIFTY OIL AND GAS": "Oil and gas", "NIFTY CONSR DURBL": "Consumer durables", "NIFTY HEALTHCARE": "Healthcare", "Nifty PSU Bank": "Government banks", "Nifty Pvt Bank": "Private banks", "Nifty Bank": "Banks", "Nifty Fin Service": "Financial services", "Nifty Infra": "Infrastructure" };
    const name = (n) => NAMES[n] || n.replace(/^nifty /i, "");
    if (!data.latest) return [notice("", "No market figures yet. The recorder collects them when it starts.")];
    const more = el("tbody", { hidden: true }), line = (p) => el("tr", {}, el("td", { class: "day" }, `${date(p.day)} ${p.day.slice(0, 4)}`), el("td", { class: "number" }, percent(p.market)),
      el("td", {}, [p.whole_market && "Whole market", ...p.sectors.map(([n, c]) => `${name(n)} ${percent(c)}`)].filter(Boolean).join(", ")));
    more.append(...data.panics.slice(8).map(line));
    return [
      quiet(view.old ? `Figures up to ${date(data.latest)}.` : data.open_now ? "The market is open. Today's figures are so far." : `The market is closed. It opens ${when(data.next_open)}.`),
      el("div", { class: "card" }, el("h3", {}, `Nifty 500, ${percent(data.change)} on ${date(data.latest)}`),
        quiet(el("span", { class: "key", "aria-hidden": "true" }), `Panic day: the index fell ${data.market_fall}% or more. For information: buying after these days did not beat the index in the study.`),
        lineChart(data, name)),
      el("div", { class: "columns" },
        el("div", { class: "card" }, el("h3", {}, `Sectors on ${date(data.latest)}`), quiet("Change from the day before."), sectorBars(data, name)),
        el("div", { class: "card" }, el("h3", {}, "Panic days"), quiet(`The market fell ${data.market_fall}% or more, or a sector fell ${data.sector_fall}% or more. Buying after a sector panic is not tested yet.`),
          el("div", { class: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Day"), el("th", { class: "number" }, "Nifty 500"), el("th", {}, "What fell hard"))), el("tbody", {}, data.panics.slice(0, 8).map(line)), more)),
          data.panics.length > 8 && toggle("panics", `Older days (${data.panics.length - 8})`, more))),
      el("div", { class: "card" }, el("h3", {}, "Coming market holidays"),
        quiet(data.holidays.length ? data.holidays.map((h) => `${date(h.day)}: ${h.name}`).join(" · ") : "None listed. Next year's list is not published in this source yet.")),
    ];
  },

  health(data) {
    const usual = (s) => (s.live_items < 5 || s.delay_seconds === null ? null : s.delay_seconds < 90 ? `${Math.round(s.delay_seconds)} seconds` : s.delay_seconds < 5400 ? `${Math.round(s.delay_seconds / 60)} minutes` : `${(s.delay_seconds / 3600).toFixed(1)} hours`);
    const NAMES = { nse: "NSE filings", et_markets: "ET Markets", cnbctv18: "CNBC TV18", bleepingcomputer: "BleepingComputer", businessline: "BusinessLine", techcrunch_ai: "TechCrunch AI", hacker_news_security: "The Hacker News" };
    const title = (s) => NAMES[s] || s.replace(/^google_/, "").split("_").map((w) => (w === "ai" ? "AI" : capital(w))).join(" ");
    const broken = data.sources.filter((s) => s.problem), running = data.recorder.running;
    const nse = data.sources.find((s) => s.source === "nse"), unread = (data.documents.failed || 0) + (data.documents.no_text || 0) + (data.documents.unsupported || 0);
    const groups = [["Company filings", (s) => s === "nse"], ["News sites", (s) => s !== "nse" && !s.startsWith("google_")], ["Google News searches", (s) => s.startsWith("google_")]];
    const tile = (n, text) => el("div", {}, el("b", {}, n), el("span", {}, text));
    return [
      !running ? notice("bad", el("b", {}, "Start the recorder: "), `double-click start-recorder.cmd.${data.recorder.last ? ` It last checked at ${when(data.recorder.last)}.` : ""}`)
        : broken.length ? notice("unsure", `${count(broken.length, "source")} not working: ${broken.map((s) => title(s.source)).join(", ")}. The recorder keeps trying.`) : notice("good", `Everything is working. Last check ${time(data.recorder.last)}.`),
      gaps(data.missing),
      el("div", { class: "tiles" }, tile((nse && usual(nse)) || "–", "from filing to us"), tile(count(data.documents.done || 0, "filing"), "read in 24 hours"), tile(String(unread), "could not be read")),
      data.sources.length > 0 && el("div", { class: "card scroll" }, el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Source"), el("th", {}, "Status"), ["Last answer", "New in 24 hours", "Failed checks", "Usual delay"].map((t) => el("th", { class: "number" }, t)))),
        el("tbody", {}, groups.map(([name, fits]) => {
          const members = data.sources.filter((s) => fits(s.source));
          return members.length > 0 && [el("tr", {}, el("th", { colspan: "6" }, name)), members.map((s) => el("tr", {},
            el("td", {}, title(s.source)), el("td", {}, s.problem ? chip("bad", s.problem) : running ? chip("good", "Working") : chip("", "Not checking")),
            el("td", { class: "number" }, s.last_ok ? when(s.last_ok) : "never"), el("td", { class: "number" }, (s.new_items || 0).toLocaleString("en-IN")),
            el("td", { class: "number" }, `${s.failed} of ${s.polls}`), el("td", { class: "number" }, usual(s) || el("span", { class: "quiet" }, "too few to say"))))];
        })))),
      quiet("Google searches are slow because Google itself lists stories late."),
    ];
  },

  history(data) {
    if (data.pages) return oldVersion(data);
    $("history-title").textContent = "History";
    if (!data.versions.length) return [notice("", "No earlier versions yet. Click \"New update\" at the top. What the pages show now is saved here first, and then all data is updated.")];
    const row = (v) => {
      const s = v.summary, open = `#history/${v.id}`, news = v.changes && told(v.changes);
      const names = (list, most) => list.slice(0, most).map(([, name]) => short(name)).join(", ") + (list.length > most ? ` and ${list.length - most} more` : "");
      return el("li", { class: "row timed" }, el("time", { class: "at", datetime: v.made_at }, time(v.made_at)),
        el("div", { class: "who" }, el("b", {}, v.kind === "morning" ? "8:30 am list" : "Before an update"), el("small", {}, v.kind === "morning" ? "Overnight list only" : "All pages")),
        el("div", { class: "what" }, el("div", { class: "title" }, el("b", { class: "amount" }, s.buy.length ? `${count(s.buy.length, "potential buy")}: ` : "No potential buys"), names(s.buy, 6)),
          el("div", { class: "meta" }, el("span", {}, `${s.later.length} don't buy now`), el("span", {}, `${s.wait.length} wait or skip`), el("span", {}, `${count(s.filings, "filing")}, ${count(s.news, "news story", "news stories")}`)),
          news && el("div", { class: "meta" }, `New since the version before: ${news}`)),
        el("div", { class: "do" }, el("a", { class: "open", href: open, "aria-label": `Open the version from ${when(v.made_at)}` }, "Open this version")));
    };
    const days = (list) => [...Map.groupBy(list, (v) => date(v.made_at))].map(([name, found]) => el("section", { class: "group" }, el("header", {}, el("h3", {}, name)), rows(found.map(row))));
    const older = el("div", {}, days(data.versions.slice(40)));
    return [
      el("p", { class: "note" }, `Each click on "New update" saves what all pages showed just before it. The 8:30 am list of each trading day is saved by itself. The newest ${data.kept} updates are kept.`),
      days(data.versions.slice(0, 40)),
      data.versions.length > 40 && [el("p", {}, toggle("older versions", `Show ${count(data.versions.length - 40, "older version")}`, older)), older],
    ];
  },
};

// --- earlier versions --------------------------------------------------------------
const PAGES = [["overnight", "Overnight list"], ["feed", "Live feed"], ["shares", "My shares"], ["market", "Market"], ["health", "Recorder"]];

// What an update brought, as one sentence.
function told(c) {
  const some = (list) => list.slice(0, 5).map(short).join(", ") + (list.length > 5 ? ` and ${list.length - 5} more` : "");
  const parts = [c.new_list && "a new overnight list started", c.buy.length && `potential buy: ${some(c.buy)}`, c.no_longer_buy.length && `no longer a potential buy: ${some(c.no_longer_buy)}`, c.later.length && `don't buy now: ${some(c.later)}`,
    (c.filings > 0 || c.news > 0) && [c.filings > 0 && count(c.filings, "filing"), c.news > 0 && count(c.news, "news story", "news stories")].filter(Boolean).join(" and ")].filter(Boolean);
  return parts.length ? `${parts.join("; ")}.` : "nothing.";
}

function oldVersion(version) {
  const { shown } = place(), base = `#history/${version.id}`, pages = PAGES.filter(([id]) => version.pages[id]), page = version.pages[shown] ? shown : "overnight";
  $("history-title").textContent = `Version from ${date(version.made_at)}, ${time(version.made_at)}`;
  view = { ...view, base: `${base}/overnight`, mine: version.pages.status?.mine || [] };
  return [
    el("div", { class: "notice unsure steps" }, el("span", {}, el("b", {}, "Old version. "), "It shows what the pages said at that time, so don't act on it."),
      el("span", {}, version.older && el("a", { href: `#history/${version.older}/${page}`, "data-key": "older" }, "← Older"), version.newer && el("a", { href: `#history/${version.newer}/${page}`, "data-key": "newer" }, "Newer →"),
        el("a", { href: "#history" }, "All versions"), el("a", { href: `#${page}` }, "Latest data"))),
    pages.length > 1 && el("nav", { class: "pills", "aria-label": "Pages of this version" }, pages.map(([id, name]) => el("a", { href: `${base}/${id}`, "aria-current": id === page ? "true" : null, "data-key": `old:${id}` }, name))),
    ...draw[page](version.pages[page]),
  ];
}

// --- charts ----------------------------------------------------------------------
function lineChart(data, name) {
  const points = data.closes, width = Math.max(280, view.width - 34), height = width < 600 ? 190 : 230, right = 52, bottom = 24, top = 10;
  const values = points.map((p) => p[1]), low = Math.min(...values), high = Math.max(...values);
  const step = [100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000].find((s) => (high - low) / s <= 4) || 20000;
  const from = Math.floor(low / step) * step, to = Math.ceil(high / step) * step || 1;
  const x = (i) => 6 + (i * (width - right - 12)) / Math.max(1, points.length - 1), y = (v) => top + ((to - v) * (height - top - bottom)) / (to - from || 1);
  const panics = new Map(data.panics.map((p) => [p.day, p])), months = points.map((p, i) => [p[0], i]).filter(([d, i]) => i > 0 && d.slice(0, 7) !== points[i - 1][0].slice(0, 7));
  const every = Math.ceil((months.length * 46) / (width - right)), lines = [];
  for (let v = from; v <= to; v += step) lines.push(svg("line", { class: "grid", x1: 0, x2: width - right, y1: y(v), y2: y(v) }), svg("text", { class: "axis", x: width - right + 8, y: y(v) + 4 }, v.toLocaleString("en-IN")));
  const hair = svg("line", { class: "hair", y1: top, y2: height - bottom, visibility: "hidden" }), here = svg("circle", { class: "here", r: 5, visibility: "hidden" }), tip = el("div", { class: "tip", hidden: true });
  const chart = svg("svg", { width, height, role: "img", "aria-label": `Nifty 500 since ${date(points[0][0])} ${points[0][0].slice(0, 4)}, from ${Math.round(values[0])} to ${Math.round(values.at(-1))}. Panic days are listed in the table below.` },
    lines, months.filter((_, i) => i % every === 0).map(([d, i]) => svg("text", { class: "axis", x: x(i), y: height - 6 }, new Date(d).toLocaleDateString("en-GB", { month: "short" }))),
    svg("path", { class: "line", d: points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(p[1]).toFixed(1)}`).join("") }),
    points.map((p, i) => panics.get(p[0])?.whole_market && svg("circle", { class: "panic", cx: x(i), cy: y(p[1]), r: 5 })), hair, here);
  const hide = () => { tip.hidden = true; hair.setAttribute("visibility", "hidden"); here.setAttribute("visibility", "hidden"); };
  chart.addEventListener("pointermove", (event) => {
    const i = Math.min(points.length - 1, Math.max(0, Math.round(((event.clientX - chart.getBoundingClientRect().left - 6) * (points.length - 1)) / (width - right - 12))));
    const [d, value] = points[i], panic = panics.get(d);
    for (const [node, props] of [[hair, { x1: x(i), x2: x(i) }], [here, { cx: x(i), cy: y(value) }]]) fill(node, { ...props, visibility: "visible" }, []);
    tip.replaceChildren(el("b", {}, value.toLocaleString("en-IN", { maximumFractionDigits: 0 })), `${date(d)} ${d.slice(0, 4)}${i ? `, ${percent(value / points[i - 1][1] - 1)}` : ""}`, ...(panic?.sectors.length ? [el("div", {}, panic.sectors.map(([n, c]) => `${name(n)} ${percent(c)}`).join(", "))] : []));
    tip.hidden = false;
    tip.style.left = `${x(i) > width / 2 ? x(i) - tip.offsetWidth - 12 : x(i) + 12}px`;
  });
  chart.addEventListener("pointerleave", hide);
  return el("div", { class: "chart" }, chart, tip);
}

function sectorBars(data, name) {
  const all = [{ name: "Nifty 500", change: data.change, whole: true }, ...data.sectors.filter((s) => s.change !== null)];
  const low = Math.min(0, ...all.map((s) => s.change)), size = Math.max(0, ...all.map((s) => s.change)) - low || 1;
  return el("div", { class: "bars" }, all.map((s) => {
    const bar = el("i", { class: s.change < 0 ? "fell" : "rose" }), area = el("div", { class: "area", "aria-hidden": "true" }, bar);
    bar.style.left = `${(100 * (Math.min(s.change, 0) - low)) / size}%`;
    bar.style.width = `${(100 * Math.abs(s.change)) / size}%`;
    area.style.setProperty("--zero", `${(-100 * low) / size}%`);
    return [el("span", { class: s.whole ? "whole" : null }, s.whole ? s.name : name(s.name)), area, el("span", { class: `number ${s.whole ? "whole" : ""}` }, percent(s.change))];
  }));
}

// --- loading ---------------------------------------------------------------------
class Unreachable extends Error {}
async function ask(path, init) {
  let reply;
  for (let tries = 0; !reply; tries++) {
    try {
      reply = await fetch(path, init);
    } catch {
      if (tries === 2 || init) throw new Unreachable();  // a change is never sent twice
      await new Promise((done) => setTimeout(done, 700));
    }
  }
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error || "something went wrong");
  return data;
}

function place() {
  // #overnight/later, or for an earlier version #history/12/overnight/later
  const steps = location.hash.slice(1).split("?")[0].split("/"), page = draw[steps[0]] ? steps[0] : "overnight", version = page === "history" && steps[1] ? steps[1] : null;
  const part = version ? steps[3] : steps[1], shown = version ? (PAGES.some(([id]) => id === steps[2]) ? steps[2] : "overnight") : page;
  return { page, version, shown, part: PARTS.some(([id]) => id === part) ? part : "buy" };
}
async function load(page, version) {
  if (!version) return ask(`/api/${page}${queryFor(page)}`);
  if (!versions.has(version)) {
    versions.set(version, await ask(`/api/version?id=${encodeURIComponent(version)}`));
    if (versions.size > 12) versions.delete(versions.keys().next().value);
  }
  return versions.get(version);
}
function queryFor(page) {
  if (page !== "feed") return "";
  const filled = new URLSearchParams([...new FormData($("filters"))].filter(([name, value]) => value && name !== "topic"));
  const [name, value] = (new FormData($("filters")).get("topic") || "").split("=");
  if (value) filled.set(name, value);
  $("clear").hidden = [...filled].every(([n, v]) => n === "days" && v === "1");
  return `?${filled}`;
}

let turn = 0;
async function refresh() {
  const { page, version } = place(), mine = ++turn;
  for (const node of document.querySelectorAll("main > section")) node.hidden = node.id !== page;
  for (const tab of document.querySelectorAll("header nav a")) {
    if (tab.hash !== `#${page}`) tab.removeAttribute("aria-current");
    else if (!tab.hasAttribute("aria-current")) {
      tab.setAttribute("aria-current", "page");
      tab.parentNode.scrollLeft = tab.offsetLeft - 100;  // on a phone the tabs are wider than the screen
    }
  }
  try {
    const [data, state] = await Promise.all([load(page, version), ask("/api/status")]);
    if (mine !== turn) return; // a newer request has started
    status = state;
    last[page] = data;
    recorder();
    show(page);
    $("problem").hidden = true;
  } catch (error) {
    if (mine !== turn) return;
    if (!(error instanceof Unreachable)) console.error(error);
    $("problem").textContent = error instanceof Unreachable ? "The dashboard program is not running. Start it again with start-dashboard.cmd." : `Could not show this page: ${error.message}`;
    $("problem").hidden = false;
    if (version && !versions.has(version)) {
      delete shown.history;
      $("history-title").textContent = "History";
      $("find-old-box").hidden = true;
      $("history-body").replaceChildren(el("p", {}, el("a", { href: "#history" }, "All versions")));
    }
  }
}
function show(page) {
  const { made_at, ...rest } = last[page], { version, part, shown: inside } = place();  // the time alone is no reason to redraw
  view = { old: version, part, find: (version ? $("find-old") : page === "overnight" ? $("find") : { value: "" }).value.trim().toLowerCase(), base: "#overnight", mine: status.mine, width: $(`${page}-body`).clientWidth };
  $("find-old-box").hidden = !version || !["overnight", "feed"].includes(inside);
  const text = version ? JSON.stringify([version, inside, part, view.find, view.width, date(new Date())]) : JSON.stringify([rest, status.mine, page === "overnight" && [part, view.find, Math.floor(Date.now() / 60000)], page === "market" && view.width, page === "feed" && rest.items.some((i) => ago(i.at)) && Math.floor(Date.now() / 60000)]);
  if (shown[page] === text) return;
  shown[page] = text;
  const focused = document.activeElement?.dataset?.key;
  $(`${page}-body`).replaceChildren(...draw[page](last[page]).flat(3).filter(Boolean));
  if (focused) document.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}
function recorder() {
  const { running, last: checked } = status.recorder;
  $("recorder").replaceChildren(el("span", { class: `dot ${running ? "on" : ""}`, "aria-hidden": "true" }),
    !running ? "Recorder stopped" : status.open_now ? "Recording, market open" : `Recording, opens in ${span(new Date(status.next_open) - Date.now())}`);
  $("recorder").title = checked ? `Last check ${when(checked)}` : "";
  $("alerts").hidden = !status.bad_shares.length;
  $("alerts").textContent = String(status.bad_shares.length);
  $("alerts").title = `Bad news: ${status.bad_shares.join(", ")}`;
}

async function change(method, symbol) {
  try {
    last.shares = await ask("/api/shares", { method, headers: { "Content-Type": "application/json", "X-StockLead": "1" }, body: JSON.stringify({ symbol }) });
    $("share-problem").hidden = true;
    await refresh();
    return true;
  } catch (error) {
    const box = place().page === "shares" ? $("share-problem") : $("problem");
    box.textContent = error instanceof Unreachable ? "The dashboard program is not running. Start it again with start-dashboard.cmd." : error.message;
    box.hidden = false;
    return false;
  }
}

let typing;
function suggest(event) {
  clearTimeout(typing);
  const text = event.target.value;
  typing = setTimeout(async () => {
    const { companies } = await ask(`/api/companies?q=${encodeURIComponent(text)}`).catch(() => ({ companies: [] }));
    $("companies").replaceChildren(...companies.map((c) => el("option", { value: c.symbol }, c.name)));
  }, 150);
}
const soon = () => { clearTimeout(refresh.wait); refresh.wait = setTimeout(refresh, 250); };

// --- "New update" ------------------------------------------------------------------
let clearing;
function report(tone, ...children) {
  if (!$("updated").hidden && children.length === 1 && $("updated").firstChild.textContent === children[0]) return;  // the same words are not read out twice
  clearTimeout(clearing);
  $("updated").className = `notice ${tone}`;
  $("updated").replaceChildren(el("span", {}, ...children), el("button", { type: "button", class: "toggle", onclick: () => { $("updated").hidden = true; } }, "Close"));
  $("updated").hidden = false;
}
async function update() {
  const button = $("update");
  button.disabled = true;
  button.textContent = "Updating…";
  try {
    const started = await ask("/api/update", { method: "POST", headers: { "Content-Type": "application/json", "X-StockLead": "1" }, body: "{}" });
    let state;
    for (const began = Date.now(); !state?.done; await new Promise((done) => setTimeout(done, 1000))) {
      state = await ask("/api/update");
      if (!state.seen && Date.now() - began > 15000) throw new Error("The recorder did not answer. Close its window, start it again with start-recorder.cmd, and try once more.");
      const checked = state.sources - state.waiting.length;
      if (!state.done) report("", checked < state.sources ? `Checking all sources: ${checked} of ${state.sources} done.` : state.reading ? `All sources checked. Reading ${count(state.reading, "new filing")}.` : "All sources checked. Getting the market figures.");
    }
    await refresh();
    const late = [...state.waiting, ...state.failed];
    report(late.length ? "unsure" : "good", el("b", {}, `Updated at ${time(new Date().toISOString())}. `), `New: ${told(state.changes)} `,
      late.length > 0 && `${count(late.length, "source")} could not be checked now. The recorder tries again by itself. `,
      el("a", { href: `#history/${started.version}` }, "See the version before"), !started.added && " (saved earlier, as nothing had changed since then)");
    if (!late.length) clearing = setTimeout(() => { $("updated").hidden = true; }, 60000);
  } catch (error) {
    report("bad", error instanceof Unreachable ? "The dashboard program is not running. Start it again with start-dashboard.cmd." : error.message);
  } finally {
    button.disabled = false;
    button.textContent = "New update";
  }
}
$("update").addEventListener("click", update);

window.addEventListener("hashchange", () => {
  const { page, version } = place();
  if (page === "history" && (!version || versions.has(version))) last.history = version ? versions.get(version) : null;
  const moved = $(page).hidden || (page === "history" && $("history").dataset.version !== (version || ""));
  $("history").dataset.version = version || "";
  if (moved) window.scrollTo(0, 0);
  else if (last[page]) show(page);  // another part of the same page needs no waiting
  refresh();
});
window.addEventListener("resize", () => place().shown === "market" && soon());
document.addEventListener("visibilitychange", () => document.hidden || refresh());
$("find").addEventListener("input", () => last.overnight && show("overnight"));
$("find-old").addEventListener("input", () => last.history && show("history"));
$("filters").addEventListener("input", (event) => { if (event.target.name === "company") suggest(event); known.clear(); soon(); });
$("filters").addEventListener("reset", () => { known.clear(); soon(); });
$("filters").addEventListener("submit", (event) => event.preventDefault());
$("add-share").addEventListener("input", suggest);
$("add-share").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (await change("POST", event.target.symbol.value)) event.target.reset();
});

(async () => {
  try {
    options = await ask("/api/options");
    const form = $("filters");
    for (const [name, value] of [...options.groups.map((g) => ["group", g]), ...options.themes.map((t) => ["theme", t])]) {
      $("topics").append(el("label", {}, el("input", { type: "radio", name: "topic", value: `${name}=${value}` }), el("span", {}, value === "ai" ? "AI" : capital(value))));
    }
    form.event.append(...options.events.map((e) => el("option", { value: e.name }, capital(e.label))));
    // Filters can be put in the address, such as #feed?group=Adani, so a view can be bookmarked.
    const [page, filters] = location.hash.split("?");
    if (filters) {
      for (const [name, value] of new URLSearchParams(filters)) {
        if (name === "group" || name === "theme") form.topic.value = `${name}=${value}`;
        else if (form[name]) form[name].type === "checkbox" ? (form[name].checked = true) : (form[name].value = value);
      }
      history.replaceState(null, "", page);
    }
  } catch { /* refresh() below shows the problem */ }
  await refresh();
  setInterval(() => document.hidden || refresh(), REFRESH);
})();
