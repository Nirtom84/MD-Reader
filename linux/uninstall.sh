#!/usr/bin/env bash
# MD Reader - removes what linux/install.sh added for the current user.
#
#   bash linux/uninstall.sh                  remove the command, menu entry and icon
#   bash linux/uninstall.sh --remove-data    also remove settings, recent files and the log
#
# System packages (GTK, WebKitGTK, markdown-it-py) are left alone: other programs may use them.

set -euo pipefail

remove_data=0
for arg in "$@"; do
    case "$arg" in
        --remove-data) remove_data=1 ;;
        -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
    esac
done

data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/mdreader"
cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}/mdreader"

for f in "$HOME/.local/bin/mdreader" \
         "$data_dir/applications/mdreader.desktop" \
         "$data_dir/icons/hicolor/scalable/apps/mdreader.svg"; do
    if [ -e "$f" ]; then
        rm -f -- "$f"
        echo "Removed $f"
    fi
done
update-desktop-database "$data_dir/applications" >/dev/null 2>&1 || true

if [ "$remove_data" -eq 1 ]; then
    for d in "$config_dir" "$cache_dir"; do
        if [ -d "$d" ]; then
            rm -rf -- "$d"
            echo "Removed $d"
        fi
    done
else
    echo "Settings were kept in $config_dir (use --remove-data to delete them)."
fi
