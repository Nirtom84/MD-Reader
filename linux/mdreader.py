#!/usr/bin/env python3
"""MD Reader for Linux.

Shows the same viewer page as the Windows version (../app) in a GTK window with WebKitGTK, and
converts markdown with markdown-it-py. Nothing listens on the network: the page and this program
talk only through WebKit script messages, and the mdr:// addresses below never leave this process.
Web documents are downloaded here (no cookies, nothing stored) and shown like local files.

    mdreader notes/readme.md                   open a file
    mdreader notes                             browse a folder
    mdreader https://example.com/readme.md     open a web document
    mdreader --self-test                       check that everything works on this computer
"""

import argparse
import codecs
import html
import json
import os
import re
import shutil
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, unquote, unquote_to_bytes, urlsplit

VERSION = '1.2.0'
HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent / 'app'
CONFIG_DIR = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'mdreader'
CACHE_DIR = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'mdreader'
SETTINGS_FILE = CONFIG_DIR / 'settings.json'
LOG_FILE = CONFIG_DIR / 'mdreader.log'

SCHEME = 'mdr'
APP_ROOT = 'mdr://app'      # serves ../app (the viewer page itself)
FILE_ROOT = 'mdr://file'    # serves images that sit next to the open document

MARKDOWN_EXTS = {'.md', '.markdown', '.mdown', '.mkd', '.mdwn', '.mdx'}
# Other text files open as a highlighted code view instead of being parsed as markdown.
CODE_EXTS = {
    '.txt': '', '.text': '', '.log': '', '.csv': '',
    '.ps1': 'powershell', '.psm1': 'powershell', '.psd1': 'powershell',
    '.bat': 'batch', '.cmd': 'batch', '.sh': 'bash', '.bash': 'bash', '.zsh': 'bash',
    '.json': 'json', '.yml': 'yaml', '.yaml': 'yaml', '.xml': 'xml', '.config': 'xml', '.html': 'xml', '.htm': 'xml',
    '.ini': 'ini', '.toml': 'ini', '.conf': 'ini', '.cfg': 'ini', '.reg': 'ini', '.desktop': 'ini', '.service': 'ini',
    '.py': 'python', '.js': 'javascript', '.ts': 'javascript', '.cs': 'csharp', '.sql': 'sql', '.css': 'css',
}
APP_FILES = {
    'viewer.html': 'text/html; charset=utf-8',
    'viewer.css': 'text/css; charset=utf-8',
    'viewer.js': 'text/javascript; charset=utf-8',
    'theme.js': 'text/javascript; charset=utf-8',
}
IMAGE_TYPES = {
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp',
    '.svg': 'image/svg+xml', '.bmp': 'image/bmp', '.ico': 'image/x-icon', '.avif': 'image/avif',
}
# The page may run only MD Reader's own scripts and styles. Markdown can carry raw HTML, so this is
# the backstop behind the sanitizer in viewer.js: injected scripts and inline handlers never run.
# mdr: is safe to allow as a whole because this program answers every mdr:// request itself, and
# hands out only the four viewer files and image files.
CSP = ("default-src 'none'; script-src mdr:; style-src mdr:; img-src mdr: https: data:; "
       "base-uri 'none'; form-action 'none'")

THEMES = ('auto', 'light', 'sepia', 'dark', 'matrix')
PAGE_PREFS = ('font', 'wide', 'sidebar', 'sidebarWidth', 'tab', 'sort', 'frontOpen')
MAX_FILE_BYTES = 8 * 1024 * 1024         # largest document, from disk or the web
MAX_IMAGE_BYTES = 64 * 1024 * 1024       # largest image read from disk
WEB_TIMEOUT = 20
WEB_ACCEPT = 'text/markdown, text/x-markdown;q=0.9, text/plain;q=0.8, */*;q=0.5'
# Web and mail addresses that may be handed to the desktop: no spaces, quotes or control characters,
# so nothing that could turn into extra command-line arguments.
EXTERNAL_URL_RX = re.compile(r'\A(?:https?://|mailto:)[^\s"<>`\x00-\x1f\x7f]+\Z', re.I)

_echo_log = False


# ------------------------------------------------------------------ utilities

def log(message):
    line = '{}  {}\n'.format(datetime.now().strftime('%Y-%m-%d %H:%M:%S'), message)
    if _echo_log:
        sys.stderr.write('  log: ' + str(message) + '\n')
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1024 * 1024:
            LOG_FILE.unlink()
        with open(LOG_FILE, 'a', encoding='utf-8', errors='replace') as f:
            f.write(line)
    except OSError:
        pass


