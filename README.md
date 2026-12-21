# MD Reader

A standalone window for reading markdown files: rendered text, a table of contents, a folder
sidebar with search, and automatic refresh when the file changes. It also reads markdown
straight from the web, such as `https://example.com/readme.md`.

It runs on Windows and Linux. Both use the same page inside the window (`app/`); each system has
its own small host program that opens the window, reads files and converts markdown.

## Setting it up on Windows

Needs Windows 10 or 11, PowerShell 7.2 or later, and the WebView2 runtime (built into
Windows 11). The binaries are not kept in the repository, so a fresh copy needs three steps,
run from this folder. None of them need admin rights.

```powershell
pwsh -File Get-Dependencies.ps1   # Microsoft's WebView2 SDK from nuget.org, checksum and signature checked
pwsh -File Build.ps1              # icon, launcher and helper, using the C# compiler that ships with Windows
pwsh -File Install.ps1 -StartMenu # "Open with" entry and Start menu shortcut, current user only
```

## Setting it up on Linux

Needs Python 3, GTK 3, WebKitGTK and markdown-it-py, all from the distribution's own packages.
Nothing is compiled. From this folder:

```bash
bash linux/install.sh
```

The script installs whichever of those packages are missing (the only step that uses `sudo`;
it knows `dnf`, `apt` and `pacman`), then adds the `mdreader` command, a menu entry and an
*Open with* entry for markdown files, for the current user only. Then check that everything
works on that computer:

```bash
mdreader --self-test
```

That opens a window for a few seconds, walks it through a sample document, and prints a list of
PASS / FAIL lines. The same report is saved in `~/.cache/mdreader/selftest/`.

| Command | What it does |
|:--------|:-------------|
| `bash linux/install.sh --default` | Also makes MD Reader the default app for markdown files |
| `bash linux/install.sh --no-deps` | Never installs packages, only reports what is missing |
| `bash linux/uninstall.sh` | Removes the command, menu entry and icon (`--remove-data` also removes settings) |
| `mdreader --check` | Lists the packages MD Reader needs and whether each is installed |
| `mdreader --safe-rendering` | Draws without the GPU. Try this if the window stays blank |

> [!NOTE]
> A blank window is nearly always WebKitGTK's GPU drawing, most often with the NVIDIA driver.
> If `--safe-rendering` fixes it, add `"safeRendering": true` to the settings file (see *Options*)
> so the menu entry uses it too.

## Using it

- **Open a file:** on Windows, double-click `MDReader.exe`; on Linux, pick *MD Reader* from the
  application menu. Or right-click a `.md` file and pick *Open with > MD Reader*. Dropping a
  file onto the window also works.
- **Make it the default:** on Windows, right-click a `.md` file > *Open with* > *Choose another
  app* > *MD Reader* > *Always* (Windows only lets you make that choice yourself). On Linux,
  use `install.sh --default`, or your file manager's *Open with* dialog.
- **From a terminal:**

```powershell
& "C:\Tools\MD Reader\MDReader.exe" C:\notes\readme.md
& "C:\Tools\MD Reader\MDReader.exe" https://example.com/readme.md
```

```bash
mdreader ~/notes/readme.md      # a file
mdreader ~/notes                # or a folder to browse
mdreader https://example.com/readme.md
```

### Web documents

Click the globe button in the toolbar (or press `Ctrl+L`), paste the address of a markdown file
and press Enter. A link dragged in from your browser, or given on the command line, works too.

- Links in a web document to other `.md` files open in MD Reader; links to anything else open in
  your browser. Links in your own files to web `.md` files also open in MD Reader.
- A GitHub file page (`github.com/.../blob/...`) is fetched as the plain file behind it.
- A web document cannot be edited, so the Edit button gives way to one that opens the page in
  your browser.
- A web document does not refresh by itself. Press `F5` to download it again.
- Web addresses appear in the *Recent* list on the start page, alongside files.

### What is in the window

| Area | What it does |
|:-----|:-------------|
| Contents tab | Headings of the open file. Click to jump; the current section is highlighted as you scroll. |
| Files tab | Markdown files in the same folder. Click folders to browse, the arrow to go up. |
| Search box | Finds text in every markdown file in the listed folder and below. Click a hit to open the file at that spot. |
| Toolbar | Back / forward, open a file, open a web address, edit (or open in browser), text size, page width, theme, print, save as PDF. |

The page re-renders by itself within about a second of the file being saved, and keeps your place.
The green dot beside the file name blinks when that happens.

### Keyboard

| Keys | Action |
|:-----|:-------|
| `Ctrl+O` | Open a file |
| `Ctrl+L` | Open a web address |
| `Ctrl+F` | Find in this page |
| `Ctrl+Shift+F` | Search the folder |
| `Ctrl+B` | Show or hide the sidebar |
| `Ctrl+E` | Edit the file (Windows: Notepad++ if installed, otherwise Notepad. Linux: Kate, KWrite, gedit or the first other editor found) |
| `Ctrl+P` | Print |
| `Ctrl` + `+` / `-` / `0` | Zoom in, out, reset |
| `Alt+Left` / `Alt+Right` | Back / forward |
| `F5` | Reload (downloads a web document again) |
| `Esc` | Clear search highlights |

