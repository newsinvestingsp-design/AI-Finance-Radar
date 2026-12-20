/* AI Finance Radar — frontend */
(() => {
  "use strict";

  const REPO_RAW = "https://raw.githubusercontent.com/newsinvestingsp-design/AI-Finance-Radar/main/";
  const IS_LOCAL = ["localhost", "127.0.0.1", ""].includes(location.hostname) || location.protocol === "file:";
  const DATA_REFRESH_MS = 60_000;   // ponowne wczytanie plików JSON
  const LIVE_BTC_MS = 30_000;       // kurs BTC na żywo z CoinGecko
  const STALE_AFTER_MIN = 45;       // GitHub Actions cron bywa opóźniony
  const SCAN_EVERY_MIN = 15;

  const state = { prices: null, news: [], filter: "ALL", liveBtc: null, lastBtcPrice: null, btcBackoffUntil: 0 };

  // ---------- Formatowanie ----------
  const fmtUsd = (v, digits = 2) =>
    v == null || isNaN(v) ? "—" : "$" + Number(v).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const fmtPct = (v) => (v == null || isNaN(v) ? "—" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "%");
  const dirClass = (v) => (v == null || isNaN(v) || Math.abs(v) < 0.005 ? "flat" : v > 0 ? "up" : "down");
  const dtFmt = new Intl.DateTimeFormat("pl-PL", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
  const timeFmt = new Intl.DateTimeFormat("pl-PL", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

  function relTime(iso) {
    if (!iso) return "—";
    const diff = (Date.now() - new Date(iso).getTime()) / 1000;
    if (diff < 60) return "przed chwilą";
    if (diff < 3600) return `${Math.floor(diff / 60)} min temu`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} godz. temu`;
    return dtFmt.format(new Date(iso));
  }

  // ---------- Pobieranie danych ----------
  async function getJson(url) {
    const sep = url.includes("?") ? "&" : "?";
    const res = await fetch(`${url}${sep}t=${Date.now()}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`${res.status} ${url}`);
    return res.json();
  }

  // Najświeższe dane: lokalne pliki (wdrożenie) lub surowe pliki z GitHuba (aktualne bez ponownego wdrożenia)
  async function loadData() {
    const bases = IS_LOCAL ? ["", REPO_RAW] : [REPO_RAW, ""];
    const results = await Promise.allSettled(bases.map((b) => getJson(b + "data/prices.json").then((p) => ({ base: b, p }))));
    const ok = results.filter((r) => r.status === "fulfilled").map((r) => r.value);
    if (!ok.length) throw new Error("Brak dostępu do data/prices.json");
    ok.sort((a, b) => new Date(b.p.last_scan || 0) - new Date(a.p.last_scan || 0));
    const best = ok[0];
    let news = [];
    try { news = await getJson(best.base + "data/news.json"); }
    catch { try { news = await getJson((best.base ? "" : REPO_RAW) + "data/news.json"); } catch { news = []; } }
    state.prices = best.p;
    state.news = Array.isArray(news) ? news : [];
  }

  async function loadLiveBtc() {
    if (Date.now() < state.btcBackoffUntil) return;
    const badge = document.querySelector("#tile-BTC .live-badge");
    try {
      const res = await fetch("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids=bitcoin&price_change_percentage=1h,24h", { cache: "no-store" });
      if (res.status === 429) { state.btcBackoffUntil = Date.now() + 120_000; throw new Error("rate limit"); }
      if (!res.ok) throw new Error(res.status);
      const [d] = await res.json();
      state.liveBtc = {
        price: d.current_price,
        change_1h: d.price_change_percentage_1h_in_currency,
        change_24h: d.price_change_percentage_24h_in_currency,
        at: new Date().toISOString(),
      };
      badge.classList.remove("off");
      badge.title = "Odświeżane na żywo z CoinGecko";
      renderTickers();
    } catch {
      badge.classList.add("off");
      badge.title = "Kurs na żywo chwilowo niedostępny — dane z ostatniego skanu";
    }
  }

  // ---------- Render: kafelki ----------
  function sparkline(svg, history, live) {
    const pts = (history || []).slice(-96).map((h) => h.price);
    if (live != null && pts.length) pts.push(live);
    if (pts.length < 2) { svg.innerHTML = ""; return; }
    const min = Math.min(...pts), max = Math.max(...pts), span = max - min || 1;
    const W = 300, H = 60, pad = 4;
    const xy = pts.map((p, i) => [(i / (pts.length - 1)) * W, H - pad - ((p - min) / span) * (H - pad * 2)]);
    const line = xy.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    const up = pts[pts.length - 1] >= pts[0];
    const color = up ? "var(--up)" : "var(--down)";
    const id = "g" + Math.random().toString(36).slice(2, 8);
    svg.innerHTML = `
      <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${up ? "#00e08a" : "#ff4d5e"}" stop-opacity=".28"/>
        <stop offset="100%" stop-color="${up ? "#00e08a" : "#ff4d5e"}" stop-opacity="0"/></linearGradient></defs>
      <path d="${line} L${W},${H} L0,${H} Z" fill="url(#${id})"/>
      <path d="${line}" fill="none" stroke="${color}" stroke-width="1.8" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>
      <circle cx="${xy[xy.length - 1][0]}" cy="${xy[xy.length - 1][1]}" r="2.6" fill="${color}"/>`;
  }

  function setChange(el, v) {
    el.textContent = fmtPct(v);
    el.className = "chg " + dirClass(v);
  }

  function renderTickers() {
    const p = state.prices;
    if (!p) return;
    for (const key of ["BTC", "SPX"]) {
      const tile = document.getElementById("tile-" + key);
      const a = (p.assets || {})[key];
      const f = (name) => tile.querySelector(`[data-field="${name}"]`);
      if (!a) { f("price").textContent = "—"; continue; }

      let { price, change_1h, change_24h } = a;
      let footer = `Skan radaru: ${relTime(a.updated)}`;
      if (key === "BTC" && state.liveBtc) {
        ({ price, change_1h, change_24h } = state.liveBtc);
        footer = `Na żywo · ${timeFmt.format(new Date(state.liveBtc.at))} · CoinGecko`;
      }
      if (key === "SPX") {
        const badge = f("market");
        badge.textContent = a.market_open ? "SESJA" : "ZAMKNIĘTY";
        badge.classList.toggle("closed", !a.market_open);
        footer = `Notowanie: ${a.quote_time ? dtFmt.format(new Date(a.quote_time)) : "—"} · skan ${relTime(a.updated)}`;
      }

      const prevShown = Number(tile.dataset.shown || 0);
      if (prevShown && price !== prevShown) {
        tile.classList.remove("flash-up", "flash-down");
        void tile.offsetWidth;
        tile.classList.add(price > prevShown ? "flash-up" : "flash-down");
      }
      tile.dataset.shown = price;

      f("price").textContent = fmtUsd(price, 2);
      setChange(f("change_1h"), change_1h);
      setChange(f("change_24h"), change_24h);
      f("updated").textContent = footer;
      sparkline(f("spark"), (p.history || {})[key], key === "BTC" && state.liveBtc ? state.liveBtc.price : null);
    }
  }

  // ---------- Render: status ----------
  function renderStatus() {
    const el = document.getElementById("status");
    const label = document.getElementById("status-label");
    const last = document.getElementById("last-scan");
    const p = state.prices;
    if (!p) { el.dataset.state = "error"; label.textContent = "Brak danych"; return; }
    const ageMin = (Date.now() - new Date(p.last_scan).getTime()) / 60000;
    let s = p.status || "ok";
    if (s === "ok" && ageMin > STALE_AFTER_MIN) s = "stale";
    el.dataset.state = s;
    label.textContent = { ok: "Radar aktywny", stale: "Radar opóźniony", degraded: "Częściowa awaria", error: "Błąd radaru" }[s] || "Radar";
    last.textContent = `Ostatni skan: ${p.last_scan ? timeFmt.format(new Date(p.last_scan)) : "—"} (${relTime(p.last_scan)})`;

    const next = new Date(new Date(p.last_scan).getTime() + SCAN_EVERY_MIN * 60000);
    const mins = Math.round((next - Date.now()) / 60000);
    document.getElementById("stat-next").textContent = mins > 0 ? `~${mins} min` : "wkrótce";
    const dayAgo = Date.now() - 86400000;
    document.getElementById("stat-24h").textContent = state.news.filter((n) => new Date(n.timestamp) > dayAgo).length;
    document.getElementById("stat-total").textContent = state.news.length;
  }

  // ---------- Render: alerty ----------
  function safeUrl(u) {
    try { const url = new URL(u); return /^https?:$/.test(url.protocol) ? url.href : null; } catch { return null; }
  }
  function hostOf(u) { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } }

  function renderNews() {
    const list = document.getElementById("news");
    const tpl = document.getElementById("news-template");
    for (const k of ["ALL", "BTC", "SPX"]) {
      document.querySelector(`[data-count="${k}"]`).textContent =
        k === "ALL" ? state.news.length : state.news.filter((n) => n.asset === k).length;
    }
    const items = state.news.filter((n) => state.filter === "ALL" || n.asset === state.filter);
    list.replaceChildren();
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.innerHTML = "<strong>Brak alertów</strong>";
      empty.append("Radar skanuje rynek co 15 minut. Alert pojawi się, gdy BTC zmieni się o >1,5% lub S&P 500 o >0,8% między odczytami.");
      list.append(empty);
      return;
    }
    for (const n of items) {
      const node = tpl.content.firstElementChild.cloneNode(true);
      const dir = n.direction === "down" ? "down" : "up";
      node.classList.add("dir-" + dir);
      const asset = node.querySelector(".pill.asset");
      asset.textContent = n.asset_name || n.asset;
      asset.classList.add(n.asset);
      const move = node.querySelector(".pill.move");
      move.textContent = `${dir === "up" ? "▲" : "▼"} ${fmtPct(n.change_pct)}${n.change_basis === "1h" ? " (1h)" : ""}`;
      move.classList.add(dir);
      const t = node.querySelector("time");
      t.dateTime = n.timestamp;
      if (n.timestamp) {
        const abs = dtFmt.format(new Date(n.timestamp)), rel = relTime(n.timestamp);
        t.textContent = rel === abs ? abs : `${abs} · ${rel}`;
      }
      node.querySelector(".pill.forced").hidden = !n.forced;
      node.querySelector(".news-title").textContent = n.title || "";
      node.querySelector(".news-summary").textContent = n.summary || "";
      const impact = node.querySelector(".news-impact");
      if (n.market_impact) impact.querySelector("p").textContent = n.market_impact; else impact.remove();
      const factors = node.querySelector(".factors");
      (n.key_factors || []).forEach((f) => { const li = document.createElement("li"); li.textContent = f; factors.append(li); });
      node.querySelector(".news-price").textContent =
        `Cena: ${fmtUsd(n.price)} · 1h ${fmtPct(n.change_1h)} · 24h ${fmtPct(n.change_24h)}`;
      const src = node.querySelector(".sources");
      (n.sources || []).forEach((s) => {
        const href = safeUrl(s.url);
        if (!href) return;
        const a = document.createElement("a");
        a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer nofollow";
        a.textContent = "↗ " + hostOf(href);
        a.title = s.title || href;
        src.append(a);
      });
      list.append(node);
    }
  }

  // ---------- Filtry ----------
  document.querySelectorAll(".filter").forEach((btn) =>
    btn.addEventListener("click", () => {
      state.filter = btn.dataset.filter;
      document.querySelectorAll(".filter").forEach((b) => {
        const on = b === btn;
        b.classList.toggle("active", on);
        b.setAttribute("aria-selected", on);
      });
      renderNews();
    })
  );

  // ---------- Pętla ----------
  async function refresh() {
    try {
      await loadData();
    } catch (e) {
      console.warn(e);
    }
    renderTickers();
    renderStatus();
    renderNews();
  }

  refresh();
  loadLiveBtc();
  setInterval(refresh, DATA_REFRESH_MS);
  setInterval(loadLiveBtc, LIVE_BTC_MS);
  setInterval(renderStatus, 30_000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { refresh(); loadLiveBtc(); } });
})();
