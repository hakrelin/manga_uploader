/* 速发：选 1–9 张图 → 填署名 → 一键发到贴吧 / B站动态 / 小黑盒 */
(function () {
  "use strict";

  const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const $ = (id) => document.getElementById(id);

  const drop = $("drop");
  const fileInput = $("file");
  const dropHint = $("dropHint");
  const fileInfo = $("fileInfo");
  const thumbsEl = $("thumbs");
  const captionEl = $("caption");
  const publishBtn = $("publish");
  const statusText = $("statusText");
  const resultsEl = $("results");
  const platsEl = $("plats");
  const heyboxCookie = $("heyboxCookie");
  function currentCookie() {
    return heyboxCookie.value.trim().replace(/^cookie:\s*/i, "");
  }
  heyboxCookie.addEventListener("input", () => {
    if (!currentCookie() && !platforms.find(p => p.key === "xiaoheihe")?.ok) selected.delete("xiaoheihe");
    renderPlatforms();
  });

  const MAX_IMAGES = 9;
  let files = [];            // 按发布顺序
  let captionEdited = false;
  let platforms = [];
  let selected = new Set();
  let dragIndex = -1;

  const SHARE_PARAMS = new Set([
    "s", "t", "a", "cn", "ref_src", "ref_url", "share_id", "from", "spm",
    "share_token", "share_from", "weibo_id",
  ]);

  function cleanUrl(raw) {
    const text = String(raw || "").trim();
    if (!/^https?:\/\//i.test(text)) return text;
    try {
      const u = new URL(text);
      const kept = [...u.searchParams.entries()].filter(([k]) => !SHARE_PARAMS.has(k.toLowerCase()));
      u.search = "";
      kept.forEach(([k, v]) => u.searchParams.append(k, v));
      return u.toString();
    } catch (e) {
      return text;
    }
  }

  function val(id) {
    return ($(id).value || "").trim();
  }

  function autoCaption() {
    const lines = [];
    const url = cleanUrl(val("url"));
    if (url) lines.push(url);
    const note = val("note");
    if (note) {
      if (lines.length) lines.push("");
      lines.push(note);
    }
    const credits = [
      ["author", "作者"],
      ["translator", "翻译"],
      ["typesetter", "嵌字"],
      ["proofreader", "校对"],
    ]
      .map(([key, label]) => {
        const v = val(key);
        return v ? label + "：" + v : "";
      })
      .filter(Boolean);
    if (credits.length) {
      if (lines.length) lines.push("");
      lines.push.apply(lines, credits);
    }
    return lines.join("\n").trim();
  }

  function refreshCaption() {
    if (!captionEdited) captionEl.value = autoCaption();
  }

  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 2200);
  }

  // ---------- 平台 ----------
  async function loadState() {
    try {
      const resp = await fetch("/api/single", { headers: { "X-CSRF-Token": CSRF } });
      const data = await resp.json();
      platforms = data.platforms || [];
    } catch (e) {
      platforms = [];
      toast("读取平台状态失败：" + e.message);
    }
    const targets = new URLSearchParams(location.search).get("targets")?.split(",");
    selected = new Set(platforms.filter(p => p.ok && (targets ? targets.includes(p.key) : p.enabled)).map(p => p.key));
    renderPlatforms();
  }

  function renderPlatforms() {
    platsEl.innerHTML = "";
    if (!platforms.length) {
      platsEl.innerHTML = '<span class="hint-text">没有可用平台，先到「平台账号」配置 Cookie。</span>';
      return;
    }
    platforms.forEach((p) => {
      if (p.key === "xiaoheihe" && currentCookie()) {
        p = { ...p, ok: true, label: p.label + "（本页登录信息）" };
      }
      const label = document.createElement("label");
      label.className = "sp-plat" + (p.ok ? "" : " disabled");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = selected.has(p.key);
      box.disabled = !p.ok;
      box.addEventListener("change", () => {
        if (box.checked) selected.add(p.key);
        else selected.delete(p.key);
        updateTargets();
      });
      label.appendChild(box);
      label.appendChild(document.createTextNode(p.label));
      if (p.target) {
        const tgt = document.createElement("span");
        tgt.className = "why";
        tgt.textContent = "（" + p.target + "）";
        label.appendChild(tgt);
      }
      if (!p.ok) {
        const why = document.createElement("span");
        why.className = "why";
        why.textContent = "（" + (p.reason || "不可用") + "）";
        label.appendChild(why);
      }
      platsEl.appendChild(label);
    });
    updateTargets();
  }
  function updateTargets() {
    publishBtn.textContent = selected.size ? "发布到 " + [...selected].map(labelOf).join("、") : "请选择平台";
  }

  // ---------- 图片列表 ----------
  function addFiles(list) {
    const incoming = Array.from(list || []).filter((f) => /^image\//.test(f.type || ""));
    if (!incoming.length) {
      toast("请选择图片文件");
      return;
    }
    for (const f of incoming) {
      if (files.length >= MAX_IMAGES) {
        toast("最多 " + MAX_IMAGES + " 张，多出的已忽略");
        break;
      }
      files.push(f);
    }
    renderThumbs();
  }

  function readFiles() {
    const dt = new DataTransfer();
    files.forEach((f) => dt.items.add(f));
    fileInput.files = dt.files;
  }

  function move(from, to) {
    if (to < 0 || to >= files.length || from === to) return;
    const [item] = files.splice(from, 1);
    files.splice(to, 0, item);
    renderThumbs();
  }

  function removeAt(index) {
    files.splice(index, 1);
    renderThumbs();
  }

  function renderThumbs() {
    thumbsEl.innerHTML = "";
    thumbsEl.hidden = !files.length;
    dropHint.hidden = files.length > 0;
    fileInfo.textContent = files.length
      ? files.length + " 张图 · " + (files.reduce((s, f) => s + f.size, 0) / 1024).toFixed(0) + " KB"
      : "";
    files.forEach((file, index) => {
      const box = document.createElement("div");
      box.className = "sp-thumb";
      box.draggable = true;

      const img = document.createElement("img");
      img.src = URL.createObjectURL(file);
      img.alt = file.name;
      img.onload = () => URL.revokeObjectURL(img.src);
      box.appendChild(img);

      const idx = document.createElement("span");
      idx.className = "idx";
      idx.textContent = index + 1;
      box.appendChild(idx);

      const ops = document.createElement("div");
      ops.className = "ops";
      const mk = (text, title, fn) => {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = text;
        b.title = title;
        b.addEventListener("click", (e) => {
          e.stopPropagation();
          fn();
        });
        return b;
      };
      ops.appendChild(mk("←", "前移", () => move(index, index - 1)));
      ops.appendChild(mk("→", "后移", () => move(index, index + 1)));
      ops.appendChild(mk("✕", "删除", () => removeAt(index)));
      box.appendChild(ops);

      box.addEventListener("dragstart", () => {
        dragIndex = index;
        box.classList.add("dragging");
      });
      box.addEventListener("dragend", () => {
        dragIndex = -1;
        document.querySelectorAll(".sp-thumb").forEach((el) => el.classList.remove("dragging", "drop-target"));
      });
      box.addEventListener("dragover", (e) => {
        e.preventDefault();
        box.classList.add("drop-target");
      });
      box.addEventListener("dragleave", () => box.classList.remove("drop-target"));
      box.addEventListener("drop", (e) => {
        e.preventDefault();
        e.stopPropagation();
        drop.classList.remove("hover");
        box.classList.remove("drop-target");
        if (dragIndex >= 0) {
          move(dragIndex, index);
        } else if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
          addFiles(e.dataTransfer.files);
        }
      });

      thumbsEl.appendChild(box);
    });
    readFiles();
  }

  // ---------- 选图入口 ----------
  drop.addEventListener("click", (e) => {
    if (e.target.closest && e.target.closest(".sp-thumb")) return;
    fileInput.click();
  });
  fileInput.addEventListener("change", () => addFiles(fileInput.files));

  ["dragenter", "dragover"].forEach((evt) =>
    drop.addEventListener(evt, (e) => {
      e.preventDefault();
      drop.classList.add("hover");
    })
  );
  ["dragleave", "drop"].forEach((evt) =>
    drop.addEventListener(evt, (e) => {
      e.preventDefault();
      drop.classList.remove("hover");
      if (evt === "drop" && e.dataTransfer && e.dataTransfer.files.length) {
        addFiles(e.dataTransfer.files);
      }
    })
  );

  // ---------- 文案 ----------
  ["url", "title", "author", "translator", "typesetter", "proofreader", "note"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("input", refreshCaption);
  });
  captionEl.addEventListener("input", () => {
    captionEdited = captionEl.value.trim().length > 0;
    if (!captionEdited) refreshCaption();
  });

  // ---------- 结果 ----------
  function labelOf(key) {
    const hit = platforms.find((p) => p.key === key);
    return hit ? hit.label : key;
  }

  function renderResults(rows, skipped) {
    resultsEl.innerHTML = "";
    (rows || []).forEach((r) => {
      const box = document.createElement("div");
      box.className = "sp-res " + (r.status || "failed");
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = r.draft && r.status === "ok" ? "已存草稿" : { ok: "成功", failed: "失败", partial: "待核实" }[r.status] || r.status;
      const msg = document.createElement("div");
      msg.className = "msg";
      msg.textContent = labelOf(r.platform) + "：" + (r.message || "");
      if (r.platform === "xiaoheihe" && r.status === "failed" && /重新登录|登录失效|请先登录|登录已过期/.test(r.message)) {
        $("heyboxLogin").open = true;
        msg.textContent += "。请在上方更新小黑盒登录信息，再单独勾选小黑盒重试。";
      }
      const links = (r.urls && r.urls.length) ? r.urls : (r.url ? [r.url] : []);
      links.forEach((u) => {
        const a = document.createElement("a");
        a.href = u;
        a.target = "_blank";
        a.rel = "noreferrer";
        a.textContent = " 查看";
        msg.appendChild(a);
      });
      box.appendChild(badge);
      box.appendChild(msg);
      resultsEl.appendChild(box);
    });
    (skipped || []).forEach((text) => {
      const box = document.createElement("div");
      box.className = "sp-res";
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = "跳过";
      const msg = document.createElement("div");
      msg.className = "msg";
      msg.textContent = text;
      box.appendChild(badge);
      box.appendChild(msg);
      resultsEl.appendChild(box);
    });
  }

  async function publish() {
    if (!files.length) { toast("先选图（1–" + MAX_IMAGES + " 张）"); return; }
    if (!selected.size) { toast("至少勾选一个平台"); return; }
    const payload = {
      url: val("url"),
      title: val("title"),
      author: val("author"),
      translator: val("translator"),
      typesetter: val("typesetter"),
      proofreader: val("proofreader"),
      note: val("note"),
      caption: captionEl.value.trim(),
      platforms: [...selected],
    };
    if (!payload.url && !captionEl.value.trim()) {
      toast("至少填一下来源链接或正文");
      return;
    }
    if (selected.has("xiaoheihe") && currentCookie()) payload.heybox_cookie = currentCookie();
    const fd = new FormData();
    fd.append("payload", JSON.stringify({...payload, review_only:true}));
    files.forEach((f, i) => fd.append("image", f, f.name || ("image-" + (i + 1) + ".png")));

    publishBtn.disabled = true;
    statusText.textContent = "正在检查账号和图片…（" + files.length + " 张图 × " + selected.size + " 个平台）";
    resultsEl.innerHTML = "";
    try {
      const send = (path = "/api/single") => fetch(path, {
        method: "POST",
        headers: { "X-CSRF-Token": CSRF },
        body: fd,
      });
      let resp = await send("/api/single-review");
      let data = await resp.json().catch(() => ({}));
      if (resp.ok && !data.marker) throw new Error("未取得预检结果，请刷新页面并更新程序");
      if (resp.ok && data.marker) {
        const summary = data.checks.map(c => [labelOf(c.platform), c.route, c.message].filter(Boolean).join(" · "));
        summary.unshift(data.stats.pages + " 张图片 · " + data.stats.formats.join("/") +
          " · 最长边 " + data.stats.longest + " px · " + Math.ceil(data.stats.bytes/1024) + " KB");
        if (data.duplicates.length) summary.push("已有相同图片记录，继续可能重复投稿。\n" + data.duplicates.join("\n"));
        if (!window.confirm(summary.join("\n") + "\n\n确认提交以上内容？")) {
          statusText.textContent = "已取消，未发布";
          return;
        }
        Object.assign(payload,{marker:data.marker,checks:data.checks,allow_duplicate:!!data.duplicates.length});
        fd.set("payload", JSON.stringify(payload));
        statusText.textContent = "正在提交…";
        resp = await send();
        data = await resp.json().catch(() => ({}));
      }
      if (data.duplicate && payload.marker) {
        statusText.textContent = "已有相同图片记录，本次尚未发布";
        if (!window.confirm(data.error)) return;
        payload.allow_duplicate = true;
        fd.set("payload", JSON.stringify(payload));
        resp = await send();
        data = await resp.json().catch(() => ({}));
      }
      if (data.preflight?.length) {
        const reasons = data.preflight.map(i => labelOf(i.platform) + "：" + i.message);
        statusText.textContent = "检查未通过，所有平台都未发布";
        renderResults([], reasons);
        const heybox = data.preflight.some(i => i.platform === "xiaoheihe");
        if (heybox) $("heyboxLogin").open = true;
        window.alert("发布前检查未通过，所有平台都未发布。\n\n" + reasons.join("\n\n") +
          "\n\n请在主面板「平台账号」修改并保存，或取消勾选异常平台后再试。" +
          (heybox ? "小黑盒也可在本页更新 Cookie。" : ""));
        return;
      }
      if (!resp.ok || data.error) throw new Error(data.error || ("HTTP " + resp.status));
      renderResults(data.results, data.skipped);
      const ok = (data.results || []).filter((r) => r.status === "ok").length;
      statusText.textContent = "完成：成功 " + ok + " / " + (data.results || []).length;
      const pending = (data.results || []).filter((r) => r.status === "partial").length;
      if (pending) statusText.textContent += "，待核实 " + pending;
      toast(pending ? "有待核实的投稿，请先查看结果，避免重复发布" :
        (ok ? "发布完成，成功 " + ok + " 个平台" : "都没发成功，看下方原因"));
    } catch (e) {
      statusText.textContent = "";
      toast("发布失败：" + e.message);
    } finally {
      publishBtn.disabled = false;
    }
  }

  publishBtn.addEventListener("click", publish);

  loadState();
  refreshCaption();
})();
