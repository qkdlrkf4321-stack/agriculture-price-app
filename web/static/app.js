/* 오늘장 화면 동작: 장바구니(휴대폰 브라우저에 저장), 검색·카테고리, 상세 시세, 견적 요청, 단골 로그인 */
(function () {
  "use strict";
  var CART_KEY = "tj_cart_v1";

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function won(v) {
    if (v === null || v === undefined || v === "" || isNaN(Number(v))) return "-";
    return Math.round(Number(v)).toLocaleString("ko-KR") + "원";
  }
  function clean(v) { return String(v || "").toLowerCase().replace(/[\s\u3000]/g, ""); }
  function uid() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 10); }

  async function api(url, body, method) {
    var opts = { method: method || (body ? "POST" : "GET"), headers: {}, credentials: "same-origin" };
    if (body) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    var res, data = {};
    try {
      res = await fetch(url, opts);
      data = await res.json().catch(function () { return {}; });
    } catch (e) {
      return { ok: false, message: "인터넷 연결을 확인한 뒤 다시 시도해 주세요." };
    }
    if (!res.ok && data.ok === undefined) data.ok = false;
    return data;
  }

  // ---------------- 장바구니 ----------------
  function loadCart() {
    try { var c = JSON.parse(localStorage.getItem(CART_KEY) || "[]"); return Array.isArray(c) ? c : []; }
    catch (e) { return []; }
  }
  function saveCart(cart) {
    try { localStorage.setItem(CART_KEY, JSON.stringify(cart)); } catch (e) {}
    updateFab();
  }
  function addToCart(entry, qty) {
    var cart = loadCart();
    var g = entry.grade || "", u = entry.unit || "";
    var m = cart.find(function (r) { return r.item === entry.item && (r.grade || "") === g && (r.unit || "") === u; });
    if (m) {
      m.quantity = Math.min(99999, (parseInt(m.quantity, 10) || 1) + (qty || 1));
      if (entry.reference_price !== null && entry.reference_price !== undefined) {
        m.reference_price = entry.reference_price; m.reference_date = entry.reference_date || ""; m.reference_type = entry.reference_type || "";
      }
    } else {
      cart.push({ line_id: uid(), item: String(entry.item), grade: g, unit: u, quantity: Math.min(99999, qty || 1),
        reference_price: entry.reference_price == null ? null : entry.reference_price,
        reference_date: entry.reference_date || "", reference_type: entry.reference_type || "" });
    }
    saveCart(cart);
  }
  function updateFab() {
    var label = $("[data-cart-label]");
    if (!label) return;
    var n = loadCart().length;
    label.textContent = n ? "장바구니 · " + n + "종" : "장바구니 담기";
  }
  var toastTimer;
  function toast(msg) {
    var t = $("[data-toast]");
    if (!t) return;
    t.textContent = msg; t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove("show"); }, 1800);
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-add]");
    if (!btn) return;
    e.preventDefault();
    try {
      var entry = JSON.parse(btn.getAttribute("data-add"));
      addToCart(entry, 1);
      toast("🛒 " + entry.item + " 담았습니다.");
    } catch (err) { toast("담지 못했습니다. 다시 시도해 주세요."); }
  });

  // ---------------- 단골 로그인 ----------------
  function setupLogin() {
    var modal = $("[data-login-modal]");
    if (!modal) return;
    $$("[data-open-login]").forEach(function (b) { b.addEventListener("click", function () { modal.classList.add("open"); var i = $("input", modal); if (i) i.focus(); }); });
    $$("[data-close-login]").forEach(function (b) { b.addEventListener("click", function () { modal.classList.remove("open"); }); });
    modal.addEventListener("click", function (e) { if (e.target === modal) modal.classList.remove("open"); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") modal.classList.remove("open"); });
    var form = $("[data-login-form]");
    if (form) form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var btn = $("button[type=submit]", form), msg = $("[data-login-msg]", form);
      btn.disabled = true; msg.innerHTML = "";
      var r = await api("/api/login", { phone: form.phone.value, pin: form.pin.value });
      btn.disabled = false;
      if (r.ok) { location.reload(); return; }
      msg.innerHTML = '<div class="err-box">' + esc(r.message || "로그인하지 못했습니다.") + "</div>";
    });
    $$("[data-logout]").forEach(function (b) {
      b.addEventListener("click", async function () { await api("/api/logout", {}); location.reload(); });
    });
  }

  // 지난 주문 · 구매 현황
  async function renderRegularBox(box, withHistory) {
    if (!box) return;
    var r = await api("/api/me" + (withHistory ? "?history=1" : ""));
    if (!r.ok || !r.customer) return;
    var html = '<div class="section">';
    html += '<div class="order-line" style="border:0;padding-top:0"><b style="font-size:17px">' + esc(r.customer.company_name) + ' 단골 로그인 중</b><button class="btn btn-line btn-small" type="button" data-logout-inline>로그아웃</button></div>';
    if (withHistory) {
      html += '<h3 class="h">내 구매 현황</h3>';
      if (r.history_error) html += '<div class="warn-box">구매 현황을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</div>';
      else if (!r.history || !r.history.days.length) html += '<p class="muted">구매가 완료된 주문이 아직 없습니다. 주문이 완료 처리되면 일자별로 쌓여요.</p>';
      else {
        html += '<p>이번 달 <b>' + r.history.month_count + "건</b>" + (r.history.month_total ? " · 합계 <b>" + won(r.history.month_total) + "</b>" : "") + "</p>";
        r.history.days.forEach(function (d) {
          html += '<details class="q"><summary>' + esc(d.day) + " · " + d.count + "건" + (d.total ? " · " + won(d.total) : "") + '</summary><div class="body">';
          d.orders.forEach(function (o) {
            html += '<p class="muted">접수번호 ' + esc(o.quote_code) + "</p><ul>";
            o.items.forEach(function (it) { html += "<li>" + esc(it.item) + " " + esc(it.spec) + " × " + Number(it.quantity).toLocaleString() + "</li>"; });
            html += "</ul>" + (o.quote_total ? "<p>견적 합계 <b>" + won(o.quote_total) + "</b></p>" : "");
          });
          html += "</div></details>";
        });
      }
    }
    if (r.orders_error) html += '<div class="warn-box">지난 주문을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.</div>';
    else if (r.orders.length) {
      html += '<h3 class="h">지난 주문 (다시 담기)</h3>';
      r.orders.forEach(function (o, i) {
        var first = o.items.length ? o.items[0].item : "품목 없음";
        var summary = first + (o.items.length > 1 ? " 외 " + (o.items.length - 1) + "건" : "");
        html += '<div class="order-line"><div><b>' + esc(summary) + '</b><div class="muted">' + esc(o.day) + " · 접수번호 " + esc(o.quote_code) + '</div></div><button class="btn btn-line btn-small" type="button" data-reorder="' + i + '">다시 담기</button></div>';
      });
    } else html += '<p class="muted">아직 지난 주문이 없습니다. 첫 견적을 보내면 여기에 표시됩니다.</p>';
    html += '<div data-reorder-msg></div></div>';
    box.innerHTML = html;
    $$("[data-reorder]", box).forEach(function (b) {
      b.addEventListener("click", async function () {
        var order = r.orders[parseInt(b.getAttribute("data-reorder"), 10)];
        b.disabled = true;
        var res = await api("/api/reorder", { items: order.items });
        b.disabled = false;
        if (!res.ok) { toast("담지 못했습니다."); return; }
        res.items.forEach(function (it) { addToCart(it, it.quantity); });
        $("[data-reorder-msg]", box).innerHTML = '<div class="ok-box">지난 주문 ' + res.items.length + "개 품목을 장바구니에 담았습니다. 가격은 오늘 시세 기준 참고값입니다.</div>";
        if (TJ._onCartChange) TJ._onCartChange();
      });
    });
    var lo = $("[data-logout-inline]", box);
    if (lo) lo.addEventListener("click", async function () { await api("/api/logout", {}); location.reload(); });
  }

  // ---------------- 시세 화면 ----------------
  function initMarket(aliases) {
    var chips = $$("[data-cat]"), input = $("[data-search]"), groups = $$("[data-group]");
    var state = { cat: "전체", q: "", open: null };
    try { var saved = JSON.parse(sessionStorage.getItem("tj_market") || "null"); if (saved) state = Object.assign(state, saved); } catch (e) {}
    groups.forEach(function (g) {
      $$(".card", g).forEach(function (c) {
        var name = c.getAttribute("data-name");
        c._keys = [name].concat(aliases[name] || []).map(clean);
      });
      $("[data-toggle]", g).addEventListener("click", function () {
        var cat = g.getAttribute("data-group");
        state.open = state.open === cat ? null : cat;
        apply();
        if (state.open === cat) g.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
    function apply() {
      var key = clean(state.q), total = 0;
      chips.forEach(function (c) { var on = c.getAttribute("data-cat") === state.cat; c.classList.toggle("on", on); c.setAttribute("aria-selected", on ? "true" : "false"); });
      groups.forEach(function (g) {
        var cat = g.getAttribute("data-group");
        var inCat = state.cat === "전체" || state.cat === cat;
        var n = 0;
        $$(".card", g).forEach(function (c) {
          var show = inCat && (!key || c._keys.some(function (k) { return k.indexOf(key) >= 0; }));
          c.classList.toggle("hidden", !show);
          if (show) n++;
        });
        total += n;
        g.classList.toggle("hidden", n === 0);
        $("[data-gcount]", g).textContent = n;
        var open = (state.cat !== "전체" && state.cat === cat) || (key && n > 0) || state.open === cat;
        $(".cat-list", g).classList.toggle("open", !!open);
        var t = $("[data-toggle]", g);
        t.classList.toggle("open", !!open); t.setAttribute("aria-expanded", open ? "true" : "false");
        $("[data-sign]", g).textContent = open ? "−" : "+";
      });
      var onChip = chips.find(function (c) { return c.classList.contains("on"); });
      if (onChip) { var row = onChip.parentElement; row.scrollTo({ left: onChip.offsetLeft - row.clientWidth / 2 + onChip.clientWidth / 2, behavior: "smooth" }); }
      var ov = $("[data-overview]");
      if (ov) ov.classList.toggle("hidden", state.cat !== "전체");  // 한눈에 보기는 '전체'에서만
      $("[data-count]").textContent = "표시 품목 " + total.toLocaleString() + "개";
      $("[data-empty]").classList.toggle("hidden", total > 0);
      try { sessionStorage.setItem("tj_market", JSON.stringify(state)); } catch (e) {}
    }
    chips.forEach(function (c) {
      c.addEventListener("click", function () {
        state.cat = c.getAttribute("data-cat"); state.q = ""; input.value = "";
        state.open = state.cat === "전체" ? null : state.cat;
        apply();
      });
    });
    // 검색어를 입력하면 카테고리와 상관없이 전체 품목에서 찾습니다.
    function onSearch() {
      state.q = input.value.trim();
      if (state.q) { state.cat = "전체"; state.open = null; }
      apply();
    }
    $("[data-search-form]").addEventListener("submit", function (e) { e.preventDefault(); onSearch(); input.blur(); });
    input.addEventListener("input", onSearch);
    input.value = state.q || "";
    apply();
  }

  // ---------------- 상세 화면 ----------------
  function drawChart(svg, history) {
    if (!svg) return;
    var W = svg.clientWidth || 600, H = 220, pad = { l: 64, r: 14, t: 14, b: 30 };
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    if (!history.length) { svg.innerHTML = ""; return; }
    var ps = history.map(function (h) { return h.price; });
    var min = Math.min.apply(null, ps), max = Math.max.apply(null, ps);
    if (min === max) { min = min * 0.9; max = max * 1.1 || 1; }
    var span = max - min; min -= span * 0.08; max += span * 0.08;
    var x = function (i) { return pad.l + (history.length === 1 ? (W - pad.l - pad.r) / 2 : i * (W - pad.l - pad.r) / (history.length - 1)); };
    var y = function (v) { return pad.t + (1 - (v - min) / (max - min)) * (H - pad.t - pad.b); };
    var s = "";
    for (var k = 0; k <= 3; k++) {
      var v = min + (max - min) * k / 3, yy = y(v);
      s += '<line x1="' + pad.l + '" x2="' + (W - pad.r) + '" y1="' + yy + '" y2="' + yy + '" stroke="#e3e9e5"/>';
      s += '<text x="' + (pad.l - 8) + '" y="' + (yy + 4) + '" text-anchor="end" font-size="11" fill="#4c5a52">' + Math.round(v).toLocaleString() + "</text>";
    }
    var path = history.map(function (h, i) { return (i ? "L" : "M") + x(i).toFixed(1) + " " + y(h.price).toFixed(1); }).join(" ");
    s += '<path d="' + path + '" fill="none" stroke="#17754a" stroke-width="2.5" stroke-linejoin="round"/>';
    history.forEach(function (h, i) {
      s += '<circle cx="' + x(i) + '" cy="' + y(h.price) + '" r="3.5" fill="#17754a"><title>' + h.date + " " + won(h.price) + "</title></circle>";
    });
    var step = Math.max(1, Math.ceil(history.length / 6));
    history.forEach(function (h, i) {
      var last = history.length - 1;
      if ((i % step === 0 && (i === last || last - i >= step)) || i === last) s += '<text x="' + x(i) + '" y="' + (H - 8) + '" text-anchor="middle" font-size="11" fill="#4c5a52">' + h.date.slice(5).replace("-", ".") + "</text>";
    });
    svg.innerHTML = s;
  }

  function initItem(d, salesDate) {
    if (d.manual) return;
    var gSel = $("[data-grade]"), uSel = $("[data-unit]"), current = null, seq = 0;
    function fillUnits(keep) {
      var units = d.units_by_grade[gSel.value] || [];
      uSel.innerHTML = units.map(function (u) { return '<option value="' + esc(u) + '">' + esc(d.unit_labels[u] || u) + "</option>"; }).join("");
      if (keep && units.indexOf(keep) >= 0) uSel.value = keep;
    }
    async function load() {
      var my = ++seq;
      var pp = $("[data-pprice]"), pd = $("[data-pdate]");
      var qs = "name=" + encodeURIComponent(d.name) + "&grade=" + encodeURIComponent(gSel.value) + "&unit=" + encodeURIComponent(uSel.value);
      if (pd && pd.value) qs += "&purchase_date=" + pd.value;
      var r = await api("/api/price?" + qs);
      if (my !== seq) return;
      current = r.ok ? r : null;
      if (!r.ok) {
        $("[data-price]").textContent = "-";
        $("[data-caption]").textContent = "선택한 규격의 가격 데이터가 없습니다.";
        ["[data-change]", "[data-avg]", "[data-avg-text]"].forEach(function (s) { $(s).textContent = ""; });
        drawChart($("[data-chart]"), []); $("[data-table]").innerHTML = "";
        return;
      }
      $("[data-caption]").textContent = "시장 참고 시세 · " + salesDate + " 판매 기준 · 실제 경매일 " + r.date.replace(/-/g, ".") + " · 가락시장 경락가격";
      $("[data-price]").textContent = won(r.price);
      var ch = r.previous_change;
      $("[data-change]").innerHTML = ch === null ? "" : ch > 0 ? '<span style="color:#c42b2b">🔴 ▲ ' + ch.toFixed(1) + "%</span> · 전 경매 대비" : ch < 0 ? '<span style="color:#1a5cc0">🔵 ▼ ' + Math.abs(ch).toFixed(1) + "%</span> · 전 경매 대비" : "⚪ 변동 없음";
      $("[data-avg]").textContent = r.recent_average !== null ? "최근 7회 평균 " + won(r.recent_average) : "";
      var ac = r.average_change;
      $("[data-avg-text]").textContent = ac === null || ac === undefined ? "" : ac > 0 ? "현재 가격이 최근 7회 평균보다 " + ac.toFixed(1) + "% 높습니다." : ac < 0 ? "현재 가격이 최근 7회 평균보다 " + Math.abs(ac).toFixed(1) + "% 낮습니다." : "현재 가격이 최근 7회 평균과 같습니다.";
      drawChart($("[data-chart]"), r.history);
      $("[data-table]").innerHTML = r.history.slice().reverse().map(function (h) {
        return "<tr><td>" + h.date + "</td><td>" + esc(gSel.value) + "</td><td>" + esc(d.unit_labels[uSel.value] || uSel.value) + '</td><td class="n">' + won(h.price) + "</td></tr>";
      }).join("");
      renderCompare();
    }
    function renderCompare() {
      var box = $("[data-compare]");
      if (!box || !current) return;
      var pm = current.purchase_market, pd = $("[data-pdate]").value;
      if (!pm) { box.innerHTML = '<div class="warn-box">선택한 구매일 당일 또는 이전에 해당 규격의 거래일 가격 데이터가 없습니다.</div>'; return; }
      var html = '<p class="muted">구매일 ' + pd.replace(/-/g, ".") + " 기준 · " + pm.auction_date.replace(/-/g, ".") + " 거래일 가격 적용 (전날 저녁 경매 반영)</p>";
      var mine = Math.round(Number($("[data-pprice]").value || 0));
      if (mine > 0 && pm.price) {
        var diff = mine - pm.price, pct = diff / pm.price * 100;
        html += '<div class="metrics"><div class="metric"><div class="l">내 구매가격</div><div class="v">' + won(mine) + '</div></div><div class="metric"><div class="l">당시 시장가격</div><div class="v">' + won(pm.price) + '</div></div><div class="metric"><div class="l">시장가격과 차이</div><div class="v">' + (diff === 0 ? "동일" : won(Math.abs(diff))) + '</div><div class="l">' + (diff > 0 ? "+" : "") + pct.toFixed(1) + "%</div></div></div>";
        if (diff > 0) html += '<div class="warn-box">당시 시장가격보다 ' + won(diff) + " (" + pct.toFixed(1) + "%) 높은 가격으로 구매했습니다.</div>";
        else if (diff < 0) html += '<div class="ok-box">당시 시장가격보다 ' + won(-diff) + " (" + Math.abs(pct).toFixed(1) + "%) 낮은 가격으로 구매했습니다.</div>";
        else html += '<div class="info-box">당시 시장가격과 같은 가격으로 구매했습니다.</div>';
      }
      box.innerHTML = html;
    }
    fillUnits(d.default_unit);
    gSel.addEventListener("change", function () { fillUnits(); load(); });
    uSel.addEventListener("change", load);
    var pdate = $("[data-pdate]"), pprice = $("[data-pprice]");
    if (pdate) pdate.addEventListener("change", load);
    if (pprice) pprice.addEventListener("input", renderCompare);
    $("[data-add-selected]").addEventListener("click", function () {
      if (!current) { toast("선택한 규격의 가격 데이터가 없습니다."); return; }
      addToCart({ item: d.name, grade: gSel.value, unit: uSel.value, reference_price: current.price, reference_date: current.date, reference_type: "가락시장 참고 경락가" }, 1);
      toast("🛒 " + d.name + " 담았습니다.");
    });
    var pform = $("[data-purchase-form]");
    if (pform) pform.addEventListener("submit", function (e) {
      var pv = parseInt(($("[data-pprice]") || {}).value, 10) || 0;
      if (pv <= 0) { e.preventDefault(); toast("위에 구매가격을 먼저 입력해 주세요."); return; }
      $("[data-pf-grade]", pform).value = gSel.value; $("[data-pf-unit]", pform).value = uSel.value;
      $("[data-pf-price]", pform).value = pv; $("[data-pf-date]", pform).value = $("[data-pdate]").value;
    });
    var rt; window.addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(function () { if (current) drawChart($("[data-chart]"), current.history); }, 150); });
    load();
  }

  // ---------------- 장바구니 · 견적 요청 ----------------
  function initCart(isRegular) {
    var list = $("[data-cart-list]"), main = $("[data-cart-main]"), empty = $("[data-empty-cart]"), done = $("[data-done]");
    var requestId = uid();
    function render() {
      var cart = loadCart();
      if (!done.classList.contains("hidden")) return;
      main.classList.toggle("hidden", !cart.length);
      empty.classList.toggle("hidden", !!cart.length);
      list.innerHTML = cart.map(function (r) {
        var spec = [r.grade, r.unit].filter(Boolean).join(" · ") || "등급·규격 협의";
        var ref = r.reference_price ? esc(r.reference_type || "시장 참고 시세") + " " + won(r.reference_price) + (r.reference_date ? " · 기준일 " + esc(r.reference_date) : "") : "참고가격 없음 · 담당자 확인 필요";
        return '<div class="cart-row" data-line="' + esc(r.line_id) + '"><div><b>' + esc(r.item) + '</b><div class="muted">' + esc(spec) + '</div><div class="muted">' + ref + "</div></div>" +
          '<div class="qty"><button type="button" data-dec aria-label="수량 줄이기">−</button><input type="number" min="1" max="99999" inputmode="numeric" value="' + (parseInt(r.quantity, 10) || 1) + '" aria-label="수량"><button type="button" data-inc aria-label="수량 늘리기">+</button></div>' +
          '<button type="button" class="del" data-del aria-label="삭제">삭제</button></div>';
      }).join("");
    }
    TJ._onCartChange = render;
    list.addEventListener("click", function (e) {
      var row = e.target.closest("[data-line]"); if (!row) return;
      var id = row.getAttribute("data-line"), cart = loadCart(), it = cart.find(function (r) { return r.line_id === id; });
      if (!it) return;
      if (e.target.closest("[data-del]")) { saveCart(cart.filter(function (r) { return r.line_id !== id; })); render(); return; }
      if (e.target.closest("[data-inc]")) it.quantity = Math.min(99999, (parseInt(it.quantity, 10) || 1) + 1);
      else if (e.target.closest("[data-dec]")) it.quantity = Math.max(1, (parseInt(it.quantity, 10) || 1) - 1);
      else return;
      saveCart(cart); $("input", row).value = it.quantity;
    });
    list.addEventListener("change", function (e) {
      if (e.target.tagName !== "INPUT") return;
      var row = e.target.closest("[data-line]"), cart = loadCart(), it = cart.find(function (r) { return r.line_id === row.getAttribute("data-line"); });
      if (!it) return;
      it.quantity = Math.max(1, Math.min(99999, parseInt(e.target.value, 10) || 1));
      e.target.value = it.quantity; saveCart(cart);
    });
    var form = $("[data-quote-form]");
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var msg = $("[data-form-msg]"), btn = $("[data-submit]");
      var phoneDigits = form.phone.value.replace(/\D/g, "");
      var err = !form.company_name.value.trim() ? "상호명을 입력해 주세요." :
        !/^01[016789]\d{7,8}$/.test(phoneDigits) ? "휴대전화 번호를 확인해 주세요. 예: 010-0000-0000" :
        !form.privacy_consent.checked ? "견적 요청을 접수하려면 필수 개인정보 수집·이용 동의가 필요합니다." :
        !loadCart().length ? "장바구니에 품목을 한 개 이상 담아 주세요." : "";
      if (err) { msg.innerHTML = '<div class="err-box">' + esc(err) + "</div>"; return; }
      btn.disabled = true; btn.textContent = "보내는 중…"; msg.innerHTML = "";
      var r = await api("/api/quote", {
        request_id: requestId,
        company_name: form.company_name.value, contact_name: form.contact_name.value, phone: form.phone.value,
        delivery_date: form.delivery_date.value || null, delivery_address: form.delivery_address.value, request_note: form.request_note.value,
        privacy_consent: form.privacy_consent.checked, marketing_kakao_consent: form.marketing_kakao_consent.checked, marketing_sms_consent: form.marketing_sms_consent.checked,
        items: loadCart(),
      });
      btn.disabled = false; btn.textContent = "견적 요청 보내기";
      if (!r.ok) { msg.innerHTML = '<div class="err-box">' + esc(r.message || "견적 요청 저장에 실패했습니다. 잠시 후 다시 시도하거나 전화로 문의해 주세요.") + "</div>"; return; }
      saveCart([]);
      $("[data-code]").textContent = r.quote_code;
      main.classList.add("hidden"); empty.classList.add("hidden"); done.classList.remove("hidden");
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    render();
    if (isRegular) renderRegularBox($("[data-regular-box]"), false);
  }

  // ---------------- 주문 · 견적 ----------------
  function renderQuotes(box, r) {
    if (!r.ok) { box.innerHTML = '<div class="' + (r.message && r.message.indexOf("너무 많이") >= 0 ? "warn-box" : "err-box") + '">' + esc(r.message || "견적 정보를 불러오지 못했습니다.") + "</div>"; return; }
    if (!r.quotes.length) { box.innerHTML = '<div class="info-box">이 번호로 요청한 견적을 찾지 못했습니다. 요청할 때 입력한 번호가 맞는지 확인해 주세요.</div>'; return; }
    var html = '<div class="ok-box">요청한 견적 ' + r.quotes.length + "건</div>";
    r.quotes.forEach(function (q, i) {
      var first = q.items.length ? q.items[0].item : "품목 없음";
      var summary = first + (q.items.length > 1 ? " 외 " + (q.items.length - 1) + "건" : "");
      var hasTotal = q.quote_total !== null && q.quote_total !== undefined;
      html += '<details class="q"' + (i === 0 ? " open" : "") + "><summary>"
        + '<span class="q-day">' + esc(q.day.slice(5)) + "</span>"
        + '<span class="q-name">' + esc(summary) + "</span>"
        + '<span class="q-st st-' + esc(q.status_key || "") + '">' + esc(q.status) + "</span></summary><div class=\"body\">";
      q.items.forEach(function (it) {
        html += '<div class="q-line"><div><b>' + esc(it.item) + '</b><span class="muted">' + esc(it.spec) + " × " + esc(it.quantity) + "</span></div>"
          + '<div class="q-amt">' + (it.line_total !== null && it.line_total !== undefined ? won(it.line_total) : "") + "</div></div>";
      });
      if (hasTotal) html += '<div class="q-total"><span>합계</span><b>' + won(q.quote_total) + "</b></div>";
      else html += '<p class="muted" style="margin:10px 0 0">견적을 준비하고 있어요.</p>';
      var meta = ["접수번호 " + q.quote_code];
      if (q.delivery_date) meta.push("희망 수령일 " + q.delivery_date);
      html += '<p class="q-meta">' + esc(meta.join(" · ")) + "</p>";
      if (q.quote_message) html += '<details class="q-msg"><summary>담당자 안내 보기</summary><p>' + esc(q.quote_message) + "</p></details>";
      html += "</div></details>";
    });
    box.innerHTML = html;
  }
  function initOrder(isRegular) {
    var box = $("[data-lookup-result]");
    if (isRegular) {
      renderRegularBox($("[data-regular-box]"), true);
      api("/api/quote-lookup", {}).then(function (r) { renderQuotes(box, r); });
      return;
    }
    var form = $("[data-lookup-form]");
    form.addEventListener("submit", async function (e) {
      e.preventDefault();
      var digits = form.phone.value.replace(/\D/g, "");
      if (!/^01[016789]\d{7,8}$/.test(digits)) { box.innerHTML = '<div class="warn-box">올바른 휴대전화 번호를 입력해 주세요.</div>'; return; }
      var btn = $("button", form); btn.disabled = true;
      box.innerHTML = '<p class="muted">불러오는 중…</p>';
      var r = await api("/api/quote-lookup", { phone: form.phone.value });
      btn.disabled = false;
      renderQuotes(box, r);
    });
  }


  // ---------------- 관리자 ----------------
  function initAdmin() {
    $$("[data-price-form]").forEach(function (f) {
      var out = $("[data-total]", f);
      function calc() {
        var t = 0;
        $$("input[data-qty]", f).forEach(function (i) { t += (parseInt(i.value, 10) || 0) * (parseInt(i.getAttribute("data-qty"), 10) || 1); });
        out.textContent = "견적 합계 " + won(t);
      }
      f.addEventListener("input", calc); calc();
    });
    $$("[data-copy]").forEach(function (b) {
      b.addEventListener("click", function () {
        var text = document.getElementById(b.getAttribute("data-copy")).innerText;
        (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () { toast("문구를 복사했습니다."); }, function () {
          var r = document.createRange(); r.selectNodeContents(document.getElementById(b.getAttribute("data-copy")));
          var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r); toast("문구를 선택했습니다. 복사해 주세요.");
        });
      });
    });
    var tf = $("[data-table-filter]");
    if (tf) tf.addEventListener("input", function () {
      var k = clean(tf.value);
      $$("[data-filter-table] tbody tr").forEach(function (tr) { tr.classList.toggle("hidden", !!k && clean(tr.cells[0].innerText).indexOf(k) < 0); });
    });
    var pf = $("[data-photo-filter]");
    if (pf) pf.addEventListener("input", function () {
      var k = clean(pf.value);
      $$("[data-photo-name]").forEach(function (l) { l.classList.toggle("hidden", !!k && clean(l.getAttribute("data-photo-name")).indexOf(k) < 0); });
    });
    var mode = $("[data-mode]");
    if (mode) {
      var price = $("[data-price]"), label = $("[data-price-label]");
      var sync = function () {
        var m = mode.value;
        price.disabled = m === "market";
        label.textContent = m === "mixed" ? "초기 사입 원가 (내부관리, 선택)" : m === "manual" ? "초기 판매 기준가격 (선택)" : "시장시세 자동 연동 품목은 가격을 입력하지 않습니다.";
      };
      mode.addEventListener("change", sync); sync();
    }
  }

  window.TJ = { initMarket: initMarket, initItem: initItem, initCart: initCart, initOrder: initOrder, initAdmin: initAdmin };
  setupLogin();
  updateFab();
  window.addEventListener("pageshow", updateFab);
})();