def read_settings():
    s = {'theme': 'auto', 'editor': '', 'recent': [], 'window': None, 'pagePrefs': {}, 'safeRendering': False}
    try:
        with open(SETTINGS_FILE, encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            s.update(data)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as ex:
        log('settings unreadable: {}'.format(ex))
    return s


def save_settings(settings):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix('.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(settings, f, indent=2)
        os.replace(tmp, SETTINGS_FILE)
    except OSError as ex:
        log('settings not saved: {}'.format(ex))


def read_regular_bytes(path, max_bytes=MAX_FILE_BYTES, head=None):
    """The bytes of a regular file, or None when it is anything else (a FIFO, a device, a folder,
    missing) or larger than max_bytes. With head, only that many leading bytes are read and the size
    does not matter. Never blocks: a FIFO with nobody writing to it would otherwise hang the window."""
    # Check the type before opening: opening some devices has side effects. fstat below re-checks the
    # descriptor in case the path was swapped in between.
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
    except OSError:
        return None
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (head is None and st.st_size > max_bytes):
            os.close(fd)
            return None
        f = os.fdopen(fd, 'rb')
    except OSError:
        os.close(fd)
        return None
    try:
        with f:
            data = f.read(max_bytes + 1 if head is None else head)
    except OSError:
        return None
    if head is None and len(data) > max_bytes:
        return None
    return data


def decode_text(data, charset=None):
    """A byte order mark wins, then the character set a web server named, then UTF-8 with a Windows fallback."""
    if data.startswith(b'\xef\xbb\xbf'):
        return data[3:].decode('utf-8', 'replace')
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16', 'replace')
    if charset:
        try:
            if codecs.lookup(charset.strip('"\' ')).name != 'utf-8':
                return data.decode(charset.strip('"\' '), 'replace')
        except LookupError:
            pass
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return data.decode('cp1252', 'replace')   # most likely an old Windows text file


def read_text_file(path):
    data = read_regular_bytes(path)
    if data is None:
        raise OSError('not a readable regular file within the size limit: ' + str(path))
    return decode_text(data)


def bytes_look_like_text(head):
    return head.startswith((b'\xff\xfe', b'\xfe\xff')) or b'\0' not in head


def looks_like_text(path):
    head = read_regular_bytes(path, head=4096)
    return head is not None and bytes_look_like_text(head)


def iso_time(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'


# Local path <-> mdr://file/home/me/dir/file
def file_url(path, as_dir=False):
    url = FILE_ROOT + quote(os.fsencode(path), safe='/')
    if as_dir and not url.endswith('/'):
        url += '/'
    return url


def path_from_url(url):
    if not isinstance(url, str) or not url.startswith(FILE_ROOT + '/'):
        return None
    raw = url[len(FILE_ROOT):].split('#', 1)[0].split('?', 1)[0]
    segs = []
    for part in raw.split('/'):
        if not part:
            continue
        seg = os.fsdecode(unquote_to_bytes(part))
        if seg == '..' or '/' in seg or '\0' in seg:
            return None
        if seg != '.':
            segs.append(seg)
    return '/' + '/'.join(segs)


def app_page(data):
    """viewer.html with the content security policy added (WebView2 gets it as a response header)."""
    meta = b'<meta http-equiv="Content-Security-Policy" content="' + CSP.encode('ascii') + b'">'
    marker = b'<meta charset="utf-8">'
    if marker not in data:
        raise ValueError('viewer.html has no charset line to anchor the content security policy to')
    return data.replace(marker, marker + b'\n' + meta, 1)


def read_resource(uri):
    """Everything the page can load from this program: (bytes, mime type), or None for 'not found'."""
    if uri.startswith(APP_ROOT + '/'):
        name = uri[len(APP_ROOT) + 1:].split('#', 1)[0].split('?', 1)[0]
        mime = APP_FILES.get(name)
        if not mime:
            return None
        data = (APP_DIR / name).read_bytes()
        if name == 'viewer.html':
            data = app_page(data)
        return data, mime
    path = path_from_url(uri)
    if path:
        mime = IMAGE_TYPES.get(os.path.splitext(path)[1].lower())
        if mime:
            data = read_regular_bytes(path, MAX_IMAGE_BYTES)
            if data is not None:
                return data, mime
    return None


# ------------------------------------------------------------------ markdown

FRONT_RX = re.compile(r'\A---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)', re.S)
ALERT_RX = re.compile(r'\A\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*(?:\n|\Z)', re.I)
TASK_RX = re.compile(r'\A\[([ xX])\][ \t]')
AUTOLINK_RX = re.compile(r'(?<![\w/@.:-])(?:https?://|ftp://|www\.)[^\s<>"`]+', re.I)

_markdown = None


def github_slug(text):
    """The id GitHub gives a heading: lower case, punctuation dropped, spaces to hyphens."""
    return re.sub(r'[^\w\- ]', '', text.strip().lower()).replace(' ', '-')


def _plain_text(inline):
    out = []
    for child in inline.children or []:
        if child.type in ('text', 'code_inline', 'text_special'):
            out.append(child.content)
        elif child.type in ('softbreak', 'hardbreak'):
            out.append(' ')
        elif child.type == 'image':
            out.append(_plain_text(child))
    return ''.join(out)


def _trim_url(url):
    while url:
        if url[-1] in '.,;:!?*_~\'':
            url = url[:-1]
        elif url[-1] == ')' and url.count(')') > url.count('('):
            url = url[:-1]
        else:
            break
    return url


class Markdown:
    """markdown-it-py set up to match the GitHub-flavoured set the Windows version gets from Markdig.

    Deliberately no math, sub/superscript or "smart" typography: in sysadmin notes a stray $ or ^
    is far more likely to be literal than markup. Bare web addresses become links only when they
    start with http://, https://, ftp:// or www. - so "readme.md" and "fw01.example.com" stay text.
    """

    def __init__(self):
        from markdown_it import MarkdownIt
        from markdown_it.token import Token
        self.Token = Token
        md = MarkdownIt('commonmark', {'html': True})
        md.enable(['table', 'strikethrough'])
        self.has_footnotes = False
        try:
            from mdit_py_plugins.footnote import footnote_plugin
            md.use(footnote_plugin)
            self.has_footnotes = True
        except Exception as ex:   # optional package
            log('footnotes unavailable: {}'.format(ex))
        md.core.ruler.after('block', 'mdr_alerts', self._alerts)
        md.core.ruler.push('mdr_tasks', self._task_lists)
        md.core.ruler.push('mdr_autolinks', self._autolinks)
        md.core.ruler.push('mdr_heading_ids', self._heading_ids)
        self.md = md

    def render(self, text):
        """Returns (html, front matter text or None)."""
        if text.startswith('\ufeff'):
            text = text[1:]
        front = None
        m = FRONT_RX.match(text)
        if m:
            front = m.group(1)
            text = text[m.end():]
        return self.md.render(text), front

    def _token(self, kind, tag, nesting, level=0, content=''):
        tok = self.Token(kind, tag, nesting)
        tok.level = level
        tok.content = content
        return tok

    # > [!NOTE] blocks become <div class="markdown-alert markdown-alert-note"> with a title line.
    def _alerts(self, state):
        tokens = state.tokens
        i = 0
        while i + 2 < len(tokens):
            tok = tokens[i]
            i += 1
            if tok.type != 'blockquote_open' or tokens[i].type != 'paragraph_open' or tokens[i + 1].type != 'inline':
                continue
            m = ALERT_RX.match(tokens[i + 1].content)
            if not m:
                continue
            close = next((t for t in tokens[i:] if t.type == 'blockquote_close' and t.level == tok.level), None)
            if close is None:
                continue
            kind = m.group(1).lower()
            tok.tag = close.tag = 'div'
            tok.attrJoin('class', 'markdown-alert markdown-alert-' + kind)
            title_open = self._token('paragraph_open', 'p', 1, tok.level + 1)
            title_open.block = True
            title_open.attrSet('class', 'markdown-alert-title')
            title_text = self._token('inline', '', 0, tok.level + 2, kind.capitalize())
            title_text.block = True
            title_text.children = []
            title_close = self._token('paragraph_close', 'p', -1, tok.level + 1)
            title_close.block = True
            title = [title_open, title_text, title_close]
            rest = tokens[i + 1].content[m.end():]
            if rest.strip():
                tokens[i + 1].content = rest
                tokens[i:i] = title
            else:
                tokens[i:i + 3] = title   # the marker was the whole first paragraph

    # "- [ ] item" and "- [x] item" become read-only checkboxes.
    def _task_lists(self, state):
        tokens = state.tokens
        for i in range(2, len(tokens)):
            tok = tokens[i]
            if tok.type != 'inline' or tokens[i - 1].type != 'paragraph_open' or tokens[i - 2].type != 'list_item_open':
                continue
            kids = tok.children or []
            if not kids or kids[0].type != 'text':
                continue
            m = TASK_RX.match(kids[0].content)
            if not m:
                continue
            kids[0].content = kids[0].content[m.end():]
            checked = ' checked' if m.group(1) != ' ' else ''
            kids.insert(0, self._token('html_inline', '', 0, kids[0].level, '<input type="checkbox" disabled' + checked + '> '))
            item = tokens[i - 2]
            item.attrJoin('class', 'task-list-item')
            for j in range(i - 3, -1, -1):
                if tokens[j].level == item.level - 1 and tokens[j].type in ('bullet_list_open', 'ordered_list_open'):
                    if 'contains-task-list' not in (tokens[j].attrGet('class') or ''):
                        tokens[j].attrJoin('class', 'contains-task-list')
                    break

    def _autolinks(self, state):
        for tok in state.tokens:
            if tok.type != 'inline' or not tok.children:
                continue
            out, depth, changed = [], 0, False
            for child in tok.children:
                if child.type == 'link_open':
                    depth += 1
                elif child.type == 'link_close':
                    depth -= 1
                elif child.type == 'html_inline':
                    if re.match(r'<a[\s>]', child.content, re.I):
                        depth += 1
                    elif re.match(r'</a\s*>', child.content, re.I):
                        depth -= 1
                if child.type != 'text' or depth > 0:
                    out.append(child)
                    continue
                text, pos = child.content, 0
                for m in AUTOLINK_RX.finditer(text):
                    url = _trim_url(m.group(0))
                    if len(url) < 8 or m.start() < pos:
                        continue
                    if m.start() > pos:
                        out.append(self._token('text', '', 0, child.level, text[pos:m.start()]))
                    link = self._token('link_open', 'a', 1, child.level)
                    link.attrSet('href', url if '://' in url else 'http://' + url)
                    out.append(link)
                    out.append(self._token('text', '', 0, child.level + 1, url))
                    out.append(self._token('link_close', 'a', -1, child.level))
                    pos = m.start() + len(url)
                if pos == 0:
                    out.append(child)
                    continue
                if pos < len(text):
                    out.append(self._token('text', '', 0, child.level, text[pos:]))
                changed = True
            if changed:
                tok.children = out

    def _heading_ids(self, state):
        seen = {}
        tokens = state.tokens
        for i, tok in enumerate(tokens):
            if tok.type != 'heading_open' or i + 1 >= len(tokens) or tok.attrGet('id'):
                continue
            slug = github_slug(_plain_text(tokens[i + 1])) or 'section'
            n = seen.get(slug, 0)
            seen[slug] = n + 1
            tok.attrSet('id', slug if n == 0 else '{}-{}'.format(slug, n))


def markdown():
    global _markdown
    if _markdown is None:
        _markdown = Markdown()
    return _markdown


def convert_text(text, ext, as_markdown=None):
    if as_markdown or (as_markdown is None and ext in MARKDOWN_EXTS):
        body, front = markdown().render(text)
        return {'kind': 'markdown', 'html': body, 'front': front}
    lang = CODE_EXTS.get(ext, '')
    cls = ' class="language-{}"'.format(lang) if lang else ''
    return {'kind': 'code', 'html': '<pre><code{}>{}</code></pre>'.format(cls, html.escape(text, quote=False)), 'front': None}


def convert_document(path):
    return convert_text(read_text_file(path), os.path.splitext(path)[1].lower())


# ------------------------------------------------------------------ web documents
# The page cannot fetch anything itself (its content security policy allows no connections), so web
# documents are downloaded here, on a worker thread, and handed over like a local file marked
# web: true. They are never watched for changes; F5 downloads them again.

HTML_PAGE_RX = re.compile(r'\A\s*(?:<!--.*?-->\s*)*<(?:!doctype\s+html|html[\s>]|head[\s>])', re.I | re.S)


class WebError(Exception):
    """A download that failed, worded for the person reading. offer_browser adds an "Open in browser" button."""

    def __init__(self, message, offer_browser=False):
        super().__init__(message)
        self.offer_browser = offer_browser


def is_web_address(text):
    return isinstance(text, str) and re.match(r'https?://[^/\s]', text, re.I) is not None


def web_site(url):
    try:
        return urlsplit(url).netloc.rsplit('@', 1)[-1]
    except ValueError:
        return ''


def web_name(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    last = parts.path.rstrip('/').rsplit('/', 1)[-1]
    return unquote(last) if last else web_site(url)


def fetch_address(url):
    """A GitHub file page is HTML; the same file as plain text is on raw.githubusercontent.com."""
    m = re.match(r'https://github\.com/([^/?#]+)/([^/?#]+)/blob/([^?#]+)', url)
    return 'https://raw.githubusercontent.com/{}/{}/{}'.format(*m.groups()) if m else url


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows at most 5 redirects, only to http(s), and never from https down to plain http."""
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url).scheme.lower(), urlsplit(newurl).scheme.lower()
        if new not in ('http', 'https') or (old == 'https' and new == 'http'):
            raise WebError('{} redirected to an address MD Reader will not follow: {}'.format(web_site(req.full_url), newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _web_opener(host):
    # Built by hand rather than with build_opener() so there are no file:, ftp: or data: handlers,
    # and no cookie handling at all. A proxy from the environment is used, except for this computer.
    host = (host or '').lower()
    loopback = host in ('localhost', '::1') or host.startswith('127.')
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.ProxyHandler({} if loopback else None), urllib.request.UnknownHandler(), urllib.request.HTTPHandler(),
                    urllib.request.HTTPSHandler(context=ssl.create_default_context()), _Redirects(),
                    urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


def _reason(error):
    return str(getattr(error, 'strerror', None) or getattr(error, 'reason', None) or error)


def fetch_web(url, timeout=WEB_TIMEOUT):
    """Downloads a web document: (final address, bytes, charset, Last-Modified). Raises WebError."""
    site = web_site(url)
    req = urllib.request.Request(fetch_address(url), headers={'User-Agent': 'MDReader/' + VERSION, 'Accept': WEB_ACCEPT})
    late = WebError('{} did not answer within {} seconds.'.format(site, timeout))
    try:
        with _web_opener(urlsplit(req.full_url).hostname).open(req, timeout=timeout) as resp:
            data = resp.read(MAX_FILE_BYTES + 1)
            final = resp.geturl()
            charset = resp.headers.get_content_charset()
            modified = resp.headers.get('Last-Modified') or ''
    except WebError:
        raise
    except urllib.error.HTTPError as ex:
        if 300 <= ex.code < 400:
            raise WebError('{} redirected too many times.'.format(site))
        raise WebError('{} answered {} {}.'.format(site, ex.code, ex.reason))
    except urllib.error.URLError as ex:
        if isinstance(ex.reason, socket.timeout):
            raise late
        raise WebError('Could not load from {}: {}.'.format(site, _reason(ex.reason).rstrip('.')))
    except socket.timeout:
        raise late
    except Exception as ex:
        raise WebError('Could not load from {}: {}.'.format(site, _reason(ex).rstrip('.')))
    if len(data) > MAX_FILE_BYTES:
        raise WebError('That document is larger than 8 MB - too large to render.')
    return final, data, charset, modified


def http_date_iso(value):
    try:
        moment = parsedate_to_datetime(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    except (TypeError, ValueError, IndexError):
        return ''


def web_document(url, final, data, charset=None, modified=''):
    """The fields of a 'doc' message for a downloaded document. Raises WebError for things that are not text."""
    if not bytes_look_like_text(data[:8000]):
        raise WebError('That address is not a text file.', offer_browser=True)
    text = decode_text(data, charset)
    if HTML_PAGE_RX.match(text):
        raise WebError('That address is a web page, not a markdown file.', offer_browser=True)
    # Anything that is not a known code or text file type is read as markdown.
    ext = os.path.splitext(unquote(urlsplit(final).path))[1].lower()
    doc = convert_text(text, ext, as_markdown=ext not in CODE_EXTS)
    doc.update({
        'type': 'doc', 'path': url, 'name': web_name(final), 'dir': '',
        'url': final, 'baseUrl': final, 'fileRoot': FILE_ROOT, 'web': True,   # path as asked for, url as downloaded
        'modified': http_date_iso(modified) if modified else '', 'size': len(data),
    })
    return doc


# ------------------------------------------------------------------ folder list and search

def dir_stamp(directory):
    try:
        return os.stat(directory).st_mtime_ns
    except OSError:
        return 0


def list_folder(directory, reveal=False):
    directory = os.path.abspath(directory)
    dirs, files, err = [], [], None
    try:
        with os.scandir(directory) as entries:
            for e in entries:
                if e.name.startswith('.'):
                    continue
                try:
                    if e.is_dir():
                        if e.name != 'node_modules':
                            dirs.append({'name': e.name, 'path': e.path})
                    elif e.is_file() and os.path.splitext(e.name)[1].lower() in MARKDOWN_EXTS:
                        st = e.stat()
                        files.append({'name': e.name, 'path': e.path, 'modified': iso_time(st.st_mtime), 'size': st.st_size})
                except OSError:
                    continue
    except OSError as ex:
        err = ex.strerror or str(ex)
    dirs.sort(key=lambda d: d['name'].lower())
    parent = os.path.dirname(directory)
    return {
        'type': 'files', 'dir': directory, 'name': os.path.basename(directory) or directory,
        'parent': parent if parent and parent != directory else None,
        'dirs': dirs, 'files': files, 'error': err, 'reveal': bool(reveal),
    }


def search_folder(directory, query, search_id):
    started = time.monotonic()
    hits, scanned, total, truncated = [], 0, 0, False
    rx = re.compile(re.escape(query), re.I)
    base_depth = directory.rstrip(os.sep).count(os.sep)
    try:
        for root, dnames, fnames in os.walk(directory):
            dnames[:] = sorted(d for d in dnames if not d.startswith('.') and d != 'node_modules')
            if root.rstrip(os.sep).count(os.sep) - base_depth >= 8:
                dnames[:] = []
            for fname in sorted(fnames):
                if fname.startswith('.') or os.path.splitext(fname)[1].lower() not in MARKDOWN_EXTS:
                    continue
                # Runs on the UI thread, so keep it bounded.
                if scanned >= 5000 or total >= 500 or time.monotonic() - started > 2.5:
                    truncated = True
                    break
                scanned += 1
                path = os.path.join(root, fname)
                name_hit = bool(rx.search(fname))
                try:
                    text = read_text_file(path)
                except OSError:
                    continue
                if not name_hit and not rx.search(text):
                    continue
                lines, occ = [], 0
                for n, line in enumerate(text.split('\n'), 1):
                    m = rx.search(line)
                    if not m:
                        continue
                    if len(lines) < 6:
                        start = max(0, m.start() - 48)
                        length = min(len(line) - start, 170)
                        snip = line[start:start + length].strip()
                        if start > 0:
                            snip = '\u2026' + snip
                        if start + length < len(line.rstrip()):
                            snip += '\u2026'
                        lines.append({'n': n, 'text': snip, 'occ': occ})
                    occ += len(rx.findall(line))
                total += occ
                hits.append({'path': path, 'rel': os.path.relpath(path, directory), 'count': occ, 'nameHit': name_hit, 'lines': lines})
            if truncated:
                break
    except OSError as ex:
        log('search: {}'.format(ex))
    hits.sort(key=lambda h: (not h['nameHit'], -h['count']))
    return {
        'type': 'searchResults', 'id': search_id, 'query': query, 'dir': directory, 'hits': hits,
        'scanned': scanned, 'total': total, 'truncated': truncated, 'ms': int((time.monotonic() - started) * 1000),
    }


# ------------------------------------------------------------------ GTK window

Gtk = Gdk = Gio = GLib = WebKit2 = None
webkit_api = None

EDITORS = ('kate', 'kwrite', 'gnome-text-editor', 'gedit', 'xed', 'pluma', 'mousepad', 'featherpad', 'geany', 'codium', 'code')


def tune_environment(safe):
    """WebKitGTK's GPU path is the usual cause of a blank window, most often with the NVIDIA driver."""
    if safe:
        os.environ['WEBKIT_DISABLE_COMPOSITING_MODE'] = '1'
        os.environ['WEBKIT_DISABLE_DMABUF_RENDERER'] = '1'
    elif os.path.exists('/proc/driver/nvidia/version'):
        os.environ.setdefault('WEBKIT_DISABLE_DMABUF_RENDERER', '1')


def load_gtk():
    """Imports GTK 3 and WebKitGTK. Kept out of module import so the rest can be checked without them."""
    global Gtk, Gdk, Gio, GLib, WebKit2, webkit_api
    if Gtk is not None:
        return
    import gi
    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    for api in ('4.1', '4.0'):
        try:
            gi.require_version('WebKit2', api)
            webkit_api = api
            break
        except ValueError:
            continue
    if not webkit_api:
        raise ImportError('WebKitGTK for GTK 3 is not installed (no WebKit2 4.1 or 4.0 introspection data)')
    from gi.repository import GLib as _GLib
    _GLib.set_prgname('mdreader')              # before GTK starts: becomes the window class / app id
    _GLib.set_application_name('MD Reader')
    from gi.repository import Gdk as _Gdk, Gio as _Gio, Gtk as _Gtk, WebKit2 as _WebKit2
    Gtk, Gdk, Gio, GLib, WebKit2 = _Gtk, _Gdk, _Gio, _GLib, _WebKit2
    try:
        Gdk.set_program_class('mdreader')
    except Exception:
        pass


class App:
    def __init__(self, args, test=None):
        self.args = args
        self.dev = bool(args.dev)
        self.test = test                     # a SelfTest, or None for normal use
        self.settings = read_settings()
        if test:
            self.settings['pagePrefs'] = {}  # a test run starts from the default layout
            self.settings['theme'] = 'light'
        self.current = None                  # {'path', 'stamp', 'missing'}, plus 'web': True for a web document
        self.web_job = 0                     # bumped by every document open; a download finishing late is dropped
        self.list_dir = None
        self.list_stamp = 0
        self.pending_stamp = None
        self.start_path = None
        if args.path:
            self.start_path = args.path if is_web_address(args.path) else os.path.abspath(args.path)
        self.system_dark = False
        self.normal_size = None
        self.print_op = None
        self.pdf_path = None
        self.pdf_error = None
        self.sandboxed = False
        self.win = None
        self.webview = None

    # ---- window

    def build(self):
        ctx = WebKit2.WebContext.new_ephemeral()      # no cookies, cache or site data kept on disk
        self.sandboxed = False
        if not self.args.no_sandbox:
            try:
                ctx.set_sandbox_enabled(True)
                self.sandboxed = True
            except Exception as ex:
                log('sandbox not enabled: {}'.format(ex))
        ctx.register_uri_scheme(SCHEME, self.on_scheme_request)

        self.webview = WebKit2.WebView.new_with_context(ctx)
        wv = self.webview
        s = wv.get_settings()
        for name, value in (
                ('enable-developer-extras', self.dev),
                ('enable-write-console-messages-to-stdout', self.dev or bool(self.test)),
                ('javascript-can-open-windows-automatically', False),
                ('enable-back-forward-navigation-gestures', False),
                ('allow-file-access-from-file-urls', False),
                ('allow-universal-access-from-file-urls', False),
                ('enable-page-cache', False),
                ('media-playback-requires-user-gesture', True)):
            try:
                s.set_property(name, value)
            except Exception as ex:
                log('setting {}: {}'.format(name, ex))
        if self.args.safe_rendering or self.settings.get('safeRendering'):
            try:
                s.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
            except Exception as ex:
                log('hardware acceleration policy: {}'.format(ex))

        ucm = wv.get_user_content_manager()
        ucm.connect('script-message-received::mdr', self.on_script_message)
        ucm.register_script_message_handler('mdr')
        wv.connect('decide-policy', self.on_decide_policy)
        wv.connect('context-menu', self.on_context_menu)
        wv.connect('load-failed', self.on_load_failed)
        wv.connect('permission-request', self.on_permission_request)
        try:
            wv.connect('web-process-terminated', self.on_web_process_terminated)
        except TypeError:
            pass

        # WebKitGTK has no find bar of its own, so Ctrl+F gets a GTK one.
        self.find_entry = Gtk.SearchEntry()
        self.find_entry.set_width_chars(34)
        self.find_label = Gtk.Label(label='')
        prev_btn = Gtk.Button.new_from_icon_name('go-up-symbolic', Gtk.IconSize.MENU)
        next_btn = Gtk.Button.new_from_icon_name('go-down-symbolic', Gtk.IconSize.MENU)
        prev_btn.set_tooltip_text('Previous match (Shift+Enter)')
        next_btn.set_tooltip_text('Next match (Enter)')
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        for widget in (self.find_entry, prev_btn, next_btn, self.find_label):
            row.pack_start(widget, False, False, 0)
        self.find_bar = Gtk.SearchBar()
        self.find_bar.set_show_close_button(True)
        self.find_bar.add(row)
        self.find_bar.connect_entry(self.find_entry)
        self.find_bar.connect('notify::search-mode-enabled', self.on_find_mode)
        self.find_entry.connect('search-changed', self.on_find_changed)
        self.find_entry.connect('activate', lambda *_: self.find_step(1))
        self.find_entry.connect('key-press-event', self.on_find_key)
        prev_btn.connect('clicked', lambda *_: self.find_step(-1))
        next_btn.connect('clicked', lambda *_: self.find_step(1))
        finder = wv.get_find_controller()
        finder.connect('found-text', lambda _c, count: self.find_label.set_text('{} match{}'.format(count, '' if count == 1 else 'es')))
        finder.connect('failed-to-find-text', lambda _c: self.find_label.set_text('No matches'))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.pack_start(self.find_bar, False, False, 0)
        box.pack_start(wv, True, True, 0)

        self.win = Gtk.Window(title='MD Reader')
        win = self.win
        try:
            if Gtk.IconTheme.get_default().has_icon('mdreader'):
                win.set_icon_name('mdreader')
            else:
                win.set_icon_from_file(str(HERE / 'mdreader.svg'))
        except Exception as ex:
            log('window icon: {}'.format(ex))
        width, height, maximized = 1220, 880, False
        saved = self.settings.get('window')
        if self.test:
            width, height = 1280, 900
        elif isinstance(saved, dict):
            try:
                if int(saved['w']) >= 400 and int(saved['h']) >= 300:
                    width, height = int(saved['w']), int(saved['h'])
                maximized = bool(saved.get('max'))
            except (KeyError, TypeError, ValueError):
                pass
        try:
            display = Gdk.Display.get_default()
            monitor = display.get_primary_monitor() or display.get_monitor(0)
            area = monitor.get_workarea()
            width, height = min(width, area.width - 40), min(height, area.height - 40)
        except Exception:
            pass
        win.set_default_size(width, height)
        win.set_size_request(560, 380)
        if maximized:
            win.maximize()
        win.add(box)
        win.connect('key-press-event', self.on_key)
        win.connect('size-allocate', self.on_size)
        win.connect('delete-event', self.on_close)
        win.connect('destroy', lambda *_: Gtk.main_quit())

        self.watch_desktop_theme()
        self.apply_window_theme()
        win.show_all()
        wv.grab_focus()
        wv.load_uri('{}/viewer.html?theme={}'.format(APP_ROOT, self.theme()))
        GLib.timeout_add(600, self.on_watch_tick)

    def run(self):
        self.build()
        if self.test:
            self.test.on_started()
        try:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda *_: self.win.close())
        except Exception:
            pass
        Gtk.main()

    # ---- theme

    def theme(self):
        t = str(self.settings.get('theme') or 'auto')
        return t if t in THEMES else 'auto'

    def watch_desktop_theme(self):
        """Reads the desktop's light/dark preference from the settings portal and follows changes."""
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            reply = bus.call_sync('org.freedesktop.portal.Desktop', '/org/freedesktop/portal/desktop',
                                  'org.freedesktop.portal.Settings', 'Read',
                                  GLib.Variant('(ss)', ('org.freedesktop.appearance', 'color-scheme')),
                                  None, Gio.DBusCallFlags.NONE, 1500, None)
            self.system_dark = reply.unpack()[0] == 1
            self.theme_bus = bus
            self.theme_sub = bus.signal_subscribe('org.freedesktop.portal.Desktop', 'org.freedesktop.portal.Settings',
                                                  'SettingChanged', '/org/freedesktop/portal/desktop', None,
                                                  Gio.DBusSignalFlags.NONE, self.on_desktop_setting)
        except Exception as ex:
            log('desktop colour scheme not available: {}'.format(ex))

    def on_desktop_setting(self, _bus, _sender, _path, _iface, _signal, params, *_):
        try:
            namespace, key, value = params.unpack()
            if namespace == 'org.freedesktop.appearance' and key == 'color-scheme':
                self.system_dark = value == 1
                self.apply_window_theme()
        except Exception as ex:
            log('desktop setting: {}'.format(ex))

    def apply_window_theme(self):
        t = self.theme()
        gs = None
        gtk_dark = False
        try:
            gs = Gtk.Settings.get_default()
            name = str(gs.get_property('gtk-theme-name') or '').lower()
            gtk_dark = name.endswith(('-dark', ':dark'))      # WebKit treats such a theme as dark too
        except Exception as ex:
            log('gtk theme: {}'.format(ex))
        dark = t in ('dark', 'matrix') or (t == 'auto' and (self.system_dark or gtk_dark))
        # WebKit takes prefers-color-scheme from this, which is what the page's "Match system" follows.
        try:
            if gs is not None:
                gs.set_property('gtk-application-prefer-dark-theme', dark)
        except Exception as ex:
            log('gtk dark preference: {}'.format(ex))
        effective = t if t != 'auto' else ('dark' if dark else 'light')
        colour = {'dark': '#16181d', 'matrix': '#010402', 'sepia': '#f8f1e3'}.get(effective, '#ffffff')
        try:
            rgba = Gdk.RGBA()
            rgba.parse(colour)
            self.webview.set_background_color(rgba)
        except Exception as ex:
            log('background colour: {}'.format(ex))

    # ---- page <-> host

    def run_js(self, script):
        wv = self.webview
        try:
            wv.evaluate_javascript(script, -1, None, None, None, None, None)
        except (AttributeError, TypeError):
            wv.run_javascript(script, None, None, None)   # WebKitGTK older than 2.40

    def send(self, message):
        self.run_js('window.__mdrReceive && window.__mdrReceive(' + json.dumps(message) + ');')

    def notice(self, level, text, reveal_path=None, url=None):
        """reveal_path adds a "Show in folder" button to the message, url an "Open in browser" button."""
        self.send({'type': 'notice', 'level': level, 'text': text, 'path': reveal_path, 'url': url})

    def showing_web(self):
        return bool(self.current and self.current.get('web'))

    def on_scheme_request(self, request, *_):
        """Answers every mdr:// request from disk. Nothing here reaches the network."""
        uri = ''
        try:
            uri = request.get_uri()
            # While a web document is showing, nothing from this computer is served at all.
            found = None if self.showing_web() and uri.startswith(FILE_ROOT + '/') else read_resource(uri)
        except Exception as ex:
            log('resource {}: {}'.format(uri, ex))
            found = None
        try:
            if found:
                data, mime = found
                request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data)), len(data), mime)
            else:
                request.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), 'Not found', Gio.IOErrorEnum.NOT_FOUND))
        except Exception as ex:
            log('resource reply {}: {}'.format(uri, ex))
            try:
                request.finish(Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(b'')), 0, 'text/plain')
            except Exception:
                pass

    def on_script_message(self, _manager, result):
        try:
            if not (self.webview.get_uri() or '').startswith(APP_ROOT + '/'):
                return
            value = result.get_js_value() if hasattr(result, 'get_js_value') else result
            msg = json.loads(value.to_string())
            if isinstance(msg, dict):
                self.on_message(msg)
        except Exception as ex:
            log('message: {!r}'.format(ex))
            try:
                self.notice('error', str(ex))
            except Exception:
                pass

    def on_message(self, msg):
        kind = msg.get('type')
        if kind == 'ready':
            self.send_init()
            if self.current:
                self.open_target(self.current['path'], nav='reload')   # page was reloaded (F5)
            elif self.start_path:
                self.open_target(self.start_path)
            if self.test:
                self.test.on_ready()
        elif kind == 'open':
            url = msg.get('url')
            target = msg.get('path')
            if url:
                target = path_from_url(url)
                if target and self.showing_web():
                    target = None            # a web page never opens local files
                elif not target and is_web_address(url):
                    target = url
            if not target:
                self.notice('error', 'That link does not point to a file MD Reader can open.')
                return
            self.open_target(str(target), str(msg.get('anchor') or ''), str(msg.get('find') or ''),
                             int(msg.get('hitIndex') or 0), str(msg.get('nav') or 'push'))
        elif kind == 'list':
            if msg.get('dir'):
                self.send_files(str(msg['dir']))
        elif kind == 'search':
            if msg.get('dir') and msg.get('query'):
                self.send(search_folder(str(msg['dir']), str(msg['query']), int(msg.get('id') or 0)))
        elif kind == 'external':
            url = str(msg.get('url') or '')
            if EXTERNAL_URL_RX.match(url):
                Gio.AppInfo.launch_default_for_uri(url, None)
        elif kind == 'pick':
            self.later(self.pick_file)      # dialogs run their own loop, so not from inside this handler
        elif kind == 'pickFolder':
            self.later(self.pick_folder)
        elif kind == 'pdf':
            self.later(self.export_pdf)
        elif kind == 'edit':
            self.edit_current()
        elif kind == 'reveal':
            path = msg.get('path') or (self.current and not self.showing_web() and self.current['path'])
            if path:
                self.reveal(str(path))
        elif kind == 'pref':
            if msg.get('theme') in THEMES:
                self.settings['theme'] = msg['theme']
                self.apply_window_theme()
                self.persist('theme')
                if self.test:
                    self.test.theme_seen = msg['theme']
        elif kind == 'pagePrefs':
            prefs = msg.get('prefs')
            if isinstance(prefs, dict):
                self.settings['pagePrefs'] = {k: v for k, v in prefs.items()
                                              if k in PAGE_PREFS and isinstance(v, (bool, int, float, str))}
                self.persist('pagePrefs')
        elif kind == 'rendered':
            if self.test:
                self.test.on_rendered(msg.get('view'))
        elif kind == 'debug':
            if self.test:
                self.test.on_debug(msg.get('tag'), msg.get('data'))
        elif kind == 'log':
            log('page: {}'.format(msg.get('text')))
            if self.test:
                self.test.page_log.append(str(msg.get('text')))

    def persist(self, *keys):
        """Saves the named settings. Re-reads the file first so several windows do not undo each other."""
        if self.test:
            return
        latest = read_settings()
        for key in keys:
            latest[key] = self.settings.get(key)
        self.settings = latest
        save_settings(latest)

    def send_init(self):
        recent = []
        for p in self.settings.get('recent') or []:
            if is_web_address(p):
                recent.append({'path': p, 'name': web_name(p), 'dir': web_site(p)})
            elif isinstance(p, str) and os.path.isfile(p):
                recent.append({'path': p, 'name': os.path.basename(p), 'dir': os.path.dirname(p)})
        self.send({'type': 'init', 'version': VERSION, 'editor': self.editor_label(),
                   'recent': [] if self.test else recent, 'pagePrefs': self.settings.get('pagePrefs') or {}})

    def remember(self, path):
        if self.test:
            return
        on_disk = read_settings().get('recent') or []
        self.settings['recent'] = ([path] + [p for p in on_disk if p and p != path])[:12]
        self.persist('recent')

    # ---- documents

    def open_target(self, target, anchor='', find='', hit_index=0, nav='push'):
        if not target:
            return
        if is_web_address(target):
            self.open_web(target, anchor, find, hit_index, nav)
            return
        full = os.path.abspath(target)
        if os.path.isdir(full):
            self.send_files(full, reveal=True)
            return
        if not os.path.isfile(full):
            # Wiki-style links often leave the extension off.
            if not os.path.splitext(full)[1] and os.path.isfile(full + '.md'):
                full += '.md'
            else:
                self.notice('error', 'File not found: ' + full)
                return
        ext = os.path.splitext(full)[1].lower()
        if ext in MARKDOWN_EXTS or ext in CODE_EXTS or (not ext and looks_like_text(full)):
            self.open_document(full, anchor, find, hit_index, nav)
        else:
            # Never launch arbitrary files from a link in a document; just point at them.
            self.notice('info', os.path.basename(full) + ' is not a text file - showing it in your file manager.')
            self.reveal(full)

    def open_document(self, path, anchor='', find='', hit_index=0, nav='push', refresh=False):
        st = os.stat(path)
        name = os.path.basename(path)
        if not stat.S_ISREG(st.st_mode):
            self.notice('error', '{} is not a regular file.'.format(name))
            return
        if st.st_size > MAX_FILE_BYTES:
            self.notice('error', '{} is {:,.0f} MB - too large to render.'.format(name, st.st_size / 1048576))
            return
        doc = convert_document(path)
        if not refresh:
            self.web_job += 1                # a file chosen now wins over a slow download
        self.current = {'path': path, 'stamp': '{}:{}'.format(st.st_mtime_ns, st.st_size), 'missing': False}
        self.pending_stamp = None
        self.win.set_title(name + ' - MD Reader')
        directory = os.path.dirname(path)
        self.send({
            'type': 'doc', 'path': path, 'name': name, 'dir': directory,
            'url': file_url(path), 'baseUrl': file_url(directory, as_dir=True), 'fileRoot': FILE_ROOT, 'web': False,
            'kind': doc['kind'], 'html': doc['html'], 'front': doc['front'],
            'modified': iso_time(st.st_mtime), 'size': st.st_size, 'refresh': bool(refresh),
            'nav': nav, 'anchor': anchor, 'find': find, 'hitIndex': hit_index,
        })
        if not refresh:
            self.remember(path)

    def open_web(self, url, anchor='', find='', hit_index=0, nav='push'):
        url, _, fragment = url.partition('#')
        if fragment and not anchor:
            anchor = unquote(fragment)
        self.web_job += 1
        job = self.web_job
        self.send({'type': 'loading', 'url': url, 'name': web_name(url)})

        def download():
            try:
                result = fetch_web(url), None
            except WebError as ex:
                result = None, ex
            except Exception as ex:
                result = None, WebError('Could not load {}: {}'.format(url, ex))
            self.later(self.finish_web, job, url, anchor, find, hit_index, nav, result)

        threading.Thread(target=download, name='mdreader-web', daemon=True).start()

    def finish_web(self, job, url, anchor, find, hit_index, nav, result):
        """Runs on the main loop once a download ends."""
        if job != self.web_job:
            return                           # something else was opened in the meantime
        fetched, error = result
        doc = None
        if error is None:
            try:
                doc = web_document(url, *fetched)
            except WebError as ex:
                error = ex
        if error is not None:
            log('web {}: {}'.format(url, error))
            self.notice('error', str(error), url=url if error.offer_browser else None)
            if self.test:
                self.test.on_web_failed(str(error))
            return
        self.current = {'path': url, 'web': True, 'stamp': None, 'missing': False}
        self.pending_stamp = None
        self.win.set_title(doc['name'] + ' - MD Reader')
        doc.update({'refresh': False, 'nav': nav, 'anchor': anchor, 'find': find, 'hitIndex': hit_index})
        self.send(doc)
        self.remember(url)

    def send_files(self, directory, reveal=False):
        listing = list_folder(directory, reveal)
        self.list_dir = listing['dir']
        self.list_stamp = dir_stamp(listing['dir'])
        self.send(listing)

    def on_watch_tick(self):
        try:
            cur = self.current
            if cur and not cur.get('web'):
                path = cur['path']
                if os.path.isfile(path):
                    st = os.stat(path)
                    stamp = '{}:{}'.format(st.st_mtime_ns, st.st_size)
                    if stamp != cur['stamp'] or cur['missing']:
                        # Wait for one quiet tick so a half-written file is not rendered.
                        if self.pending_stamp == stamp:
                            self.open_document(path, refresh=True)
                        else:
                            self.pending_stamp = stamp
                elif not cur['missing']:
                    cur['missing'] = True
                    self.notice('error', os.path.basename(path) + ' was moved or deleted.')
            if self.list_dir and dir_stamp(self.list_dir) != self.list_stamp:
                self.send_files(self.list_dir)
        except Exception as ex:
            log('watch: {!r}'.format(ex))
        return True

    # ---- actions

    def start_folder(self):
        if self.current and not self.showing_web():
            return os.path.dirname(self.current['path'])
        return self.list_dir

    def choose(self, title, action, accept):
        dlg = Gtk.FileChooserNative.new(title, self.win, action, accept, '_Cancel')
        folder = self.start_folder()
        if folder and os.path.isdir(folder):
            dlg.set_current_folder(folder)
        return dlg

    def pick_file(self):
        dlg = self.choose('Open markdown file', Gtk.FileChooserAction.OPEN, '_Open')
        for label, patterns in (('Markdown', ['*.md', '*.markdown', '*.mdown', '*.mkd', '*.mdx']),
                                ('Text files', ['*.txt', '*.log']), ('All files', ['*'])):
            flt = Gtk.FileFilter()
            flt.set_name(label)
            for pattern in patterns:
                flt.add_pattern(pattern)
            dlg.add_filter(flt)
        chosen = dlg.get_filename() if dlg.run() == Gtk.ResponseType.ACCEPT else None
        dlg.destroy()
        if chosen:
            self.guarded(self.open_target, chosen)
        return False

    def pick_folder(self):
        dlg = self.choose('Choose a folder of markdown files', Gtk.FileChooserAction.SELECT_FOLDER, '_Select')
        chosen = dlg.get_filename() if dlg.run() == Gtk.ResponseType.ACCEPT else None
        dlg.destroy()
        if chosen:
            self.guarded(self.send_files, chosen, True)
        return False

    def export_pdf(self):
        if not self.current:
            return False
        if self.test:
            target = str(self.test.out_dir / 'test.pdf')   # test runs have nobody to answer a dialog
        else:
            dlg = self.choose('Save as PDF', Gtk.FileChooserAction.SAVE, '_Save')
            flt = Gtk.FileFilter()
            flt.set_name('PDF document')
            flt.add_pattern('*.pdf')
            dlg.add_filter(flt)
            dlg.set_do_overwrite_confirmation(True)
            if self.showing_web():
                base = os.path.splitext(web_name(self.current['path']))[0].replace('/', '_').replace('\0', '_')
            else:
                base = os.path.splitext(os.path.basename(self.current['path']))[0]
            dlg.set_current_name((base or 'web document') + '.pdf')
            target = dlg.get_filename() if dlg.run() == Gtk.ResponseType.ACCEPT else None
            dlg.destroy()
            if not target:
                return False
            if not target.lower().endswith('.pdf'):
                target += '.pdf'
        self.print_to_pdf(target)
        return False

    def print_to_pdf(self, target):
        """Prints the page to a PDF file through GTK's "Print to File" printer, without a dialog."""
        self.pdf_path = target
        self.pdf_error = None
        settings = Gtk.PrintSettings.new()
        settings.set('printer', GLib.dgettext('gtk30', 'Print to File'))
        settings.set('output-file-format', 'pdf')
        settings.set('output-uri', Gio.File.new_for_path(target).get_uri())
        op = WebKit2.PrintOperation.new(self.webview)
        op.set_print_settings(settings)
        op.set_page_setup(Gtk.PageSetup.new())
        op.connect('failed', self.on_pdf_failed)
        op.connect('finished', self.on_pdf_finished)   # WebKit sends this after a failure as well
        self.print_op = op          # keep it alive until it reports back
        op.print_()

    def on_pdf_failed(self, _op, error):
        self.pdf_error = str(getattr(error, 'message', error)) or 'printing failed'
        log('pdf: ' + self.pdf_error)

    def on_pdf_finished(self, _op):
        self.print_op = None
        if self.pdf_error:
            self.notice('error', 'Could not write the PDF: ' + self.pdf_error)
        else:
            self.notice('ok', 'Saved ' + os.path.basename(self.pdf_path), self.pdf_path)
        if self.test:
            self.test.on_pdf(self.pdf_error)

    def find_editor(self):
        custom = str(self.settings.get('editor') or '').strip()
        for name in ((custom,) if custom else ()) + EDITORS:
            found = shutil.which(name)
            if found:
                return found
        return None

    def editor_label(self):
        exe = self.find_editor()
        if exe:
            return os.path.basename(exe)
        try:
            app = Gio.AppInfo.get_default_for_type('text/plain', False)
            if app:
                return app.get_display_name()
        except Exception:
            pass
        return 'text editor'

    def edit_current(self):
        if not self.current or self.showing_web():
            return
        path = self.current['path']
        exe = self.find_editor()
        if exe:
            subprocess.Popen([exe, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return
        app = Gio.AppInfo.get_default_for_type('text/plain', False)
        if app and 'mdreader' not in (app.get_id() or ''):
            app.launch([Gio.File.new_for_path(path)], None)
        else:
            self.notice('error', 'No text editor found. Set "editor" in ' + str(SETTINGS_FILE))

    def reveal(self, path):
        """Shows a file in the file manager (selected, where the file manager supports it)."""
        try:
            if os.path.isdir(path):
                Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_uri(), None)
                return
            if not os.path.exists(path):
                return
            uri = Gio.File.new_for_path(path).get_uri()
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.call_sync('org.freedesktop.FileManager1', '/org/freedesktop/FileManager1',
                              'org.freedesktop.FileManager1', 'ShowItems', GLib.Variant('(ass)', ([uri], '')),
                              None, Gio.DBusCallFlags.NONE, 3000, None)
            except Exception:
                Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(os.path.dirname(path)).get_uri(), None)
        except Exception as ex:
            log('reveal: {!r}'.format(ex))

    def guarded(self, fn, *args):
        try:
            fn(*args)
        except Exception as ex:
            log('{}: {!r}'.format(getattr(fn, '__name__', 'action'), ex))
            try:
                self.notice('error', str(ex))
            except Exception:
                pass

    def later(self, fn, *args):
        def run():
            self.guarded(fn, *args)
            return False
        GLib.idle_add(run)

    # ---- find in page

    def find_options(self):
        return int(WebKit2.FindOptions.CASE_INSENSITIVE) | int(WebKit2.FindOptions.WRAP_AROUND)

    def on_find_changed(self, entry):
        text = entry.get_text()
        finder = self.webview.get_find_controller()
        if text:
            finder.search(text, self.find_options(), 1000)
        else:
            finder.search_finish()
            self.find_label.set_text('')

    def find_step(self, direction):
        if not self.find_entry.get_text():
            return
        finder = self.webview.get_find_controller()
        if direction > 0:
            finder.search_next()
        else:
            finder.search_previous()

    def on_find_key(self, _entry, event):
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and event.state & Gdk.ModifierType.SHIFT_MASK:
            self.find_step(-1)
            return True
        return False

    def on_find_mode(self, bar, _param):
        if not bar.get_search_mode():
            self.webview.get_find_controller().search_finish()
            self.find_label.set_text('')
            self.webview.grab_focus()

    # ---- window events

    def on_key(self, _win, event):
        key = Gdk.keyval_name(event.keyval) or ''
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)
        if ctrl and not alt and not shift and key.lower() == 'f':
            self.find_bar.set_search_mode(True)
            self.find_entry.grab_focus()
            self.on_find_changed(self.find_entry)   # search again for text left from last time
            return True
        if ctrl and not alt and key.lower() == 'p':
            self.run_js('window.print()')
            return True
        if ctrl and not alt and key in ('plus', 'equal', 'KP_Add'):
            self.webview.set_zoom_level(min(3.0, self.webview.get_zoom_level() + 0.1))
            return True
        if ctrl and not alt and key in ('minus', 'KP_Subtract'):
            self.webview.set_zoom_level(max(0.5, self.webview.get_zoom_level() - 0.1))
            return True
        if ctrl and not alt and key in ('0', 'KP_0'):
            self.webview.set_zoom_level(1.0)
            return True
        if key == 'F5':
            self.webview.reload()
            return True
        if key == 'F12' and self.dev:
            self.webview.get_inspector().show()
            return True
        return False

    def on_size(self, _win, _allocation):
        if not self.win.is_maximized():
            self.normal_size = self.win.get_size()

    def on_close(self, *_):
        try:
            if not self.test:
                width, height = self.normal_size or self.win.get_size()
                self.settings['window'] = {'w': int(width), 'h': int(height), 'max': bool(self.win.is_maximized())}
                self.persist('window', 'theme')
        except Exception as ex:
            log('closing: {!r}'.format(ex))
        return False

    def on_decide_policy(self, _wv, decision, kind):
        """The window only ever shows the viewer page. A dropped file arrives here as a file:// navigation,
        a link dragged in from a browser as an http(s) one."""
        types = WebKit2.PolicyDecisionType
        if kind not in (types.NAVIGATION_ACTION, types.NEW_WINDOW_ACTION):
            return False
        try:
            uri = decision.get_navigation_action().get_request().get_uri() or ''
        except Exception as ex:
            log('navigation: {!r}'.format(ex))
            uri = ''
        if kind == types.NAVIGATION_ACTION and uri.startswith(APP_ROOT + '/'):
            return False
        decision.ignore()
        if uri.startswith('file://'):
            path = Gio.File.new_for_uri(uri).get_path()
            if path:
                self.later(self.open_target, path)
        elif kind == types.NAVIGATION_ACTION and is_web_address(uri):
            self.later(self.open_target, uri)
        return True

    def on_context_menu(self, _wv, menu, _event, _hit):
        if self.dev:
            return False
        actions = WebKit2.ContextMenuAction
        keep = (actions.COPY, actions.CUT, actions.PASTE, actions.SELECT_ALL,
                actions.COPY_LINK_TO_CLIPBOARD, actions.COPY_IMAGE_TO_CLIPBOARD)
        for item in list(menu.get_items()):
            if item.is_separator() or item.get_stock_action() not in keep:
                menu.remove(item)
        return menu.get_n_items() == 0

    def on_permission_request(self, _wv, request):
        request.deny()
        return True

    def on_load_failed(self, _wv, _event, uri, error):
        log('load failed {}: {}'.format(uri, getattr(error, 'message', error)))
        if self.test:
            self.test.problems.append('page load failed: {} ({})'.format(uri, getattr(error, 'message', error)))
        return False

    def on_web_process_terminated(self, _wv, reason):
        log('web process ended: {}'.format(reason))
        if self.test:
            self.test.problems.append('the web process ended unexpectedly ({})'.format(reason))
            self.test.finish()


