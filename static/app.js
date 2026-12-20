"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const B = document.body.dataset.base || "", CSRF = document.body.dataset.csrf || "", ADMIN = document.body.dataset.role === "admin";
  if (location.hash) {
    const anchor = document.querySelector(location.hash);
    if (anchor && anchor.tagName === "DETAILS") anchor.open = true;
  }
  window.SBM_LANG = document.body.dataset.lang || "ru";
  const I18N = Object.create(null);
  const T = (k, vars) => {
    let s = I18N[k];
    if (s == null) return k;
    if (vars) Object.keys(vars).forEach((n) => { s = String(s).split("{" + n + "}").join(vars[n]); });
    return s;
  };
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const now = () => Math.floor(Date.now() / 1000);
  const ago = (t, n) => {
    if (!t) return "—";
    const s = Math.max(0, (n || now()) - t);
    if (s < 60) return T("js.just_now");
    if (s < 3600) return Math.floor(s / 60) + T("js.min_ago");
    if (s < 86400) return Math.floor(s / 3600) + T("js.h_ago") + Math.floor((s % 3600) / 60) + T("js.min_ago2");
    return Math.floor(s / 86400) + T("js.d_ago");
  };
  const dur = (t, n) => {
    if (!t) return "";
    let s = Math.max(0, (n || now()) - t);
    const d = Math.floor(s / 86400); s %= 86400;
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return (d ? d + T("js.d") : "") + (d || h ? h + T("js.h") : "") + m + T("js.min");
  };
  const secs = (s) => { s = +s || 0; const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return (d ? d + T("js.d") : "") + h + T("js.h") + m + T("js.min"); };
  const ts = (t) => t ? new Date(t * 1000).toLocaleString(window.SBM_LANG === "en" ? "en-GB" : "ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
  const every = (s) => s >= 3600 ? (s / 3600).toFixed(s % 3600 ? 1 : 0) + T("js.h").trim() : s >= 60 ? Math.round(s / 60) + T("js.min") : s + T("js.s");
  const kb = (n) => n < 1024 ? n + " " + T("js.b") : n < 1048576 ? (n / 1024).toFixed(1) + " " + T("js.kb") : (n / 1048576).toFixed(1) + " " + T("js.mb");
  const bytes = (n) => {
    n = +n || 0;
    if (!n) return '<span class="muted">—</span>';
    const u = [T("js.b"), T("js.kb"), T("js.mb"), T("js.gb"), T("js.tb")];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2) : n) + " " + u[i];
  };
  let S = null;                       // последний /api/status (главная)
  const tag = (t, c, title) => `<span class="pill ${c || ""}"${title ? ` title="${esc(title)}"` : ""}>${esc(t)}</span>`;
  const kv = (k, v) => `<div class="kv"><div class="k">${esc(k)}</div><div class="v">${v}</div></div>`;

  // подтверждение форм (в том числе добавленных скриптом)
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (!f.dataset || !f.dataset.confirm) return;
    if (!window.confirm(f.dataset.confirm)) { e.preventDefault(); return; }
    const b = f.querySelector("button");
    if (b) b.disabled = true;
  });

  async function post(url, body, hdr) {
    const h = Object.assign({ "X-CSRF": CSRF }, hdr || {});
    try {
      const r = await fetch(B + url, { method: "POST", credentials: "same-origin", headers: h, body: body });
      if (r.status === 401) { location.href = B + "/login"; return { ok: false }; }
      return await r.json().catch(() => ({ ok: false, error: "HTTP " + r.status }));
    } catch (e) { return { ok: false, error: T("js.no_link") }; }
  }
  async function action(payload) {
    const r = await post("/api/action", JSON.stringify(payload), { "Content-Type": "application/json" });
    if (!r.ok && r.error) alert(r.error);
    pollJob(true);
    return r;
  }

  // ---- ход действия (на всех страницах администратора) ----
  let jobSeen = null, jobTimer = null, jobRunning = false;
  function renderJob(j) {
    const box = $("job");
    if (!box) return;
    if (!j || (j.state !== "running" && j.ended && now() - j.ended > 900 && jobSeen === null)) { box.hidden = true; jobRunning = false; return; }
    const st = { running: tag(T("js.running"), "pri"), ok: tag(T("js.done"), "ok"), warn: tag(T("js.done_warn"), "warn"), error: tag(T("js.error"), "bad") }[j.state] || "";
    const pre = $("joblog");
    const atBottom = !pre || pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 20;
    box.hidden = false;
    box.innerHTML = `<div class="card-h"><h2>${esc(j.title)} ${st}</h2><span class="hint">${esc(j.who || "")} · ${esc(ts(j.started))}${j.ended ? " — " + esc(ts(j.ended)) : ""}</span></div>` +
      `<pre id="joblog">${esc((j.log || []).join("\n"))}</pre>`;
    const p2 = $("joblog");
    if (atBottom) p2.scrollTop = p2.scrollHeight;
    jobRunning = j.state === "running";
    document.querySelectorAll("[data-act],#upbtn,#domain-btn,#useradd button,[data-user-op]").forEach((b) => {
      if (b.id === "restorebtn" && !b.dataset.ok) return;
      b.disabled = jobRunning;
    });
    // действие на этой странице закончилось — перечитать страницу (таблица пользователей, домен)
    if (jobSeen && jobSeen.id === j.id && jobSeen.state === "running" && j.state !== "running" && !$("services")) {
      setTimeout(() => location.reload(), 1200);
    }
    jobSeen = { id: j.id, state: j.state };
  }
  async function pollJob(soon) {
    if (!ADMIN || !$("job") || $("services")) return;       // на главной ход приходит вместе со статусом
    clearTimeout(jobTimer);
    if (soon) { jobTimer = setTimeout(pollJob, 400); return; }
    try {
      const r = await fetch(B + "/api/job", { credentials: "same-origin", cache: "no-store" });
      if (r.ok) renderJob((await r.json()).job);
    } catch (e) { /* повторим */ }
    jobTimer = setTimeout(pollJob, jobRunning ? 2000 : 15000);
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || b.disabled) return;
    if (b.dataset.act) {
      if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
      b.disabled = true;
      action({ action: b.dataset.act }).then(() => (S ? load() : null));
    } else if (b.classList.contains("copy")) {
      const inp = b.parentNode.querySelector("input");
      inp.select();
      (navigator.clipboard ? navigator.clipboard.writeText(inp.value) : Promise.reject()).catch(() => document.execCommand("copy"));
      b.textContent = T("js.copied");
      setTimeout(() => (b.textContent = T("js.copy")), 1500);
    } else if (b.classList.contains("copylink") || b.classList.contains("copyall")) {
      const text = b.classList.contains("copylink") ? b.dataset.link : b.parentNode.querySelector("textarea").value;
      const done = () => { const t0 = b.textContent; b.textContent = T("js.copied_ok"); setTimeout(() => (b.textContent = t0), 1500); };
      const fallback = () => {
        const ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select();
        try { document.execCommand("copy"); done(); } catch (e) { prompt(T("js.copy_prompt"), text); }
        ta.remove();
      };
      if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
    } else if (b.dataset.userOp) {
      const n = b.dataset.name, op = b.dataset.userOp;
      const tags = Array.from(document.querySelectorAll("#useradd input[name=ib]")).map((x) => x.value);
      const q = { user_del: T("js.del_user", {n}),
        user_block: T("js.block_user", {n}),
        user_unblock: T("js.unblock_user", {n}) }[op];
      if (!confirm(q + T("js.user_op_tail", {tags: tags.join(", ")}))) return;
      action({ action: op, name: n, inbounds: tags });
    } else if (b.id === "domain-btn") {
      const d = $("domain-in").value.trim();
      if (!d) return alert(T("js.need_domain"));
      if (!confirm(T("js.domain_confirm", {d, bp: B}))) return;
      action({ action: "domain", domain: d });
    } else if (b.id === "upbtn") {
      const f = $("cfgfile").files[0];
      if (!f) return alert(T("js.need_file"));
      if (f.size > 2097152) return alert(T("js.file_big"));
      if (!confirm(T("js.upload_confirm", {name: f.name}))) return;
      b.disabled = true;
      post("/api/config", f, { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(f.name) }).then((r) => {
        if (!r.ok && r.error) alert(r.error);
        load();
      });
    }
  });
  const ua = $("useradd");
  if (ua) ua.addEventListener("submit", (e) => {
    e.preventDefault();
    const name = ua.elements.name.value.trim();
    const tags = Array.from(ua.querySelectorAll("input[name=ib]:checked")).map((x) => x.value);
    if (!tags.length) return alert(T("js.need_inbound"));
    if (!confirm(T("js.create_confirm", {name, tags: tags.join(", ")}))) return;
    action({ action: "user_add", name: name, inbounds: tags });
  });

  // ---- главная страница ----
  const ON_DASH = !!$("services");
  if (!ON_DASH) {
    /* vpn/settings: только job-poll после i18n */
  } else {

  function renderServices(r) {
    $("svc-hint").textContent = T("js.every") + every(r.services_interval);
    $("services").innerHTML = r.services.map((s) => {
      const cls = s.ok === true ? "ok" : s.ok === false ? "bad" : "unk";
      const state = s.ok === true ? T("js.running_svc") : s.load === "not-found" ? T("js.not_installed") : s.ok === false ? (s.active + (s.sub ? " · " + s.sub : "")) : T("js.not_checked");
      const sub = s.ok ? (s.since ? T("js.started") + dur(s.since, r.now) + T("js.ago") : "") : (s.checked ? T("js.checked") + ago(s.checked, r.now) : "");
      return `<div class="svc ${cls}"><span class="dot"></span><div class="svc-main"><b>${esc(s.name)}</b><span class="svc-sub">${esc(sub)}</span></div><span class="pill ${cls}">${esc(state)}</span></div>`;
    }).join("");
    const i = r.info || {}, lt = r.latest || {}, ck = i.cfgcheck;
    let h = kv(T("js.sb_ver"), esc(i.sbver || "—") + " " + (lt.ver ? (r.sb_newer ? tag(T("js.available") + lt.ver, "pri") : tag(T("js.latest_stable"), "ok"))
      : lt.err ? tag(T("js.not_verified"), "warn", lt.err) : tag(T("js.checking"))) + (lt.t ? `<div class="sub">${esc(T("js.checked") + ago(lt.t, r.now))}</div>` : ""));
    if (ck) h += kv(T("js.config"), (ck.ok === true ? tag(T("js.check_ok"), "ok") : ck.ok === false ? tag(T("js.error"), "bad") : `<span class="warn-t">${esc(T(ck.text))}</span>`) +
      `<div class="sub">${esc(ago(ck.t, r.now))}</div>` + (ck.ok === false ? `<details class="sub"><summary>${esc(T("js.check_out"))}</summary><pre>${esc(ck.cmd + "\n" + T(ck.text))}</pre></details>` : ""));
    $("sbinfo").innerHTML = h;
    const ub = $("sbupd");
    if (ub) { ub.textContent = T("js.update_sb") + (r.sb_newer ? T("js.to") + lt.ver : ""); ub.classList.toggle("primary", !!r.sb_newer); }
  }

  function renderOutbounds(r) {
    const c = r.clash;
    $("ob-hint").textContent = T("js.every") + every(c.interval) + (c.checked ? " · " + ago(c.checked, r.now) : "");
    if (c.ok === false) {
      $("outbounds").innerHTML = `<div class="svc bad"><span class="dot"></span><div class="svc-main"><b>${esc(T("js.clash_down"))}</b><span class="svc-sub">${esc(c.error)}</span></div></div>`;
      return;
    }
    if (!r.outbounds.length) { $("outbounds").innerHTML = `<div class="muted">${c.checked ? T("js.no_ob") : T("js.ob_pending")}</div>`; return; }
    $("outbounds").innerHTML = r.outbounds.map((o) => {
      const cls = o.ok ? (o.delay > 1500 ? "warn" : "ok") : o.ok === false ? "bad" : "unk";
      return `<div class="ob ${cls}" title="${esc(o.ok ? T("js.delay") + o.delay + T("js.ms") : o.error)}"><span class="dot"></span><span class="ob-name">${esc(o.name)}</span>
        <span class="ob-type">${esc(o.type)}</span><span class="ob-val">${esc(o.ok ? o.delay + T("js.ms") : T("js.fail"))}</span>${o.ok ? "" : `<span class="ob-err">${esc(o.error)}</span>`}</div>`;
    }).join("");
  }

  function renderSystem(r) {
    const i = r.info || {}, a = r.apt || {}, d = i.disk || {};
    $("sys-hint").textContent = i.t ? T("js.updated") + ago(i.t, r.now) + " · " + T("js.every") + every(r.info_interval) : "";
    const warning = i.state_error ? `<div class="warn-t">${esc(T(i.state_error))}</div>` : "";
    if (!i.t) {
      $("sysinfo").innerHTML = `<div class="muted">${esc(T("js.state_pending"))}</div>` + warning;
      $("seclist").textContent = "";
      return;
    }
    const cls = d.pct >= 90 ? "bad" : d.pct >= 75 ? "warn" : "";
    let apt;
    if (a.noapt) apt = tag(T("js.no_apt"));
    else if (!a.t) apt = tag(T("js.checking"));
    else apt = (a.sec ? tag(T("js.crit") + a.sec, "bad") : tag(T("js.no_crit"), "ok")) + ` <span class="sub">${T("js.total")}${a.total || 0}</span>` +
      (a.err ? `<div class="sub warn-t">${esc(a.err)}</div>` : "") + `<div class="sub">${esc(T("js.checked") + ago(a.t, r.now))} · ${esc(T("js.every") + r.apt_hours + T("js.h").trim())}</div>`;
    $("sysinfo").innerHTML = warning +
      kv(T("js.disk_free"), `${esc(d.free_gb)} ${T("js.gb")} <span class="sub">${T("js.of")}${esc(d.total_gb)} ${T("js.gb")}${T("js.used")}${esc(d.pct)}%</span><div class="bar"><i class="${cls}" data-w="${Math.min(100, d.pct || 0)}"></i></div>`) +
      kv(T("js.os"), esc(i.os) + `<div class="sub">${T("js.kernel")}${esc(i.kernel)}, ${esc(i.arch)}</div>`) +
      kv(T("js.uptime_ram"), esc(secs(i.uptime)) + `<div class="sub">RAM ${esc(i.ram_pct)}% ${T("js.of")}${esc(i.ram_mb)} ${T("js.mb")}${i.load ? T("js.load") + esc(i.load.join(" ")) : ""}</div>`) +
      kv(T("js.linux_upd"), apt + (i.reboot ? "<div>" + tag(T("js.need_reboot"), "warn") + "</div>" : ""));
    $("sysinfo").querySelectorAll("[data-w]").forEach((x) => (x.style.width = x.dataset.w + "%"));
    $("seclist").innerHTML = a.sec ? `<details class="sub"><summary>${esc(T("js.sec_pkgs") + a.sec + ")")}</summary><pre>${esc((a.seclist || []).join("\n"))}</pre></details>` : "";
  }

  function renderProblems(r) {
    const n = r.problems.length;
    $("problems-box").classList.toggle("has", n > 0);
    $("pcount").textContent = n ? n : T("js.none");
    $("pcount").className = "count " + (n ? "bad" : "ok");
    $("phint").textContent = n ? T("js.oldest") + dur(r.problems[0].since, r.now) : T("js.all_ok");
    let h = n ? '<ul class="plist">' + r.problems.map((p) => `<li class="${esc(p.level)}"><span class="dot"></span><span class="pmsg">${esc(T(p.msg))}</span>
       <span class="ptime" title="с ${esc(ts(p.since))}">${esc(dur(p.since, r.now))}</span></li>`).join("") + "</ul>" : '<div class="muted pad">' + T("js.no_problems") + '</div>';
    if (r.resolved && r.resolved.length) h += '<div class="resolved"><div class="rh">' + T("js.recently_fixed") + '</div><ul>' + r.resolved.map((p) =>
      `<li><span class="pmsg">${esc(T(p.msg))}</span><span class="ptime">${esc(ts(p.since))} → ${esc(ts(p.until))}</span></li>`).join("") + "</ul></div>";
    $("problems").innerHTML = h;
  }

  let sortKey = "name", sortDir = 1;
  try { const sv = JSON.parse(localStorage.getItem("sbm_sort") || "null"); if (sv && sv.k) { sortKey = sv.k; sortDir = sv.d === -1 ? -1 : 1; } } catch (e) { /* нет хранилища */ }
  const collator = new Intl.Collator(window.SBM_LANG === "en" ? "en" : "ru", { sensitivity: "base", numeric: true });
  function sortUsers(list) {
    const v = (u) => sortKey === "name" ? u.name : sortKey === "inb" ? u.inbounds.join(", ") : sortKey === "conn" ? (u.connections || 0) * 1e10 + (u.last_seen || 0) :
      sortKey === "ipnow" ? (u.ips_now || 0) : sortKey === "ipmax" ? (u.ips_max || 0) * 1e10 + (u.ips_max_at || 0) : (+u[sortKey] || 0);
    return list.slice().sort((a, b) => { const x = v(a), y = v(b); const c = typeof x === "number" ? x - y : collator.compare(x, y); return (c || collator.compare(a.name, b.name)) * (c ? sortDir : 1); });
  }
  document.querySelectorAll("table.traffic th.sort").forEach((th) => {
    th.tabIndex = 0;
    const go = () => {
      const k = th.dataset.sort;
      if (k === sortKey) sortDir = -sortDir; else { sortKey = k; sortDir = (k === "name" || k === "inb") ? 1 : -1; }
      try { localStorage.setItem("sbm_sort", JSON.stringify({ k: sortKey, d: sortDir })); } catch (e) { /* нет хранилища */ }
      if (S) renderTraffic(S);
    };
    th.addEventListener("click", go);
    th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
  });

  function renderTraffic(r) {
    document.querySelectorAll("table.traffic th.sort").forEach((th) => {
      const on = th.dataset.sort === sortKey;
      th.classList.toggle("asc", on && sortDir === 1); th.classList.toggle("desc", on && sortDir === -1);
    });
    const t = r.traffic, P = ["day", "week", "month", "year"], pl = t.periods || {}, ip = t.ip || {};
    $("tr-hint").textContent = (T("dir." + (t.direction || "")) || t.direction_ru) + " · " + T("js.every") + every(t.refresh);
    const ths = document.querySelectorAll("table.traffic thead th.per");
    const periods = T("js.periods") || ["Day","Week","Month","Year"];
    P.forEach((p, i) => { ths[i].innerHTML = '<span class="sl">' + periods[i] + "</span>" + (pl[p] ? `<small>${esc(String(pl[p]).replace(/^(сутки|неделя|месяц|год|day|week|month|year)\s*/i, ""))}</small>` : ""); });
    if (!t.users.length) {
      $("users").innerHTML = '<tr><td colspan="9" class="muted">' + T("js.no_users") + '</td></tr>';
      $("utotal").innerHTML = "";
    } else {
      $("users").innerHTML = sortUsers(t.users).map((u) => {
        const st = u.connections ? `<span class="on" title="${esc(T("js.online") + u.connections)}"></span>` : `<span class="off" title="${u.last_seen ? esc(T("js.was") + ago(u.last_seen, r.now)) : esc(T("js.no_data"))}"></span>`;
        const conn = u.connections ? `<span class="conn on-t">${u.connections}</span>` : `<span class="conn muted">${u.last_seen ? esc(ago(u.last_seen, r.now)) : "—"}</span>`;
        let ipn, ipm;
        if (!ip.ok) ipn = ipm = '<span class="muted" title="' + esc(T("js.ip_na")) + '">—</span>';
        else {
          ipn = u.ips_now ? `<span class="${u.ips_now > 1 ? "ipmulti" : ""}">${u.ips_now}</span>` : '<span class="muted">0</span>';
          ipm = u.ips_max ? `<span class="${u.ips_max > 1 ? "ipmulti" : ""}" title="${esc(T("js.fixed_at") + ts(u.ips_max_at))}">${u.ips_max}</span>` : '<span class="muted">0</span>';
        }
        return `<tr><td class="uname">${st}${esc(u.name)}</td><td class="ib">${esc(u.inbounds.join(", "))}</td><td class="num">${conn}</td><td class="num">${ipn}</td><td class="num">${ipm}</td>` +
          P.map((p) => `<td class="num">${bytes(u[p])}</td>`).join("") + "</tr>";
      }).join("");
      const online = t.users.filter((u) => u.connections).length, conns = t.users.reduce((a, u) => a + (u.connections || 0), 0);
      const multi = t.users.filter((u) => u.ips_now > 1).length;
      $("utotal").innerHTML = `<tr><td>${T("js.total_row")}</td><td class="ib">${T("js.online_of", {a: online, b: t.users.length})}</td><td class="num">${conns}</td><td class="num">${ip.ok && multi ? '<span class="ipmulti">2+: ' + multi + "</span>" : ""}</td><td class="num"></td>` +
        P.map((p) => `<td class="num">${bytes(t.totals[p])}</td>`).join("") + "</tr>";
    }
    let note = t.ok === false ? `<span class="bad-t">${esc(T("js.sbt_down") + t.error)}</span> · ` : "";
    if (t.updated) note += T("js.traffic_data") + ago(t.updated, r.now);
    if (t.users_updated) note += T("js.users_from_cfg") + ts(t.users_updated);
    $("tr-note").innerHTML = note;
  }

  function renderConfig(r) {
    if (!$("cfginfo")) return;
    const cf = (r.info || {}).config || {}, b = r.backups || {};
    $("cfginfo").innerHTML = kv(T("js.work_cfg"), `<code>${esc(cf.path || "")}</code>` + (cf.exists ? `<div class="sub">${esc(kb(cf.size))}${T("js.changed")}${esc(ts(cf.mtime))}</div>` : `<div class="sub bad-t">${T("js.no_file")}</div>`)) +
      kv(T("js.cfg_copies"), `<code>${esc(b.dir)}</code><div class="sub">${b.count || 0}${T("js.kept")}${esc(b.keep)}</div>`);
    const rb = $("restorebtn");
    if (b.next) { rb.dataset.ok = "1"; rb.disabled = jobRunning; rb.dataset.confirm = T("js.restore_confirm", {name: b.next.name, t: ts(b.next.mtime)}); }
    else { delete rb.dataset.ok; rb.disabled = true; }
    $("restorenote").innerHTML = b.next ? T("js.will_restore") + `<code>${esc(b.next.name)}</code> ` + esc(ts(b.next.mtime)) + T("js.restore_again") : T("js.no_diff_copies");
    $("backups").innerHTML = (b.items || []).length ? "<table class=\"plain\"><tbody>" + b.items.map((x) =>
      `<tr><td>${esc(x.name)}</td><td class="num muted">${esc(kb(x.size))}</td><td class="num muted">${esc(ts(x.mtime))}</td></tr>`).join("") + "</tbody></table>" : '<div class="muted">' + T("js.no_copies") + '</div>';
  }

  let timer = null, fails = 0;
  async function load() {
    clearTimeout(timer);
    try {
      const resp = await fetch(B + "/api/status", { credentials: "same-origin", cache: "no-store" });
      if (resp.status === 401) { location.href = B + "/login"; return; }
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const r = await resp.json();
      S = r;
      renderServices(r); renderOutbounds(r); renderSystem(r); renderProblems(r); renderTraffic(r); renderConfig(r);
      if (ADMIN) renderJob(r.job);
      fails = 0;
      document.body.classList.remove("stale");
    } catch (e) {
      if (++fails >= 2) document.body.classList.add("stale");
    }
    const per = jobRunning ? 2000 : Math.max(5, Math.min(15, +(S && S.traffic.refresh) || 15)) * 1000;
    timer = setTimeout(load, per);
  }
  } // ON_DASH

  async function boot() {
    try {
      const r = await fetch(B + "/static/i18n.json", { credentials: "same-origin", cache: "no-cache" });
      if (r.ok) {
        const all = await r.json();
        Object.assign(I18N, all[window.SBM_LANG] || all.ru || {});
      }
    } catch (e) { /* keys remain as fallbacks */ }
    pollJob();
    if (ON_DASH) {
      load();
      document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
    }
  }
  boot();
})();
