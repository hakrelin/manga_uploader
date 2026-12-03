/* 单图速发：选图 → 填署名 → 一键发到贴吧 / B站动态 / 小黑盒 */
(function () {
  "use strict";

  const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const $ = (id) => document.getElementById(id);

  const drop = $("drop");
  const fileInput = $("file");
  const preview = $("preview");
  const fileInfo = $("fileInfo");
  const dropHint = $("dropHint");
  const captionEl = $("caption");
  const publishBtn = $("publish");
  const statusText = $("statusText");
  const resultsEl = $("results");
  const platsEl = $("plats");

  let pickedFile = null;
  let captionEdited = false;
  let platforms = [];        // 后端返回的平台状态
  let selected = new Set();  // 勾选的平台

  // 与后端 clean_share_url 保持一致：去掉推特/微博的分享追踪参数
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

  // ---------- 平台状态 ----------
  async function loadState() {
    try {
      const resp = await fetch("/api/single", { headers: { "X-CSRF-Token": CSRF } });
      const data = await resp.json();
      platforms = data.platforms || [];
    } catch (e) {
      platforms = [];
      toast("读取平台状态失败：" + e.message);
    }
    selected = new Set(platforms.filter((p) => p.ok).map((p) => p.key));
    renderPlatforms();
  }

  function renderPlatforms() {
    platsEl.innerHTML = "";
    if (!platforms.length) {
      platsEl.innerHTML = '<span class="hint-text">没有可用平台，先到「平台账号」配置 Cookie。</span>';
      return;
    }
    platforms.forEach((p) => {
      const label = document.createElement("label");
      label.className = "sp-plat" + (p.ok ? "" : " disabled");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = selected.has(p.key);
      box.disabled = !p.ok;
      box.addEventListener("change", () => {
        if (box.checked) selected.add(p.key);
        else selected.delete(p.key);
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
  }

  // ---------- 选图 ----------
  function setFile(file) {
    if (!file) return;
    if (!/^image\//.test(file.type || "")) {
      toast("请选择图片文件");
      return;
    }
    pickedFile = file;
    preview.src = URL.createObjectURL(file);
    preview.hidden = false;
    dropHint.hidden = true;
    fileInfo.textContent = file.name + " · " + (file.size / 1024).toFixed(0) + " KB";
  }

  drop.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", (e) => setFile(e.target.files && e.target.files[0]));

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
        setFile(e.dataTransfer.files[0]);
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

  // ---------- 发布 ----------
  function renderResults(rows, skipped) {
    resultsEl.innerHTML = "";
    (rows || []).forEach((r) => {
      const box = document.createElement("div");
      box.className = "sp-res " + (r.status || "failed");
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = { ok: "成功", failed: "失败", partial: "部分" }[r.status] || r.status;
      const msg = document.createElement("div");
      msg.className = "msg";
      msg.textContent = (labelOf(r.platform) + "：" + (r.message || ""));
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

  function labelOf(key) {
    const hit = platforms.find((p) => p.key === key);
    return hit ? hit.label : key;
  }

  async function publish() {
    if (!pickedFile) { toast("先选一张图"); return; }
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
    const fd = new FormData();
    fd.append("payload", JSON.stringify(payload));
    fd.append("image", pickedFile, pickedFile.name || "image.png");

    publishBtn.disabled = true;
    statusText.textContent = "发布中…（贴吧/B站/小黑盒逐个发，通常 10–30 秒）";
    resultsEl.innerHTML = "";
    try {
      const resp = await fetch("/api/single", {
        method: "POST",
        headers: { "X-CSRF-Token": CSRF },
        body: fd,
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.error) throw new Error(data.error || ("HTTP " + resp.status));
      renderResults(data.results, data.skipped);
      const ok = (data.results || []).filter((r) => r.status === "ok").length;
      statusText.textContent = "完成：成功 " + ok + " / " + (data.results || []).length;
      toast(ok ? "发布完成，成功 " + ok + " 个平台" : "都没发成功，看下方原因");
    } catch (e) {
      statusText.textContent = "";
      toast("发布失败：" + e.message);
    } finally {
      publishBtn.disabled = false;
    }
  }

  publishBtn.addEventListener("click", publish);

  // ---------- 初始化 ----------
  loadState();
  refreshCaption();
})();
