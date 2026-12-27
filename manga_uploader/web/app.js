/* 漫画多平台发布器 — 前端逻辑（Vue 3,零构建） */
const { createApp, ref, reactive, computed, nextTick, onMounted, watch } = Vue;

const CSRF = window.CSRF_TOKEN || "";

const SOURCE_CHOICES = [
  ["章节标题", "title"],
  ["系列名", "series"],
  ["作者", "author"],
  ["简介", "description"],
  ["标签", "tags"],
  ["manga.json/config 字段", "meta:"],
  ["固定文本", "text:"],
  ["下拉框：分类（按选项文本匹配）", "category"],
  ["下拉框：语言（按选项文本匹配）", "language"],
  ["下拉框：评分（按选项文本匹配）", "rating"],
];

// 下拉框展示中文说明，保存时仍使用上传接口要求的原值。
const GALLERY_LANGUAGES = {
  Chinese:"中文", Japanese:"日文", English:"英文", "No Text":"无字", Korean:"韩文",
  French:"法文", German:"德文", Spanish:"西班牙文", Italian:"意大利文",
  Russian:"俄文", Portuguese:"葡萄牙文", Thai:"泰文", Vietnamese:"越南文",
  Indonesian:"印尼文", Polish:"波兰文", Other:"其他",
};
const UPLOAD_CHOICES = {
  category_label: { Doujinshi:"同人志", Manga:"漫画", "Non-H":"非成人向",
    "Artist CG":"画师 CG", "Game CG":"游戏 CG", Western:"欧美", "Image Set":"图集",
    Cosplay:"角色扮演", "Asian Porn":"亚洲成人", Misc:"其他" },
  language_label: GALLERY_LANGUAGES,
  langtype: { "0":"官方 / 无字", "1":"汉化", "2":"改写" },
  cate: { "1":"原创作品", "2":"原创汉化", "3":"个人扫漫", "4":"转载作品" },
};
const settingKey = key => ({ category:"category_label", language:"language_label" })[key] || key;
const UploadChoice = {
  props: ["modelValue", "field", "label", "emptyLabel"],
  emits: ["update:modelValue"],
  setup(props, { emit }) {
    const choices = computed(() => UPLOAD_CHOICES[settingKey(props.field)]);
    const value = computed(() => String(props.modelValue ?? ""));
    const custom = ref(false);
    const editable = ["category_label", "language_label"].includes(settingKey(props.field));
    const unknown = computed(() => value.value && !Object.hasOwn(choices.value, value.value));
    function choose(event) {
      custom.value = event.target.value === "__custom__";
      if (!custom.value) emit("update:modelValue", event.target.value);
      else nextTick(() => event.target.nextElementSibling?.focus());
    }
    watch(() => props.modelValue, v => { if (v && !unknown.value) custom.value = false; });
    return { choices, value, editable, custom, unknown, choose };
  },
  template: `
    <select class="input" :aria-label="label" :value="custom ? '__custom__' : value" @change="choose">
      <option v-if="emptyLabel" value="">{{ emptyLabel }}</option>
      <option v-if="unknown" :value="value">{{ value }}（自定义）</option>
      <option v-for="(name, code) in choices" :key="code" :value="code">{{ name }} · {{ code }}</option>
      <option v-if="editable" value="__custom__">自定义…</option>
    </select>
    <input v-if="custom" class="input" :aria-label="'自定义' + label" :value="value"
      placeholder="填写上传页中的选项名称" @input="$emit('update:modelValue', $event.target.value)">
  `,
};

// 漫画信息 · 次级字段（展会/社团/汉化组/日英标题/系列/标签等，对齐 composer）
const META_EXTRA = [
  { key: "event", label: "展会（如 C105）" },
  { key: "event_en", label: "展会罗马音" },
  { key: "author_en", label: "作者罗马音" },
  { key: "circle", label: "社团" },
  { key: "circle_en", label: "社团罗马音" },
  { key: "group", label: "汉化组（如 茶与金平糖汉化组）" },
  { key: "title_jp", label: "日文原标题" },
  { key: "title_en", label: "英文/罗马音标题" },
  { key: "series", label: "系列/tag 中文（如 东方）" },
  { key: "series_en", label: "系列英文（如 Touhou Project）" },
  { key: "series_jp", label: "系列日文（如 東方Project）" },
  { key: "language", label: "语言（Chinese）" },
  { key: "tags", label: "标签（逗号分隔，如 东方,汉化）" },
  { key: "chapter_name", label: "章节名（默认短篇）" },
];

// 次要/自动生成字段：基本信息（中文标题/日文标题/作者/社团/简介）已在
// 上方单独陈列，这里放罗马音、展会、系列等补充项
const META_EXTRA_EXTRA = [
  { key: "event", label: "展会（如 C105）" },
  { key: "event_en", label: "展会罗马音（自动）" },
  { key: "author_en", label: "作者罗马音（自动）" },
  { key: "circle_en", label: "社团罗马音（自动）" },
  { key: "title_en", label: "英文/罗马音标题（自动）" },
  { key: "series", label: "系列/tag 中文（如 东方）" },
  { key: "series_en", label: "系列英文（如 Touhou Project）" },
  { key: "series_jp", label: "系列日文（如 東方Project）" },
  { key: "language", label: "标题标注语言" },
  { key: "chapter_name", label: "章节名（默认短篇）" },
];

// 各平台发布内容（对齐 composer.PLATFORM_SCHEMA；留空 = 自动组合）
const PLATFORM_CONTENT_SCHEMA = {
  bilibili: [
    { key: "title", label: "标题（默认【汉化组】中文标题）", kind: "text" },
    { key: "description", label: "正文（默认 作者/社团/简介）", kind: "textarea" },
    { key: "tags", label: "标签（逗号分隔，最多 10 个；留空用漫画顶层标签）", kind: "text" },
    { key: "list_name", label: "专栏文集（留空=不加入；不存在会自动新建）", kind: "text" },
  ],
  tieba: [
    { key: "forum", label: "目标吧名（多个用逗号分隔，依次串行发布）", kind: "text" },
    { key: "title", label: "标题", kind: "text" },
    { key: "description", label: "正文", kind: "textarea" },
  ],
  ehentai: [
    { key: "category", label: "画廊类型", kind: "select" },
    { key: "language", label: "画廊语言", kind: "select" },
    { key: "langtype", label: "语言类型", kind: "select" },
    { key: "gname_en", label: "英文标题", kind: "text" },
    { key: "gname_jp", label: "日文标题", kind: "text" },
    { key: "comment", label: "上传者评论", kind: "textarea" },
  ],
  zaimanhua: [
    { key: "work_name", label: "作品名", kind: "text" },
    { key: "chapter_name", label: "章节名（默认短篇）", kind: "text" },
    { key: "introduction", label: "简介", kind: "textarea" },
    { key: "cate", label: "作品类型", kind: "select" },
  ],
  xiaoheihe: [
    { key: "title", label: "标题（≤30 字）", kind: "text" },
    { key: "description", label: "正文（默认 作者/社团/简介）", kind: "textarea" },
  ],
};

const EXTRA_LABELS = {
  forum: "目标吧名（多个用逗号分隔，依次发布）",
  category_label: "默认分类",
  cate: "作品类型",
  language_label: "画廊语言",
  langtype: "语言类型",
  title_jpn: "默认日文标题",
  topic_ids: "关联社区 id（逗号分隔）",
  hashtags: "关联话题（逗号分隔）",
  source: "站外转载来源",
};

const NAV_ITEMS = [
  { key: "workbench", label: "工作台", icon: "◈" },
  { key: "history", label: "任务中心", icon: "◷" },
  { key: "accounts", label: "平台账号", icon: "⇄" },
  { key: "settings", label: "设置", icon: "⚙" },
];

const PLAT_LABELS = {
  bilibili: "B站",
  tieba: "贴吧",
  ehentai: "e-hentai",
  xiaoheihe: "小黑盒",
  zaimanhua: "再漫画",
};

const STAGE_LABELS = {
  overall: "总体",
  prepare: "准备图片",
  upload: "上传图片",
  zip: "打包 ZIP",
  wait: "站点处理",
  publish: "正式发布",
  article: "发布专栏",
  dynamic: "发布动态",
  post: "发布帖子",
  comment: "评论区续图",
};

const ARCHIVE_RE = /\.(zip|cbz|7z|rar)$/i;

function parseCookies(text) {
  text = (text || "").trim();
  if (!text) return {};
  try {
    if (text.startsWith("{")) {
      const obj = JSON.parse(text);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) {
        const out = {};
        for (const [k, v] of Object.entries(obj)) out[String(k)] = String(v);
        return out;
      }
    }
  } catch (e) { /* 非 JSON，走 k=v 拆分 */ }
  const out = {};
  text.split(/[;,\n]/).forEach((chunk) => {
    chunk = chunk.trim();
    if (!chunk || !chunk.includes("=")) return;
    const i = chunk.indexOf("=");
    const k = chunk.slice(0, i).trim();
    let v = chunk.slice(i + 1).trim().replace(/^['"]|['"]$/g, "");
    if (k) out[k] = v;
  });
  return out;
}

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (opts.json) headers["Content-Type"] = "application/json";
  headers["X-CSRF-Token"] = CSRF;
  let resp;
  try {
    resp = await fetch(path, Object.assign({}, opts, { headers }));
  } catch (e) {
    // fetch 网络层失败（连不上/服务重启/端口变了）：给可直接行动的中文提示
    throw new Error(
      "无法连接本地服务。请确认黑色启动窗口里的网址"
      + "（形如 http://127.0.0.1:8971/）并用该地址打开页面，"
      + "或重新运行 start.bat 后刷新重试"
    );
  }
  if (!resp.ok) {
    let msg = "HTTP " + resp.status;
    const j = await resp.json().catch(() => null);
    const error = new Error(j?.error || msg);
    error.preflight = j?.preflight;
    error.duplicate = j?.duplicate;
    error.incomplete = j?.incomplete;
    error.applied = j?.applied;
    throw error;
  }
  const ct = resp.headers.get("content-type") || "";
  return ct.includes("application/json") ? resp.json() : resp;
}