# ------------------------------------------------------------------ self-test

SAMPLE_MD = r'''---
name: sample-doc
description: Exercise every feature of the reader
---

# Server Migration Runbook

A sample page with **bold**, *italic*, ~~struck~~ text, `inline code`, and a [web link](https://example.com/page).
Prices like $5 and $10, paths like C:\Temp\$Recycle.Bin, and 2^10 must stay literal. A bare address
https://example.org/auto. becomes a link, while readme.md and fw01.example.com stay plain text.

> [!WARNING]
> Take a snapshot before you start.

## Checklist

- [x] Snapshot HV04A
- [ ] Move SQL02
- [ ] Verify backups

## Commands

```powershell
# Find stale computers
$cutoff = (Get-Date).AddDays(-90)
Get-ADComputer -Filter * -Properties LastLogonDate | Where-Object { $_.LastLogonDate -lt $cutoff }
```

```bash
sudo dnf install -y nginx   # web server
for f in /var/log/*.log; do echo "$f: $(wc -l < "$f")"; done
```

```json
{ "name": "fw01", "ports": [443, 8443], "enabled": true, "note": null }
```

```yaml
server:
  host: fw01.example.com
  port: 443
```

## Inventory

| Host   | Role        | RAM (GB) |
|:-------|:-----------:|---------:|
| HV04A  | Hyper-V     | 256      |
| SQL02  | SQL Server  | 64       |

### Images

![local picture](sub%20folder/pic%20one.png)
![missing picture](nope.png)

### Links

See the [other note](other.md#second-part), a [deep note](sub%20folder/deep.md), and [this section](#checklist).
Footnote here.[^1]

## Hostile HTML

<script>window.__xss = 1</script>
<img src="x" onerror="window.__xss = 2">
<a href="javascript:window.__xss=3">js link</a>
<iframe src="https://example.com"></iframe>
<div onclick="window.__xss=4" style="background:url(https://example.com/x)">styled div</div>
<details><summary>Allowed details</summary>Hidden <kbd>Ctrl</kbd>+<kbd>C</kbd> text</details>

[^1]: The footnote text.
'''