## How it works

The page in `app/` does the display work: it cleans the converted HTML, colours code, and builds
the contents list, folder list and search results. The host program does everything that needs
the computer: opening the window, reading files, converting markdown, watching for changes.
The two talk by passing messages inside the window; the same messages on both systems.

| Path | Purpose |
|:-----|:--------|
| `app/` | The page inside the window (`viewer.html`, `viewer.css`, `viewer.js`, `theme.js`), shared by both systems |
| `MDReader.ps1` | Windows host: WebView2 window (the engine in Edge), markdown converted with Markdig, which ships with PowerShell 7 |
| `MDReader.exe` | Windows launcher, built by `Build.ps1`: starts `MDReader.ps1` with no console window |
| `lib/` | Windows, created during setup: Microsoft's WebView2 SDK DLLs and a small helper DLL |
| `Get-Dependencies.ps1` | Windows: downloads the WebView2 SDK (pinned to v1.0.4370.26) and verifies it |
| `src/` + `Build.ps1` | Windows: source for the launcher and helper; `Build.ps1` rebuilds them and the icon |
| `Install.ps1` / `Uninstall.ps1` | Windows: add or remove the *Open with* entry (current user only) |
| `linux/mdreader.py` | Linux host: GTK window with WebKitGTK, markdown converted with markdown-it-py |
| `linux/install.sh` / `uninstall.sh` | Linux: add or remove the command, menu entry and icon (current user only) |

Settings, recent files and the log (`mdreader.log`) live in `%LOCALAPPDATA%\MDReader` on Windows
and `~/.config/mdreader` on Linux.

> [!NOTE]
> The *Open with* entry on Windows and the `mdreader` command on Linux store the full path to
> this folder. If you move the folder, run the install script again.

## Safety notes

- Nothing listens on the network. The page and the host program talk only through the web
  view's own message channel.
- Web documents are downloaded by the host program, never by the page, and only when you ask for
  one. No cookies are kept or sent, no sign-in details are offered (on Windows, not even your
  Windows account), redirects are followed at most 5 times and never from `https` down to `http`,
  and anything over 8 MB, not text, or a normal web page (HTML) is refused. The request names
  itself `MDReader/<version>` and carries nothing else about you.
- A web document gets the same cleaning as a local file, and more: it cannot link to or show
  anything on your computer. Links and images that point at local files are removed, and the host
  program refuses local files while a web document is showing.
- Markdown can contain raw HTML. It is rebuilt from an allowlist before display, and the page's
  content security policy blocks any script that is not part of MD Reader itself. Only the style
  classes markdown itself produces are kept, so a document cannot dress itself up as part of the
  MD Reader window.
- Links to web pages open in your normal browser. Links to other markdown or text files open in
  MD Reader. Links to anything else are only *shown* in the file manager, never run. Only plain
  `http(s)` and `mailto` addresses are handed to the browser or mail program; one with spaces,
  quotes or control characters in it is dropped.
- Images load from the document's folder or over `https`. A page with remote images will contact
  that site when opened, the same as viewing it in a browser.
- On Windows, a document cannot reach other computers through file sharing. An image or link
  written as a share path (`\\server\share\...`) works only when the open document itself came
  from that server; anything else is removed. Without this, opening a file from someone else
  could make Windows offer your sign-in to a server the file names, with no click needed for an
  image. Files you open yourself from a share (Open, drag and drop, the command line, Recent)
  work as before.
- Only ordinary files are read: documents up to 8 MB and images up to 64 MB. Device names and
  special files such as a Linux FIFO are refused, so a planted one cannot hang the window.
- On Linux the web view keeps no cookies, cache or site data on disk, and runs inside
  WebKitGTK's process sandbox.

## Options

Edit the settings file while MD Reader is closed: `%LOCALAPPDATA%\MDReader\settings.json` on
Windows, `~/.config/mdreader/settings.json` on Linux.

```json
{ "theme": "auto", "editor": "C:\\Program Files\\Notepad++\\notepad++.exe" }
```

| Setting | Meaning |
|:--------|:--------|
| `theme` | `auto`, `light`, `sepia`, `dark` or `matrix`. The theme menu in the toolbar sets it for you |
| `editor` | The program the Edit button starts. On Linux a command name such as `"kate"` is enough |
| `safeRendering` | Linux only. `true` draws without the GPU, the same as `mdreader --safe-rendering` |

For changing the page itself, `pwsh -File MDReader.ps1 -Dev somefile.md` on Windows or
`mdreader --dev somefile.md` on Linux turns on the browser's developer tools (F12).
