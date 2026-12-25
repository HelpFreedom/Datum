#!/bin/bash
# Собирает /Applications/Datum.app — ярлык для запуска проекта Datum.
# .app запускает electron напрямую, поэтому в Dock видно имя и значок Datum,
# а не «Electron», и аргументы (путь к проекту) проходят насквозь.
set -euo pipefail

ROOT="/Users/ejaysss/Datum"
APP="/Applications/Datum.app"
LOG="$HOME/.local/state/datum/window.log"
ELECTRON="$ROOT/node_modules/electron/dist/electron"
MAIN="$ROOT/apps/shell/dist/main/main.js"

[[ -x "$ELECTRON" ]] || { echo "нет Electron: $ELECTRON"; exit 1; }
[[ -f "$MAIN" ]] || { echo "нет собранной оболочки: $MAIN"; exit 1; }

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# Логотип: тёмный квадрат с «D» цветом акцента Datum.
ICON_OK=0
if python3 -c "import PIL" 2>/dev/null; then
  python3 - "$APP/Contents/Resources" <<'PY'
import sys, os
from PIL import Image, ImageDraw, ImageFont
out = sys.argv[1]
sizes = [16, 32, 64, 128, 256, 512, 1024]
base = None
for s in sizes:
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = max(1, s // 16)
    d.rounded_rectangle([pad, pad, s - pad, s - pad], radius=s // 5,
                        fill=(12, 17, 24, 255), outline=(95, 179, 255, 255),
                        width=max(1, s // 48))
    # буква D
    try:
        font = ImageFont.truetype("/System/Library/Fonts/SFNSRounded.ttf", int(s * 0.56))
    except Exception:
        font = ImageFont.load_default()
    text = "D"
    box = d.textbbox((0, 0), text, font=font)
    d.text(((s - (box[2] - box[0])) / 2 - box[0], (s - (box[3] - box[1])) / 2 - box[1]),
           text, font=font, fill=(95, 179, 255, 255))
    img.save(os.path.join(out, f"icon_{s}.png"))
    if s == 1024:
        base = img
base.save(os.path.join(out, "icon.png"))
PY
  ICON_OK=1
fi

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Datum</string>
  <key>CFBundleDisplayName</key><string>Datum</string>
  <key>CFBundleIdentifier</key><string>app.datum.desktop</string>
  <key>CFBundleVersion</key><string>0.1.2</string>
  <key>CFBundleShortVersionString</key><string>0.1.2</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>Datum</string>
  <key>CFBundleIconFile</key><string>Datum</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.graphics-design</string>
</dict>
</plist>
PLIST

# Запускалка: тот же каталог проекта и тот же журнал, что у scripts/datum.
cat > "$APP/Contents/MacOS/Datum" <<LAUNCH
#!/bin/bash
# Ярлык Datum. Аргументы: путь к проекту (необязательно).
LOG="$LOG"
mkdir -p "\$(dirname "\$LOG")"
{ echo; echo "=== \$(date '+%F %T') datum \${*:-} (из ярлыка)"; } >> "\$LOG"
cd "$ROOT"
exec "$ELECTRON" "$MAIN" "\$@" >> "\$LOG" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/Datum"

if [[ $ICON_OK -eq 1 ]]; then
  ICONSET="$APP/Contents/Resources/Datum.iconset"
  mkdir -p "$ICONSET"
  R="$APP/Contents/Resources"
  for pair in "16 16x16" "32 16x16@2x" "32 32x32" "64 32x32@2x" "128 128x128" \
              "256 128x128@2x" "256 256x256" "512 256x256@2x" "512 512x512" "1024 512x512@2x"; do
    set -- $pair
    cp "$R/icon_$1.png" "$ICONSET/icon_$2.png"
  done
  iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/Datum.icns" 2>/dev/null || true
  rm -rf "$ICONSET" "$R"/icon_*.png
fi

touch "$APP"
echo "готово: $APP"
ls -1 "$APP/Contents" "$APP/Contents/Resources" | head -12