OTHER_MD = ('# Other note\n\nIntro paragraph mentions snapshot once.\n\n## First part\n\n'
            + 'Filler line about nothing in particular.\n\n' * 45
            + '## Second part\n\nThe snapshot lives here.\n')
DEEP_MD = '# Deep note\n\nA file in a folder with a space in its name, one more snapshot.\n'


def tiny_png(width=24, height=24, rgb=(59, 124, 240)):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    row = b'\x00' + bytes(rgb) * width
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row * height)) + chunk(b'IEND', b''))


def write_sample_docs(folder):
    sub = folder / 'sub folder'
    sub.mkdir(parents=True, exist_ok=True)
    (folder / 'sample.md').write_text(SAMPLE_MD, encoding='utf-8')
    (folder / 'other.md').write_text(OTHER_MD, encoding='utf-8')
    (sub / 'deep.md').write_text(DEEP_MD, encoding='utf-8')
    (sub / 'pic one.png').write_bytes(tiny_png())
    (folder / 'notes.txt').write_text('not markdown, so not listed or searched: snapshot\n', encoding='utf-8')


def web_sample_doc(docs):
    """A page for the self-test's web step: everything in it that points at this computer must be dropped."""
    pic = docs / 'sub folder' / 'pic one.png'
    other = docs / 'other.md'
    return ('# Web sample\n\nServed by a test server on this computer.\n\n## Links\n\n'
            '- [other note](other.md#second-part)\n'
            '- [absolute local file](<{other}>)\n'
            '- [file address]({other_file})\n'
            '- <a href="{other_mdr}">local address</a>\n\n'
            '![absolute local image](<{pic}>)\n\n'
            '<img src="{pic_mdr}">\n\n'
            '<script>window.__xss = 5</script>\n').format(
                other=other, other_file=Path(other).as_uri(), other_mdr=file_url(str(other)),
                pic=pic, pic_mdr=file_url(str(pic)))