createApp({
  components: { UploadChoice },
  setup() {
    // 支持 ?page=accounts|settings|workbench 直达（可收藏/调试）
    const pageParam = new URLSearchParams(location.search).get("page");
    const nav = ref(NAV_ITEMS.some((n) => n.key === pageParam) ? pageParam : "workbench");
    const navItems = NAV_ITEMS;
    const version = ref("");
    const note = ref("");
    const running = ref(false);
    const busy = ref(false);
    const cards = ref([]);
    const config = reactive({ common: {}, platforms: {} });
    // 后端给的平台默认设置快照（只在“预设里没写 settings”时兜底，Cookie 不兜底）
    const advancedDefaults = ref({});
    function advancedKeys(card) {
      return Object.keys(advancedDefaults.value[card.key] || {}).filter(k => card.controls?.[k]);
    }
    function resetPlatform(card) {
      const target = config.platforms[card.key].settings;
      for (const key of advancedKeys(card)) target[key] = advancedDefaults.value[card.key][key];
      toastMsg("已恢复本平台高级设置，保存配置后生效");
    }
    const configDefaults = { common: {}, platforms: {} };
    // 配置切换表（config.profiles.yaml 里的多套预设）
    const historyJobs = ref([]);
    const historyBusy = ref(false);
    const historyFilter = ref("");
    const visibleJobs = computed(() => historyJobs.value.map(job => ({...job, rows:job.rows.filter(
      r => !historyFilter.value || resultLabel(r) === historyFilter.value
    )})).filter(job => job.rows.length));
    const historyLabels = computed(() => [...new Set(historyJobs.value.flatMap(j => j.rows.map(resultLabel)))]);
    async function refreshHistory() {
      historyBusy.value = true;
      try {
        historyJobs.value = (await api("/api/history")).jobs;
        if (!historyLabels.value.includes(historyFilter.value)) historyFilter.value = "";
      }
      catch (e) { toastMsg(e.message); }
      finally { historyBusy.value = false; }
    }
    watch([nav, running], (_, __, cleanup) => {
      if (nav.value !== "history") return;
      refreshHistory();
      if (running.value) {
        const timer = setInterval(() => { if (!historyBusy.value) refreshHistory(); }, 3000);
        cleanup(() => clearInterval(timer));
      }
    });
    function resultLabel(r) {
      if (r.status === "ok" && r.draft) return "已存草稿";
      if (r.status === "partial" && !r.unconfirmed && (r.url || r.links?.length)) return "部分成功";
      if (r.status === "ok" && r.platform === "zaimanhua") return "已提交审核";
      return {ok:"成功", pending:"尚未提交", partial:"待核实", failed:"失败", skipped:"跳过"}[r.status] || r.status;
    }
    async function downloadDiagnostics() {
      try {
        const response = await api("/api/diagnostics");
        const a = document.createElement("a");
        a.href = URL.createObjectURL(await response.blob());
        a.download = "diagnostics.zip";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 30000);
      } catch (e) { toastMsg(e.message); }
    }
    function resetAdvanced() {
      if (!window.confirm("恢复图片压缩、超时、重试和间隔的默认值？保存配置后生效。")) return;
      Object.assign(config.common, {max_width:2400, max_height:0, max_bytes_mb:10, quality:88,
        timeout:30, retries:3, interval_seconds:0});
    }
    async function submitLocal(pub, form) {
      try {
        await api("/api/publish", form ? {method:"POST", body:form} :
          {method:"POST", json:true, body:JSON.stringify(pub)});
      } catch (e) {
        if (e.applied) await loadComic();
        if (e.incomplete && !pub.allow_incomplete) {
          if (!window.confirm(e.message + "\n仍要沿用自动生成的内容提交吗？取消可返回修改。")) return false;
          return submitLocal({...pub, allow_incomplete:true});
        }
        if (!e.duplicate) throw e;
        if (!window.confirm(e.message + "\n仍要重复提交吗？")) return false;
        await api("/api/publish", {method:"POST", json:true,
          body:JSON.stringify({...pub, allow_duplicate:true})});
      }
      return true;
    }
    async function retryItem(job, row) {
      const cfg = payload([row.platform]);
      if (!cfg.platforms[row.platform]) { toastMsg("请先配置平台账号"); return; }
      cfg.platforms[row.platform].enabled = true;
      if (!window.confirm(row.resume_comments
          ? "请先核对原帖和当前账号。仅补发失败的评论，主帖不会重发。继续吗？"
          : "仅使用当前账号重试 " + schedPlatformLabel(row.platform) + " · " +
            row.title + "？将重新读取原目录，其他项目不会提交。")) return;
      busy.value = true;
      try {
        if (job.single) {
          await api("/api/retry-single", {method:"POST", json:true, body:JSON.stringify({
            id:job.id, platform:row.platform, config:cfg})});
          await refreshHistory();
        } else if (await submitLocal({dir:job.source, chapters:[row.chapter], config:cfg, retry_id:job.id})) {
          running.value = true;
          toastMsg("已开始单项重试");
        }
      } catch (e) { if (!showPreflight(e)) window.alert(e.message); }
      finally { busy.value = false; }
    }
    const profiles = ref([]);
    const activeProfile = ref("");
    const quickProfile = ref("");
    const newProfileName = ref("");
    const statuses = reactive({});
    const checkingPublish = ref(false);
    function showPreflight(error) {
      if (!error.preflight?.length) return false;
      for (const issue of error.preflight) setStatus(issue.platform, false, issue.message);
      modal.value = { kind: "preflight", title: "发布前检查未通过", issues: error.preflight };
      return true;
    }
    const pendingFix = new Set();
    function fixAccount(key) {
      pendingFix.add(key);
      modal.value = null;
      schedOpen.value = false;
      openAccount(key);
    }
    const expanded = reactive({});
    // 「浏览器登录」：检测到 Cookie 过期时是否自动打开浏览器去登录（可在平台账号页关掉）
    const autoBrowserLogin = ref(true);
    try {
      const savedAuto = localStorage.getItem("mu-auto-browser-login");
      if (savedAuto !== null) autoBrowserLogin.value = savedAuto !== "0";
    } catch (e) {}
    function setAutoBrowserLogin(value) {
      autoBrowserLogin.value = !!value;
      try { localStorage.setItem("mu-auto-browser-login", autoBrowserLogin.value ? "1" : "0"); } catch (e) {}
    }
    // 发布进度条（后端 publish 日志里的 progress 事件驱动）
    const pubProgress = reactive({
      active: false,
      cur: { platform: "", label: "", stage: "", done: 0, total: 0, message: "" },
      overall: { done: 0, total: 0 },
      platforms: {},
    });
    let pubDoneTimer = null;
    // 最近一次发布的目标平台（发布结束后复查登录态，失效就自动开浏览器登录）
    let lastPublishTargets = [];

    const comicDir = ref("");
    // 本地页序改动过的章节（key 集合）：排序纯前端生效，落盘推迟到发布/预览/
    // 涉及磁盘页序的操作前统一 flush，后端最终按这份 JSON 决定发送
    const dirtyPageChapters = new Set();
    const summary = ref(null);
    const metaForm = reactive({ title: "", author: "", description: "", language: "Chinese" });
    META_EXTRA.forEach((f) => { metaForm[f.key] = ""; });
    metaForm.language = metaForm.language || "Chinese";
    const platformContent = reactive({});
    const platformTouched = reactive({}); // 用户手写过的平台字段（组合刷新不覆盖）
    Object.keys(PLATFORM_CONTENT_SCHEMA).forEach((plat) => {
      platformContent[plat] = {};
      platformTouched[plat] = {};
      PLATFORM_CONTENT_SCHEMA[plat].forEach((f) => { platformContent[plat][f.key] = ""; });
    });
    const dragOver = ref(false);
    const previewText = ref("");
    const previewChapters = ref([]);
    const previewMode = ref("card");
    // 页面编辑：待选文件的编辑目标 + 右键菜单状态
    const pendingPageEdit = ref(null); // { key, index, mode: 'insert'|'replace' }
    const pageEditFile = ref(null);
    const pageMenu = reactive({
      visible: false, x: 0, y: 0, ch: null, index: null, name: null,
    });
    // staff 页生成面板（前端 canvas 渲染，预览==成品同源）
    const staffPanel = reactive({ open: false, ch: null });
    const staffRows = ref([]); // 职位、署名、空间、B站昵称、头像
    const staffSearch = reactive({row:null, users:[], message:"", index:0});
    let searchTimer, searchSeq = 0;
    function stopStaffSearch() {
      clearTimeout(searchTimer);
      searchSeq++;
      Object.assign(staffSearch, {row:null, users:[], message:"", index:0});
    }
    function searchStaff(row) {
      stopStaffSearch();
      const text = (row[2] || "").trim();
      if (!/^[@＠]/.test(text)) return;
      const keyword = text.slice(1).trim();
      staffSearch.row = row;
      staffSearch.message = keyword ? "正在搜索…" : "输入 B 站昵称，选择匹配的账号";
      if (!keyword) return;
      const seq = searchSeq;
      searchTimer = setTimeout(async () => {
        try {
          const r = await api("/api/bilibili/staff-search", {
            method:"POST", json:true, body:JSON.stringify({keyword, config:payload(['bilibili'])}),
          });
          if (seq !== searchSeq) return;
          staffSearch.users = r.users;
          staffSearch.message = r.users.length ? "" : "没有找到匹配的用户，请换个昵称或填写 UID";
        } catch (e) {
          if (seq === searchSeq) staffSearch.message = e.message;
        }
      }, 400);
    }
    function pickStaff(row, user) {
      if (!user || row !== staffSearch.row) return;
      if (!row[1].trim()) row[1] = user.name;
      row.splice(2, 3, "https://space.bilibili.com/" + user.uid, user.name, user.face);
      stopStaffSearch();
      renderStaffPreview();
    }
    function staffKey(e, row) {
      if (e.isComposing || row !== staffSearch.row) return;
      const n = staffSearch.users.length;
      if (e.key === "Escape") {
        stopStaffSearch();
        row[2] = "";
      } else if (n && ["ArrowDown", "ArrowUp", "Enter"].includes(e.key)) {
        e.preventDefault();
        if (e.key === "Enter") pickStaff(row, staffSearch.users[staffSearch.index]);
        else {
          staffSearch.index = (staffSearch.index + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
          nextTick(() => document.querySelector(".staff-hit.active")?.scrollIntoView({block:"nearest"}));
        }
      }
    }
    function previewArticle(ch) {
      return quickTargets.value.bilibili &&
        (ch.biliMode || config.platforms.bilibili?.settings?.publish_mode || "article") === "article";
    }
    const staffCanvas = ref(null);
    const staffBusy = ref(false);
    const staffFontStatus = ref(""); // 面板里显示实际选用的字体与来源，排查“变雅黑”用
    const staffExportOpen = ref(false); // 确定键 ▾ 下拉（导出 PNG/JPG）
    const staffBgIndex = ref(0); // 背景页 0-based：默认第 1 页（封面），面板可改任意页
    const staffBgPage = computed({
      get: () => staffBgIndex.value + 1, // 界面用 1-based 页码
      set: (v) => { staffBgIndex.value = Number.isFinite(v) ? Math.max(1, v) - 1 : 1; },
    });
    // 职位条目（中间那一块“职位：名字”）的位置与大小：scale 缩放字号+行距，
    // dx/dy 是相对布局默认中心的设计像素偏移；默认值不落盘（见 staffAdjustPayload）
    const staffAdjust = reactive({ scale: 1, dx: 0, dy: 0 });
    let staffDrag = null; // 预览里拖动职位块的起点（null = 没在拖）
    const chapterToolsOpen = ref(null); // 展开章节工具菜单的章节 key
    // B站封面面板：默认第一页整图，可手动调截取范围或上传自定义封面
    const bcover = reactive({
      open: false,
      ch: null,
      mode: "first",
      pos: 50,       // 0=顶部 50=中央 100=底部（B站 600×336 裁剪窗内）
      imgRatio: 0,   // 第一页宽高比（图片加载后填充）
      custom: false,
      file: null,
      fileUrl: "",
    });
    const bcoverFileEl = ref(null);
    let staffLayout = null; // staff_layout.json 缓存
    let staffBaseImg = null; // 固定半透明底图
    const staffFonts = {}; // 已加载的 webfont
    const staffBgCache = {}; // 章节背景页 Image 缓存
    let staffReady = false;
    let staffRenderId = 0;

    const logLines = ref([]);
    const publishIssues = ref([]);
    const logBox = ref(null);
    const logOpen = ref(false);
    const logNew = ref(0);
    const toast = ref("");

    const modal = ref(null);
    const helpOpen = ref(false);

    // ---------------- 云端定时发布 ----------------
    let cloudSaved = {};
    try { cloudSaved = JSON.parse(localStorage.getItem("mu-cloud-sched") || "{}"); } catch (e) {}
    const schedOpen = ref(false);
    const sched = reactive({
      server: cloudSaved.server || "https://8.147.64.46:8972",
      token: cloudSaved.token || "",
      at: "",
      platforms: {},     // 平台 key -> true
      allCh: true,       // true=全部章节
      chapters: {},      // 章节 key -> true
      jobs: [],
      error: "",
      busy: false,
    });
    function schedPersist() {
      try {
        localStorage.setItem("mu-cloud-sched", JSON.stringify({
          server: sched.server, token: sched.token,
        }));
      } catch (e) {}
    }
    function schedPlatformNames() {
      return Object.keys(sched.platforms).filter((k) => sched.platforms[k]);
    }
    function schedChapterNames() {
      return Object.keys(sched.chapters).filter((k) => sched.chapters[k]);
    }
    function openSched() {
      schedPersist();
      schedOpen.value = true;
      const picks = {};
      cards.value.forEach((c) => { if (quickTargets.value[c.key]) picks[c.key] = true; });
      sched.platforms = picks;
      sched.allCh = true;
      sched.chapters = {};
      sched.error = "";
      refreshSchedJobs();
    }
    async function refreshSchedJobs() {
      if (!sched.server || !sched.token) return;
      sched.error = "";
      try {
        const r = await api("/api/remote-jobs", {
          method: "POST", json: true,
          body: JSON.stringify({ server: sched.server, token: sched.token }),
        });
        sched.jobs = r.jobs || [];
        if (!r.ok) sched.error = r.error || "";
      } catch (e) {
        sched.error = "获取任务列表失败：" + e.message;
      }
    }
    async function testSchedConn() {
      schedPersist();
      sched.error = "";
      try {
        const r = await api("/api/remote-jobs", {
          method: "POST", json: true,
          body: JSON.stringify({ server: sched.server, token: sched.token }),
        });
        if (!r.ok) throw new Error(r.error || "连接失败");
        toastMsg("云端连接成功，当前任务 " + (r.jobs || []).length + " 个");
        sched.jobs = r.jobs || [];
      } catch (e) {
        toastMsg("云端连接失败：" + e.message);
      }
    }
    async function createSchedJob() {
      if (!comicDir.value.trim()) { toastMsg("请先加载漫画目录"); return; }
      const names = schedPlatformNames();
      if (!names.length) { toastMsg("请至少选择一个平台"); return; }
      if (!sched.at) { toastMsg("请选择发布时间"); return; }
      // 选到过去的时间点时云端会“立刻”发布（很多人以为定时没生效），这里先拦下来
      const atMs = new Date(sched.at).getTime();
      if (!Number.isFinite(atMs) || atMs < Date.now() - 60000) {
        const msg = "发布时间已经过去（" + sched.at + "），云端会当成「立即发布」直接发出去。请改选将来的时间。";
        sched.error = msg;
        toastMsg(msg);
        return;
      }
      sched.busy = true;
      sched.error = "";
      try {
        const chapters = sched.allCh ? null : schedChapterNames();
        if (chapters && !chapters.length) throw new Error("请至少选择一个章节");
        const { fd, hasEdits } = buildEditsRequest({ dir: comicDir.value.trim() });
        const cloudConfig = payload(names);
        if (hasEdits) {
          if (!window.confirm("有尚未应用的页面修改。是否先保存到本地，再按当前顺序创建定时任务？")) return;
          await api("/api/apply", { method: "POST", body: fd });
        }
        await saveContentMeta();
        if (hasEdits) {
          await loadComic();
          if (!summary.value) throw new Error("重新加载失败，请检查漫画目录");
        }
        const plan = {dir:comicDir.value.trim(),config:cloudConfig,platforms:names,chapters};
        const report = await inspectPublication(plan);
        if (report.issues.length) throw new Error(report.issues.join("\n"));
        if (!window.confirm(reviewText(report) + "\n\n确认创建定时任务？\n" +
            new Date(atMs).toLocaleString() + "\n目标服务器 " + sched.server)) return;
        const r = await api("/api/remote-schedule", {
          method: "POST", json: true,
          body: JSON.stringify({
            server: sched.server,
            token: sched.token,
            dir: comicDir.value.trim(),
            config: cloudConfig,
            allow_duplicate: !!report.duplicates.length,
            marker:report.marker, accounts:report.accounts,
            platforms: names,
            chapters,
            // 用绝对时间戳（秒）提交：不受服务器/本机时区差异影响
            publish_at: Math.floor(atMs / 1000),
            title: (summary.value && summary.value.meta && summary.value.meta.title) || metaForm.title || "",
          }),
        });
        const accText = schedAccountsText(r.job);
        toastMsg("云端定时任务已创建：" + (r.job && r.job.id ? r.job.id : "")
          + "（" + ((r.job || {}).publish_at_text || "") + "）"
          + (accText ? "，使用账号：" + accText : ""));
        await refreshSchedJobs();
      } catch (e) {
        sched.error = e.message;
        if (showPreflight(e)) return;
        toastMsg("云端定时提交失败：" + e.message);
      } finally {
        sched.busy = false;
      }
    }
    async function schedJobAction(job, action) {
      sched.error = "";
      try {
        const r = await api("/api/remote-job", {
          method: "POST", json: true,
          body: JSON.stringify({ server: sched.server, token: sched.token, id: job.id, action }),
        });
        if (!r.ok) throw new Error(r.error || "操作失败");
        toastMsg("任务" + (action === "cancel" ? "已取消" : action === "retry" ? "已重试" : "已删除"));
        await refreshSchedJobs();
      } catch (e) {
        sched.error = e.message;
        toastMsg("操作失败：" + e.message);
      }
    }
    function schedStatusBadge(job) {
      if (job.status === "done" && job.result?.counts?.partial) return "待核实";
      const map = { pending: "待发布", running: "发布中", done: "已完成", failed: "失败", error: "错误", canceled: "已取消", staging: "待上传", uploaded: "已上传" };
      return map[job.status] || job.status;
    }
    function schedAccountsText(job) {
      const acc = (job && job.accounts) || {};
      return Object.keys(acc)
        .filter((k) => acc[k])
        .map((k) => schedPlatformLabel(k) + "=" + acc[k])
        .join("；");
    }
    function schedResultText(job) {
      if (!job.result) return "";
      const c = job.result.counts || {};
      return `成功${c.ok || 0} 部分${c.partial || 0} 失败${c.failed || 0} 跳过${c.skipped || 0}`;
    }
    function schedPlatformLabel(key) { return PLAT_LABELS[key] || key; }
    let composeTimer = null;
    let composeVersion = 0;
    let filling = false;
    const generatedNames = {};
    const romanSources = {author:"author_en", event:"event_en", circle:"circle_en", title_jp:"title_en"};
    const autoSave = ref(true);
    try { autoSave.value = localStorage.getItem("mu-meta-autosave") !== "0"; } catch {}
    const dirty = ref(false), saving = ref(false), saveError = ref(""), savedAt = ref("");
    const backupId = ref("");
    let saveTimer, activeWrite, editVersion = 0;
    let composedBook = "";
    const saveStatus = computed(() => saveError.value || (saving.value ? "正在保存…" :
      dirty.value ? (autoSave.value ? "正在编辑 · 等待自动保存" : "有未保存的修改") :
      savedAt.value || (autoSave.value ? "自动保存已开启" : "手动保存模式")));

    function queueSave() {
      clearTimeout(saveTimer);
      if (autoSave.value && dirty.value) {
        saveTimer = setTimeout(() => saveContentMeta(true).catch(e => toastMsg(e.message)), 2000);
      }
    }
    function edited() {
      if (filling || !summary.value) return;
      editVersion++;
      dirty.value = true;
      saveError.value = "";
      queueSave();
    }
    watch(autoSave, on => {
      try { localStorage.setItem("mu-meta-autosave", on ? "1" : "0"); } catch {}
      queueSave();
    });
    window.addEventListener("beforeunload", e => {
      if (!dirty.value && !saving.value && !previewChapters.value.some(ch => chapterEdits(ch))) return;
      e.preventDefault();
      e.returnValue = "";
    });


    function markPlatformTouched(plat, field) {
      edited();
      platformTouched[plat][field] = true;
      platformEdited[plat][field] = true; // 本次会话里手写过的（提示时不用再提醒用户）
    }
    function setChoice(plat, field, value) {
      edited();
      platformContent[plat][field] = value;
      platformTouched[plat][field] = platformEdited[plat][field] = !!value;
    }
    function restoreAuto(plat, field) {
      edited();
      platformContent[plat][field] = platformAuto[plat][field] || "";
      platformTouched[plat][field] = platformEdited[plat][field] = false;
    }
    function defaultChoice(plat, field) {
      const key = settingKey(field);
      const value = String(config.platforms[plat]?.settings?.[key] ?? "").trim()
        || (key === "langtype" ? "1" : "");
      const name = UPLOAD_CHOICES[key][value] || value || "上传页默认";
      return "跟随账号 · " + name;
    }
    const showAllPlatforms = ref(false);

    // 每个平台字段「最后一次纯自动组合出来的值」（忽略 manga.json 里已存的覆盖），
    // 用来区分“自动内容”和“手写覆盖”，并发现“改信息前留下的旧值”
    const platformAuto = reactive({});
    const platformEdited = reactive({});
    Object.keys(PLATFORM_CONTENT_SCHEMA).forEach((plat) => {
      platformAuto[plat] = {};
      platformEdited[plat] = {};
    });

    // 把一份组合结果合并到页面上的各平台发布内容：
    // - 留空的字段：直接显示自动组合结果（= 跟随漫画信息，不写盘）
    // - 与自动结果相同的字段：说明只是以前自动写入的值，跟着信息走（不再当成手写覆盖）
    // - 已存且不同于自动结果的字段按手写覆盖保留
    // - 真手写的字段（输入框里改过）：保留，除非 force（按漫画信息重新生成）
    function mergeComposed(pc, force = false) {
      Object.keys(pc || {}).forEach((plat) => {
        const values = pc[plat] || {};
        if (!platformContent[plat] || !platformAuto[plat]) return;
        Object.keys(values).forEach((field) => {
          if (!(field in platformContent[plat])) return;
          const auto = values[field] || "";
          platformAuto[plat][field] = auto;
          const cur = platformContent[plat][field];
          // 分区、文集等没有自动值，重新生成也不能清掉手填设置。
          if (cur && cur !== auto && platformTouched[plat][field] && !(force && auto)) return;
          platformContent[plat][field] = auto;
          platformTouched[plat][field] = false;
          platformEdited[plat][field] = false;
        });
      });
    }

    // 与当前漫画信息组合结果不一致的字段：可能是“改信息前”留下的旧值，
    // 也可能是用户手写的覆盖（手写是在文件里、还是刚在页面上改的）
    function platformDiffRows() {
      const rows = [];
      Object.keys(PLATFORM_CONTENT_SCHEMA).forEach((plat) => {
        const auto = platformAuto[plat] || {};
        PLATFORM_CONTENT_SCHEMA[plat].forEach((f) => {
          const cur = String(platformContent[plat][f.key] || "").trim();
          if (!cur) return;
          const label = `${PLAT_LABELS[plat] || plat}·${f.label.split("（")[0]}`;
          if (platformEdited[plat][f.key]) {
            rows.push({ label, session: true });
            return;
          }
          const expect = String(auto[f.key] || "").trim();
          if (!expect || cur === expect) return;
          rows.push({ label, session: false });
        });
      });
      return rows;
    }
    const platformDrift = computed(() =>
      platformDiffRows().filter((r) => !r.session).map((r) => r.label));

    // 按当前漫画信息实时组合各平台发布内容（不写盘），并回填留空的罗马音
    async function refreshCompose(forceNonTouched = false) {
      clearTimeout(composeTimer);
      const dir = comicDir.value.trim();
      if (!dir) return false;
      const version = ++composeVersion;
      const book = metaBook();
      const current = () => version === composeVersion && dir === comicDir.value.trim()
        && JSON.stringify(book) === JSON.stringify(metaBook());
      try {
        const r = await api("/api/compose", {
          method: "POST", json: true,
          body: JSON.stringify({ dir, book }),
        });
        if (!current()) return false;
        const romaji = r.romaji || {};
        filling = true;
        try {
          if (r.language && !metaForm.language) metaForm.language = r.language;
          for (const k of Object.values(romanSources)) {
            if (romaji[k] && !metaForm[k]) {
              generatedNames[k] = romaji[k];
              metaForm[k] = romaji[k];
            }
          }
        } finally { filling = false; }
        // platforms_auto = 不参考已存覆盖、纯按漫画信息算出来的值（后端提供）
        mergeComposed(r.platforms_auto || r.platforms_content || {}, forceNonTouched);
        composedBook = JSON.stringify(metaBook());
        return true;
      } catch (e) {
        if (current()) toastMsg("自动组合失败：" + e.message);
        return false;
      }
    }

    // 一键把各平台发布内容按当前漫画信息重算（会覆盖手写的字段）
    async function regeneratePlatformContent() {
      if (!comicDir.value.trim()) { toastMsg("先选择一本漫画"); return; }
      const rows = platformDiffRows();
      if (rows.length && !window.confirm(
        "将按当前「漫画信息」重新生成各平台发布内容，覆盖这些字段里已有的内容：\n\n"
        + rows.map((r) => "  · " + r.label + (r.session ? "（本次手写）" : "")).join("\n")
        + "\n\n继续吗？"
      )) return;
      busy.value = true;
      try {
        if (await refreshCompose(true)) {
          edited();
          toastMsg("已按当前漫画信息重新生成");
        }
      } finally {
        busy.value = false;
      }
    }

    function scheduleCompose() {
      if (filling) return;
      edited();
      clearTimeout(composeTimer);
      composeTimer = setTimeout(refreshCompose, 500);
    }

    // ---------------- AI 罗马音设置（config.yaml 顶层 ai 段） ----------------

    const aiForm = reactive({ enabled: false, base_url: "", api_key: "", model: "", timeout: 60 });
    const aiStatus = ref("");

    async function loadAi() {
      try {
        const r = await api("/api/ai");
        const ai = r.ai || {};
        aiForm.enabled = !!ai.enabled;
        aiForm.base_url = ai.base_url || "";
        aiForm.api_key = ai.api_key || "";
        aiForm.model = ai.model || "";
        aiForm.timeout = Number(ai.timeout) || 60;
      } catch (e) { /* 无 config.yaml 时静默用默认 */ }
    }

    async function aiSave() {
      busy.value = true;
      try {
        await api("/api/ai", { method: "POST", json: true, body: JSON.stringify({ ai: { ...aiForm } }) });
        aiStatus.value = "已保存" + (aiForm.enabled ? "（AI 转换已开启）" : "（AI 转换未开启）");
        toastMsg("AI 设置已保存");
      } catch (e) {
        toastMsg(e.message);
      } finally {
        busy.value = false;
      }
    }

    async function aiTest() {
      busy.value = true;
      aiStatus.value = "测试中…";
      try {
        const r = await api("/api/ai/test", { method: "POST", json: true, body: JSON.stringify({ ai: { ...aiForm } }) });
        aiStatus.value = r.ok ? `测试通过：例大祭 → ${r.result}` : "测试失败：" + (r.error || "未知");
      } catch (e) {
        aiStatus.value = "测试失败：" + e.message;
      } finally {
        busy.value = false;
      }
    }

    function dictOpen() {
      api("/api/dict").then((r) => {
        const text = (r.rows || []).map(([k, v]) => `${k}=${v}`).join("\n");
        modal.value = { kind: "dict", title: "罗马音覆盖词典", text };
      }).catch((e) => toastMsg("读取词典失败：" + e.message));
    }

    const lanAddr = window.location.host;

    // ---------------- 主题（跟随系统/浅色/深色，localStorage 记忆） ----------------

    const theme = ref((() => {
      try { return localStorage.getItem("mu-theme") || "system"; } catch (e) { return "system"; }
    })());
    const themeLabel = computed(() =>
      theme.value === "system" ? "跟随系统" : theme.value === "light" ? "浅色" : "深色");
    const themeIcon = computed(() =>
      theme.value === "dark" ? "🌙" : theme.value === "light" ? "☀" : "◐");

    function applyTheme() {
      if (theme.value === "light" || theme.value === "dark") {
        document.documentElement.setAttribute("data-theme", theme.value);
      } else {
        document.documentElement.removeAttribute("data-theme");
      }
    }
    function cycleTheme() {
      const order = ["system", "light", "dark"];
      theme.value = order[(order.indexOf(theme.value) + 1) % order.length];
      try { localStorage.setItem("mu-theme", theme.value); } catch (e) {}
      applyTheme();
    }

    // ---------------- 工具 ----------------

    function toastMsg(msg) {
      toast.value = msg;
      setTimeout(() => { toast.value = ""; }, 3200);
    }

    function requiredCookies(card) {
      return (card.cookie_fields || []).filter((f) => f.required).map((f) => f.name);
    }

    function connected(card) {
      const p = config.platforms[card.key];
      if (!p || !p.enabled) return false;
      return requiredCookies(card).every((n) => (p.cookies || {})[n]);
    }

    const anyUnconfigured = computed(() =>
      cards.value.some((c) => !connected(c)));
    const publishTargetsText = computed(() => {
      const names = cards.value.filter(connected).map((c) => c.label.split("（")[0]);
      return "发布到：" + (names.length ? names.join("、") : "（未配置，去「平台账号」连接）");
    });

    // ---------------- 工作台：快速切换发布平台 ----------------
    // 与「平台账号」页的“启用此平台”是同一份状态（config.platforms[key].enabled）：
    // 「一键发布」和「云端定时」都按它决定发到哪些平台，所以在这里点一下就能改本次发布目标。
    const quickTargets = computed(() => {
      const out = {};
      cards.value.forEach((c) => {
        const p = config.platforms[c.key];
        out[c.key] = !!(p && p.enabled);
      });
      return out;
    });
    const quickPlatHint = computed(() => {
      const on = cards.value.filter((c) => quickTargets.value[c.key]);
      if (!on.length) {
        return "未选平台：一键发布会直接报“没有启用的平台”，先点上面的平台名选中要发的平台。";
      }
      const ready = on.filter(connected);
      const missing = on.filter((c) => !connected(c));
      const missingText = missing.map(platShort).join("、");
      let text;
      if (!missing.length) text = "本次会发到：" + ready.map(platShort).join("、");
      else if (!ready.length) text = "已选中 " + missingText + "，但还缺 Cookie，点「管理账号…」补全后才能发出去";
      else {
        text = missingText + " 还缺 Cookie，请补全或取消勾选后再发布";
      }
      // 顺便提示“账号已配好但本次没勾”的平台，避免以为账号丢了
      const idle = cards.value.filter((c) => !quickTargets.value[c.key] && connectedReady(c));
      if (idle.length) text += "；另有 " + idle.map(platShort).join("、") + " 已配好账号，点一下即可加入本次发布";
      return text;
    });
    // 只看 Cookie 是否齐（忽略 enabled）：用于提示“账号还在，只是没勾”
    function connectedReady(card) {
      const p = config.platforms[card.key];
      if (!p) return false;
      return requiredCookies(card).every((n) => (p.cookies || {})[n]);
    }
    function quickChipTitle(card) {
      const p = config.platforms[card.key] || {};
      const missing = requiredCookies(card).filter((n) => !(p.cookies || {})[n]);
      if (!p.enabled) {
        return missing.length
          ? card.label + " 还没填 " + missing.join("/") + "：点一下选中它，再去「平台账号」补 Cookie"
          : "点一下把 " + card.label + " 加进本次发布（账号已配好）";
      }
      if (connected(card)) return platStatus(card) + "，点一下本次不发这个平台";
      return "已启用，但缺少 " + (missing.join("/") || "必需 Cookie")
        + "，点「管理账号…」补全后才能发布";
    }
    function quickWarning(card) {
      return !connected(card) || (card.key === "xiaoheihe" && statuses.xiaoheihe?.[0]?.ok === false);
    }
    function toggleQuickPlatform(card) {
      const p = config.platforms[card.key];
      if (!p) return;
      p.enabled = !p.enabled;
      if (p.enabled && !connected(card)) {
        const missing = requiredCookies(card).filter((n) => !(p.cookies || {})[n]);
        toastMsg("已选中 " + platShort(card) + "，但还缺 " + (missing.join("/") || "必需 Cookie")
          + "，去「平台账号」补全后才能发出去");
      } else {
        toastMsg((p.enabled ? "本次发布会发到 " : "本次发布不发 ") + platShort(card));
      }
    }
    // ---------------- 发布进度条 ----------------

    const pubChips = computed(() =>
      Object.values(pubProgress.platforms).filter((p) => p && p.platform));
    const pubPercent = computed(() => {
      const total = pubProgress.cur.total || 0;
      if (!total) return 0;
      const done = pubProgress.cur.done || 0;
      return Math.min(100, Math.max(0, Math.round((done / total) * 100)));
    });

    function stageLabel(stage) {
      return STAGE_LABELS[stage] || stage || "";
    }

    // 进度数值文案：字节型进度（大文件上传）显示成 MB，其余显示成计数
    function progressNum(p) {
      if (!p) return "";
      const done = Number(p.done) || 0;
      const total = Number(p.total) || 0;
      if (!total) return "";
      if (p.unit === "bytes") {
        return `${fmtMb(done)} / ${fmtMb(total)}`;
      }
      return `${done}/${total}`;
    }
    function fmtMb(bytes) {
      const mb = (Number(bytes) || 0) / 1048576;
      return (mb >= 100 ? mb.toFixed(0) : mb.toFixed(1)) + " MB";
    }

    function startPublishUi() {
      publishIssues.value = [];
      running.value = true;
      pubProgress.active = true;
      pubProgress.cur = { platform: "", label: "", stage: "", done: 0, total: 0, unit: "", message: "" };
      pubProgress.overall.done = 0;
      pubProgress.overall.total = 0;
      Object.keys(pubProgress.platforms).forEach((k) => delete pubProgress.platforms[k]);
      if (pubDoneTimer) clearTimeout(pubDoneTimer);
      pubDoneTimer = null;
    }

    function finishPublishUi() {
      running.value = false;
      pubProgress.cur.message = pubProgress.cur.message || "发布流程结束，详见右侧日志";
      // 短暂保留最终状态，随后收起进度面板
      if (pubDoneTimer) clearTimeout(pubDoneTimer);
      pubDoneTimer = setTimeout(() => { pubProgress.active = false; }, 8000);
      // 发完复查一次这几个平台：登录态失效的话会自动打开浏览器登录
      const targets = lastPublishTargets.filter(k => publishIssues.value.some(r => r.platform === k && looksLikeLoginProblem(r.message)));
      lastPublishTargets = [];
      if (targets.length && autoBrowserLogin.value) {
        setTimeout(() => { runCheck(targets); }, 1000);
      }
    }

    function handleLogEvent(d) {
      if (!d || typeof d.seq !== "number") return;
      if (Array.isArray(d.publish_issues)) {
        publishIssues.value = d.publish_issues;
        if (running.value && d.publish_issues.some(i => i.platform === "xiaoheihe" && /请重新登录|请先登录|登录失效/.test(i.message))) {
          setStatus("xiaoheihe", false, "登录失效，请重新登录小黑盒");
        }
      }
      // 结构化进度事件：只驱动进度条，不塞进日志抽屉
      if (d.progress && typeof d.progress === "object") {
        const p = d.progress;
        pubProgress.active = true;
        pubProgress.cur = {
          platform: p.platform || "",
          label: p.label || "",
          stage: p.stage || "",
          done: Number(p.done) || 0,
          total: Number(p.total) || 0,
          unit: p.unit || "",
          message: p.message || "",
        };
        if (p.stage === "overall") {
          pubProgress.overall.done = Number(p.done) || 0;
          pubProgress.overall.total = Number(p.total) || 0;
        } else if (p.platform) {
          pubProgress.platforms[p.platform] = Object.assign({}, pubProgress.cur);
        }
        return;
      }
      logLines.value.push(d);
      if (logLines.value.length > 2000) logLines.value.splice(0, logLines.value.length - 2000);
      if (d.msg && /开始发布到/.test(d.msg)) startPublishUi();
      if (d.msg && /发布完成：|发布任务异常/.test(d.msg)) finishPublishUi();
      if (!logOpen.value) logNew.value += 1;
      scrollLog();
    }

    // 小黑盒发布快捷设置：让工作台的开关/下拉直接改 config.platforms.xiaoheihe.settings
    const xhSettings = computed(() => {
      const p = config.platforms.xiaoheihe;
      if (!p) return null;
      if (!p.settings) p.settings = {};
      if (p.settings.publish_mode === undefined) p.settings.publish_mode = "auto";
      if (p.settings.publish_draft === undefined) p.settings.publish_draft = true;
      return p.settings;
    });

    function platShort(card) { return card.label.split("（")[0]; }

    // 页面里的 Cookie 和 config.yaml 对不上时的提示（发布前给用户看）
    function staleAccountsText(diff) {
      const rows = Object.entries(diff || {})
        .map(([k, names]) => `  · ${PLAT_LABELS[k] || k}：${names.join("、")}`);
      if (!rows.length) return "";
      return "⚠ 页面里的 Cookie 与 config.yaml 不一致（可能是另一个标签页/预设改过）：\n"
        + rows.join("\n")
        + "\n本次按上面「使用账号」里的那份发；不确定就先点「保存配置」。";
    }

    function platStatus(card) {
      if (connected(card)) {
        const check = statuses[card.key]?.find(s => !s.network);
        if (!check) return "已填 Cookie，待检查";
        if (check.ok) return card.key === "xiaoheihe" ? "上传权限已验证" : "登录已验证";
        return looksLikeLoginProblem(check.message) ? "需要重新登录" : "检查未通过";
      }
      const p = config.platforms[card.key];
      // 填了 Cookie 却没开「启用此平台」：一键发布不会发它，最容易误判成“发了但没发出去”
      if (p && !p.enabled && hasCookies(card)) return "已填 Cookie，未启用（不会发布）";
      if (!p || !p.enabled) return "未启用";
      const missing = requiredCookies(card).filter((n) => !(p.cookies || {})[n]);
      return missing.length ? "缺少 " + missing.join("/") : "已启用";
    }

    function hasCookies(card) {
      const p = config.platforms[card.key];
      const required = requiredCookies(card);
      const cookies = (p && p.cookies) || {};
      if (required.length) return required.every((n) => String(cookies[n] || "").trim());
      return Object.values(cookies).some((v) => String(v || "").trim());
    }

    // 有一堆平台填了 Cookie 但没启用 → 发布前提醒，别让人以为“发出去了”
    function disabledWithCookiesText(targets) {
      const rows = cards.value
        .filter((c) => !targets.includes(c.key) && hasCookies(c))
        .map((c) => `  · ${PLAT_LABELS[c.key] || c.key}`);
      if (!rows.length) return "";
      return "⚠ 下面这些平台已经填了 Cookie，但「启用此平台」是关的，本次不会发布：\n"
        + rows.join("\n") + "\n要发它们：展开卡片打开「启用此平台」，再点发布。";
    }

    function extrasOf(card) {
      const out = {};
      (card.extras || []).forEach(([k, v]) => { out[k] = v; });
      return out;
    }
    function extraLabel(k) { return EXTRA_LABELS[k] || k; }

    function setNetworkStatus(key, ok, message) {
      statuses[key] = [...(statuses[key] || []).filter(s => !s.network), {network:true, ok, message}];
    }
    function setStatus(key, ok, message) {
      statuses[key] = [{ ok, message }];
    }

    // ---------------- 初始化 ----------------

    async function loadState() {
      try {
        const st = await api("/api/state");
        version.value = st.version || "";
        note.value = st.note || "";
        cards.value = st.cards || [];
        advancedDefaults.value = st.advanced_defaults || {};
        captureConfigDefaults(st.config);
        applyConfigPayload(st.config);
        running.value = !!st.running;
        if (running.value) pubProgress.active = true; // 页面打开时已有任务在跑：先显示不确定进度
        loadSystemProxy(); // 只用于显示“自动代理现状”，不参与配置
      } catch (e) {
        toastMsg("加载配置失败：" + e.message);
      }
    }

    // 记一份“打开页面时的平台设置”当兜底默认值（切换预设时 settings 缺字段用）
    function captureConfigDefaults(cfg) {
      const c = cfg || {};
      configDefaults.common = Object.assign({}, c.common || {});
      configDefaults.platforms = {};
      for (const [k, v] of Object.entries(c.platforms || {})) {
        if (!v || typeof v !== "object") continue;
        configDefaults.platforms[k] = { settings: Object.assign({}, v.settings || {}) };
      }
    }

    // 合并一份配置载荷到页面状态。
    // 语义：**整套替换**。预设是完整快照，里面没写的平台 / 空 Cookie 一律按空处理。
    // 以前这里是“合并”（页面里已有的平台/Cookie 保留），结果是切到 B 以后页面
    // 还挂着 A 的贴吧 BDUSS，随后一保存就把 A 的号写进了 B —— 两套配置互相串号。
    let savedAccounts = {};
    function accountSnapshot(key) {
      const p = config.platforms[key] || {};
      return JSON.stringify([p.cookies, p.settings, config.common.network_mode, config.common.proxy_url]);
    }
    const singleKeys = ["tieba", "xiaoheihe", "bilibili"];
    function rememberAccounts() {
      savedAccounts = Object.fromEntries(singleKeys.map(k => [k, accountSnapshot(k)]));
    }
    for (const key of Object.keys(PLAT_LABELS)) {
      watch(() => accountSnapshot(key), () => { delete statuses[key]; }, {flush:"sync"});
    }
    function applyConfigPayload(cfg) {
      const c = cfg || {};
      Object.keys(config.common).forEach((k) => delete config.common[k]);
      Object.assign(config.common, {network_mode:"auto"}, c.common || {});
      const incoming = (c.platforms && typeof c.platforms === "object") ? c.platforms : {};
      // 平台清单以“所有已知平台 ∪ 载荷里的平台”为准：预设里没有的平台显示成空，
      // 而不是继续显示上一套的值。settings 的缺失字段用上次加载到的默认值兜底，
      // Cookie 绝不兜底。
      const keys = new Set(Object.keys(PLAT_LABELS).concat(Object.keys(incoming)));
      Object.keys(config.platforms).forEach((k) => delete config.platforms[k]);
      keys.forEach((k) => {
        const src = (incoming[k] && typeof incoming[k] === "object") ? incoming[k] : null;
        const defaults = (configDefaults.platforms[k] || {});
        config.platforms[k] = src
          ? {
              enabled: !!src.enabled,
              cookies: Object.assign({}, src.cookies || {}),
              settings: Object.assign({}, defaults.settings || {}, src.settings || {}),
            }
          : {
              enabled: false,
              cookies: {},
              settings: Object.assign({}, defaults.settings || {}),
            };
        const settings = config.platforms[k].settings;
        settings.network_mode = src?.settings?.network_mode || "";
        settings.proxy_url = src?.settings?.proxy_url || "";
      });
      rememberAccounts();
    }

    // ---------------- 配置切换表 ----------------

    async function loadProfiles() {
      try {
        const r = await api("/api/config-profiles");
        profiles.value = r.profiles || [];
        activeProfile.value = r.active || "";
        const activeExists = profiles.value.some((p) => p.name === activeProfile.value);
        if (!activeExists) activeProfile.value = "";
        quickProfile.value = activeProfile.value;
      } catch (e) {
        // 旧版后端没有该接口时静默，功能入口不可用
      }
    }

    async function saveProfileAs(rawName) {
      const target = String(rawName == null ? newProfileName.value : rawName).trim();
      if (!target) {
        toastMsg("请先填写配置名称");
        return;
      }
      if (profiles.value.some((p) => p.name === target)
          && !window.confirm(`配置「${target}」已存在，用当前页面内容覆盖它？`)) {
        return;
      }
      busy.value = true;
      try {
        // apply=true：保存预设的同时写进 config.yaml 并设为当前。
        // 只存预设不生效的话，切走一次就会被别的预设盖回去。
        const r = await api("/api/config-profiles", {
          method: "POST", json: true,
          body: JSON.stringify({ action: "save", name: target, config: payload(), apply: true }),
        });
        newProfileName.value = "";
        if (r && r.warning) {
          toastMsg(r.warning);
        } else {
          toastMsg(`已保存并应用配置预设：${target}`);
        }
        await loadProfiles();
      } catch (e) {
        toastMsg("保存预设失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // 把页面内容保存进「当前配置」（同名覆盖），并落盘 config.yaml。
    // 这是改完 Cookie 后最该点的那颗键：两边一起更新，切走再切回来不会变回去。
    async function saveToActiveProfile() {
      const target = String(activeProfile.value || "").trim();
      if (!target) {
        toastMsg("当前没有选中的配置预设：先在下面填名字点「保存当前为新配置」");
        return;
      }
      busy.value = true;
      try {
        await api("/api/config-profiles", {
          method: "POST", json: true,
          body: JSON.stringify({ action: "save", name: target, config: payload(), apply: true }),
        });
        toastMsg(`已保存到配置「${target}」，config.yaml 同步更新`);
        await loadProfiles();
      } catch (e) {
        toastMsg("保存失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function switchProfile(name) {
      const target = String(name || "").trim();
      if (!target) return;
      busy.value = true;
      try {
        // 预设是完整快照，切换就是整套替换。先把「会换成谁的号」和
        // 「会清掉什么」都摆出来，避免静默换号 / 静默丢登录态。
        let sets = {}, clears = {}, drops = [];
        try {
          const pre = await api("/api/config-profiles", {
            method: "POST", json: true,
            body: JSON.stringify({ action: "preview", name: target }),
          });
          sets = pre.changes || {};
          clears = pre.clears || {};
          drops = pre.drops || [];
        } catch (e) { sets = {}; }
        const lines = [];
        const setRows = Object.entries(sets)
          .map(([k, names]) => `  · ${PLAT_LABELS[k] || k}：${names.join("、")}`);
        const clearRows = Object.entries(clears)
          .map(([k, names]) => `  · ${PLAT_LABELS[k] || k}：${names.join("、")}`);
        const dropRows = drops.map((k) => `  · ${PLAT_LABELS[k] || k}：整套平台配置`);
        if (setRows.length) lines.push("会写入/替换的 Cookie：", ...setRows);
        if (clearRows.length) lines.push("会被清空的 Cookie：", ...clearRows);
        if (dropRows.length) lines.push("会被移除的平台：", ...dropRows);
        if (lines.length && !window.confirm(
          `切换到配置「${target}」：\n` + lines.join("\n") +
          "\n\n切换会把该预设整套写进 config.yaml（AI/代理设置保留），" +
          "\n页面里还没保存的改动会丢失。确认切换？"
        )) {
          return;
        }
        const r = await api("/api/config-profiles", {
          method: "POST", json: true,
          body: JSON.stringify({ action: "switch", name: target }),
        });
        applyConfigPayload(r.config || {});
        activeProfile.value = r.active || target;
        quickProfile.value = activeProfile.value;
        await loadProfiles(); // 切走时当前预设已被写回现场，更新时间要刷新
        toastMsg(`已切换到配置：${target}`);
        // 切换后立刻探测“现在到底会用哪个账号”，直接把结果摆给用户
        const probeKeys = Object.keys(sets).filter((k) => PLAT_LABELS[k]);
        if (probeKeys.length) {
          try {
            const acc = await api("/api/accounts", {
              method: "POST", json: true,
              body: JSON.stringify({ config: payload(), platforms: probeKeys }),
            });
            const text = Object.entries(acc.accounts || {})
              .map(([k, v]) => `${PLAT_LABELS[k] || k}=${v}`).join("；");
            if (text) toastMsg(`已切换到配置：${target}｜当前使用账号：${text}`);
          } catch (e) { /* 探测失败不影响切换 */ }
        }
      } catch (e) {
        toastMsg("切换配置失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function renameProfile(oldName) {
      const next = window.prompt(`把配置「${oldName}」重命名为：`, oldName);
      if (next == null) return;
      const target = String(next).trim();
      if (!target || target === oldName) return;
      if (profiles.value.some((p) => p.name === target)) {
        toastMsg(`已存在同名配置：${target}`);
        return;
      }
      busy.value = true;
      try {
        await api("/api/config-profiles", {
          method: "POST", json: true,
          body: JSON.stringify({ action: "rename", old: oldName, new: target }),
        });
        toastMsg(`已重命名：${oldName} → ${target}`);
        await loadProfiles();
      } catch (e) {
        toastMsg("重命名失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function deleteProfile(name) {
      if (!window.confirm(`确认删除配置预设「${name}」？\n当前正在使用的 config.yaml 不受影响。`)) {
        return;
      }
      busy.value = true;
      try {
        await api("/api/config-profiles", {
          method: "POST", json: true,
          body: JSON.stringify({ action: "delete", name }),
        });
        toastMsg(`已删除配置：${name}`);
        await loadProfiles();
      } catch (e) {
        toastMsg("删除失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // ---------------- 日志（SSE） ----------------

    function connectLog() {
      // ?nosse：调试旁路（headless 截图等场景跳过长连接）
      if (new URLSearchParams(location.search).has("nosse")) return;
      const es = new EventSource("/api/events?token=" + encodeURIComponent(CSRF) + "&since=0");
      es.onmessage = (e) => {
        let d = null;
        try { d = JSON.parse(e.data); } catch (err) { return; }
        handleLogEvent(d);
      };
      es.onerror = () => { /* EventSource 自动重连 */ };
    }

    function scrollLog() {
      nextTick(() => {
        if (logBox.value) logBox.value.scrollTop = logBox.value.scrollHeight;
      });
    }
    function clearLog() { logLines.value = []; }

    // ---------------- 保存配置 ----------------

    function payload(only) {
      const out = { common: Object.assign({}, config.common), platforms: {} };
      for (const [k, v] of Object.entries(config.platforms)) {
        if (only && !only.includes(k)) continue;
        out.platforms[k] = {
          enabled: !!v.enabled,
          cookies: Object.assign({}, v.cookies),
          settings: Object.assign({}, v.settings),
        };
      }
      return out;
    }

    async function openSingle() {
      const url = "/single.html?targets=" + encodeURIComponent(Object.keys(quickTargets.value)
        .filter(k => quickTargets.value[k]).join(","));
      if (singleKeys.every(k => savedAccounts[k] === accountSnapshot(k))) {
        window.open(url, "_blank", "noopener");
        return;
      }
      if (!window.confirm("速发相关账号或设置已修改。速发读取已保存的配置，是否保存当前配置并打开速发？")) return;
      const tab = window.open("about:blank", "_blank");
      if (tab) tab.opener = null;
      if (!(await saveConfig())) {
        if (tab) tab.close();
        return;
      }
      if (tab) tab.location.replace(url);
      else toastMsg("配置已保存，请允许弹窗后再点速发");
    }

    async function saveConfig() {
      busy.value = true;
      try {
        const snapshot = Object.fromEntries(singleKeys.map(k => [k, accountSnapshot(k)]));
        const r = await api("/api/config", { method: "POST", json: true, body: JSON.stringify({ config: payload() }) });
        savedAccounts = snapshot;
        const prof = (r && r.profile) ? r.profile : "";
        toastMsg(prof ? `已保存配置，并同步到配置预设「${prof}」` : "已保存配置");
        if (prof) await loadProfiles();
        if (pendingFix.size) {
          const names = [...pendingFix];
          pendingFix.clear();
          await runCheck(names, false);
        }
        return true;
      } catch (e) {
        toastMsg("保存失败：" + e.message);
        return false;
      } finally {
        busy.value = false;
      }
    }

    // ---------------- 平台账号 ----------------

    function openAccount(key) {
      expanded[key] = true;
      nav.value = "accounts";
      nextTick(() => document.getElementById("account-" + key)?.scrollIntoView({block:"center"}));
    }
    function toggleExpand(key) {
      expanded[key] = !expanded[key];
    }
    function openLogin(card) { window.open(card.login_url, "_blank"); }

    function checkOne(key) { runCheck([key]); }
    function checkAll() { runCheck(null); }

    async function runCheck(names, allowLogin = true) {
      busy.value = true;
      const before = Object.fromEntries(cards.value.map(c => [c.key, accountSnapshot(c.key)]));
      const checkingHeybox = !names || names.includes("xiaoheihe");
      if (checkingHeybox) delete statuses.xiaoheihe;
      try {
        const checkConfig = payload();
        for (const key of names || []) if (checkConfig.platforms[key]) checkConfig.platforms[key].enabled = true;
        const r = await api("/api/check", {
          method: "POST", json: true,
          body: JSON.stringify({ config: checkConfig, platforms: names || undefined }),
        });
        const checked = (r.results || []).filter(res =>
          before[res.platform] === accountSnapshot(res.platform)
        ).map((res) => {
          setStatus(res.platform, res.ok, res.message);
          return res;
        });
        // 登录态失效/缺 Cookie 的平台：自动打开浏览器登录（每个平台最多一次）
        const tried = new Set();
        checked.forEach((res) => {
          if (res.ok || tried.has(res.platform)) return;
          if (!allowLogin || !autoBrowserLogin.value || !browserLoginSupported(res.platform)) return;
          if (!looksLikeLoginProblem(res.message)) return;
          tried.add(res.platform);
          browserLogin(cardOf(res.platform), {
            auto: true,
            reason: res.message || "",
          });
        });
      } catch (e) {
        toastMsg("检查失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    function pasteCookie(card) {
      modal.value = { kind: "paste", title: "粘贴整段 Cookie · " + card.label, key: card.key, text: "" };
    }

    // ---------------- 浏览器登录（打开真实浏览器 → 自动抓 Cookie） ----------------

    const LOGIN_PROBLEM_PATTERNS = [
      /过期/, /请先登录/, /请重新登录/, /未登录/, /登录失效/, /登录已失效/,
      /缺少 Cookie/, /Cookie 无效/, /token 无效/,
    ];

    function cardOf(key) {
      return (cards.value || []).find((c) => c.key === key) || { key: key, label: key };
    }
    function browserLoginSupported(key) {
      const card = cardOf(key);
      return !!card.browser_login;
    }
    function looksLikeLoginProblem(message) {
      const text = String(message || "");
      return LOGIN_PROBLEM_PATTERNS.some((re) => re.test(text));
    }

    let browserLoginTimer = null;
    let browserLoginActive = false;

    function stopBrowserLoginPolling() {
      if (browserLoginTimer) clearInterval(browserLoginTimer);
      browserLoginTimer = null;
    }

    function browserLogin(card, opts) {
      const o = opts || {};
      if (browserLoginActive) {
        toastMsg("已经有一个浏览器登录在等待中，先完成它（或到弹窗里点「停止等待」）");
        return;
      }
      const label = card.label || card.key;
      modal.value = {
        kind: "browserlogin",
        key: card.key,
        title: "🌐 浏览器登录 · " + label,
        label: label,
        note: card.browser_login_note || "",
        auto: !!o.auto,
        reason: o.reason || "",
        state: { status: "starting", message: "正在启动浏览器…" },
      };
      browserLoginActive = true;
      toastMsg(
        (o.auto ? "检测到 " + label + " 登录失效，已" : "已") +
          "打开浏览器，请在新窗口里登录（登录完成会自动填好 Cookie）"
      );
      startBrowserLoginPolling();
      api("/api/browser-login/start", {
        method: "POST", json: true,
        body: JSON.stringify({ platform: card.key, save: true }),
      })
        .then((r) => {
          if (r && r.state && modal.value && modal.value.kind === "browserlogin") {
            modal.value.state = r.state;
          }
          if (r && r.ok === false && r.error) toastMsg(r.error);
        })
        .catch((e) => {
          if (modal.value && modal.value.kind === "browserlogin") {
            modal.value.state = { status: "error", message: "启动失败：" + e.message };
          }
        });
    }

    function browserLoginStop() {
      browserLoginActive = false;
      stopBrowserLoginPolling();
      api("/api/browser-login/stop", { method: "POST", json: true, body: "{}" }).catch(() => {});
      modal.value = null;
    }

    function startBrowserLoginPolling() {
      stopBrowserLoginPolling();
      browserLoginTimer = setInterval(async () => {
        if (!modal.value || modal.value.kind !== "browserlogin") {
          stopBrowserLoginPolling();
          browserLoginActive = false;
          return;
        }
        let r;
        try {
          r = await api("/api/browser-login/status");
        } catch (e) {
          return;
        }
        const st = r.state || {};
        modal.value.state = st;
        if (st.status === "ok") {
          stopBrowserLoginPolling();
          browserLoginActive = false;
          applyBrowserCookies(modal.value.key, st.cookies || {}, st.saved_profile || "");
        } else if (st.status === "error" || st.status === "cancelled") {
          stopBrowserLoginPolling();
          browserLoginActive = false;
        }
      }, 1500);
    }

    function applyBrowserCookies(key, cookies, savedProfile) {
      const p = (config.platforms || {})[key];
      if (!p) return;
      p.cookies = p.cookies || {};
      const names = [];
      for (const [name, value] of Object.entries(cookies || {})) {
        const text = String(value == null ? "" : value).trim();
        if (!text) continue;
        p.cookies[name] = text;
        names.push(name);
      }
      if (!names.length) return;
      if (savedAccounts[key]) {
        const [cookiesBefore, ...priorSettings] = JSON.parse(savedAccounts[key]);
        savedAccounts[key] = JSON.stringify([{...cookiesBefore, ...cookies}, ...priorSettings]);
      }
      pendingFix.delete(key);
      runCheck([key], false);
      const where = savedProfile
        ? `（config.yaml 与配置预设「${savedProfile}」都已更新）`
        : "（已保存到 config.yaml）";
      toastMsg("✓ " + (cardOf(key).label || key) + " 已自动填入 " + names.join("/") + where);
    }

    // ---------------- B站专栏文集 ----------------

    async function biliListsOpen(card) {
      const settings = (config.platforms.bilibili || {}).settings || {};
      modal.value = {
        kind: "bililists",
        title: "选择专栏文集 · " + (card ? card.label : "B站"),
        lists: [], loading: true, error: "", busy: false,
        newName: "", picked: String(settings.list_name || ""),
      };
      try {
        const r = await api("/api/bilibili/lists", {
          method: "POST", json: true, body: JSON.stringify({ config: payload() }),
        });
        if (!r.ok) throw new Error(r.error || "读取失败");
        if (modal.value && modal.value.kind === "bililists") modal.value.lists = r.lists || [];
      } catch (e) {
        if (modal.value && modal.value.kind === "bililists") {
          modal.value.error = "读取文集失败：" + e.message;
        }
      } finally {
        if (modal.value && modal.value.kind === "bililists") modal.value.loading = false;
      }
    }

    // 文集只记名字：发布时按名字找（找不到自动新建），这样每本漫画也能在
    // 「各平台发布内容」里单独覆盖，不会被全局 id 顶掉
    function applyBiliList(name) {
      const p = config.platforms.bilibili;
      if (!p) return;
      if (!p.settings) p.settings = {};
      p.settings.list_name = name || "";
    }
    function pickBiliList(item) {
      applyBiliList(item.name);
      toastMsg("文集已设为：" + item.name);
      modal.value = null;
    }
    function clearBiliList() {
      applyBiliList("");
      toastMsg("已设为不加入文集");
      modal.value = null;
    }
    async function createBiliList() {
      const m = modal.value;
      if (!m || m.kind !== "bililists" || !m.newName) return;
      m.busy = true;
      try {
        const r = await api("/api/bilibili/list-create", {
          method: "POST", json: true,
          body: JSON.stringify({ config: payload(), name: m.newName }),
        });
        if (!r.ok) throw new Error(r.error || "新建失败");
        applyBiliList(r.name || m.newName);
        toastMsg((r.existing ? "已有同名文集，已选用：" : "已新建并选用文集：")
          + (r.name || m.newName));
        modal.value = null;
      } catch (e) {
        m.error = "新建文集失败：" + e.message;
        toastMsg("新建文集失败：" + e.message);
      } finally {
        if (modal.value && modal.value.kind === "bililists") modal.value.busy = false;
      }
    }

    // ---------------- B站扫码 ----------------

    function qrLogin(card) {
      modal.value = {
        kind: "qr", title: "B站扫码登录", key: card.key,
        qrUrl: "/api/qr/start?" + Date.now(), qrMsg: "等待扫码…",
      };
      pollQr();
    }

    function pollQr() {
      const timer = setInterval(async () => {
        if (!modal.value || modal.value.kind !== "qr") { clearInterval(timer); return; }
        try {
          const r = await api("/api/qr/status");
          if (r.status === "ok" && r.cookies) {
            const p = config.platforms.bilibili;
            for (const [k, v] of Object.entries(r.cookies)) p.cookies[k] = v;
            toastMsg("B站扫码登录成功");
            modal.value = null;
            clearInterval(timer);
          } else if (r.status === "expired") {
            modal.value.qrMsg = "二维码已失效，请重新打开";
            modal.value.qrUrl = "";
            clearInterval(timer);
          } else if (r.status === "confirmed") {
            modal.value.qrMsg = "已扫码，请在手机上确认";
          } else if (r.status === "idle") {
            clearInterval(timer);
          }
        } catch (e) { /* 网络抖动忽略 */ }
      }, 2000);
    }

    // ---------------- 代理 ----------------

    const networkModes = {
      auto: "自动 · 国内优先直连，E站优先代理",
      proxy: "仅用代理 · 不回退直连",
      prefer_proxy: "优先代理 · 允许回退直连",
      tun: "系统路由 · 交给虚拟网卡（TUN）",
    };
    const usesProxy = mode => ["proxy", "prefer_proxy"].includes(mode);
    const systemProxyUrl = ref("");
    const autoProxyText = computed(() => systemProxyUrl.value || "未检测到系统代理");

    async function loadSystemProxy() {
      try {
        const r = await api("/api/proxy/detect");
        systemProxyUrl.value = r.url || "";
      } catch (e) {
        systemProxyUrl.value = "";
      }
    }

    // 出口检测仅发送网络模式和地址，不带平台 Cookie。
    function networkConfig(key) {
      const route = obj => ({network_mode:obj.network_mode, proxy_url:obj.proxy_url});
      return {common:route(config.common), platforms:{[key]:{settings:route(config.platforms[key].settings)}}};
    }
    async function checkExitIp(card) {
      const key = card && card.key ? card.key : "ehentai";
      busy.value = true;
      try {
        const r = await api("/api/ip", {method:"POST", json:true,
          body:JSON.stringify({platform:key, config:networkConfig(key)})});
        if (!r.ok) throw new Error(r.error || "检测失败");
        const where = r.country ? (r.note || r.country) : "未知地区";
        const via = r.proxy ? `（${r.proxy}）` : "（直连）";
        if (r.blocked) {
          toastMsg(`⚠ 出口 IP ${r.ip || "未知"} 在${where}${via}，请使用欧美 IP 上传`);
          setNetworkStatus(key, false, `出口 IP 在${where}，请换欧美节点`);
        } else {
          toastMsg(`出口 IP：${r.ip || "未知"} ${where}${via}`);
          setNetworkStatus(key, true, `出口 IP：${r.ip || "未知"} ${where}`);
        }
      } catch (e) {
        toastMsg("检测出口 IP 失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // 读取系统代理，不修改发布模式。
    async function detectProxy() {
      await loadSystemProxy();
      toastMsg(systemProxyUrl.value
        ? "本机系统代理：" + systemProxyUrl.value + ""
        : "本机没检测到系统代理");
    }

    // ---------------- e-hentai 上传表单字段 ----------------

    function fieldMapOpen(key) {
      const settings = config.platforms[key].settings || {};
      const rows = (settings.field_map || []).map((row) => splitSource(row));
      modal.value = {
        kind: "fieldmap", title: "上传表单填写配置 · e-hentai", key,
        rows: rows.length ? rows : [{ label: "", field: "", base: "title", param: "" }],
      };
    }

    function splitSource(row) {
      let source = row.source || "title";
      for (const [, token] of SOURCE_CHOICES) {
        if (source === token) return { label: row.label || "", field: row.field || "", base: token, param: "" };
        if (token.endsWith(":") && source.startsWith(token)) {
          return { label: row.label || "", field: row.field || "", base: token, param: source.slice(token.length) };
        }
      }
      return { label: row.label || "", field: row.field || "", base: "title", param: "" };
    }

    function onSourceChange(row) {
      if (row.base && !row.base.endsWith(":")) row.param = "";
    }

    // ---------------- 漫画 ----------------

    function pickDir() {
      api("/api/pick").then((r) => {
        if (r.ok && r.picked) { comicDir.value = r.picked; return loadComic(); }
        if (r.error) toastMsg(r.error);
      }).catch((e) => toastMsg("浏览失败：" + e.message));
    }

    function pickZip() {
      api("/api/pick?kind=file").then((r) => {
        if (r.ok && r.dir) { comicDir.value = r.dir; return loadComic(); }
        if (r.error) toastMsg(r.error);
      }).catch((e) => toastMsg("导入失败：" + e.message));
    }

    function populateMeta(r) {
      clearTimeout(saveTimer);
      clearTimeout(composeTimer);
      composeVersion++;
      composedBook = "";
      dirty.value = false;
      saveError.value = savedAt.value = backupId.value = "";
      filling = true;
      try {
        for (const key in generatedNames) delete generatedNames[key];
        const m = (r.meta || {});
        metaForm.title = m.title || "";
        metaForm.author = m.author || "";
        metaForm.description = m.description || "";
        META_EXTRA.forEach((f) => { metaForm[f.key] = m[f.key] || ""; });
        if (!metaForm.language) metaForm.language = "Chinese";
        // 预填充：系列三字段留空时默认按东方系列填（仅表单，保存才写盘）
        if (!metaForm.series) metaForm.series = "东方";
        if (!metaForm.series_en) metaForm.series_en = "Touhou Project";
        if (!metaForm.series_jp) metaForm.series_jp = "東方Project";
        const pc = r.platforms_content || {};
        Object.keys(PLATFORM_CONTENT_SCHEMA).forEach((plat) => {
          const saved = pc[plat] || {};
          PLATFORM_CONTENT_SCHEMA[plat].forEach((f) => {
            platformContent[plat][f.key] = saved[f.key] || "";
            platformTouched[plat][f.key] = !!saved[f.key]; // 已存覆盖视为“用户意图”
            platformEdited[plat][f.key] = false;
          });
        });
      } finally { filling = false; }
    }

    async function loadComic() {
      if (summary.value && (dirty.value || saving.value)) {
        try { await saveContentMeta(); }
        catch (e) { toastMsg(e.message); return; }
      }
      let raw = comicDir.value.trim();
      if (!raw) { toastMsg("请先填写漫画目录路径"); return; }
      busy.value = true;
      try {
        if (ARCHIVE_RE.test(raw)) {
          // 路径是压缩包 → 先自动导入（解压到导入缓存）再按目录加载
          const imp = await api("/api/import-path", {
            method: "POST", json: true, body: JSON.stringify({ path: raw }),
          });
          comicDir.value = imp.dir || raw;
          raw = comicDir.value.trim();
        }
        const r = await api("/api/load", {
          method: "POST", json: true, body: JSON.stringify({ dir: raw }),
        });
        summary.value = r;
        populateMeta(r);
        await refreshCompose(); // 各平台栏目立即显示自动组合结果
        await previewFull(); // 加载后自动弹出发布预览
      } catch (e) {
        summary.value = null;
        toastMsg("加载失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function resetPick() {
      if (busy.value || running.value) return;
      if (previewChapters.value.some(ch => chapterEdits(ch)) &&
          !window.confirm("换一本会丢弃尚未应用的图片编辑，继续吗？")) return;
      if (dirty.value || saving.value) {
        if (!autoSave.value && !saving.value && !window.confirm("还有未保存的漫画信息。保存后换一本？")) return;
        busy.value = true;
        try { await saveContentMeta(); }
        catch (e) { toastMsg(e.message); return; }
        finally { busy.value = false; }
      }
      clearTimeout(composeTimer);
      clearTimeout(saveTimer);
      composeVersion++;
      summary.value = null;
      comicDir.value = "";
      previewChapters.value = [];
      previewText.value = "";
    }

    function metaBook() {
      // 只收集已知漫画信息字段（空串照传，后端负责删除）
      const book = { title: metaForm.title, author: metaForm.author, description: metaForm.description };
      META_EXTRA.forEach((f) => { book[f.key] = metaForm[f.key] || ""; });
      return book;
    }

    // 漫画信息 + 各平台发布内容一次写盘（一键发布/云端定时都用它，
    // 避免朋友在“各平台发布内容”里填的标题/简介没写进 manga.json）
    // 各平台发布内容只写「手写过」的字段：没手写的留空 = 发布时由 composer
    // 按漫画信息实时组合。以前把自动组合结果也写进 manga.json，等于把它固化成
    // 覆盖值，之后再改标题/简介就不会跟着更新了。
    function platformOverridesPayload() {
      const out = {};
      Object.keys(PLATFORM_CONTENT_SCHEMA).forEach((plat) => {
        out[plat] = {};
        PLATFORM_CONTENT_SCHEMA[plat].forEach((f) => {
          out[plat][f.key] = platformTouched[plat][f.key]
            ? String(platformContent[plat][f.key] == null ? "" : platformContent[plat][f.key])
            : "";
        });
      });
      return out;
    }

    async function saveContentMeta(automatic = false) {
      clearTimeout(saveTimer);
      while (activeWrite) {
        await activeWrite;
        if (!dirty.value) return;
      }
      const dir = comicDir.value.trim();
      if (!summary.value || !dir) throw new Error("请先加载漫画");
      if (automatic && (!dirty.value || !autoSave.value)) return;
      const version = editVersion;
      saving.value = true;
      saveError.value = "";
      activeWrite = (async () => {
        // 手动保存或发布可能早于 500ms 组合计时器。先拿到当前的自动值。
        const needsCompose = composedBook !== JSON.stringify(metaBook());
        if ((needsCompose && !await refreshCompose()) || editVersion !== version) {
          if (automatic && editVersion !== version) return;
          throw new Error("漫画信息正在更新，请稍后重试保存");
        }
        if (automatic && !autoSave.value) return;
        const result = await api("/api/meta", {
          method: "POST", json: true,
          body: JSON.stringify({ dir, revision: summary.value.revision,
            book: metaBook(), platforms: platformOverridesPayload() }),
        });
        Object.assign(summary.value, {revision: result.revision, backups: result.backups});
        backupId.value = "";
        if (editVersion !== version) {
          if (!automatic) throw new Error("保存期间内容有变化，请重新确认");
          return;
        }
        summary.value.meta = metaBook();
        dirty.value = false;
        savedAt.value = (automatic ? "已自动保存 " : "已保存 ") + new Date().toLocaleTimeString();
      })();
      try { await activeWrite; }
      catch (e) {
        dirty.value = true;
        saveError.value = e.message;
        throw e;
      } finally {
        saving.value = false;
        activeWrite = null;
      }
    }

    async function restoreMeta() {
      if (!backupId.value || saving.value || busy.value || dirty.value) return;
      if (!window.confirm("恢复所选版本的漫画信息和平台设置？当前版本会保留为备份，图片和页序不变。")) return;
      busy.value = true;
      try {
        const r = await api("/api/meta", {method:"POST", json:true,
          body:JSON.stringify({dir: comicDir.value.trim(), restore: backupId.value, revision: summary.value.revision})});
        Object.assign(summary.value, r);
        populateMeta(r);
        await refreshCompose();
        savedAt.value = "已恢复 " + new Date().toLocaleTimeString();
      } catch(e) { toastMsg(e.message); }
      finally { busy.value = false; }
    }

    async function fillRomajiNames() {
      busy.value = true;
      try {
        const r = await api("/api/romaji", {
          method: "POST", json: true,
          body: JSON.stringify({ values: { event: metaForm.event, author: metaForm.author, circle: metaForm.circle } }),
        });
        const map = r.romaji || {};
        ["event_en", "author_en", "circle_en"].forEach((k) => { if (map[k]) metaForm[k] = map[k]; });
        toastMsg("已转罗马音：展会/作者/社团");
      } catch (e) {
        toastMsg("罗马音转换失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function fillRomajiTitle() {
      busy.value = true;
      try {
        const r = await api("/api/romaji", {
          method: "POST", json: true,
          body: JSON.stringify({ values: { title_jp: metaForm.title_jp } }),
        });
        if (r.romaji && r.romaji.title_en) metaForm.title_en = r.romaji.title_en;
        toastMsg("已转罗马音标题");
      } catch (e) {
        toastMsg("罗马音转换失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // 预填系列（东方），沿用表单保存逻辑 manga.json
    function prefillTouhouSeries() {
      metaForm.series = "东方";
      metaForm.series_en = "Touhou Project";
      metaForm.series_jp = "東方Project";
      toastMsg("已预填系列：东方 / Touhou Project / 東方Project");
    }

    async function saveMeta() {
      if (!comicDir.value.trim()) return;
      busy.value = true;
      try {
        await saveContentMeta();
        toastMsg("漫画信息已保存");
      } catch (e) {
        toastMsg("保存失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function onDrop(e) {
      dragOver.value = false;
      if (busy.value) { toastMsg("正在导入中，请稍候…"); return; }
      const dt = e && e.dataTransfer;
      const items = Array.from((dt && dt.items) || []);
      const entries = items
        .map((it) => it.webkitGetAsEntry && it.webkitGetAsEntry())
        .filter(Boolean);
      if (entries.some((en) => en.isDirectory)) {
        await uploadDroppedFolders(entries);
        return;
      }
      const files = Array.from((dt && dt.files) || []);
      if (!files.length) return;
      const zips = files.filter((f) => ARCHIVE_RE.test(f.name));
      const imgs = files.filter((f) => /\.(jpg|jpeg|png|gif|webp)$/i.test(f.name));
      if (zips.length) {
        importUpload([zips[0]], null);
      } else if (imgs.length) {
        modal.value = {
          kind: "meta", title: "单本漫画信息",
          pending: imgs, title: "", author: "", desc: "",
        };
      } else {
        toastMsg("只支持 ZIP / CBZ / 7Z / RAR 压缩包、文件夹或 jpg/png/gif/webp 图片");
      }
    }

    // 递归读取拖入的文件夹（Chrome/Edge 的 DataTransferItem.webkitGetAsEntry）
    function walkDroppedEntry(entry, prefix) {
      const files = [];
      async function walk(en, base) {
        if (en.isFile) {
          const file = await new Promise((res, rej) => en.file(res, rej));
          file._relPath = base ? base + "/" + file.name : file.name;
          files.push(file);
        } else if (en.isDirectory) {
          const reader = en.createReader();
          const nextBase = base ? base + "/" + en.name : en.name;
          for (;;) {
            const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
            for (const child of batch) await walk(child, nextBase);
            if (!batch.length) break;
          }
        }
      }
      return walk(entry, "").then(() => files);
    }

    async function uploadDroppedFolders(entries) {
      busy.value = true;
      try {
        const files = [];
        for (const en of entries) {
          files.push(...(await walkDroppedEntry(en, "")));
        }
        if (!files.length) {
          toastMsg("文件夹里没有可导入的文件");
          return;
        }
        const fd = new FormData();
        fd.append("folder_upload", "1");
        fd.append("folder_name", entries[0].name || "漫画文件夹");
        files.forEach((f) =>
          fd.append("file", f, f._relPath.replace(/\\/g, "/")));
        const r = await api("/api/import", { method: "POST", body: fd });
        comicDir.value = r.dir;
        await loadComic();
        toastMsg("已导入文件夹：请检查章节列表");
      } catch (e) {
        toastMsg("导入失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function importUpload(files, meta) {
      busy.value = true;
      try {
        const fd = new FormData();
        files.forEach((f) => fd.append("file", f));
        if (meta) {
          fd.append("meta_title", meta.title || "");
          fd.append("meta_author", meta.author || "");
          fd.append("meta_desc", meta.desc || "");
        }
        const r = await api("/api/import", { method: "POST", body: fd });
        comicDir.value = r.dir;
        await loadComic();
        toastMsg("已导入：请检查章节列表");
      } catch (e) {
        toastMsg("导入失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // ---------------- 预览 / 发布 ----------------

    async function previewPlan() { await runPreview("/api/plan", "生成计划失败"); }
    async function previewFull() { await runPreview("/api/preview", "全文预览失败"); }

    function pageUrl(ch, pgName, index, maxPx = 720) {
      // 页图 URL 按文件名走（服务端 name 参数）：排序=同一文件换位置，URL 不变
      // 同名覆盖（例如重新生成 Staff 页）时原图和缩略图都要刷新。
      // 本地待发布的新图（blob）直接用对象 URL，预览即上传内容；
      // 纯重命名（blob 为空但有 orig 磁盘文件）在落盘前按磁盘原名取图，
      // 否则新名 404，预览破图。
      const m = ch && ch._pageMeta ? ch._pageMeta[pgName] : null;
      if (m && m.blob) {
        if (!m.url) m.url = URL.createObjectURL(m.blob);
        return m.url;
      }
      if (m && m.orig && m.orig !== pgName) pgName = m.orig;
      const q = "/api/page?dir=" + encodeURIComponent(comicDir.value.trim()) +
        "&chapter=" + encodeURIComponent(ch.key) + "&max=" + (Number(maxPx) || 0) + "&";
      const version = ch.pageVersions?.[pgName];
      if (pgName) return q + "name=" + encodeURIComponent(pgName) +
        (version ? "&v=" + encodeURIComponent(version) : "");
      return q + "index=" + index;
    }

    async function runPreview(endpoint, errPrefix) {
      if (!comicDir.value.trim()) { toastMsg("请先加载漫画目录"); return; }
      busy.value = true;
      try {
        const r = await api(endpoint, {
          method: "POST", json: true,
          body: JSON.stringify({ dir: comicDir.value.trim(), config: payload() }),
        });
        previewText.value = r.text || "";
        // 页面编辑的真值在前端：每章挂本地编辑状态（待上传新图 / 磁盘文件重命名来源）
        previewChapters.value = (r.chapters || []).map((c) =>
          Object.assign({}, c, { _pageMeta: {}, _dirty: false }));
        previewMode.value = r.chapters && r.chapters.length ? "card" : "text";
        nav.value = "workbench";
      } catch (e) {
        toastMsg(errPrefix + "：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // 把章节的本地页面编辑整理成发布清单（无改动返回 null）。
    // pages 是该章最终每一页的完整有序列表（全体副本），item 三型与后端
    // _materialize_edits 对应：keep / rename+from / set+upload；删除由后端
    // 按「磁盘有、清单没有」的差集执行
    function chapterEdits(ch) {
      const meta = ch._pageMeta || {};
      // 只要动过页面（含纯删除/纯排序），就提交完整清单让后端按差集落盘；
      // 否则删除/排序会被静默丢掉，重载后旧页面又“复活”。
      if (!ch._dirty && !Object.keys(meta).length) return null;
      const uploads = []; // [ref, blob, 文件名]
      const pages = (ch.pages || []).map((name) => {
        const m = meta[name];
        if (m && m.blob) {
          const ref = "u" + previewChapters.value.indexOf(ch) + "_" + uploads.length;
          uploads.push([ref, m.blob, name]);
          return { set: name, upload: ref };
        }
        if (m && m.orig && m.orig !== name) return { rename: name, from: m.orig };
        return { keep: name };
      });
      return { pages, uploads };
    }

    // 组装页面改动请求（publish 与「应用改动」共用）：
    // 返回 {edits, fd, hasEdits}；fd 里 payload=JSON（base 字段 + edits 全体副本），
    // 其余 part=新页图 blob
    function buildEditsRequest(base) {
      const edits = {};
      let hasEdits = false;
      previewChapters.value.forEach((ch) => {
        const e = chapterEdits(ch);
        if (e) { hasEdits = true; edits[ch.key] = e; }
      });
      const fd = new FormData();
      if (hasEdits) {
        fd.append("payload", JSON.stringify(Object.assign({}, base, { edits })));
        // 后端 multipart 解析按 filename 取 part，filename 必须就是 upload 引用名
        previewChapters.value.forEach((ch) => {
          const e = edits[ch.key];
          if (e) e.uploads.forEach(([ref, blob]) => fd.append(ref, blob, ref));
        });
      }
      return { edits, fd, hasEdits };
    }

    // 检查点：把攒着的页面改动一次性落盘（动文件 + 写 manga.json 页序），不发布
    async function applyPageEdits() {
      if (!comicDir.value.trim()) { toastMsg("请先加载漫画目录"); return; }
      const { fd, hasEdits } = buildEditsRequest({ dir: comicDir.value.trim() });
      if (!hasEdits) { toastMsg("没有待应用的页面改动"); return; }
      busy.value = true;
      try {
        await api("/api/apply", { method: "POST", body: fd });
        toastMsg("页面改动已落盘");
        await loadComic(); // 与磁盘重新对齐（新图从 blob URL 切回服务端 URL）
      } catch (e) {
        toastMsg("应用改动失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    async function inspectPublication(base, form) {
      const report = await api("/api/preflight", form ? {method:"POST", body:form} :
        {method:"POST", json:true, body:JSON.stringify(base)});
      for (const check of report.checks) setStatus(check.platform, check.ok, check.message);
      return report;
    }
    function reviewText(report) {
      const s = report.stats;
      const mb = n => n < 1048576 ? Math.ceil(n/1024) + " KB" : (n / 1048576).toFixed(2) + " MB";
      const lines = [
        report.titles.slice(0,3).join("、") + (report.titles.length > 3 ? " 等" : ""),
        report.titles.length + " 章 · " + s.pages + " 张 · " + s.formats.join("/") + " · " + mb(s.bytes),
        "最长边 " + s.longest + " px，最大单图 " + mb(s.largest),
      ];
      if (s.resize || s.compress) lines.push("超过通用尺寸限制 " + s.resize + " 张，超过大小限制 " + s.compress + " 张，按平台规则处理。");
      for (const check of report.checks) {
        const identity = report.accounts?.[check.platform];
        lines.push([...new Set([schedPlatformLabel(check.platform),check.route,identity,check.message].filter(Boolean))].join(" · "));
      }
      if (report.issues.length) lines.push("请核对自动生成的内容\n" + report.issues.slice(0,5).join("\n"));
      if (report.duplicates.length) lines.push("注意，以下图片已有投稿记录，继续可能重复发布\n" + report.duplicates.slice(0,5).join("\n"));
      if (Object.keys(report.stale || {}).length) lines.push(staleAccountsText(report.stale));
      return lines.join("\n");
    }
    async function publish() {
      if (busy.value || running.value) return;
      if (!comicDir.value.trim()) { toastMsg("请先加载漫画目录"); return; }
      const configSnapshot = payload();
      const targets = cards.value.filter(c => configSnapshot.platforms[c.key]?.enabled).map(c => c.key);
      if (!targets.length) { toastMsg("请先选择发布平台"); return; }
      const pub = {dir:comicDir.value.trim(), config:configSnapshot, platforms:targets};
      const snapshot = () => JSON.stringify([comicDir.value.trim(), payload(), metaBook(), platformOverridesPayload()]);
      const configBefore = JSON.stringify(configSnapshot);
      busy.value = checkingPublish.value = true;
      try {
        await saveContentMeta();
        if (configBefore !== JSON.stringify(payload())) throw new Error("配置已变化，请重新检查。");
        const before = snapshot();
        const {fd,hasEdits} = buildEditsRequest(pub);
        const report = await inspectPublication(pub, hasEdits ? fd : null);
        if (snapshot() !== before) throw new Error("配置或漫画信息已变化，请重新检查。");
        const warning = disabledWithCookiesText(targets);
        const mode = targets.includes("xiaoheihe") && configSnapshot.platforms.xiaoheihe.settings.publish_draft
          ? (configSnapshot.platforms.xiaoheihe.settings.overflow_mode === "private_comment"
             ? "小黑盒超限时会改为私密正式帖。" : "小黑盒将保存为草稿。") : "";
        if (!window.confirm([reviewText(report),mode,warning,
          "确认立即提交以上内容？取消可返回修改。"].filter(Boolean).join("\n\n"))) return;
        Object.assign(pub,{marker:report.marker, accounts:report.accounts, allow_duplicate:!!report.duplicates.length,
          allow_incomplete:!!report.issues.length});
        if (hasEdits) {
          const body = JSON.parse(fd.get("payload"));
          fd.set("payload", JSON.stringify({...body,...pub}));
        }
        if (!(await submitLocal(pub,hasEdits ? fd : null))) return;
        running.value = true;
        if (hasEdits) previewChapters.value.forEach(ch => {
          for (const m of Object.values(ch._pageMeta || {})) if (m.url) URL.revokeObjectURL(m.url);
          ch._pageMeta = {}; ch._dirty = false;
        });
        lastPublishTargets = targets.slice();
        nav.value = "workbench";
      } catch (e) {
        if (!showPreflight(e)) window.alert("发布未完成。\n" + e.message);
      } finally {
        checkingPublish.value = false;
        busy.value = false;
      }
    }

    // ---------------- 页面编辑（插入 / 替换 / 删除） ----------------

    function startInsert(ch, index) {
      // index：0-based 插入位（插到第 index+1 页前；= page_count 即尾页追加）
      pickPageFile({ key: ch.key, index, mode: "insert" });
    }

    function startReplace(ch, pageNo) {
      pickPageFile({ key: ch.key, index: pageNo - 1, mode: "replace" });
    }

    function pickPageFile(target) {
      pendingPageEdit.value = target;
      const input = pageEditFile.value;
      if (!input) { toastMsg("文件选择器不可用"); return; }
      input.value = ""; // 允许连续选同一文件
      input.click();
    }

    // 选完图：插入/替换都只改前端状态（页名 + 待上传 blob），发布时统一落盘
    function onPageEditPicked(e) {
      const file = e.target.files && e.target.files[0];
      const p = pendingPageEdit.value;
      pendingPageEdit.value = null;
      if (!file || !p) return;
      const ch = previewChapters.value.find((c) => c.key === p.key);
      if (!ch) { toastMsg("章节已不存在，请重新加载"); return; }
      const pages = ch.pages;
      // 本地起名，与现有页名去重
      const dot = file.name.lastIndexOf(".");
      const base = dot >= 0 ? file.name.slice(0, dot) : file.name;
      const ext = dot >= 0 ? file.name.slice(dot) : "";
      let name = file.name;
      for (let n = 1; pages.includes(name); n++) name = `${base}(${n})${ext}`;
      if (p.mode === "replace") {
        const old = pages[p.index];
        const m = ch._pageMeta[old];
        // 全体副本语义：被顶替的旧磁盘文件不在最终清单里，后端按差集自动删除；
        // 同名顶替时 set 直接覆盖磁盘文件，无需任何删除标记
        if (name !== old) delete ch._pageMeta[old];
        ch._pageMeta[name] = { blob: file, orig: m ? m.orig : old };
        pages.splice(p.index, 1, name);
        ch._dirty = true;
        toastMsg(`已替换第 ${p.index + 1} 页（发布时落盘）`);
      } else {
        pages.splice(p.index, 0, name);
        ch._pageMeta[name] = { blob: file, orig: null };
        ch._dirty = true;
        toastMsg(`已插入第 ${p.index + 1} 页，共 ${pages.length} 页（发布时落盘）`);
      }
      ch.page_count = pages.length;
    }

    function startDeletePage(ch, pageNo) {
      if (!window.confirm(`确认删除第 ${pageNo} 页？\n\n发布时该文件将从磁盘删除。`)) return;
      deletePageDirect(ch, pageNo - 1);
    }

    // 真正执行删除（调用方负责确认）：纯前端。全体副本里不再有这一页，
    // 发布时后端按「磁盘有、清单没有」的差集删文件
    function deletePageDirect(ch, index) {
      const name = (ch.pages || [])[index];
      if (!name) return;
      delete ch._pageMeta[name];
      ch.pages.splice(index, 1);
      ch.page_count = ch.pages.length;
      ch._dirty = true;
      toastMsg(`已删除第 ${index + 1} 页，剩 ${ch.pages.length} 页（发布时落盘）`);
    }

    // ---------------- 页面操作（右键菜单 / 外科级移动） ----------------

    function openPageMenu(e, ch, i, pgName) {
      pageMenu.ch = ch;
      pageMenu.index = i;
      pageMenu.name = pgName;
      // 粗估菜单尺寸，限制不超出视口
      const mw = 200, mh = 280;
      pageMenu.x = Math.max(6, Math.min(e.clientX, window.innerWidth - mw - 6));
      pageMenu.y = Math.max(6, Math.min(e.clientY, window.innerHeight - mh - 6));
      pageMenu.visible = true;
    }

    function closePageMenu() {
      pageMenu.visible = false;
      pageMenu.ch = null;
      pageMenu.index = null;
      pageMenu.name = null;
    }

    // 右键菜单动作
    function menuReplace() {
      const { ch, index } = pageMenu;
      closePageMenu();
      startReplace(ch, index + 1); // 替换语义 A：新文件名字内容一起顶上来（名随内容）
    }

    function menuDelete() {
      const { ch, index } = pageMenu;
      closePageMenu();
      startDeletePage(ch, index + 1);
    }

    function menuMoveToFront() {
      const from = (pageMenu.ch.pages || []).indexOf(pageMenu.name);
      if (from === 0) { toastMsg("已经在第一页了"); closePageMenu(); return; }
      menuMoveTo(0);
    }

    function menuMoveToLast() {
      const total = (pageMenu.ch.pages || []).length;
      const from = (pageMenu.ch.pages || []).indexOf(pageMenu.name);
      if (from === total - 1) { toastMsg("已经在最后一页了"); closePageMenu(); return; }
      menuMoveTo(total - 1);
    }

    function menuMoveUp() {
      const from = (pageMenu.ch.pages || []).indexOf(pageMenu.name);
      if (from <= 0) { toastMsg("已经在第一页了"); closePageMenu(); return; }
      menuMoveTo(from - 1);
    }

    function menuMoveDown() {
      const from = (pageMenu.ch.pages || []).indexOf(pageMenu.name);
      const total = (pageMenu.ch.pages || []).length;
      if (from < 0 || from >= total - 1) { toastMsg("已经在最后一页了"); closePageMenu(); return; }
      menuMoveTo(from + 1);
    }

    function menuMoveToN() {
      const total = (pageMenu.ch.pages || []).length;
      const input = window.prompt(
        `把「${pageMenu.name}」移动到第几页？（1 ~ ${total}）`,
        String(pageMenu.index + 1),
      );
      if (input === null) { closePageMenu(); return; }
      const n = parseInt(input, 10);
      if (!Number.isFinite(n) || n < 1 || n > total) {
        closePageMenu();
        toastMsg(`页号需在 1 ~ ${total} 之间`);
        return;
      }
      menuMoveTo(n - 1); // menuMoveTo 内部会先取 ch/name 再 closePageMenu
    }

    // 把当前右键页移到新位置（新数组下标）：纯前端 splice，UI 立即生效，发布时落盘
    function menuMoveTo(targetIndex) {
      const ch = pageMenu.ch;
      const name = pageMenu.name;
      closePageMenu();
      if (!ch || !name) return;
      const list = (ch.pages || []).slice();
      const from = list.indexOf(name);
      if (from < 0 || from === targetIndex) return;
      if (targetIndex < 0 || targetIndex > list.length) return;
      list.splice(from, 1);
      list.splice(targetIndex, 0, name);
      ch.pages = list;
      ch._dirty = true;
      toastMsg(`已移动：${name} → 第 ${targetIndex + 1} 页（发布时落盘）`);
    }

    // 全局：点击 / 滚动 / 窗口缩放关闭右键菜单；右键非页面处也关闭
    document.addEventListener("click", closePageMenu);
    document.addEventListener("click", () => {
      staffExportOpen.value = false;
      chapterToolsOpen.value = null;
    });
    document.addEventListener("contextmenu", (e) => {
      if (!e.target.closest(".pv-fig")) closePageMenu();
    }, true);
    window.addEventListener("scroll", () => {
      closePageMenu();
      chapterToolsOpen.value = null;
    }, true);
    window.addEventListener("resize", closePageMenu);

    // 命名工具：按当前页序重命名为 001 / 002…（只改文件名主体，扩展名保持原样）。
    // 纯前端：本地重算页名 + 记录待重命名的磁盘文件，发布时统一落盘
    function isStaffPageName(name) {
      const dot = String(name || "").lastIndexOf(".");
      const stem = (dot >= 0 ? String(name).slice(0, dot) : String(name || "")).toLowerCase();
      return stem === "staff" || stem.endsWith("staff");
    }

    function startRenameNumeric(ch) {
      if (!window.confirm(`确认把「${ch.title || ch.key}」全部页面按当前页序重命名为 001 / 002 / …？\n\n只改文件名主体，扩展名保持原样；发布时落盘。`)) return;
      const plan = [];
      const seen = new Set();
      let seq = 1;
      const pad3 = (n) => String(n).padStart(3, "0");
      const stemOf = (name) => {
        const dot = String(name).lastIndexOf(".");
        return dot >= 0 ? String(name).slice(0, dot) : String(name);
      };
      for (let i = 0; i < ch.pages.length; i++) {
        const old = ch.pages[i];
        const dot = old.lastIndexOf(".");
        const ext = dot >= 0 ? old.slice(dot) : "";
        const prev = plan.length ? plan[plan.length - 1][1] : null;
        let neu;
        if (isStaffPageName(old)) {
          // staff 页不参与 001/002 编号：跟随前一页的新名称并保留 staff 标识，
          // 例如 001.png 后的 staff 页保持 001staff.png，按文件名排序时正好
          // 落在封面与第 2 页之间，也不会被当成普通页“抹掉身份”。
          const base = prev && !isStaffPageName(prev) ? stemOf(prev) : pad3(seq);
          neu = base + "staff" + ext;
          if (!prev || isStaffPageName(prev)) seq += 1; // staff 在队首/连续时的编号占位
        } else {
          neu = pad3(seq) + ext;
          seq += 1;
        }
        if (seen.has(neu)) { toastMsg(`重命名产生重复文件名：${neu}，已取消`); return; }
        seen.add(neu);
        plan.push([old, neu]);
      }
      plan.forEach(([old, neu]) => {
        if (neu === old) return;
        const m = ch._pageMeta[old];
        if (m) {
          delete ch._pageMeta[old];
          ch._pageMeta[neu] = m; // 本地新图只改名；待重命名的磁盘引用（orig）随条目走
        } else {
          ch._pageMeta[neu] = { blob: null, orig: old };
        }
      });
      ch.pages = plan.map(([, neu]) => neu);
      ch._dirty = true;
      toastMsg("已按页序重命名为 001…（发布时落盘）");
    }

    // ---------------- B站封面（截取第一页 / 自定义上传） ----------------

    async function openBcover(ch) {
      bcover.ch = ch || null;
      bcover.open = true;
      bcover.mode = "first";
      bcover.pos = 50;
      bcover.imgRatio = 0;
      bcover.custom = false;
      bcover.file = null;
      if (bcover.fileUrl) URL.revokeObjectURL(bcover.fileUrl);
      bcover.fileUrl = "";
      if (!comicDir.value.trim() || !ch) return;
      try {
        const r = await api(
          "/api/bcover?dir=" + encodeURIComponent(comicDir.value.trim())
          + "&chapter=" + encodeURIComponent(ch.key)
        );
        bcover.mode = r.mode === "custom" ? "custom" : "first";
        const c = r.crop || [0, 0, 1, 1];
        // 旧版任意框设置：按整页默认读取，保留 mode/自定义状态
        bcover.pos = 50;
        bcover.custom = !!r.custom;
      } catch (e) {
        toastMsg("读取 B站封面设置失败：" + e.message);
      }
    }

    function closeBcover() {
      bcover.open = false;
      bcover.ch = null;
    }

    function bcoverPickFile() {
      if (bcoverFileEl.value) bcoverFileEl.value.click();
    }

    function onBcoverFile(e) {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      if (bcover.fileUrl) URL.revokeObjectURL(bcover.fileUrl);
      bcover.fileUrl = URL.createObjectURL(file);
      bcover.file = file;
      bcover.mode = "custom";
    }

    function bcoverPreset(pos) {
      bcover.pos = Math.max(0, Math.min(100, Number(pos) || 50));
      bcover.mode = "first";
    }

    function onBcoverImgLoad(ev) {
      const img = ev && ev.target;
      if (img && img.naturalWidth > 0) {
        bcover.imgRatio = img.naturalWidth / img.naturalHeight;
      }
    }

    function bcoverTranslateY() {
      const ratio = bcover.imgRatio > 0 ? bcover.imgRatio : 0.7;
      if (ratio <= 1 / 0.56) {
        // 裁剪窗高 = 图宽 × 0.56；图片高 = 图宽 ÷ ratio
        const visibleFrac = 0.56 * ratio;
        const maxMove = 1 - visibleFrac; // 图片比裁剪窗高时可上移的比例
        return "translateY(" + (-maxMove * (bcover.pos / 100) * 100).toFixed(2) + "%)";
      }
      return "translateY(0)";
    }

    async function saveBcover() {
      const ch = bcover.ch;
      if (!ch || !comicDir.value.trim()) return;
      busy.value = true;
      try {
        // B站封面尺寸 600×336：第一页按裁剪窗上下取位换算成归一化裁切范围
        const ratio = bcover.imgRatio > 0 ? bcover.imgRatio : 0.7;
        let crop = [0, 0, 1, 1];
        if (bcover.mode === "first" && ratio <= 1 / 0.56) {
          const hFrac = 0.56 * ratio;
          const yFrac = (1 - hFrac) * (bcover.pos / 100);
          crop = [0, yFrac, 1, hFrac];
        }
        const fd = new FormData();
        fd.append("dir", comicDir.value.trim());
        fd.append("chapter", ch.key);
        fd.append("cover", JSON.stringify({ mode: bcover.mode, crop }));
        if (bcover.file) fd.append("file", bcover.file, "cover.jpg");
        await api("/api/bcover", { method: "POST", body: fd });
        toastMsg("B站封面设置已保存");
        bcover.open = false;
        bcover.ch = null;
        await loadComic();
      } catch (e) {
        toastMsg("保存 B站封面失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // ---------------- staff 页（前端 canvas 渲染：预览==成品同源） ----------------

    async function loadStaffLayout() {
      if (staffLayout) return staffLayout;
      const resp = await fetch("/staff_layout.json");
      if (!resp.ok) throw new Error("staff_layout.json 读取失败");
      staffLayout = await resp.json();
      return staffLayout;
    }

    // 度量法探测系统字体：fonts.check 会把未知家族也判 true（回退也算可用），
    // 必须比宽度——候选家族渲染宽度和 monospace 不同才说明真有这个字体
    function staffFontAvailable(family) {
      try {
        const c = document.createElement("canvas").getContext("2d");
        const s = "茶与金平糖汉化組ABCabc123、之";
        c.font = `72px "${family}", monospace`;
        const wa = c.measureText(s).width;
        c.font = `72px monospace`;
        const wm = c.measureText(s).width;
        return Math.abs(wa - wm) > 0.5;
      } catch (e) {
        return false;
      }
    }

    // 字体三级回退：本地字体文件（FontFace，确定性）→ 系统字体（度量探测）→ 占位
    async function ensureStaffFont(sec) {
      if (sec.__family) return sec.__family;
      const aliases = sec.font_aliases && sec.font_aliases.length ? sec.font_aliases : [sec.font];
      try {
        const face = new FontFace(aliases[0], `url(${sec.font_file})`);
        await face.load();
        document.fonts.add(face);
        sec.__family = aliases[0];
        sec.__source = "local";
        return sec.__family;
      } catch (e) { /* 本地没放字体文件 → 探测系统 */ }
      for (const fam of aliases) {
        if (staffFontAvailable(fam)) {
          sec.__family = fam;
          sec.__source = "system";
          return fam;
        }
      }
      const face = new FontFace(sec.fallback_font, `url(${sec.fallback_file})`);
      await face.load();
      document.fonts.add(face);
      sec.__family = sec.fallback_font;
      sec.__source = "fallback";
      return sec.__family;
    }

    function staffFontSourceTag(sec) {
      return sec.__source === "local" ? "本地字体文件"
        : sec.__source === "system" ? "系统字体" : "开源占位⚠（没找到海宝体）";
    }

    async function loadStaffBase() {
      if (staffBaseImg) return staffBaseImg;
      const layout = await loadStaffLayout();
      staffBaseImg = await new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error("staff 底图加载失败"));
        img.src = layout.base;
      });
      return staffBaseImg;
    }

    // 背景页：默认第 1 页（封面），面板可选任意页；页不够时退回封面
    function staffBgUrl(ch) {
      let index = staffBgIndex.value;
      const pages = ch.pages || [];
      if (index < 0 || index >= pages.length) index = 0;
      return pageUrl(ch, pages[index], index, 0); // staff 背景要原图精度，不用预览缩略图
    }

    async function loadStaffBg(ch) {
      const url = staffBgUrl(ch);
      const hit = staffBgCache[ch.key];
      if (hit && hit.url === url) return hit.img;
      const img = await new Promise((resolve, reject) => {
        const im = new Image();
        im.onload = () => resolve(im);
        im.onerror = () => reject(new Error("背景页加载失败"));
        im.src = url;
      });
      staffBgCache[ch.key] = { url, img };
      return img;
    }

    function drawStaff(canvas, layout, bgImg, baseImg, rowsFamily) {
      const ctx = canvas.getContext("2d");
      const W = bgImg.naturalWidth, H = bgImg.naturalHeight;
      canvas.width = W;
      canvas.height = H;
      ctx.clearRect(0, 0, W, H);
      ctx.drawImage(bgImg, 0, 0); // 背景=第 1 页（封面）整页
      ctx.drawImage(baseImg, 0, 0, W, H); // 固定底图拉伸铺满（整页设计稿）
      const scale = W / layout.design.w;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      // 描边（PSD 外部描边）：先 2 倍宽 strokeText 再 fillText = 外扩 stroke
      const drawText = (txt, x, y, stroke) => {
        if (stroke && stroke.width > 0) {
          ctx.lineJoin = "round";
          ctx.lineWidth = stroke.width * 2 * scale;
          ctx.strokeStyle = stroke.color;
          ctx.strokeText(txt, x, y);
        }
        ctx.fillText(txt, x, y);
      };
      const rows = staffRows.value
        .map((r) => [(r[0] || "").trim(), (r[1] || "").trim()])
        .filter((r) => r[0] || r[1]);
      // 声明已固化底图；职位行围绕设计块中心居中，增删行上下均匀伸缩。
      // 面板里的「大小/左右/上下」是相对这套默认值的覆盖（字号、行距、描边等比缩放）。
      const geom = staffGeometry(layout);
      ctx.fillStyle = layout.rows.color;
      ctx.font = `${geom.sizePx * scale}px "${rowsFamily}"`;
      rows.forEach((r, i) => {
        const y = (geom.centerY + (i - (rows.length - 1) / 2) * geom.lineHeight) * scale;
        drawText(
          r.join(layout.rows.join),
          geom.centerX * scale,
          y,
          geom.strokeWidth > 0 ? { width: geom.strokeWidth, color: layout.rows.stroke.color } : null,
        );
      });
    }

    // 布局默认值 + 面板调整 → 实际绘制几何（设计像素）。预览/导出/生成同源。
    function staffGeometry(layout) {
      const base = layout.rows;
      const scale = Number(staffAdjust.scale) > 0 ? Number(staffAdjust.scale) : 1;
      return {
        scale,
        sizePx: base.size_px * scale,
        lineHeight: base.line_height * scale,
        centerX: layout.center_x + (Number(staffAdjust.dx) || 0),
        centerY: base.block_center_y + (Number(staffAdjust.dy) || 0),
        strokeWidth: (base.stroke && base.stroke.width ? base.stroke.width : 0) * scale,
      };
    }

    // 落盘用的覆盖值：全默认时返回 {}（后端会删掉 manga.json 里的 staff.layout）
    function staffAdjustPayload() {
      const scale = Math.round((Number(staffAdjust.scale) || 1) * 1000) / 1000;
      const dx = Math.round(Number(staffAdjust.dx) || 0);
      const dy = Math.round(Number(staffAdjust.dy) || 0);
      if (scale === 1 && dx === 0 && dy === 0) return {};
      return { scale, dx, dy };
    }

    function applyStaffAdjust(saved) {
      const src = saved && typeof saved === "object" ? saved : {};
      const scale = Number(src.scale);
      const dx = Number(src.dx);
      const dy = Number(src.dy);
      staffAdjust.scale = Number.isFinite(scale) && scale > 0 ? scale : 1;
      staffAdjust.dx = Number.isFinite(dx) ? Math.round(dx) : 0;
      staffAdjust.dy = Number.isFinite(dy) ? Math.round(dy) : 0;
    }

    // 拖动/拖滑块时重绘很频繁：用 rAF 合并，避免每次 mousemove 都重画整页
    let staffRenderRaf = 0;
    function staffRenderSoon() {
      if (staffRenderRaf) return;
      staffRenderRaf = requestAnimationFrame(() => {
        staffRenderRaf = 0;
        renderStaffPreview();
      });
    }

    // 面板控件：大小（%）/ 左右 / 上下（设计像素偏移）
    function setStaffScale(percent) {
      const n = Number(percent);
      if (Number.isFinite(n)) {
        staffAdjust.scale = Math.min(200, Math.max(40, n)) / 100;
        staffRenderSoon();
      }
    }

    function setStaffOffset(axis, value) {
      const n = Number(value);
      if (!Number.isFinite(n) || (axis !== "dx" && axis !== "dy")) return;
      staffAdjust[axis] = Math.min(800, Math.max(-800, Math.round(n)));
      staffRenderSoon();
    }

    function resetStaffAdjust() {
      staffAdjust.scale = 1;
      staffAdjust.dx = 0;
      staffAdjust.dy = 0;
      renderStaffPreview();
    }

    // 预览里直接拖动职位块：屏幕像素 → 设计像素（按画布显示比例换算）
    function staffDragStart(e) {
      const canvas = staffCanvas.value;
      const layout = staffLayout;
      if (!canvas || !layout || !layout.design || e.button !== 0) return;
      const rect = canvas.getBoundingClientRect();
      if (!rect.width) return;
      e.preventDefault();
      staffDrag = {
        x: e.clientX,
        y: e.clientY,
        dx: Number(staffAdjust.dx) || 0,
        dy: Number(staffAdjust.dy) || 0,
        designPerScreen: layout.design.w / rect.width,
      };
      canvas.classList.add("staff-canvas-dragging");
      document.addEventListener("mousemove", staffDragMove);
      document.addEventListener("mouseup", staffDragEnd);
    }

    function staffDragMove(e) {
      if (!staffDrag) return;
      const dx = staffDrag.dx + (e.clientX - staffDrag.x) * staffDrag.designPerScreen;
      const dy = staffDrag.dy + (e.clientY - staffDrag.y) * staffDrag.designPerScreen;
      staffAdjust.dx = Math.min(800, Math.max(-800, Math.round(dx)));
      staffAdjust.dy = Math.min(800, Math.max(-800, Math.round(dy)));
      staffRenderSoon();
    }

    function staffDragEnd() {
      if (!staffDrag) return;
      staffDrag = null;
      const canvas = staffCanvas.value;
      if (canvas) canvas.classList.remove("staff-canvas-dragging");
      document.removeEventListener("mousemove", staffDragMove);
      document.removeEventListener("mouseup", staffDragEnd);
    }

    async function renderStaffPreview() {
      const id = ++staffRenderId;
      staffReady = false;
      if (!staffPanel.open) return;
      const canvas = staffCanvas.value;
      const ch = staffPanel.ch;
      if (!canvas || !ch) return;
      try {
        const layout = await loadStaffLayout();
        const rowsFamily = await ensureStaffFont(layout.rows);
        staffFontStatus.value = `字体：${rowsFamily}（${staffFontSourceTag(layout.rows)}）`;
        const base = await loadStaffBase();
        const bg = await loadStaffBg(ch);
        if (id !== staffRenderId || ch !== staffPanel.ch || canvas !== staffCanvas.value) return;
        drawStaff(canvas, layout, bg, base, rowsFamily);
        staffReady = canvas.width > 0 && canvas.height > 0;
        return staffReady;
      } catch (e) {
        if (id === staffRenderId) toastMsg("staff 预览失败：" + e.message);
      }
    }

    async function openStaff(ch) {
      staffReady = false;
      staffBusy.value = true;
      staffPanel.ch = ch;
      staffPanel.open = true;
      applyStaffAdjust(null); // 先归零：上一章的调整不能串到本章
      try {
        const layout = await loadStaffLayout();
        let saved = null;
        try {
          const r = await api("/api/staff?dir=" + encodeURIComponent(comicDir.value.trim())
            + "&chapter=" + encodeURIComponent(ch.key));
          saved = Array.isArray(r.rows) ? r.rows : null; // 显式保存过空名单也要尊重
          staffBgIndex.value = Number.isFinite(r.bg) && r.bg !== null && r.bg >= 0
            ? r.bg : (layout.bg_default_index || 0);
          applyStaffAdjust(r.layout); // 章节里存过的职位条目位置/大小
        } catch (e) { /* 读取失败时保持空白名单 */ }
        // 不再自动塞“常用职位模版”：默认空白，需要时点「填入常用职位」
        staffRows.value = (saved || []).map(row => [row[0], row[1], row[2] || "", row[3] || "", row[4] || ""]);
        await renderStaffPreview();
      } catch (e) {
        toastMsg("staff 面板打开失败：" + e.message);
      } finally {
        staffBusy.value = false;
      }
    }

    // 加尾页：把内置尾页素材追加到章节末尾（与 staff 页一样落盘到章节目录）
    async function addTailPage(ch) {
      if (!comicDir.value.trim()) { toastMsg("请先加载漫画目录"); return; }
      if (!ch) return;
      busy.value = true;
      try {
        const r = await api("/api/tail", {
          method: "POST", json: true,
          body: JSON.stringify({ dir: comicDir.value.trim(), chapter: ch.key }),
        });
        toastMsg(
          r.added
            ? `已添加尾页（${r.name}，共 ${r.pages} 页）`
            : `章节已有尾页（${r.name}），未重复添加`
        );
        await loadComic();
      } catch (e) {
        toastMsg("加尾页失败：" + e.message);
      } finally {
        busy.value = false;
      }
    }

    // 用户主动填回常用职位模版（图源/修图/翻译/嵌字/校对）
    async function fillStaffTemplate() {
      try {
        const layout = await loadStaffLayout();
        if (staffRows.value.some(row => row[1] || row[2]) &&
            !window.confirm("填入模板会替换当前姓名和空间链接，继续吗？")) return;
        staffRows.value = (layout.default_rows || []).map((row) => [row[0] || "", row[1] || "", ""]);
        renderStaffPreview();
      } catch (e) {
        toastMsg("读取职位模版失败：" + e.message);
      }
    }

    function closeStaff() {
      if (staffBusy.value) return;
      ++staffRenderId;
      staffReady = false;
      cancelAnimationFrame(staffRenderRaf);
      staffRenderRaf = 0;
      stopStaffSearch();
      staffPanel.open = false;
      staffPanel.ch = null;
      staffDragEnd();
    }

    async function saveStaffRows() {
      const ch = staffPanel.ch;
      if (!ch) return;
      staffBusy.value = true;
      try {
        const r = await api("/api/staff", {
          method: "POST", json: true,
          body: JSON.stringify({ dir: comicDir.value.trim(), chapter: ch.key,
            rows: staffRows.value, bg: staffBgIndex.value, layout: staffAdjustPayload() }),
        });
        ch.credits = r.credits || [];
        toastMsg(`已保存名单（${r.rows} 行）`);
      } catch (e) {
        toastMsg("保存名单失败：" + e.message);
      } finally {
        staffBusy.value = false;
      }
    }

    async function renderStaffPage() {
      const canvas = staffCanvas.value;
      const ch = staffPanel.ch;
      if (!canvas || !ch || staffBusy.value) return;
      staffBusy.value = true;
      try {
        staffDragEnd();
        cancelAnimationFrame(staffRenderRaf);
        staffRenderRaf = 0;
        if (!await renderStaffPreview()) return;
        // 无待发布改动时把本地页序一并带给后端（staff 页插回位置才符合所见）；
        // 有改动（含删除/移动）时磁盘页名与本地对不上，跳过页序校验，
        // 让后端按当前磁盘页序插 staff，避免“删了模板页再生成”报页数不一致。
        const clean = !ch._dirty && !Object.keys(ch._pageMeta || {}).length;
        const body = { dir: comicDir.value.trim(), chapter: ch.key,
          rows: staffRows.value, bg: staffBgIndex.value, layout: staffAdjustPayload() };
        const bgName = ch.pages[body.bg];
        const saved = JSON.stringify(body);
        const blob = await new Promise((resolve, reject) =>
          canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("导出失败"))), "image/png"));
        await api("/api/staff", { method: "POST", json: true, body: saved });
        const fd = new FormData();
        fd.append("dir", body.dir);
        fd.append("chapter", ch.key);
        // 无待发布改动时把本地页序带给后端：staff 页插回与所见一致的位置。
        // 有 blob/重命名等改动时磁盘集合与前端不一致，后端会拒绝页序校验，
        // 提示先点「应用页面改动」落盘（生成 staff 本身也需要基于真实文件）。
        if (clean) fd.append("pages", JSON.stringify(ch.pages || []));
        fd.append("file", blob, "staff.png");
        const r = await api("/api/staff/render", { method: "POST", body: fd });
        toastMsg(`已生成 staff 页（第 2 页，共 ${r.pages} 页）`);
        await loadComic();
        const updated = previewChapters.value.find(c => c.key === ch.key);
        if (updated && updated !== ch) {
          staffPanel.ch = updated;
          staffBgIndex.value = Math.max(0, updated.pages.indexOf(bgName));
          await renderStaffPreview();
        }
      } catch (e) {
        toastMsg("staff 生成失败：" + e.message);
      } finally {
        staffBusy.value = false;
      }
    }

    // 背景页码改动的钳制 + 重绘（界面 1-based，内部存 0-based）
    function onStaffBgChange() {
      const ch = staffPanel.ch;
      const total = ch ? (ch.page_count || 1) : 1;
      if (!Number.isFinite(staffBgIndex.value) || staffBgIndex.value < 0) staffBgIndex.value = 0;
      if (staffBgIndex.value > total - 1) staffBgIndex.value = total - 1;
      renderStaffPreview();
    }

    // 章节 ⚙ 工具菜单开关（悬浮按钮，全局唯一，菜单里按章节分行）
    function toggleChapterTools() {
      chapterToolsOpen.value = chapterToolsOpen.value ? null : true;
    }

    // 背景页翻页（▲=上一页 / ▼=下一页）
    function staffBgStep(delta) {
      staffBgPage.value = (Number(staffBgPage.value) || 1) + delta;
      onStaffBgChange();
    }

    // 导出预览成品为图片文件（不落页）：a[download] 存盘
    function exportStaffImage(fmt) {
      const canvas = staffCanvas.value;
      if (!canvas) return;
      if (!staffReady) { toastMsg("预览还没渲染好，先等背景图加载"); return; }
      staffExportOpen.value = false;
      canvas.toBlob((blob) => {
        if (!blob) { toastMsg("导出失败"); return; }
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "staff." + fmt;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 5000);
        toastMsg("已导出 staff." + fmt);
      }, fmt === "jpg" ? "image/jpeg" : "image/png", 0.92);
    }

    // ---------------- Modal 确定 ----------------

    async function modalOk() {
      const m = modal.value;
      if (!m) return;
      if (m.kind === "dict") {
        const rows = m.text.split("\n")
          .map((line) => line.trim())
          .filter(Boolean)
          .map((line) => {
            const i = line.indexOf("=");
            return i > 0 ? [line.slice(0, i).trim(), line.slice(i + 1).trim()] : null;
          })
          .filter(Boolean);
        try {
          await api("/api/dict", { method: "POST", json: true, body: JSON.stringify({ rows }) });
          toastMsg(`词典已保存：${rows.length} 条`);
          modal.value = null;
        } catch (e) {
          toastMsg("词典保存失败：" + e.message);
        }
        return;
      }
      if (m.kind === "paste") {
        const parsed = parseCookies(m.text);
        const keys = Object.keys(parsed);
        if (!keys.length) { toastMsg("没有解析到任何 Cookie（格式：k=v; k2=v2）"); return; }
        const p = config.platforms[m.key].cookies;
        // 小黑盒：整段 Cookie 保存（含登录态与设备标识），不做字段拆分。
        // 从解析结果重建：归一化换行并丢弃 HttpOnly/Path 等非 cookie-pair
        // 标记行，避免带内部换行的粘贴导致请求头 InvalidHeader。
        if (m.key === "xiaoheihe") {
          const only = Object.entries(parsed).map(([k, v]) => `${k}=${v}`).join("; ");
          if (!only) { toastMsg("Cookie 内容为空"); return; }
          p.cookie = only;
          // 顺带解析 heybox_id（可选，便于诊断）
          p.heybox_id = parsed.heybox_id || "";
          toastMsg("已填入小黑盒 Cookie，请保存配置后使用速发");
          modal.value = null;
          return;
        }
        // 可填充的键 = 本平台卡片声明的 Cookie 字段（buvid3/buvid4/b_nut/
        // DedeUserID 等，即使配置里原本没有这些键）+ 配置里已有的键。
        const card = cards.value.find((c) => c.key === m.key);
        const known = new Set(Object.keys(p));
        ((card && card.cookie_fields) || []).forEach((f) => known.add(f.name));
        let filled = 0;
        const unknown = [];
        keys.forEach((k) => {
          if (known.has(k)) { p[k] = parsed[k]; filled++; } else { unknown.push(k); }
        });
        toastMsg(
          `已填 ${filled} 个 Cookie 到 ${m.key}` +
          (unknown.length ? `（忽略未用到的 ${unknown.length} 项）` : "")
        );
        modal.value = null;
      } else if (m.kind === "meta") {
        if (!m.title.trim()) { toastMsg("标题不能为空"); return; }
        importUpload(m.pending, { title: m.title, author: m.author, desc: m.desc });
        modal.value = null;
      } else if (m.kind === "fieldmap") {
        const rows = m.rows
          .filter((r) => r.label || r.field || r.base)
          .map((r) => {
            let source = r.base || "title";
            if (source.endsWith(":")) source = source + (r.param || "");
            return { label: (r.label || "").trim(), field: (r.field || "").trim(), source };
          });
        config.platforms[m.key].settings.field_map = rows;
        toastMsg(`已保存 ${m.key} 的上传表单字段映射：${rows.length} 行`);
        modal.value = null;
        saveConfig();
      } else {
        modal.value = null;
      }
    }

    // ---------------- 启动 ----------------

    async function autoPreview() {
      // ?autopreview：调试/回归用，自动加载示例漫画并打开全文预览
      comicDir.value = "examples/my_comic";
      await loadComic();
      await runPreview("/api/preview", "全文预览失败");
    }

    onMounted(() => {
      applyTheme();
      loadState().then(() => {
        if (new URLSearchParams(location.search).has("autopreview")) autoPreview();
      });
      loadProfiles();
      loadAi();
      connectLog();
      if (nav.value === "history") refreshHistory();
      // 漫画信息变化 → 自动组合各平台发布内容并回填罗马音（本地引擎）。
      // 只联动本次自动生成的罗马音，保留手填和从磁盘读到的值。
      for (const [source, target] of Object.entries(romanSources)) {
        watch(() => metaForm[source], () => {
          if (!filling && generatedNames[target] && generatedNames[target] === metaForm[target]) {
            metaForm[target] = "";
          }
        }, {flush:"sync"});
        watch(() => metaForm[target], () => {
          if (!filling) delete generatedNames[target];
        }, {flush:"sync"});
      }
      watch(metaForm, scheduleCompose, { flush: "sync" });
      watch(logLines, scrollLog);
      watch(logOpen, (v) => { if (v) logNew.value = 0; });
    });

    return {
      advancedKeys, resetPlatform, historyJobs, historyBusy, historyFilter, visibleJobs, historyLabels, refreshHistory, retryItem, resultLabel, downloadDiagnostics, resetAdvanced,
      nav, navItems, version, note, running, busy, cards, config, statuses, expanded,
      profiles, activeProfile, quickProfile, newProfileName,
      loadProfiles, saveProfileAs, saveToActiveProfile, switchProfile, renameProfile, deleteProfile,
      comicDir, summary, metaForm, dragOver, previewText, previewChapters, previewMode,
      pageEditFile, startInsert, startReplace, startDeletePage, onPageEditPicked,
      pageMenu, openPageMenu, closePageMenu,
      menuReplace, menuDelete, menuMoveToFront, menuMoveToLast, menuMoveUp, menuMoveDown, menuMoveToN,
      startRenameNumeric,
      staffPanel, staffRows, staffCanvas, staffBusy, staffExportOpen, previewArticle,
      staffSearch, stopStaffSearch, searchStaff, pickStaff, staffKey,
      staffBgPage, staffBgStep, onStaffBgChange, staffFontStatus,
      staffAdjust, setStaffScale, setStaffOffset, resetStaffAdjust,
      staffDragStart, staffDragMove, staffDragEnd,
      chapterToolsOpen, toggleChapterTools, applyPageEdits,
      openStaff, closeStaff, renderStaffPreview, saveStaffRows, renderStaffPage, exportStaffImage,
      addTailPage,
      bcover, bcoverFileEl, openBcover, closeBcover, bcoverPickFile,
      onBcoverFile, bcoverPreset, onBcoverImgLoad, bcoverTranslateY, saveBcover,
      fillStaffTemplate,
      resetPick, saveMeta, autoSave, dirty, saving, saveStatus, saveError, backupId, restoreMeta,
      logLines, logBox, logOpen, logNew, clearLog, toast, modal, helpOpen, lanAddr,
      publishIssues, looksLikeLoginProblem, checkingPublish, fixAccount,
      theme, themeLabel, themeIcon, cycleTheme,
      aiForm, aiStatus, aiSave, aiTest, dictOpen,
      PLAT_LABELS, pageUrl, META_EXTRA, META_EXTRA_EXTRA, PLATFORM_CONTENT_SCHEMA, platformContent,
      SOURCE_CHOICES, UPLOAD_CHOICES, defaultChoice, setChoice, restoreAuto,
      showAllPlatforms, platformTouched,
      markPlatformTouched, platformDrift, regeneratePlatformContent,
      anyUnconfigured, publishTargetsText, xhSettings,
      quickTargets, quickPlatHint, quickChipTitle, quickWarning, toggleQuickPlatform,
      pubProgress, pubChips, pubPercent, stageLabel,
      progressNum, fmtMb,
      platShort, platStatus, connected, extrasOf, extraLabel, staleAccountsText,
      saveConfig, openSingle, openAccount, toggleExpand, openLogin,
      checkOne, checkAll, pasteCookie, qrLogin, detectProxy, checkExitIp,
      systemProxyUrl, autoProxyText, loadSystemProxy, networkModes, usesProxy,
      browserLogin, browserLoginStop, autoBrowserLogin, setAutoBrowserLogin,
      biliListsOpen, pickBiliList, clearBiliList, createBiliList,
      fieldMapOpen, onSourceChange, pickDir, pickZip, loadComic, onDrop,
      fillRomajiNames, fillRomajiTitle, prefillTouhouSeries,
      previewPlan, previewFull, publish, modalOk,
      schedOpen, sched, openSched, refreshSchedJobs, testSchedConn, createSchedJob,
      schedJobAction, schedStatusBadge, schedAccountsText, schedResultText,
      schedPlatformNames, schedChapterNames, schedPlatformLabel,
    };
  },
}).mount("#app");
