// MD Reader - viewer page logic.
// The host (MDReader.ps1 on Windows, linux/mdreader.py on Linux) sends rendered HTML as messages;
// this file sanitizes it, shows it, and builds the reading aids around it (contents, folder list,
// search, highlighting).
(() => {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';

  // Two hosts speak the same message protocol to this page:
  //   Windows  MDReader.ps1       WebView2    local files at https://mdfile.example/C:/dir/file
  //   Linux    linux/mdreader.py  WebKitGTK   local files at mdr://file/home/me/dir/file
  // Web documents (https://site/notes.md) are downloaded by the host and arrive the same way, marked web: true.
  const webview = window.chrome && window.chrome.webview;
  const webkitHost = !webview && window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.mdr;
  const IS_WINDOWS = !!webview || (!webkitHost && /Windows/.test(navigator.userAgent));
  const post = msg => {
    if (webview) webview.postMessage(msg);
    else if (webkitHost) webkitHost.postMessage(JSON.stringify(msg));
  };

  const errors = [];
  window.addEventListener('error', e => {
    const text = `${e.message} @ ${(e.filename || '').split('/').pop()}:${e.lineno}`;
    errors.push(text);
    post({ type: 'log', text });
  });

  const $ = id => document.getElementById('mdr-' + id);
  const ui = {
    app: $('app'), scroller: $('scroller'), content: $('content'), welcome: $('welcome'),
    docName: $('doc-name'), docMeta: $('doc-meta'), live: $('live'), progress: $('progress'),
    tabToc: $('tab-toc'), tabFiles: $('tab-files'), panelToc: $('panel-toc'), panelFiles: $('panel-files'),
    toc: $('toc'), fileList: $('file-list'), results: $('results'), folderName: $('folder-name'),
    search: $('search'), searchClear: $('search-clear'),
    btnSidebar: $('btn-sidebar'), btnBack: $('btn-back'), btnForward: $('btn-forward'), btnOpen: $('btn-open'),
    btnEdit: $('btn-edit'), btnSmaller: $('btn-smaller'), btnLarger: $('btn-larger'), btnWidth: $('btn-width'),
    btnTheme: $('btn-theme'), themeMenu: $('theme-menu'), btnPrint: $('btn-print'), btnPdf: $('btn-pdf'),
    btnUp: $('btn-up'), btnSort: $('btn-sort'), btnFolder: $('btn-folder'), resizer: $('resizer'),
    btnWeb: $('btn-web'), urlBox: $('url-box'), urlInput: $('url-input'), urlGo: $('url-go'), urlHint: $('url-hint'),
    btnBrowser: $('btn-browser'),
    recent: $('recent'), recentList: $('recent-list'),
    toast: $('toast'), toastText: $('toast-text'), toastAction: $('toast-action'),
  };

  // Display preferences. WebView2 keeps them in localStorage; the Linux host also saves a copy in its
  // settings file and hands it back in the init message, because storage on a custom scheme is not a given.
  const prefStore = {};
  let prefTimer = 0;
  let prefsLoaded = false;   // nothing is sent back until the host's saved copy has arrived
  const prefs = {
    get(key, fallback) {
      if (key in prefStore) return prefStore[key];
      try { const v = localStorage.getItem('mdr.' + key); return v === null ? fallback : JSON.parse(v); } catch { return fallback; }
    },
    set(key, value) {
      prefStore[key] = value;
      try { localStorage.setItem('mdr.' + key, JSON.stringify(value)); } catch { /* storage unavailable */ }
      if (webkitHost && prefsLoaded) {
        clearTimeout(prefTimer);
        prefTimer = setTimeout(() => post({ type: 'pagePrefs', prefs: prefStore }), 300);
      }
    },
  };

  const state = {
    doc: null, baseUrl: '', docUrl: '', localRoot: '', web: false, toastKind: '',
    listing: null, listDir: null,
    history: [], hIndex: -1, pendingIndex: null,
    headings: [], activeToc: -1, scrollRaf: 0,
    query: '', searchSeq: 0, searchTimer: 0, toastTimer: 0, liveTimer: 0,
    editor: 'editor',
  };

  // ------------------------------------------------------------ small helpers

  function h(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  const ICONS = {
    file: ['M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z', 'M14 3v5h5'],
    folder: ['M3 7.5a2 2 0 0 1 2-2h4l2 2.2h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z'],
    copy: ['M10 9h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-8a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2z', 'M5 15V6a2 2 0 0 1 2-2h8'],
    check: ['M5 12.5l4.5 4.5L19 7.5'],
  };
  function icon(paths) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('class', 'ico');
    for (const d of paths) {
      const p = document.createElementNS(SVG_NS, 'path');
      p.setAttribute('d', d);
      svg.appendChild(p);
    }
    return svg;
  }

  // File names are case-insensitive on Windows only; web addresses never are.
  const samePath = (a, b) => !!a && !!b && (IS_WINDOWS && !/^https?:/i.test(a) ? a.toLowerCase() === b.toLowerCase() : a === b);

  function formatDate(iso, long) {
    const d = new Date(iso);
    if (isNaN(d)) return '';
    const now = new Date();
    const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    if (d.toDateString() === now.toDateString()) return long ? `today ${time}` : time;
    const opts = d.getFullYear() === now.getFullYear() ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: 'numeric' };
    const day = d.toLocaleDateString([], opts);
    return long ? `${day}, ${time}` : day;
  }

  // opts.kind 'loading' stays up until the document arrives (or something else replaces it).
  function toast(text, opts = {}) {
    clearTimeout(state.toastTimer);
    state.toastKind = opts.kind || '';
    ui.toastText.textContent = text;
    ui.toast.classList.toggle('error', opts.level === 'error');
    ui.toastAction.hidden = !opts.action;
    if (opts.action) {
      ui.toastAction.textContent = opts.action.label;
      ui.toastAction.onclick = () => { opts.action.run(); ui.toast.hidden = true; };
    }
    ui.toast.hidden = false;
    const ms = opts.kind === 'loading' ? 30000 : opts.action || opts.level === 'error' ? 7000 : 2600;
    state.toastTimer = setTimeout(() => { ui.toast.hidden = true; state.toastKind = ''; }, ms);
  }
  function hideLoading() {
    if (state.toastKind !== 'loading') return;
    clearTimeout(state.toastTimer);
    ui.toast.hidden = true;
    state.toastKind = '';
  }

  function copyText(text) {
    const ta = h('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    if (!ok && navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
    return ok;
  }

  // ------------------------------------------------------------ URLs

  // state.localRoot is the scheme and host the current host serves local files from (sent with each
  // document as fileRoot), so nothing here is tied to one platform.
  const isLocal = u => !!state.localRoot && u.protocol + '//' + u.host === state.localRoot;
  const isWeb = u => (u.protocol === 'http:' || u.protocol === 'https:') && !isLocal(u);
  // Web links MD Reader opens itself instead of handing them to the browser.
  const MD_PATH = /\.(?:md|markdown|mdown|mkd|mdwn|mdx)$/i;
  const isWebMarkdown = u => isWeb(u) && MD_PATH.test(u.pathname);
  const anchorOf = u => { try { return decodeURIComponent(u.hash.slice(1)); } catch { return u.hash.slice(1); } };

  // The server of a Windows share address (/unc/server/share/...), lower-cased; null when the address
  // is not a share; false when it is malformed or a device path (/unc/./..., /unc/?/...).
  function uncServerFromUrl(u) {
    let segs;
    try {
      segs = u.pathname.split('/').filter(Boolean).map(s => decodeURIComponent(s));
    } catch { return false; }
    if (!segs.length || segs[0].toLowerCase() !== 'unc') return null;
    if (segs.length < 3 || /^[.?]/.test(segs[1])) return false;
    return segs[1].toLowerCase();
  }

  // On Windows a document may only reach share paths on the server it was opened from. Reaching any
  // other server would offer that server the user's Windows sign-in, without a click when it is an
  // image. The host program enforces the same rule; this keeps such links from looking clickable.
  function isAllowedLocalUrl(u, base) {
    if (!IS_WINDOWS) return true;
    const server = uncServerFromUrl(u);
    if (server === null) return true;
    if (server === false || !base) return false;
    try {
      const b = new URL(base);
      return isLocal(b) && uncServerFromUrl(b) === server;
    } catch { return false; }
  }

  // An absolute path written into a document (C:\dir\x.png, \\server\share\x.png, /home/me/x.png).
  function localUrl(path) {
    let p = path.replace(/\\/g, '/');
    if (IS_WINDOWS && p.startsWith('//')) {
      const rest = p.replace(/^\/+/, '');
      if (!rest || /^[.?](?:\/|$)/.test(rest)) return null;
      p = '/unc/' + rest;
    }
    if (!p.startsWith('/')) p = '/' + p;
    return state.localRoot + p.split('/').map(s => (/^[A-Za-z]:$/.test(s) ? s : encodeURIComponent(s))).join('/');
  }

  // Resolves a link or image reference from the document. Local files come back under state.localRoot.
  function resolveUrl(raw, base) {
    const v = (raw || '').trim();
    if (!v) return null;
    try {
      let u = null;
      if (/^[A-Za-z]:[\\/]/.test(v) || (IS_WINDOWS && v.startsWith('\\\\'))) {
        const mapped = localUrl(v);
        if (!mapped) return null;
        u = new URL(mapped);
      } else if (/^file:/i.test(v)) {
        if (IS_WINDOWS && /^file:[/\\]{2,}[.?](?:[/\\]|$)/i.test(v)) return null;
        const f = new URL(v);
        let p = decodeURIComponent(f.pathname).replace(/^\/(?=[A-Za-z]:)/, '');
        if (f.host) p = '//' + f.host + p;
        const mapped = localUrl(p);
        if (!mapped) return null;
        u = new URL(mapped);
      } else {
        u = new URL(v, base);
      }
      if (isLocal(u) && !isAllowedLocalUrl(u, base)) return null;
      return u;
    } catch { return null; }
  }

  // Hands a web or mail address to the system's browser or mail program.
  function openExternal(url) {
    let href = '';
    try { href = new URL(url).href; } catch { return; }
    if (SAFE_EXTERNAL_URL.test(href)) post({ type: 'external', url: href });
  }

  const urlPath = u => {
    let p = u.pathname;
    try { p = decodeURIComponent(p); } catch { /* keep as written */ }
    return IS_WINDOWS ? p.toLowerCase() : p;
  };

  // The path a local URL stands for, the way the operating system writes it (for tooltips).
  function displayPath(u) {
    let p = u.pathname;
    try { p = decodeURIComponent(p); } catch { /* keep as written */ }
    if (!IS_WINDOWS) return p;
    return p.replace(/^\/(unc\/)?/, (m, unc) => (unc ? '\\\\' : '')).replace(/\//g, '\\');
  }

  // ------------------------------------------------------------ sanitizer
  // Markdown may contain raw HTML. Everything is rebuilt element by element from an allowlist,
  // so scripts, event handlers, frames, forms and odd URL schemes never reach the live page.
  // A web document (state.web) may point at other web pages but never at files on this computer.

  const KEEP = new Set(('a abbr address article aside b bdi bdo blockquote br caption center cite code col colgroup dd del details dfn div dl dt em ' +
    'figcaption figure footer h1 h2 h3 h4 h5 h6 header hr i img input ins kbd li mark nav ol p pre q rp rt ruby s samp section small span strike ' +
    'strong sub summary sup table tbody td tfoot th thead tr tt u ul var wbr').split(' '));
  const DROP = new Set(('script style iframe frame frameset object embed applet svg math template noscript form select option optgroup textarea ' +
    'button link meta base head title audio video source track canvas map area dialog slot portal xmp plaintext listing').split(' '));
  const GLOBAL_ATTRS = new Set(['id', 'class', 'title', 'lang', 'dir', 'align']);
  const TAG_ATTRS = {
    a: ['name'], img: ['alt'], td: ['colspan', 'rowspan'], th: ['colspan', 'rowspan', 'scope'],
    ol: ['start', 'type', 'reversed'], li: ['value'], details: ['open'], col: ['span'], colgroup: ['span'],
  };
  const DATA_IMAGE = /^data:image\/(?:png|jpe?g|gif|webp|avif|bmp);base64,/i;
  // Web and mail addresses that may be handed to the system: no spaces, quotes or control characters,
  // so nothing that could turn into extra command-line arguments. The host programs check again.
  const SAFE_EXTERNAL_URL = /^(?:https?:\/\/|mailto:)[^\s"<>`\x00-\x1f\x7f]+$/i;
  const ALLOWED_CLASSES = new Set([
    'contains-task-list', 'task-list-item',
    'markdown-alert', 'markdown-alert-title',
    'markdown-alert-note', 'markdown-alert-tip', 'markdown-alert-important', 'markdown-alert-warning', 'markdown-alert-caution',
    'footnotes', 'footnotes-sep', 'footnotes-list', 'footnote-item', 'footnote-ref', 'footnote-backref', 'footnote-back-ref',
    'header-anchor',
  ]);
  const isAllowedClass = c => ALLOWED_CLASSES.has(c) || /^language-[a-z0-9_.+#-]+$/i.test(c);

  function sanitizeInto(src, dst, base) {
    for (const node of src.childNodes) {
      if (node.nodeType === Node.TEXT_NODE) { dst.appendChild(document.createTextNode(node.nodeValue)); continue; }
      if (node.nodeType !== Node.ELEMENT_NODE) continue;
      const tag = node.localName;
      if (DROP.has(tag) || node.namespaceURI !== 'http://www.w3.org/1999/xhtml') continue;
      if (!KEEP.has(tag)) { sanitizeInto(node, dst, base); continue; }   // unknown wrapper: keep its text

      if (tag === 'input') {
        if ((node.getAttribute('type') || '').toLowerCase() !== 'checkbox') continue;
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.checked = node.hasAttribute('checked');
        box.tabIndex = -1;          // read-only, but not greyed out the way a disabled box is
        box.addEventListener('click', e => e.preventDefault());
        dst.appendChild(box);
        continue;
      }

      const out = document.createElement(tag);
      const allowed = TAG_ATTRS[tag] || [];
      for (const attr of node.attributes) {
        const name = attr.name.toLowerCase();
        if (!GLOBAL_ATTRS.has(name) && !allowed.includes(name)) continue;
        let value = attr.value;
        if (name === 'id' && /^mdr-/i.test(value)) continue;
        if (name === 'class') value = value.split(/\s+/).filter(isAllowedClass).join(' ');
        if (value !== '' || name === 'open' || name === 'reversed') out.setAttribute(name, value);
      }

      if (tag === 'a') {
        const raw = (node.getAttribute('href') || '').trim();
        if (raw.startsWith('#')) out.setAttribute('href', raw);
        else if (raw) {
          const u = resolveUrl(raw, base);
          if (u && (isLocal(u) ? !state.web : SAFE_EXTERNAL_URL.test(u.href))) {
            out.setAttribute('href', raw);
            if (!isLocal(u) && !isWebMarkdown(u)) out.classList.add('external');
            if (!out.title) out.title = isLocal(u) ? displayPath(u) : u.href;
          }
        }
      } else if (tag === 'img') {
        const raw = (node.getAttribute('src') || '').trim();
        for (const dim of ['width', 'height']) {
          const v = node.getAttribute(dim);
          if (v && /^\d{1,5}%?$/.test(v)) out.setAttribute(dim, v);
        }
        out.loading = 'lazy';
        if (DATA_IMAGE.test(raw)) out.src = raw;
        else {
          const u = resolveUrl(raw, base);
          if (u && (isLocal(u) ? !state.web : u.protocol === 'https:')) out.src = u.href;
        }
      } else if (tag === 'td' || tag === 'th') {
        const m = /text-align:\s*(left|right|center)/i.exec(node.getAttribute('style') || '');
        if (m) out.style.textAlign = m[1].toLowerCase();
      }

      sanitizeInto(node, out, base);
      dst.appendChild(out);
    }
  }

  // ------------------------------------------------------------ syntax highlighting
  // A small rule-based tokenizer: at each position the first matching rule wins.

  const kw = (words, flags = 'y') => new RegExp('\\b(?:' + words + ')\\b', flags);
  const NUM = /\b(?:0x[\da-fA-F]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?:kb|mb|gb|tb)?\b/iy;
  const DQ = /"(?:\\[\s\S]|[^"\\\n])*"/y;
  const SQ = /'(?:\\[\s\S]|[^'\\\n])*'/y;
  const C_COMMENT = /\/\/.*|\/\*[\s\S]*?\*\//y;

  const BASH = [
    ['comment', /(?<![\w$\\{])#.*/y],
    ['string', /\$?"(?:\\[\s\S]|[^"\\])*"|\$?'[^']*'/y],
    ['variable', /\$(?:\{[^}\n]*\}|[A-Za-z_]\w*|[0-9@#?*!$-])/y],
    ['keyword', /\b(?:if|then|else|elif|fi|for|while|until|do|done|case|esac|in|function|select|return|exit|break|continue|local|export|readonly|declare|unset|shift|source|alias|set|trap|eval|exec)\b(?![\w-])/y],
    ['function', /(?<=(?:^|[|;&(])[ \t]*(?:sudo[ \t]+)?)[A-Za-z_][\w.+-]*(?=[ \t\n;|&)]|$)/my],
    ['param', /(?<=\s)-{1,2}[A-Za-z0-9][\w-]*/y],
    ['number', NUM],
  ];

  const GRAMMARS = {
    powershell: [
      ['comment', /<#[\s\S]*?#>|(?<![\w$])#.*/y],
      ['string', /@"[\s\S]*?\n\s*"@|@'[\s\S]*?\n\s*'@|"(?:`[\s\S]|""|[^"`])*"|'(?:''|[^'])*'/y],
      ['variable', /\$(?:\{[^}\n]+\}|(?:[A-Za-z_]\w*:)?\w+|[$?^])|@[A-Za-z_]\w*\b/y],
      ['type', /\[[A-Za-z_][\w.]*(?:\[[\w., ]*\])*\]/y],
      ['function', /\b[A-Za-z]+-[A-Za-z][A-Za-z0-9]*\b/y],   // Verb-Noun, before keywords so ForEach-Object stays whole
      ['keyword', kw('begin|break|catch|class|continue|data|do|dynamicparam|else|elseif|end|enum|exit|filter|finally|for|foreach|function|hidden|if|in|param|process|return|static|switch|throw|trap|try|until|using|while', 'iy')],
      ['operator', /(?<![\w$)\]])-(?:[ci]?(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch|contains|notcontains|in|notin|replace|split)|join|is|isnot|as|and|or|not|xor|band|bor|bnot|bxor|shl|shr|f)\b/iy],
      ['param', /(?<![\w$)\]])-{1,2}[A-Za-z][\w-]*:?/y],
      ['number', NUM],
    ],
    bash: BASH,
    docker: [['keyword', /^(?:FROM|RUN|CMD|LABEL|EXPOSE|ENV|ADD|COPY|ENTRYPOINT|VOLUME|USER|WORKDIR|ARG|ONBUILD|STOPSIGNAL|HEALTHCHECK|SHELL)\b/imy]].concat(BASH),
    batch: [
      ['comment', /(?<=^[ \t]*@?)(?:rem\b.*|::.*)/imy],
      ['string', /"[^"\n]*"/y],
      ['variable', /%[\w()~]+%|%~?\w+|%\*|![\w]+!/y],
      ['function', /(?<=^[ \t]*):[\w.-]+/my],
      ['keyword', kw('if|else|for|in|do|goto|call|exit|set|setlocal|endlocal|echo|not|exist|defined|errorlevel|equ|neq|lss|leq|gtr|geq|pause|shift|start|cd|chdir|md|mkdir|rd|rmdir|del|copy|xcopy|robocopy|move|ren|type|cls|title', 'iy')],
      ['param', /(?<=\s)\/[A-Za-z?][\w:]*/y],
      ['number', NUM],
    ],
    json: [
      ['comment', C_COMMENT],
      ['property', /"(?:\\.|[^"\\\n])*"(?=\s*:)/y],
      ['string', DQ],
      ['keyword', /\b(?:true|false|null)\b/y],
      ['number', /-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b/y],
    ],
    yaml: [
      ['comment', /(?<=^|\s)#.*/my],
      ['property', /(?<=^[ \t]*(?:-[ \t]+)*)(?:[\w$@.][\w.\-/$@ ]*|"[^"\n]*"|'[^'\n]*')(?=[ \t]*:(?:[ \t]|$))/my],
      ['string', /"(?:\\.|[^"\\\n])*"|'(?:''|[^'\n])*'/y],
      ['keyword', /\b(?:true|false|null|yes|no|on|off)\b(?=[ \t]*(?:#|$))/imy],
      ['variable', /(?<=\s)[&*][\w-]+|!![\w]+/y],
      ['number', /(?<=[:\-\s,[] ?)-?\d+(?:\.\d+)?\b(?=[ \t]*(?:#|$|,|\]|\}))/my],
    ],
    python: [
      ['comment', /#.*/y],
      ['string', /(?<!\w)[rRbBfFuU]{0,2}(?:"""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\[\s\S]|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n])*')/y],
      ['keyword', kw('and|as|assert|async|await|break|class|continue|def|del|elif|else|except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|return|try|while|with|yield|match|case|True|False|None')],
      ['function', /(?<=\b(?:def|class)\s+)[A-Za-z_]\w*/y],
      ['variable', /(?<=^[ \t]*)@[\w.]+/my],
      ['type', kw('print|len|range|str|int|float|list|dict|set|tuple|bool|open|isinstance|enumerate|zip|map|filter|sorted|sum|min|max|abs|any|all|type|super|self|cls')],
      ['number', NUM],
    ],
    javascript: [
      ['comment', C_COMMENT],
      ['string', /"(?:\\[\s\S]|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n])*'|`(?:\\[\s\S]|[^`\\])*`/y],
      ['keyword', kw('abstract|as|async|await|break|case|catch|class|const|continue|debugger|declare|default|delete|do|else|enum|export|extends|finally|for|from|function|get|if|implements|import|in|instanceof|interface|let|new|of|private|protected|public|readonly|return|set|static|super|switch|this|throw|try|type|typeof|var|void|while|with|yield|true|false|null|undefined')],
      ['function', /\b[A-Za-z_$][\w$]*(?=\s*\()/y],
      ['number', NUM],
    ],
    clike: [
      ['comment', C_COMMENT],
      ['keyword', /(?<=^[ \t]*)#[A-Za-z]+/my],
      ['string', /@?"(?:\\[\s\S]|""|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n]){1,2}'/y],
      ['keyword', kw('abstract|as|async|auto|await|base|bool|boolean|break|byte|case|catch|chan|char|class|const|continue|decimal|default|defer|delegate|do|double|else|enum|explicit|extends|extern|false|final|finally|float|fn|for|foreach|func|go|goto|if|impl|implements|import|in|inline|int|interface|internal|is|let|lock|long|match|mod|mut|namespace|new|nil|null|nullptr|object|operator|out|override|package|private|protected|pub|public|readonly|ref|return|sealed|short|signed|sizeof|static|string|struct|super|switch|template|this|throw|throws|trait|true|try|type|typedef|typeof|uint|ulong|union|unsigned|use|using|var|virtual|void|volatile|where|while|yield')],
      ['function', /\b[A-Za-z_]\w*(?=\s*\()/y],
      ['number', NUM],
    ],
    sql: [
      ['comment', /--.*|\/\*[\s\S]*?\*\//y],
      ['string', /N?'(?:''|[^'])*'/y],
      ['variable', /@@?[\w$#]+|\[[^\]\n]+\]/y],
      ['keyword', kw('add|all|alter|and|as|asc|backup|begin|between|by|case|check|column|commit|constraint|create|cross|database|declare|default|delete|desc|distinct|drop|else|end|exec|execute|exists|foreign|from|full|function|go|grant|group|having|if|in|index|inner|insert|into|is|join|key|left|like|limit|not|null|on|or|order|outer|primary|procedure|references|restore|return|returns|revoke|right|rollback|select|set|table|then|top|transaction|trigger|truncate|union|unique|update|use|values|view|when|where|while|with', 'iy')],
      ['function', /\b[A-Za-z_]\w*(?=\()/y],
      ['number', NUM],
    ],
    xml: [
      ['comment', /<!--[\s\S]*?-->/y],
      ['meta', /<!\[CDATA\[[\s\S]*?\]\]>|<![A-Za-z][^>]*>|<\?[\s\S]*?\?>/y],
      ['tag', /<\/?[A-Za-z_][\w:.-]*|\/?>/y],
      ['property', /(?<=\s)[A-Za-z_:@][\w:.-]*(?=\s*=)/y],
      ['string', /"[^"]*"|'[^']*'/y],
    ],
    ini: [
      ['comment', /(?<=^[ \t]*)[;#].*|(?<=\s)#.*/my],
      ['tag', /(?<=^[ \t]*)\[[^\]\n]*\]+/my],
      ['property', /(?<=^[ \t]*)[\w."@][\w.\-"@ \\]*?(?=[ \t]*=)/my],
      ['string', /"(?:\\.|[^"\\\n])*"|'[^'\n]*'/y],
      ['keyword', /\b(?:true|false|on|off|yes|no)\b/iy],
      ['number', NUM],
    ],
    css: [
      ['comment', /\/\*[\s\S]*?\*\//y],
      ['string', /"[^"\n]*"|'[^'\n]*'/y],
      ['keyword', /@[\w-]+|!important/y],
      ['property', /(?<=(?:^|[{;])[ \t]*)[\w-]+(?=\s*:)/my],
      ['number', /#[\da-fA-F]{3,8}\b|-?\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms|deg|fr)?/y],
    ],
    diff: [
      ['meta', /^(?:@@.*|diff .*|index .*|\+\+\+ .*|--- .*)/my],
      ['inserted', /^\+.*/my],
      ['deleted', /^-.*/my],
    ],
  };
  const ALIASES = {
    ps: 'powershell', ps1: 'powershell', pwsh: 'powershell', psm1: 'powershell',
    sh: 'bash', shell: 'bash', zsh: 'bash', console: 'bash', shellsession: 'bash', dockerfile: 'docker',
    bat: 'batch', cmd: 'batch', dos: 'batch',
    jsonc: 'json', json5: 'json', yml: 'yaml', py: 'python',
    js: 'javascript', jsx: 'javascript', ts: 'javascript', tsx: 'javascript', typescript: 'javascript', mjs: 'javascript',
    c: 'clike', cpp: 'clike', 'c++': 'clike', h: 'clike', cs: 'clike', csharp: 'clike', java: 'clike', go: 'clike', rust: 'clike', rs: 'clike', kotlin: 'clike', swift: 'clike', php: 'clike', hcl: 'clike', terraform: 'clike',
    tsql: 'sql', mysql: 'sql', psql: 'sql', pgsql: 'sql',
    html: 'xml', svg: 'xml', xaml: 'xml', xhtml: 'xml',
    toml: 'ini', conf: 'ini', cfg: 'ini', properties: 'ini', reg: 'ini', env: 'ini',
    scss: 'css', less: 'css', patch: 'diff',
  };

  function tokenize(text, rules) {
    const frag = document.createDocumentFragment();
    const n = text.length;
    let i = 0, plain = 0;
    const flush = end => { if (end > plain) frag.appendChild(document.createTextNode(text.slice(plain, end))); };
    while (i < n) {
      const c = text.charCodeAt(i);
      if (c === 32 || c === 10 || c === 13 || c === 9) { i++; continue; }
      let hit = false;
      for (const [type, re] of rules) {
        re.lastIndex = i;
        const m = re.exec(text);
        if (m && m[0].length) {
          flush(i);
          frag.appendChild(h('span', 'tk-' + type, m[0]));
          i += m[0].length;
          plain = i;
          hit = true;
          break;
        }
      }
      if (!hit) {
        // Step over a whole word so rules are never tried from the middle of an identifier.
        if ((c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c === 95) {
          i++;
          while (i < n) {
            const d = text.charCodeAt(i);
            if ((d >= 48 && d <= 57) || (d >= 65 && d <= 90) || (d >= 97 && d <= 122) || d === 95) i++; else break;
          }
        } else i++;
      }
    }
    flush(n);
    return frag;
  }

  function decorateCode(pre) {
    const code = pre.querySelector(':scope > code') || pre;
    const m = /(?:^|\s)language-(\S+)/.exec(code.className || '');
    const lang = m ? m[1].toLowerCase() : '';
    const grammar = GRAMMARS[ALIASES[lang] || lang];
    const text = code.textContent;
    if (grammar && text.length <= 400000) {
      try { code.replaceChildren(tokenize(text, grammar)); } catch (err) { errors.push('highlight ' + lang + ': ' + err.message); }
    }
    const block = h('div', 'code-block');
    const head = h('div', 'code-head');
    if (lang) head.appendChild(h('span', 'code-lang', lang));
    const btn = h('button', 'code-copy');
    btn.type = 'button';
    btn.title = 'Copy';
    btn.appendChild(icon(ICONS.copy));
    btn.addEventListener('click', () => {
      copyText(text.replace(/\n$/, ''));
      btn.replaceChildren(icon(ICONS.check));
      btn.classList.add('done');
      setTimeout(() => { btn.replaceChildren(icon(ICONS.copy)); btn.classList.remove('done'); }, 1400);
    });
    head.appendChild(btn);
    pre.replaceWith(block);
    block.append(head, pre);
  }

  // ------------------------------------------------------------ document

  function buildFrontMatter(text) {
    const box = h('details', 'frontmatter');
    box.open = prefs.get('frontOpen', true);
    box.appendChild(h('summary', '', 'Front matter'));
    const pre = h('pre');
    const code = h('code');
    code.appendChild(tokenize(text, GRAMMARS.yaml));
    pre.appendChild(code);
    box.appendChild(pre);
    box.addEventListener('toggle', () => prefs.set('frontOpen', box.open));
    return box;
  }

  function showDoc(m) {
    const same = state.doc && samePath(state.doc.path, m.path);
    const sc = ui.scroller;
    const prevTop = sc.scrollTop;
    const atBottom = prevTop > 0 && sc.scrollHeight - sc.clientHeight - prevTop < 40;
    const isRefresh = m.refresh && same;
    if (!isRefresh) saveScroll();

    state.web = !!m.web;
    state.baseUrl = m.baseUrl;
    state.docUrl = m.url;
    if (m.fileRoot) state.localRoot = m.fileRoot;
    else if (!state.web) { const root = new URL(m.baseUrl); state.localRoot = root.protocol + '//' + root.host; }
    hideLoading();

    const frag = document.createDocumentFragment();
    const parsed = new DOMParser().parseFromString('<!doctype html><body>' + m.html, 'text/html');
    sanitizeInto(parsed.body, frag, m.baseUrl);
    for (const table of frag.querySelectorAll('table')) {
      const wrap = h('div', 'table-wrap');
      table.replaceWith(wrap);
      wrap.appendChild(table);
    }
    for (const pre of frag.querySelectorAll('pre')) decorateCode(pre);
    if (m.front) frag.prepend(buildFrontMatter(m.front));

    ui.content.replaceChildren(frag);
    ui.content.classList.toggle('code-view', m.kind !== 'markdown');
    ui.content.hidden = false;
    ui.welcome.hidden = true;
    ui.app.classList.remove('no-doc');
    ui.app.classList.toggle('web-doc', state.web);

    state.doc = { path: m.path, name: m.name, dir: m.dir, kind: m.kind };
    buildToc();
    updateHeader(m);

    let restoreTop = 0;
    if (!isRefresh) {
      if (m.nav === 'history' && state.pendingIndex != null) {
        state.hIndex = state.pendingIndex;
        restoreTop = state.history[state.hIndex].top || 0;
      } else if (!state.history[state.hIndex] || !samePath(state.history[state.hIndex].path, m.path)) {
        state.history.splice(state.hIndex + 1);
        state.history.push({ path: m.path, top: 0 });
        state.hIndex = state.history.length - 1;
      }
      state.pendingIndex = null;
      updateNavButtons();
    }

    if (isRefresh) {
      sc.scrollTop = atBottom ? sc.scrollHeight : prevTop;
      pulseLive();
    } else if (m.anchor && scrollToAnchor(m.anchor)) {
      /* positioned on the anchor */
    } else if (m.find) {
      sc.scrollTop = 0;
      markHits(m.find, m.hitIndex);
    } else {
      sc.scrollTop = restoreTop;
    }
    onScroll();

    if (!isRefresh) {
      // A web document has no folder; the list keeps showing the last local one.
      if (!state.query && m.dir) post({ type: 'list', dir: m.dir });
      else renderFileList();
      if (document.activeElement !== ui.search) sc.focus({ preventScroll: true });
    } else renderFileList();
    post({ type: 'rendered', view: 'doc' });
  }

  function updateHeader(m) {
    ui.docName.textContent = m.name;
    ui.docName.title = m.path;
    const parts = [];
    if (m.kind === 'markdown') {
      const words = (ui.content.textContent.match(/\S+/g) || []).length;
      parts.push(`${words.toLocaleString()} words`, `${Math.max(1, Math.round(words / 230))} min read`);
    }
    if (m.web) {
      let site = '';
      try { site = new URL(m.url).host; } catch { /* no site to show */ }
      if (site) parts.push('From ' + site);
    }
    if (m.modified) parts.push('Modified ' + formatDate(m.modified, true));
    ui.docMeta.textContent = parts.join('  \u00b7  ');
    ui.docMeta.title = m.path;
    document.title = m.name + ' - MD Reader';
  }

  function pulseLive() {
    clearTimeout(state.liveTimer);
    ui.live.classList.add('pulse');
    state.liveTimer = setTimeout(() => ui.live.classList.remove('pulse'), 900);
  }

  function scrollToAnchor(id) {
    if (!id) return false;
    let target = null;
    try { target = ui.content.querySelector('#' + CSS.escape(id)) || ui.content.querySelector(`a[name="${CSS.escape(id)}"]`); } catch { target = null; }
    if (!target) {
      // Fall back to a heading whose text slugifies to the same id.
      const want = id.toLowerCase();
      target = state.headings.map(x => x.el).find(el => el.textContent.trim().toLowerCase().replace(/[^\w\- ]/g, '').replace(/ /g, '-') === want) || null;
    }
    if (!target) return false;
    target.scrollIntoView({ block: 'start' });
    return true;
  }

  // ------------------------------------------------------------ contents

  function buildToc() {
    const els = [...ui.content.querySelectorAll('h1, h2, h3, h4')].filter(el => !el.closest('blockquote, .footnotes, details'));
    state.headings = els.map(el => ({ el, level: +el.tagName[1] }));
    state.activeToc = -1;
    const frag = document.createDocumentFragment();
    if (!els.length) {
      frag.appendChild(h('div', 'empty', state.doc && state.doc.kind !== 'markdown' ? 'Contents are available for markdown files.' : 'This document has no headings.'));
    } else {
      const min = Math.min(...state.headings.map(x => x.level));
      state.headings.forEach((x, i) => {
        const item = h('a', 'toc-item', x.el.textContent.trim());
        item.dataset.level = Math.min(3, x.level - min);
        item.dataset.index = i;
        item.title = item.textContent;
        frag.appendChild(item);
      });
    }
    ui.toc.replaceChildren(frag);
  }

  function onScroll() {
    if (state.scrollRaf) return;
    state.scrollRaf = requestAnimationFrame(() => {
      state.scrollRaf = 0;
      const sc = ui.scroller;
      const max = sc.scrollHeight - sc.clientHeight;
      ui.progress.style.width = (max > 0 && !ui.content.hidden ? Math.min(100, (sc.scrollTop / max) * 100) : 0) + '%';
      const line = sc.getBoundingClientRect().top + 80;
      let active = -1;
      for (let i = 0; i < state.headings.length; i++) {
        if (state.headings[i].el.getBoundingClientRect().top <= line) active = i; else break;
      }
      // A short last section can never reach the top of the window; at the very bottom it is the current one.
      if (max > 0 && sc.scrollTop >= max - 2 && state.headings.length) active = state.headings.length - 1;
      if (active === state.activeToc) return;
      const items = ui.toc.children;
      if (items[state.activeToc]) items[state.activeToc].classList.remove('active');
      state.activeToc = active;
      if (items[active] && items[active].classList.contains('toc-item')) {
        items[active].classList.add('active');
        items[active].scrollIntoView({ block: 'nearest' });
      }
    });
  }

  // ------------------------------------------------------------ search hits inside the document

  function clearHits() {
    for (const mk of ui.content.querySelectorAll('mark.mdr-hit')) {
      const parent = mk.parentNode;
      parent.replaceChild(document.createTextNode(mk.textContent), mk);
      parent.normalize();
    }
  }

  function markHits(query, index) {
    clearHits();
    const q = (query || '').toLowerCase();
    if (!q) return 0;
    const walker = document.createTreeWalker(ui.content, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    const marks = [];
    for (const node of nodes) {
      const text = node.nodeValue;
      const lower = text.toLowerCase();
      let pos = lower.indexOf(q);
      if (pos < 0 || lower.length !== text.length) continue;
      const frag = document.createDocumentFragment();
      let last = 0;
      while (pos >= 0) {
        if (pos > last) frag.appendChild(document.createTextNode(text.slice(last, pos)));
        const mk = h('mark', 'mdr-hit', text.slice(pos, pos + q.length));
        frag.appendChild(mk);
        marks.push(mk);
        last = pos + q.length;
        pos = lower.indexOf(q, last);
      }
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
      node.parentNode.replaceChild(frag, node);
    }
    if (marks.length) {
      const target = marks[Math.min(Math.max(index | 0, 0), marks.length - 1)];
      target.classList.add('current');
      target.scrollIntoView({ block: 'center' });
    }
    return marks.length;
  }

  // ------------------------------------------------------------ history

  function saveScroll() {
    const entry = state.history[state.hIndex];
    if (entry) entry.top = ui.scroller.scrollTop;
  }
  function updateNavButtons() {
    ui.btnBack.disabled = state.hIndex <= 0;
    ui.btnForward.disabled = state.hIndex >= state.history.length - 1;
  }
  function go(delta) {
    const i = state.hIndex + delta;
    if (i < 0 || i >= state.history.length) return;
    state.pendingIndex = i;
    post({ type: 'open', path: state.history[i].path, nav: 'history' });
  }

  // ------------------------------------------------------------ files panel

  function selectTab(name, focusSearch) {
    const files = name === 'files';
    ui.tabToc.setAttribute('aria-selected', String(!files));
    ui.tabFiles.setAttribute('aria-selected', String(files));
    ui.panelToc.hidden = files;
    ui.panelFiles.hidden = !files;
    prefs.set('tab', name);
    if (files && focusSearch) { ui.search.focus(); ui.search.select(); }
  }

  function setSidebar(open) {
    ui.app.classList.toggle('no-sidebar', !open);
    ui.btnSidebar.classList.toggle('on', open);
    prefs.set('sidebar', open);
  }

  function renderFileList() {
    const m = state.listing;
    if (!m) return;
    const byDate = prefs.get('sort', 'name') === 'date';
    ui.btnSort.title = byDate ? 'Sorted by date, newest first - click for name' : 'Sorted by name - click for newest first';
    ui.btnSort.classList.toggle('on', byDate);
    const files = m.files.slice().sort(byDate
      ? (a, b) => b.modified.localeCompare(a.modified)
      : (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }));
    const frag = document.createDocumentFragment();
    for (const d of m.dirs) {
      const row = h('div', 'file-row dir');
      row.dataset.dir = d.path;
      row.title = d.path;
      row.append(icon(ICONS.folder), h('span', 'file-name', d.name));
      frag.appendChild(row);
    }
    for (const f of files) {
      const row = h('div', 'file-row');
      if (state.doc && samePath(state.doc.path, f.path)) row.classList.add('current');
      row.dataset.path = f.path;
      row.title = f.path;
      row.append(icon(ICONS.file), h('span', 'file-name', f.name), h('span', 'file-date', formatDate(f.modified, false)));
      frag.appendChild(row);
    }
    if (m.error) frag.appendChild(h('div', 'empty', m.error));
    else if (!m.dirs.length && !files.length) frag.appendChild(h('div', 'empty', 'No markdown files in this folder.'));
    ui.fileList.replaceChildren(frag);
  }

  function showFiles(m) {
    state.listing = m;
    state.listDir = m.dir;
    ui.folderName.textContent = m.name || m.dir;
    ui.folderName.title = m.dir;
    ui.btnUp.disabled = !m.parent;
    renderFileList();
    if (m.reveal) { setSidebar(true); selectTab('files'); }
    post({ type: 'rendered', view: 'files' });
  }

  function highlighted(text, query, className) {
    const el = h('span', className);
    const lower = text.toLowerCase();
    const q = query.toLowerCase();
    let last = 0, pos = lower.indexOf(q);
    while (q && pos >= 0) {
      if (pos > last) el.appendChild(document.createTextNode(text.slice(last, pos)));
      el.appendChild(h('mark', '', text.slice(pos, pos + q.length)));
      last = pos + q.length;
      pos = lower.indexOf(q, last);
    }
    el.appendChild(document.createTextNode(text.slice(last)));
    return el;
  }

  function showResults(m) {
    if (!m) {
      ui.results.hidden = true;
      ui.fileList.hidden = false;
      ui.results.replaceChildren();
      return;
    }
    const frag = document.createDocumentFragment();
    let summary = m.total ? `${m.total.toLocaleString()} match${m.total === 1 ? '' : 'es'} in ${m.hits.length} file${m.hits.length === 1 ? '' : 's'}` : (m.hits.length ? `${m.hits.length} file name match${m.hits.length === 1 ? '' : 'es'}` : `Nothing found for "${m.query}"`);
    if (m.truncated) summary += ' (stopped early - try a narrower folder)';
    frag.appendChild(h('div', 'results-summary', summary));
    for (const hit of m.hits) {
      const group = h('div', 'result-group');
      const head = h('div', 'result-file');
      head.dataset.path = hit.path;
      head.title = hit.path;
      head.append(icon(ICONS.file), highlighted(hit.rel, m.query, 'file-name'));
      if (hit.count) head.appendChild(h('span', 'result-count', String(hit.count)));
      group.appendChild(head);
      for (const line of hit.lines) {
        const row = h('div', 'result-line');
        row.dataset.path = hit.path;
        row.dataset.occ = line.occ;
        row.append(h('span', 'result-n', String(line.n)), highlighted(line.text, m.query, 'result-text'));
        group.appendChild(row);
      }
      frag.appendChild(group);
    }
    ui.results.replaceChildren(frag);
    ui.results.hidden = false;
    ui.fileList.hidden = true;
    ui.results.scrollTop = 0;
  }

  function runSearch() {
    const q = ui.search.value.trim();
    state.query = q;
    ui.searchClear.hidden = !ui.search.value;
    clearTimeout(state.searchTimer);
    if (q.length < 2) { showResults(null); return; }
    if (!state.listDir) { toast('Open a file or folder first.'); return; }
    state.searchTimer = setTimeout(() => {
      post({ type: 'search', id: ++state.searchSeq, dir: state.listDir, query: q });
    }, 260);
  }

  function clearSearch() {
    ui.search.value = '';
    runSearch();
    clearHits();
    if (state.doc && !samePath(state.listDir, state.doc.dir)) post({ type: 'list', dir: state.doc.dir });
  }

  // ------------------------------------------------------------ display preferences

  function applyFont(px) {
    const size = Math.min(24, Math.max(13, px));
    document.documentElement.style.setProperty('--doc-font', size + 'px');
    prefs.set('font', size);
    return size;
  }
  function applyWide(wide) {
    ui.app.classList.toggle('wide', wide);
    ui.btnWidth.classList.toggle('on', wide);
    prefs.set('wide', wide);
  }
  function applySidebarWidth(px) {
    const w = Math.min(560, Math.max(200, Math.round(px)));
    document.documentElement.style.setProperty('--sidebar-w', w + 'px');
    return w;
  }
  // Theme menu. To add a theme: one entry here, a swatch and a html[data-theme] block in viewer.css,
  // the name in theme.js, and the three theme lists in MDReader.ps1.
  const THEMES = [
    { id: 'auto', label: IS_WINDOWS ? 'Match Windows' : 'Match system' },
    { id: 'light', label: 'Light' },
    { id: 'sepia', label: 'Sepia' },
    { id: 'dark', label: 'Dark' },
    { id: 'matrix', label: 'Matrix' },
  ];
  function buildThemeMenu() {
    for (const t of THEMES) {
      const item = h('button', 'menu-item');
      item.type = 'button';
      item.setAttribute('role', 'menuitemradio');
      item.dataset.choice = t.id;
      item.append(h('span', 'swatch swatch-' + t.id), h('span', 'menu-label', t.label), icon(ICONS.check));
      ui.themeMenu.appendChild(item);
    }
  }
  function syncThemeMenu() {
    for (const item of ui.themeMenu.children) item.setAttribute('aria-checked', String(item.dataset.choice === window.__mdrTheme.pref));
  }
  const themeMenuOpen = () => !ui.themeMenu.hidden;
  function openThemeMenu(open, returnFocus) {
    if (open && urlBoxOpen()) openUrlBox(false);
    ui.themeMenu.hidden = !open;
    ui.btnTheme.setAttribute('aria-expanded', String(open));
    ui.btnTheme.classList.toggle('on', open);
    if (open) {
      syncThemeMenu();
      (ui.themeMenu.querySelector('[aria-checked="true"]') || ui.themeMenu.firstElementChild).focus();
    } else if (returnFocus) ui.btnTheme.focus();
  }
  function setTheme(id) {
    window.__mdrTheme.apply(id);
    post({ type: 'pref', theme: id });
    syncThemeMenu();
  }

  // ------------------------------------------------------------ web address box

  const URL_HINT = 'Any web address of a .md file. GitHub file pages work too.';
  // Accepts what people paste or type: a full address, or one without https:// in front.
  function webAddress(text) {
    let v = (text || '').trim();
    if (!v) return null;
    if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) v = 'https://' + v;
    try {
      const u = new URL(v);
      return isWeb(u) && u.hostname ? u : null;
    } catch { return null; }
  }
  const urlBoxOpen = () => !ui.urlBox.hidden;
  function openUrlBox(open, returnFocus) {
    if (open && themeMenuOpen()) openThemeMenu(false);
    ui.urlBox.hidden = !open;
    ui.btnWeb.setAttribute('aria-expanded', String(open));
    ui.btnWeb.classList.toggle('on', open);
    if (open) {
      ui.urlHint.textContent = URL_HINT;
      ui.urlHint.classList.remove('error');
      if (state.web && state.doc) ui.urlInput.value = state.doc.path;
      ui.urlInput.focus();
      ui.urlInput.select();
    } else if (returnFocus) ui.btnWeb.focus();
  }
  function submitUrl() {
    const u = webAddress(ui.urlInput.value);
    if (!u) {
      ui.urlHint.textContent = 'That is not a web address. It should look like https://example.com/readme.md';
      ui.urlHint.classList.add('error');
      ui.urlInput.focus();
      return;
    }
    const anchor = anchorOf(u);
    u.hash = '';
    openUrlBox(false);
    post({ type: 'open', url: u.href, anchor, nav: 'push' });
  }

  // ------------------------------------------------------------ host messages

  function showInit(m) {
    if (m.pagePrefs && typeof m.pagePrefs === 'object') {
      Object.assign(prefStore, m.pagePrefs);
      applyPrefs();
    }
    prefsLoaded = true;
    state.editor = m.editor || 'editor';
    ui.btnEdit.title = `Edit in ${state.editor} (Ctrl+E)`;
    const frag = document.createDocumentFragment();
    for (const r of m.recent || []) {
      if (!r || !r.path) continue;
      const row = h('div', 'recent-item');
      row.dataset.path = r.path;
      row.title = r.path;
      row.append(h('span', 'recent-name', r.name), h('span', 'recent-dir', r.dir));
      frag.appendChild(row);
    }
    ui.recentList.replaceChildren(frag);
    ui.recent.hidden = !(m.recent && m.recent.length);
  }

  function onHostMessage(m) {
    if (!m || typeof m !== 'object') return;
    switch (m.type) {
      case 'init': showInit(m); break;
      case 'doc': showDoc(m); break;
      case 'files': showFiles(m); break;
      case 'searchResults': if (m.id === state.searchSeq && state.query) showResults(m); break;
      case 'notice': {
        state.pendingIndex = null;
        let action = null;
        if (m.path) action = { label: 'Show in folder', run: () => post({ type: 'reveal', path: m.path }) };
        else if (m.url) action = { label: 'Open in browser', run: () => openExternal(m.url) };
        toast(m.text, { level: m.level, action });
        break;
      }
      case 'loading': toast(`Loading ${m.name || m.url}…`, { kind: 'loading' }); break;
    }
  }

  // ------------------------------------------------------------ events

  ui.content.addEventListener('click', e => {
    const a = e.target.closest('a');
    if (!a || !ui.content.contains(a)) return;
    e.preventDefault();
    const raw = a.getAttribute('href');
    if (!raw) return;
    if (raw.startsWith('#')) {
      let id = raw.slice(1);
      try { id = decodeURIComponent(id); } catch { /* keep as written */ }
      scrollToAnchor(id);
      return;
    }
    const u = resolveUrl(raw, state.baseUrl);
    if (!u) return;
    const full = u.href;
    const anchor = anchorOf(u);
    u.hash = '';
    if (isLocal(u)) {
      if (state.web) return;   // the sanitizer already dropped these; never open local files from a web page
      if (urlPath(u) === urlPath(new URL(state.docUrl))) { if (anchor) scrollToAnchor(anchor); return; }
      post({ type: 'open', url: u.href, anchor, nav: 'push' });
    } else if (isWeb(u)) {
      if (state.web) {
        const here = new URL(state.docUrl);
        here.hash = '';
        if (u.href === here.href) { if (anchor) scrollToAnchor(anchor); return; }
      }
      if (isWebMarkdown(u)) post({ type: 'open', url: u.href, anchor, nav: 'push' });
      else openExternal(full);
    } else if (u.protocol === 'mailto:') {
      openExternal(full);
    }
  });
  ui.content.addEventListener('auxclick', e => { if (e.target.closest('a')) e.preventDefault(); });

  ui.toc.addEventListener('click', e => {
    const item = e.target.closest('.toc-item');
    if (!item) return;
    const x = state.headings[+item.dataset.index];
    if (x) x.el.scrollIntoView({ block: 'start', behavior: 'smooth' });
  });

  ui.fileList.addEventListener('click', e => {
    const row = e.target.closest('.file-row');
    if (!row) return;
    if (row.dataset.dir) post({ type: 'list', dir: row.dataset.dir });
    else post({ type: 'open', path: row.dataset.path, nav: 'push' });
  });

  ui.results.addEventListener('click', e => {
    const row = e.target.closest('.result-line, .result-file');
    if (!row) return;
    const occ = row.dataset.occ ? +row.dataset.occ : 0;
    if (state.doc && samePath(state.doc.path, row.dataset.path)) markHits(state.query, occ);
    else post({ type: 'open', path: row.dataset.path, find: state.query, hitIndex: occ, nav: 'push' });
  });

  ui.recentList.addEventListener('click', e => {
    const row = e.target.closest('.recent-item');
    if (row) post({ type: 'open', path: row.dataset.path, nav: 'push' });
  });

  ui.scroller.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('resize', onScroll);

  ui.tabToc.addEventListener('click', () => selectTab('toc'));
  ui.tabFiles.addEventListener('click', () => selectTab('files'));
  ui.btnSidebar.addEventListener('click', () => setSidebar(ui.app.classList.contains('no-sidebar')));
  ui.btnBack.addEventListener('click', () => go(-1));
  ui.btnForward.addEventListener('click', () => go(1));
  ui.btnOpen.addEventListener('click', () => post({ type: 'pick' }));
  ui.btnEdit.addEventListener('click', () => post({ type: 'edit' }));
  ui.btnBrowser.addEventListener('click', () => { if (state.web && state.doc) openExternal(state.doc.path); });
  ui.btnWeb.addEventListener('click', () => openUrlBox(!urlBoxOpen()));
  ui.urlGo.addEventListener('click', submitUrl);
  ui.urlInput.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); submitUrl(); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); openUrlBox(false, true); }
  });
  ui.urlInput.addEventListener('input', () => {
    if (!ui.urlHint.classList.contains('error')) return;
    ui.urlHint.textContent = URL_HINT;
    ui.urlHint.classList.remove('error');
  });
  ui.btnSmaller.addEventListener('click', () => applyFont(prefs.get('font', 16.5) - 1));
  ui.btnLarger.addEventListener('click', () => applyFont(prefs.get('font', 16.5) + 1));
  ui.btnWidth.addEventListener('click', () => applyWide(!ui.app.classList.contains('wide')));
  ui.btnTheme.addEventListener('click', () => openThemeMenu(!themeMenuOpen()));
  ui.themeMenu.addEventListener('click', e => {
    const item = e.target.closest('.menu-item');
    if (!item) return;
    setTheme(item.dataset.choice);
    openThemeMenu(false, true);
  });
  ui.themeMenu.addEventListener('keydown', e => {
    const items = [...ui.themeMenu.children];
    const at = items.indexOf(document.activeElement);
    let next = -1;
    if (e.key === 'ArrowDown') next = (at + 1) % items.length;
    else if (e.key === 'ArrowUp') next = (at - 1 + items.length) % items.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = items.length - 1;
    else if (e.key === 'Tab') { openThemeMenu(false); return; }
    if (next >= 0) { e.preventDefault(); items[next].focus(); }
  });
  document.addEventListener('pointerdown', e => {
    if (themeMenuOpen() && !ui.btnTheme.parentElement.contains(e.target)) openThemeMenu(false);
    if (urlBoxOpen() && !ui.btnWeb.parentElement.contains(e.target)) openUrlBox(false);
  });
  window.addEventListener('blur', () => { if (themeMenuOpen()) openThemeMenu(false); });
  ui.btnPrint.addEventListener('click', () => window.print());
  ui.btnPdf.addEventListener('click', () => post({ type: 'pdf' }));
  ui.btnUp.addEventListener('click', () => { if (state.listing && state.listing.parent) post({ type: 'list', dir: state.listing.parent }); });
  ui.btnSort.addEventListener('click', () => { prefs.set('sort', prefs.get('sort', 'name') === 'date' ? 'name' : 'date'); renderFileList(); });
  ui.btnFolder.addEventListener('click', () => post({ type: 'pickFolder' }));
  ui.search.addEventListener('input', runSearch);
  ui.searchClear.addEventListener('click', () => { clearSearch(); ui.search.focus(); });
  $('welcome-open').addEventListener('click', () => post({ type: 'pick' }));
  $('welcome-folder').addEventListener('click', () => post({ type: 'pickFolder' }));
  $('welcome-web').addEventListener('click', () => openUrlBox(true));

  ui.resizer.addEventListener('pointerdown', e => {
    e.preventDefault();
    ui.resizer.setPointerCapture(e.pointerId);
    ui.app.classList.add('resizing');
    const move = ev => applySidebarWidth(ev.clientX);
    const up = ev => {
      ui.resizer.releasePointerCapture(ev.pointerId);
      ui.resizer.removeEventListener('pointermove', move);
      ui.resizer.removeEventListener('pointerup', up);
      ui.app.classList.remove('resizing');
      prefs.set('sidebarWidth', applySidebarWidth(ev.clientX));
    };
    ui.resizer.addEventListener('pointermove', move);
    ui.resizer.addEventListener('pointerup', up);
  });

  document.addEventListener('keydown', e => {
    const key = e.key.toLowerCase();
    if (e.ctrlKey && !e.altKey) {
      if (key === 'o') { e.preventDefault(); post({ type: 'pick' }); }
      else if (key === 'l' && !e.shiftKey) { e.preventDefault(); openUrlBox(true); }
      else if (key === 'b') { e.preventDefault(); setSidebar(ui.app.classList.contains('no-sidebar')); }
      else if (key === 'e') {
        e.preventDefault();
        if (state.web) toast('A web document cannot be edited here. Use the browser button to see it on its site.');
        else post({ type: 'edit' });
      }
      else if (key === 'f' && e.shiftKey) { e.preventDefault(); setSidebar(true); selectTab('files', true); }
    } else if (e.altKey && key === 'arrowleft') { e.preventDefault(); go(-1); }
    else if (e.altKey && key === 'arrowright') { e.preventDefault(); go(1); }
    else if (key === 'escape') {
      if (urlBoxOpen()) openUrlBox(false, true);
      else if (themeMenuOpen()) openThemeMenu(false, true);
      else if (document.activeElement === ui.search && ui.search.value) clearSearch();
      else clearHits();
    }
  });
  document.addEventListener('mouseup', e => {
    if (e.button === 3) { e.preventDefault(); go(-1); }
    else if (e.button === 4) { e.preventDefault(); go(1); }
  });
  // A file dropped on the window. WebView2 can hand the File objects to its host, which sees their
  // real paths. Elsewhere the drop is left alone: it becomes a file:// navigation the host intercepts.
  // A link dragged in from a browser always takes that route: an http(s) navigation the host opens.
  if (webview && webview.postMessageWithAdditionalObjects) {
    document.addEventListener('dragover', e => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) e.preventDefault(); });
    document.addEventListener('drop', e => {
      const files = e.dataTransfer && e.dataTransfer.files;
      if (!files || !files.length) return;
      e.preventDefault();
      webview.postMessageWithAdditionalObjects({ type: 'drop' }, files);
    });
  }

  // ------------------------------------------------------------ start

  function applyPrefs() {
    applyFont(prefs.get('font', 16.5));
    applyWide(prefs.get('wide', false));
    applySidebarWidth(prefs.get('sidebarWidth', 290));
    setSidebar(prefs.get('sidebar', true));
    selectTab(prefs.get('tab', 'toc'));
  }
  applyPrefs();
  buildThemeMenu();
  ui.app.classList.add('no-doc');
  ui.toc.appendChild(h('div', 'empty', 'Headings of the open document appear here.'));
  ui.fileList.appendChild(h('div', 'empty', 'Open a file or choose a folder to list its markdown files here.'));
  ui.btnUp.disabled = true;

  // True when the content security policy stops an injected inline script from running.
  function cspBlocksInlineScript() {
    window.__mdrProbe = 0;
    const s = document.createElement('script');
    s.textContent = 'window.__mdrProbe = 1;';
    document.head.appendChild(s);
    s.remove();
    return window.__mdrProbe !== 1;
  }

  // Used by the self-test hooks in both hosts to check a render without a person looking at it.
  window.__mdrDebug = () => ({
    errors,
    host: webview ? 'webview2' : webkitHost ? 'webkitgtk' : 'none',
    cspActive: cspBlocksInlineScript(),
    localRoot: state.localRoot,
    web: state.web,
    docUrl: state.docUrl,
    toast: ui.toast.hidden ? null : ui.toastText.textContent,
    urlBox: urlBoxOpen() ? { value: ui.urlInput.value, hint: ui.urlHint.textContent } : null,
    view: ui.welcome.hidden ? 'doc' : 'welcome',
    name: ui.docName.textContent,
    meta: ui.docMeta.textContent,
    theme: document.documentElement.dataset.theme,
    themePref: window.__mdrTheme.pref,
    themeMenu: themeMenuOpen() ? [...ui.themeMenu.children].map(i => i.textContent + (i.getAttribute('aria-checked') === 'true' ? ' *' : '')) : null,
    headings: ui.content.querySelectorAll('h1,h2,h3,h4,h5,h6').length,
    toc: ui.toc.querySelectorAll('.toc-item').length,
    activeToc: state.activeToc,
    codeBlocks: ui.content.querySelectorAll('.code-block').length,
    tokens: ui.content.querySelectorAll('span[class^="tk-"]').length,
    tables: ui.content.querySelectorAll('table').length,
    checkboxes: ui.content.querySelectorAll('input[type=checkbox]').length,
    links: [...ui.content.querySelectorAll('a')].map(a => a.getAttribute('href')),
    images: [...ui.content.querySelectorAll('img')].map(i => ({ src: i.getAttribute('src'), loaded: i.complete && i.naturalWidth > 0 })),
    unsafe: ui.content.querySelectorAll('script,iframe,style,form,object,embed,[onclick],[onerror],[onload],[style*="url"]').length,
    xssRan: !!window.__xss,
    frontMatter: !!ui.content.querySelector('.frontmatter'),
    listDir: state.listDir,
    files: state.listing ? state.listing.files.map(f => f.name) : null,
    dirs: state.listing ? state.listing.dirs.map(d => d.name) : null,
    results: ui.results.hidden ? null : {
      summary: (ui.results.querySelector('.results-summary') || {}).textContent,
      files: ui.results.querySelectorAll('.result-file').length,
      lines: ui.results.querySelectorAll('.result-line').length,
    },
    marks: ui.content.querySelectorAll('mark.mdr-hit').length,
    scrollTop: Math.round(ui.scroller.scrollTop),
    history: state.history.map(x => x.path),
    hIndex: state.hIndex,
    recent: ui.recentList.children.length,
  });

  const receive = m => {
    try { onHostMessage(m); } catch (err) {
      errors.push('message ' + (m && m.type) + ': ' + err.message);
      post({ type: 'log', text: 'message ' + (m && m.type) + ': ' + (err.stack || err.message) });
    }
  };
  if (webview) webview.addEventListener('message', e => receive(e.data));
  else if (webkitHost) window.__mdrReceive = receive;   // the Linux host calls this directly
  if (webview || webkitHost) post({ type: 'ready' });
})();