def start_test_server(folder):
    """A web server on 127.0.0.1 for the self-test, so the web step needs no internet."""
    import functools
    import http.server

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, name='mdreader-selftest-web', daemon=True).start()
    return server


def basic_checks(with_gtk=True):
    """Checks that need no window. Returns ([(status, label, detail)], [facts about this system])."""
    results, facts = [], []

    def add(ok, label, detail='', optional=False):
        results.append(('PASS' if ok else ('WARN' if optional else 'FAIL'), label, detail))

    facts.append('Python {}'.format(sys.version.split()[0]))
    add(sys.version_info >= (3, 8), 'Python 3.8 or later')
    missing = [n for n in APP_FILES if not (APP_DIR / n).is_file()]
    add(not missing, 'viewer page files in ' + str(APP_DIR), 'missing: ' + ', '.join(missing) if missing else '')

    md = None
    try:
        import markdown_it
        facts.append('markdown-it-py {}'.format(getattr(markdown_it, '__version__', '?')))
        md = markdown()
        add(True, 'markdown-it-py is installed')
    except Exception as ex:
        add(False, 'markdown-it-py is installed', repr(ex))
    if md:
        try:
            body, front = md.render(SAMPLE_MD)
            add(front is not None and 'name: sample-doc' in front and 'sample-doc' not in body, 'markdown: front matter')
            add('<table>' in body and 'text-align:right' in body.replace(' ', ''), 'markdown: tables')
            add('<s>struck</s>' in body or '<del>struck</del>' in body, 'markdown: strikethrough')
            add('contains-task-list' in body and body.count('type="checkbox"') == 3 and body.count('disabled checked>') == 1, 'markdown: task lists')
            add('markdown-alert markdown-alert-warning' in body and 'markdown-alert-title' in body and '[!WARNING]' not in body, 'markdown: alerts')
            add('<h2 id="checklist">' in body and '<h1 id="server-migration-runbook">' in body, 'markdown: heading ids')
            add('<a href="https://example.org/auto">https://example.org/auto</a>.' in body
                and 'href="http://readme.md"' not in body and 'fw01.example.com</a>' not in body, 'markdown: bare links only with http(s)')
            add('class="language-powershell"' in body, 'markdown: code fences')
            add('$5 and $10' in body and '2^10' in body, 'markdown: $ and ^ stay literal')
            add('<details>' in body and '<script>' in body, 'markdown: raw HTML is passed on for the page to sanitize')
            add(md.has_footnotes and 'footnote' in body, 'markdown: footnotes',
                '' if md.has_footnotes else 'optional package mdit-py-plugins is not installed; footnotes show as plain text', optional=True)
        except Exception as ex:
            add(False, 'markdown: conversion runs', repr(ex))

    try:
        add(fetch_address('https://github.com/a/b/blob/main/x%20y.md?plain=1') == 'https://raw.githubusercontent.com/a/b/main/x%20y.md'
            and web_name('https://x.example/docs/read%20me.md') == 'read me.md' and web_site('http://u@x.example:8080/a') == 'x.example:8080'
            and is_web_address('https://x.example/a') and not is_web_address('/home/me/a.md')
            and bool(HTML_PAGE_RX.match('\n<!DOCTYPE html>\n<html>')) and not HTML_PAGE_RX.match('<p align="center">x</p>\n# Title')
            and decode_text(b'caf\xe9', 'iso-8859-1') == 'caf\u00e9' and decode_text('caf\u00e9'.encode('utf-8'), 'nonsense') == 'caf\u00e9',
            'web addresses: helpers')
    except Exception as ex:
        add(False, 'web addresses: helpers', repr(ex))

    try:
        launch = ("https://en.wikipedia.org/wiki/Conway's_Game_of_Life", 'mailto:a@example.com?subject=Hi%20there')
        refuse = ('https://example.com/a b', 'mailto:a@example.com" --attach "/etc/passwd', 'file:///etc/passwd', 'javascript:alert(1)',
                  'https://example.com/x\ncalc', '/usr/bin/xterm')
        add(all(EXTERNAL_URL_RX.match(u) for u in launch) and not any(EXTERNAL_URL_RX.match(u) for u in refuse),
            'links: only plain web and mail addresses are handed to the desktop')
    except Exception as ex:
        add(False, 'links: only plain web and mail addresses are handed to the desktop', repr(ex))

    try:
        with tempfile.TemporaryDirectory() as tmp:
            plain = os.path.join(tmp, 'a.md')
            with open(plain, 'wb') as f:
                f.write(b'0123456789')
            ok = (read_regular_bytes(plain) == b'0123456789' and read_regular_bytes(plain, 5) is None
                  and read_regular_bytes(plain, head=4) == b'0123' and read_regular_bytes(tmp) is None
                  and read_regular_bytes(os.path.join(tmp, 'missing.md')) is None)
            if hasattr(os, 'mkfifo'):
                fifo = os.path.join(tmp, 'pipe.md')
                os.mkfifo(fifo)            # opening this the plain way would wait for ever for a writer
                ok = ok and read_regular_bytes(fifo) is None and not looks_like_text(fifo)
        add(ok, 'files: only ordinary files within the size limit are read')
    except Exception as ex:
        add(False, 'files: only ordinary files within the size limit are read', repr(ex))

    try:
        tricky = '/tmp/a b/100% #1?/\u00fc.md'
        add(path_from_url(file_url(tricky)) == tricky and path_from_url(file_url('/tmp/x', as_dir=True)) == '/tmp/x'
            and path_from_url('mdr://file/a/%2e%2e/b') is None and path_from_url('https://example.com/a') is None,
            'file addresses round-trip')
    except Exception as ex:
        add(False, 'file addresses round-trip', repr(ex))

    if with_gtk:
        try:
            load_gtk()
            facts.append('GTK {}.{}.{}'.format(Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()))
            facts.append('WebKitGTK {}.{}.{} (API {})'.format(WebKit2.get_major_version(), WebKit2.get_minor_version(),
                                                              WebKit2.get_micro_version(), webkit_api))
            add(True, 'GTK 3 and WebKitGTK are installed')
        except Exception as ex:
            add(False, 'GTK 3 and WebKitGTK are installed', repr(ex))
    return results, facts


