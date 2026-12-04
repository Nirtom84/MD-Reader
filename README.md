# MD Reader

A standalone window for reading markdown files: rendered text, a table of contents, a folder
sidebar with search, and automatic refresh when the file changes.

## Setting it up

Needs Windows 10 or 11, PowerShell 7.2 or later, and the WebView2 runtime (built into
Windows 11). The binaries are not kept in the repository, so a fresh copy needs three steps,
run from this folder. None of them need admin rights.

```powershell
pwsh -File Get-Dependencies.ps1   # Microsoft's WebView2 SDK from nuget.org, checksum and signature checked
pwsh -File Build.ps1              # icon, launcher and helper, using the C# compiler that ships with Windows
pwsh -File Install.ps1 -StartMenu # "Open with" entry and Start menu shortcut, current user only
```

## Using it

- **Open a file:** double-click `MDReader.exe`, or right-click a `.md` file and pick
  *Open with > MD Reader*. Dropping a file onto the window also works.
- **Make it the default:** right-click a `.md` file > *Open with* > *Choose another app* >
  *MD Reader* > *Always*. Windows only lets you make that choice yourself.
- **From a terminal:**

```powershell
& "C:\Tools\MD Reader\MDReader.exe" C:\notes\readme.md
```

### What is in the window

| Area | What it does |
|:-----|:-------------|
| Contents tab | Headings of the open file. Click to jump; the current section is highlighted as you scroll. |
| Files tab | Markdown files in the same folder. Click folders to browse, the arrow to go up. |
| Search box | Finds text in every markdown file in the listed folder and below. Click a hit to open the file at that spot. |
| Toolbar | Back / forward, open, edit, text size, page width, theme, print, save as PDF. |

The page re-renders by itself within about a second of the file being saved, and keeps your place.
The green dot beside the file name blinks when that happens.

### Keyboard

| Keys | Action |
|:-----|:-------|
| `Ctrl+O` | Open a file |
| `Ctrl+F` | Find in this page |
| `Ctrl+Shift+F` | Search the folder |
| `Ctrl+B` | Show or hide the sidebar |
| `Ctrl+E` | Edit the file (Notepad++ if installed, otherwise Notepad) |
| `Ctrl+P` | Print |
| `Alt+Left` / `Alt+Right` | Back / forward |
| `Esc` | Clear search highlights |

## How it works

`MDReader.exe` is a tiny launcher that starts `MDReader.ps1` in PowerShell 7 with no console
window. The script converts markdown with Markdig (the engine that ships with PowerShell 7) and
shows the result in a WebView2 control, the same engine as Edge.

| Path | Purpose |
|:-----|:--------|
| `MDReader.ps1` | The program: window, markdown conversion, folder list, search, refresh, PDF |
| `app\` | The page inside the window (`viewer.html`, `viewer.css`, `viewer.js`, `theme.js`) and the icon |
| `lib\` | Created during setup: Microsoft's WebView2 SDK DLLs and a small helper DLL |
| `Get-Dependencies.ps1` | Downloads the WebView2 SDK (pinned to v1.0.4370.26) and verifies it |
| `src\` + `Build.ps1` | Source for the launcher and helper; `Build.ps1` rebuilds them and the icon |
| `Install.ps1` / `Uninstall.ps1` | Add or remove the *Open with* entry (current user only) |

Settings, recent files and the web view cache live in `%LOCALAPPDATA%\MDReader`. Errors are
written to `mdreader.log` in that folder.

> [!NOTE]
> The *Open with* entry stores the full path to `MDReader.exe`. If you move this folder, run
> `Install.ps1` again.

## Safety notes

- Nothing listens on the network. The page and the script talk through WebView2 messages only.
- Markdown can contain raw HTML. It is rebuilt from an allowlist before display, and the page's
  content security policy blocks any script that is not part of MD Reader itself.
- Links to web pages open in your normal browser. Links to other markdown or text files open in
  MD Reader. Links to anything else are only *shown* in File Explorer, never run.
- Images load from the document's folder or over `https`. A page with remote images will contact
  that site when opened, the same as viewing it in a browser.

## Options

Edit `%LOCALAPPDATA%\MDReader\settings.json` while MD Reader is closed:

```json
{ "theme": "auto", "editor": "C:\\Program Files\\Notepad++\\notepad++.exe" }
```

`theme` is `auto`, `light`, `sepia` or `dark`. `editor` is the program the Edit button starts.

Run `pwsh -File MDReader.ps1 -Dev somefile.md` to get DevTools (F12) when changing the page.
