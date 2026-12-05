#!/usr/bin/env bash
# MD Reader - Linux setup.
#
# Adds, for the current user only:
#   ~/.local/bin/mdreader                           the command
#   ~/.local/share/applications/mdreader.desktop    menu entry and "Open with" for markdown files
#   ~/.local/share/icons/.../mdreader.svg           the icon
#
# sudo is used only if system packages are missing (GTK, WebKitGTK, markdown-it-py).
# MD Reader runs from this folder; if you move the folder, run this script again.
#
#   bash linux/install.sh              set up
#   bash linux/install.sh --default    also make MD Reader the default app for markdown files
#   bash linux/install.sh --no-deps    never install system packages, only report what is missing

set -euo pipefail

make_default=0
install_deps=1
for arg in "$@"; do
    case "$arg" in
        --default) make_default=1 ;;
        --no-deps) install_deps=0 ;;
        -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" -eq 0 ]; then
    echo "Run this as your normal user, not with sudo. It asks for sudo itself if packages are missing." >&2
    exit 1
fi

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app="$here/mdreader.py"
bin_dir="$HOME/.local/bin"
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
desktop_file="$data_dir/applications/mdreader.desktop"
icon_file="$data_dir/icons/hicolor/scalable/apps/mdreader.svg"

for f in "$app" "$here/mdreader.svg" "$here/../app/viewer.html"; do
    [ -f "$f" ] || { echo "Missing $f - run this from a complete copy of MD Reader." >&2; exit 1; }
done

# The system Python is the one the distribution's GTK and WebKit packages are installed for.
py=/usr/bin/python3
[ -x "$py" ] || py="$(command -v python3 || true)"

# ---------------------------------------------------------------- system packages

deps_ok() { [ -n "$py" ] && "$py" "$app" --check >/dev/null 2>&1; }

if deps_ok; then
    echo "System packages: already installed."
elif [ "$install_deps" -eq 0 ]; then
    echo "System packages are missing (--no-deps given, so nothing was installed):"
    [ -n "$py" ] && "$py" "$app" --check || true
else
    # "optional" adds footnote support; MD Reader works without it.
    if command -v dnf >/dev/null 2>&1; then              # Fedora, Nobara, Bazzite ...
        required=(python3 python3-gobject webkit2gtk4.1 python3-markdown-it-py)
        optional=(python3-mdit-py-plugins)
        install=(sudo dnf install -y)
    elif command -v apt-get >/dev/null 2>&1; then        # Debian, Ubuntu, Mint, Pop!_OS ...
        required=(python3 python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 python3-markdown-it)
        optional=(python3-mdit-py-plugins)
        install=(sudo apt-get install -y)
    elif command -v pacman >/dev/null 2>&1; then         # Arch, EndeavourOS, CachyOS ...
        required=(python python-gobject webkit2gtk-4.1 python-markdown-it-py)
        optional=(python-mdit_py_plugins)
        install=(sudo pacman -S --needed --noconfirm)
    else
        echo "This script knows dnf, apt and pacman, and found none of them." >&2
        echo "Install these with your package manager, then run this script again:" >&2
        echo "  Python 3, PyGObject (GTK 3), WebKitGTK 4.1 for GTK 3 with its introspection data," >&2
        echo "  markdown-it-py, and optionally mdit-py-plugins" >&2
        exit 1
    fi
    echo "Installing system packages (sudo will ask for your password):"
    echo "  ${install[*]} ${required[*]}"
    "${install[@]}" "${required[@]}"
    echo "  ${install[*]} ${optional[*]}   (optional)"
    "${install[@]}" "${optional[@]}" || echo "  Optional package not available - footnotes will show as plain text."

    py=/usr/bin/python3
    [ -x "$py" ] || py="$(command -v python3)"
    if ! deps_ok; then
        echo >&2
        echo "Something MD Reader needs is still missing:" >&2
        "$py" "$app" --check >&2 || true
        exit 1
    fi
fi

# ---------------------------------------------------------------- command, menu entry, icon

sq() { printf "'%s'" "${1//\'/\'\\\'\'}"; }       # single-quote a value for a shell script

mkdir -p "$bin_dir" "$(dirname "$desktop_file")" "$(dirname "$icon_file")"

cat > "$bin_dir/mdreader" <<EOF
#!/bin/sh
# Starts MD Reader. Written by linux/install.sh - run that again if the folder moves.
exec $(sq "${py:-python3}") $(sq "$app") "\$@"
EOF
chmod +x "$bin_dir/mdreader"
echo "Command:     $bin_dir/mdreader"

install -m 644 "$here/mdreader.svg" "$icon_file"
echo "Icon:        $icon_file"

exec_path="$bin_dir/mdreader"
exec_path="${exec_path//\\/\\\\}"
exec_path="${exec_path//\"/\\\"}"
cat > "$desktop_file" <<EOF
[Desktop Entry]
Type=Application
Name=MD Reader
GenericName=Markdown Reader
Comment=Read markdown files
Exec="$exec_path" %f
Icon=mdreader
Terminal=false
Categories=Office;Viewer;
MimeType=text/markdown;text/x-markdown;
Keywords=markdown;md;reader;viewer;
StartupNotify=true
StartupWMClass=mdreader
EOF
echo "Menu entry:  $desktop_file"

update-desktop-database "$data_dir/applications" >/dev/null 2>&1 || true
gtk-update-icon-cache -q -t -f "$data_dir/icons/hicolor" >/dev/null 2>&1 || true

if [ "$make_default" -eq 1 ]; then
    if xdg-mime default mdreader.desktop text/markdown text/x-markdown; then
        echo "Default app:  MD Reader now opens markdown files."
    else
        echo "Could not set the default app; choose MD Reader with 'Open with' in your file manager instead."
    fi
fi

case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *) echo
       echo "Note: $bin_dir is not on your PATH, so the 'mdreader' command needs its full path"
       echo "      (the menu entry and 'Open with' work either way)." ;;
esac

echo
echo "Done. Check that it works on this computer:"
echo "  $bin_dir/mdreader --self-test"