def system_facts():
    facts = []
    try:
        with open('/etc/os-release', encoding='utf-8') as f:
            pretty = [line.split('=', 1)[1].strip().strip('"') for line in f if line.startswith('PRETTY_NAME=')]
        if pretty:
            facts.append(pretty[0])
    except OSError:
        pass
    facts.append('session {} / {}'.format(os.environ.get('XDG_SESSION_TYPE', '?'), os.environ.get('XDG_CURRENT_DESKTOP', '?')))
    if os.path.exists('/proc/driver/nvidia/version'):
        facts.append('NVIDIA driver present')
    return facts


def print_report(results, facts, extra=(), title='self-test'):
    lines = ['MD Reader {} {}'.format(VERSION, title), '  ' + '  |  '.join(facts), '']
    for status, label, detail in results:
        lines.append('[{}] {}{}'.format(status, label, '  -  ' + detail if detail else ''))
    lines.extend(extra)
    failed = sum(1 for r in results if r[0] == 'FAIL')
    warned = sum(1 for r in results if r[0] == 'WARN')
    lines.append('')
    lines.append('Result: {} passed, {} failed{}'.format(sum(1 for r in results if r[0] == 'PASS'), failed,
                                                         ', {} optional item(s) missing'.format(warned) if warned else ''))
    text = '\n'.join(lines)
    print(text)
    return text, failed


