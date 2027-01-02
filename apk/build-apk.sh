#!/usr/bin/env bash
# 光影坦克 · Android 打包脚本
# 作用：把"薄壳 WebView"APK 重新打一遍（壳不变，页面永远来自线上）
# 依赖：JDK 17+、Android build-tools 34、platform android-34
#
# 用法：
#   ./build-apk.sh                     # 用默认 sdk 路径
#   ANDROID_SDK=/Users/you/Library/Android/sdk ./build-apk.sh
#   VERSION_CODE=51 VERSION_NAME=1.0.51 ./build-apk.sh
#
# 说明：签名密钥 lighttank-release.jks 必须一直用同一个，否则新包不能覆盖安装旧包（会提示"签名冲突"）。

set -euo pipefail
cd "$(dirname "$0")"

SDK="${ANDROID_SDK:-/tmp/sdk}"
BT="$SDK/bt/android-14"                       # build-tools 目录
ANDROID_JAR="$SDK/pf/android-UpsideDownCake/android.jar"
JAVA_HOME="${JAVA_HOME:-/tmp/jdk}"

VERSION_CODE="${VERSION_CODE:-50}"
VERSION_NAME="${VERSION_NAME:-1.0.50}"
KS_PASS="${KS_PASS:-lighttank2027}"
OUT="lighttank-v${VERSION_NAME}.apk"

for f in "$BT/aapt2" "$BT/zipalign" "$BT/apksigner" "$BT/lib/d8.jar" "$ANDROID_JAR" "$JAVA_HOME/bin/javac"; do
  if [ ! -e "$f" ]; then echo "缺少构建组件：$f" >&2; exit 1; fi
done

# 页面和离线副本用同一份源文件，避免"包里那份"跟线上不是一版
if [ -f ../坦克对战-M1单机切片.html ]; then
  cp ../坦克对战-M1单机切片.html assets/index.html
  echo "已同步最新单文件版到 assets/index.html"
fi

rm -rf build && mkdir -p build/dex

"$BT/aapt2" compile --dir res -o build/res.zip
"$BT/aapt2" link -o build/base.apk \
  --manifest AndroidManifest.xml -I "$ANDROID_JAR" -A assets build/res.zip \
  --min-sdk-version 21 --target-sdk-version 34 \
  --version-code "$VERSION_CODE" --version-name "$VERSION_NAME" --auto-add-overlay

"$JAVA_HOME/bin/javac" -source 8 -target 8 -encoding UTF-8 -classpath "$ANDROID_JAR" \
  -d build/classes java/cc/okppt/lighttank/MainActivity.java

"$JAVA_HOME/bin/java" -cp "$BT/lib/d8.jar" com.android.tools.r8.D8 --release \
  --lib "$ANDROID_JAR" --min-api 21 --output build/dex build/classes/cc/okppt/lighttank/*.class

cp build/base.apk build/unsigned.apk
( cd build/dex && zip -q ../unsigned.apk classes.dex )
"$BT/zipalign" -f 4 build/unsigned.apk build/aligned.apk

"$BT/apksigner" sign --ks lighttank-release.jks --ks-key-alias lighttank \
  --ks-pass "pass:$KS_PASS" --key-pass "pass:$KS_PASS" \
  --v1-signing-enabled true --v2-signing-enabled true \
  --out "$OUT" build/aligned.apk

"$BT/apksigner" verify --print-certs "$OUT" | head -3
ls -la "$OUT"
echo "完成：$(pwd)/$OUT"