class SelfTest:
    """Drives the real window through a few steps and checks what the page reports back."""

    STEPS = ('doc', 'link', 'search', 'theme', 'web')

    def __init__(self, out_dir, results, facts):
        self.out_dir = out_dir
        self.docs = out_dir / 'docs'
        self.results = results
        self.facts = facts
        self.app = None
        self.snapshots = {}
        self.page_log = []
        self.problems = []
        self.stage = 'start'
        self.ready = False
        self.theme_seen = None
        self.pdf_error = 'not attempted'
        self.shot_ok = False
        self.server = None
        self.web_failed = None
        self.web_capture = False
        self.done = False
        self.failed = 1

    def add(self, ok, label, detail='', optional=False):
        self.results.append(('PASS' if ok else ('WARN' if optional else 'FAIL'), label, detail))

    def js(self, code):
        self.app.run_js('try { ' + code + ' } catch (e) { window.webkit.messageHandlers.mdr.postMessage('
                        'JSON.stringify({ type: "log", text: "self-test step failed: " + e })); }')

    def capture(self, tag):
        self.stage = tag
        self.js('window.webkit.messageHandlers.mdr.postMessage(JSON.stringify({ type: "debug", tag: "' + tag
                + '", data: window.__mdrDebug() }));')
        return False

    def on_started(self):
        self.stage = 'starting the page'
        GLib.timeout_add_seconds(45, self.on_timeout)   # never leave a stuck window behind

    def on_ready(self):
        self.ready = True
        self.stage = 'waiting for the document'

    def on_rendered(self, view):
        if view == 'doc' and 'doc' not in self.snapshots and self.stage == 'waiting for the document':
            self.stage = 'doc'
            GLib.timeout_add(900, self.capture, 'doc')
        elif view == 'doc' and self.stage == 'web' and not self.web_capture:
            self.web_capture = True
            GLib.timeout_add(700, self.capture, 'web')

    def on_web_failed(self, text):
        if self.stage == 'web' and not self.web_capture:
            self.web_failed = text
            self.web_capture = True
            GLib.timeout_add(300, self.capture, 'web')

    def on_debug(self, tag, data):
        self.snapshots[tag] = data if isinstance(data, dict) else {}
        if tag == 'doc':
            self.stage = 'screenshot'
            try:
                self.app.webview.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, self.on_snapshot)
            except Exception as ex:
                self.problems.append('screenshot: {!r}'.format(ex))
            GLib.timeout_add(1500, self.step_link)
        elif tag == 'link':
            self.js('document.getElementById("mdr-tab-files").click(); var i = document.getElementById("mdr-search"); '
                    'i.value = "snapshot"; i.dispatchEvent(new Event("input"));')
            GLib.timeout_add(1500, self.capture, 'search')
        elif tag == 'search':
            self.js('document.getElementById("mdr-btn-theme").click(); '
                    'document.querySelector(".menu-item[data-choice=\\"matrix\\"]").click();')
            GLib.timeout_add(700, self.capture, 'theme')
        elif tag == 'theme':
            self.step_web()
        elif tag == 'web':
            self.step_pdf()

    def step_web(self):
        """Opens a page through a web server on this computer, so no internet is needed."""
        self.stage = 'web'
        try:
            (self.docs / 'web.md').write_text(web_sample_doc(self.docs), encoding='utf-8')
            self.server = start_test_server(self.docs)
            self.app.open_target('http://127.0.0.1:{}/web.md'.format(self.server.server_address[1]))
        except Exception as ex:
            self.problems.append('web step: {!r}'.format(ex))
            self.step_pdf()

    def step_pdf(self):
        self.stage = 'pdf'
        self.pdf_error = 'no answer from the print system within 10 seconds'
        GLib.timeout_add_seconds(10, self.finish)
        try:
            self.app.export_pdf()
        except Exception as ex:
            self.pdf_error = repr(ex)
            GLib.timeout_add(300, self.finish)

    def step_link(self):
        if 'link' not in self.snapshots and self.stage == 'screenshot':
            self.stage = 'link'
            self.js('document.querySelector("#mdr-content a[href^=\\"other.md\\"]").click();')
            GLib.timeout_add(1400, self.capture, 'link')
        return False

    def on_snapshot(self, webview, result, *_):
        try:
            surface = webview.get_snapshot_finish(result)
            surface.write_to_png(str(self.out_dir / 'shot.png'))
            self.shot_ok = True
        except Exception as ex:
            self.problems.append('screenshot: {!r}'.format(ex))

    def on_pdf(self, error):
        self.pdf_error = error or None
        GLib.timeout_add(400, self.finish)

    def on_timeout(self):
        if not self.done:
            self.problems.append('timed out during step: ' + self.stage)
            self.finish()
        return False

    def finish(self):
        if self.done:
            return False
        self.done = True
        add, snap = self.add, self.snapshots
        add(self.ready, 'window: page started and reached this program',
            '' if self.ready else 'the page never answered - see the notes at the end')
        d = snap.get('doc')
        if d is not None:
            add(d.get('host') == 'webkitgtk' and not d.get('errors'), 'window: no script errors', '; '.join(d.get('errors') or []))
            add(d.get('cspActive') is True, 'window: content security policy is active')
            add(d.get('name') == 'sample.md' and d.get('headings') == 7 and d.get('toc') == 7,
                'window: document and contents rendered', 'headings {} / contents {}'.format(d.get('headings'), d.get('toc')))
            add(d.get('codeBlocks') == 4 and (d.get('tokens') or 0) > 20, 'window: code highlighted',
                'blocks {} / coloured pieces {}'.format(d.get('codeBlocks'), d.get('tokens')))
            add(d.get('tables') == 1 and d.get('checkboxes') == 3 and d.get('frontMatter') is True, 'window: table, checkboxes, front matter')
            images = d.get('images') or []
            add(len(images) >= 2 and images[0].get('loaded') is True and images[1].get('loaded') is False,
                'window: local image loads, missing one does not', json.dumps(images)[:300] if not (images and images[0].get('loaded')) else '')
            add(d.get('unsafe') == 0 and d.get('xssRan') is False, 'window: hostile HTML neutralized')
            add('other.md' in (d.get('files') or []) and 'sub folder' in (d.get('dirs') or []), 'window: folder list',
                'files {} / folders {}'.format(d.get('files'), d.get('dirs')))
        else:
            add(False, 'window: document rendered', 'no report from the page')
        k = snap.get('link')
        if k is not None:
            add(k.get('name') == 'other.md' and (k.get('scrollTop') or 0) > 0 and len(k.get('history') or []) == 2,
                'window: link opens the other file at its heading', 'showing {} at {}'.format(k.get('name'), k.get('scrollTop')))
        s = snap.get('search')
        if s is not None:
            found = s.get('results') or {}
            add((found.get('files') or 0) >= 3, 'window: folder search', str(found.get('summary')))
        t = snap.get('theme')
        if t is not None:
            add(t.get('theme') == 'matrix' and self.theme_seen == 'matrix', 'window: theme menu',
                'page {} / program {}'.format(t.get('theme'), self.theme_seen))
        w = snap.get('web')
        if w is not None:
            ok = (not self.web_failed and w.get('web') is True and w.get('name') == 'web.md' and w.get('headings') == 2
                  and str(w.get('docUrl') or '').startswith('http://127.0.0.1:'))
            add(ok, 'window: web document opens (from a test server on this computer)',
                '' if ok else self.web_failed or 'showing {} / web {} / headings {}'.format(w.get('name'), w.get('web'), w.get('headings')))
            links = [x for x in (w.get('links') or []) if x]
            sources = [i.get('src') for i in (w.get('images') or []) if i.get('src')]
            local = [x for x in links + sources if not x.startswith(('http:', 'https:', 'other.md', '#'))]
            add(not self.web_failed and 'other.md#second-part' in links and not local and not any(i.get('loaded') for i in w.get('images') or [])
                and w.get('unsafe') == 0 and w.get('xssRan') is False,
                'window: a web document cannot reach files on this computer',
                'local addresses left in the page: ' + ', '.join(local) if local else '')
        for tag in self.STEPS[1:]:
            if tag not in snap and d is not None:
                add(False, 'window: step "{}"'.format(tag), 'not reached')
        if self.server is not None:
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        pdf = self.out_dir / 'test.pdf'
        if 'theme' in snap:
            add(self.pdf_error is None and pdf.is_file() and pdf.stat().st_size > 1000, 'window: save as PDF', self.pdf_error or '')
            add(self.shot_ok, 'window: screenshot saved', '' if self.shot_ok else 'not saved; only the picture is missing, nothing else depends on it', optional=True)
        for problem in self.problems:
            add(False, 'problem', problem)

        extra = []
        if self.page_log:
            extra += ['', 'Messages from the page:'] + ['  ' + line for line in self.page_log[:20]]
        if not self.ready or d is None:
            extra += ['', 'If the window appeared but stayed blank, try:  mdreader --safe-rendering --self-test',
                      'If no window appeared at all, try:              mdreader --no-sandbox --self-test']
        extra += ['', 'Lines above from the browser engine about refusing an inline script are expected:',
                  'that is the content security policy check doing its job.',
                  '', 'Details were written to ' + str(self.out_dir)]
        facts = self.facts + ['sandbox ' + ('on' if self.app.sandboxed else 'off')]
        text, self.failed = print_report(self.results, facts, extra)
        try:
            (self.out_dir / 'report.txt').write_text(text + '\n', encoding='utf-8')
            (self.out_dir / 'result.json').write_text(json.dumps(snap, indent=2), encoding='utf-8')
        except OSError as ex:
            print('could not write the report files: {}'.format(ex))
        self.app.win.destroy()
        return False


def run_self_test(args):
    global _echo_log
    _echo_log = True
    out_dir = CACHE_DIR / 'selftest'
    shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    results, facts = basic_checks()
    facts = system_facts() + facts
    if any(r[0] == 'FAIL' for r in results):
        print_report(results, facts, ['', 'The window test was skipped because something it needs is missing.',
                                      'Run linux/install.sh, then try again.'])
        return 1
    test = SelfTest(out_dir, results, facts)
    write_sample_docs(test.docs)
    args.path = str(test.docs / 'sample.md')
    app = App(args, test)
    test.app = app
    app.run()
    if not test.done:      # the window was closed by hand before the steps finished
        test.problems.append('the window closed before the test finished (step: {})'.format(test.stage))
        test.done = True
        _, test.failed = print_report(test.results, test.facts)
    return 1 if test.failed else 0


# ------------------------------------------------------------------ main

def main(argv=None):
    parser = argparse.ArgumentParser(prog='mdreader', description='MD Reader - a window for reading markdown files.')
    parser.add_argument('path', nargs='?', help='markdown file or folder to open')
    parser.add_argument('--self-test', action='store_true', help='check that MD Reader works on this computer, then exit')
    parser.add_argument('--check', action='store_true', help='check that the system packages it needs are installed, then exit')
    parser.add_argument('--safe-rendering', action='store_true', help='draw without the GPU (try this if the window stays blank)')
    parser.add_argument('--no-sandbox', action='store_true', help="turn off WebKit's process sandbox (troubleshooting only)")
    parser.add_argument('--dev', action='store_true', help='enable the web inspector (F12, or right-click > Inspect Element)')
    parser.add_argument('--version', action='version', version='MD Reader ' + VERSION)
    args = parser.parse_args(argv)

    if args.check:
        results, facts = basic_checks()
        _, failed = print_report(results, system_facts() + facts, title='system check')
        return 1 if failed else 0

    tune_environment(args.safe_rendering or bool(read_settings().get('safeRendering')))
    if args.self_test:
        return run_self_test(args)
    try:
        load_gtk()
        markdown()
    except Exception as ex:
        log('fatal: {!r}'.format(ex))
        sys.stderr.write('MD Reader cannot start: {}\nRun linux/install.sh to install what it needs, '
                         'or "mdreader --check" to see what is missing.\n'.format(ex))
        return 1
    App(args).run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
