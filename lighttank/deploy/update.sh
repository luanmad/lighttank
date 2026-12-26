#!/usr/bin/env bash
# lighttank 升级 / 打补丁脚本
#
# 用法（在服务器上，root 或能 sudo 的账号）：
#   sudo ./deploy/update.sh                          # 自动用 /tmp 里最新的 lighttank-*.tar.gz
#   sudo ./deploy/update.sh /tmp/lighttank-v1.0.1.tar.gz
#   sudo ./deploy/update.sh --rollback              # 回滚到上一次备份
#   sudo ./deploy/update.sh --check                 # 只做体检，不改文件
#
# 上传的包一般就丢在 /tmp（scp xxx.tar.gz user@host:/tmp/），不带参数时脚本会自己找。
#
# 做什么：
#   1. 解包 → 校验 index.html 完整性并读出里面的版本号
#   2. 备份当前 index.html（带时间戳，保留最近 10 份）
#   3. 只有 index.html 变化就只换静态文件，不动服务（nginx 直接读磁盘，无需 reload）
#      只有 server.py 变化才重启 systemd
#   4. 体检：/api/ping、首页版本号、WebSocket 101 握手；任一失败自动回滚
#
# 说明：本游戏的规则/音效/图标全在 index.html 里，server.py 只是 WS 中继 + 战绩库。
#      绝大多数补丁只换 index.html，玩家刷新页面就生效，不需要停服。
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/app/games/lighttank}"
RUN_USER="${RUN_USER:-okppt}"
SVC="${SVC:-lighttank}"
PORT="${PORT:-8888}"
# 公网入口（经 nginx）。设成空字符串可跳过公网体检：PUBLIC_BASE= sudo ./update.sh
PUBLIC_BASE="${PUBLIC_BASE-https://games.okppt.cc/arcade/lighttank}"
BACKUP_DIR="$APP_DIR/backups"
KEEP=10

c_ok()   { printf '\033[32m%s\033[0m\n' "$*"; }
c_bad()  { printf '\033[31m%s\033[0m\n' "$*"; }
c_info() { printf '\033[36m%s\033[0m\n' "$*"; }
die()    { c_bad "✗ $*"; exit 1; }

# root 才能改属主；非 root 但目录可写时（比如自测）也能跑，只是不设 -o/-g
OWN=()
need_root() {
  if [ "$(id -u)" = "0" ]; then OWN=(-o "$RUN_USER" -g "$RUN_USER"); return; fi
  [ -d "$APP_DIR" ] && [ -w "$APP_DIR" ] || die "请用 root 或 sudo 运行（或让当前账号对 $APP_DIR 有写权限）"
  c_info "提示：非 root 运行，文件属主保持不变"
}

check_env() {
  [ -d "$APP_DIR" ] || die "安装目录不存在：$APP_DIR（首次部署请按 DEPLOY.md 第三、四节做）"
  [ -f "$APP_DIR/index.html" ] || die "$APP_DIR/index.html 不存在，这不像一个已部署的目录"
  systemctl cat "$SVC" >/dev/null 2>&1 || c_info "提示：没找到 systemd 服务 $SVC（可能还没装服务，只测静态部分）"
}

# ---------- 体检 ----------
health() {
  local ver_ok=1 ws_ok=1 ping_ok=1
  # 1) 应用端口
  if curl -fsS --max-time 5 "http://127.0.0.1:$PORT/api/ping" 2>/dev/null | grep -q '"ok"'; then
    c_ok "  ✓ /api/ping 正常"
  else
    c_bad "  ✗ /api/ping 不通（服务没起？端口不对？）"; ping_ok=0
  fi
  # 2) 首页 + 版本号
  local ver
  ver=$(curl -fsS --max-time 5 "http://127.0.0.1:$PORT/" 2>/dev/null | grep -o 'v1\.[0-9][0-9.]*' | head -1 || true)
  if [ -n "$ver" ]; then c_ok "  ✓ 首页可访问，版本 $ver"; else c_bad "  ✗ 首页取不到版本号"; ver_ok=0; fi
  # 3) WebSocket 握手（server.py 自己的 /ws）
  # 注意：101 之后连接转成 WS，curl 会一直等数据直到 --max-time（退出码 28），这是正常的，
  # 所以把响应头先落到文件再判，别用管道（pipefail 下 curl 的 28 / SIGPIPE 会误判成失败）
  local key hdrf="/tmp/.lt_ws_$$"
  key=$(head -c 16 /dev/urandom | base64)
  curl -s -i -N --http1.1 --max-time 2 \
      -H "Connection: Upgrade" -H "Upgrade: websocket" \
      -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: $key" \
      "http://127.0.0.1:$PORT/ws" > "$hdrf" 2>/dev/null || true
  if head -1 "$hdrf" 2>/dev/null | grep -q "101"; then
    c_ok "  ✓ WebSocket 101 握手正常"
  else
    c_bad "  ✗ WebSocket 没回 101"; ws_ok=0
  fi
  rm -f "$hdrf"

  # 4) 公网链路（经 nginx）：本机全绿但反代没配，玩家看到的照样是 404，
  #    所以这一项要单独测。它不是补丁的问题，只提示，不触发回滚。
  if [ -n "${PUBLIC_BASE:-}" ]; then
    local pc wc
    # 注意：curl 失败时 -w 仍会打印 000，所以不能再 `|| echo 000`（会拼成 000000）
    pc=$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 "$PUBLIC_BASE/api/ping" 2>/dev/null) || pc=000
    case "$pc" in
      200) c_ok "  ✓ 公网 api/ping 正常（$PUBLIC_BASE/api/ping）" ;;
      000) c_info "  · 公网链路未测（域名没解析到本机 / 本机出网受限）" ;;
      *)   c_bad "  ✗ 公网 api/ping 返回 $pc —— nginx 没把 /arcade/lighttank/api/ 转给 127.0.0.1:$PORT"
           c_info "    本机链路是通的，所以补丁没问题；要改的是 nginx（见 DEPLOY.md 第九节「公网 404」）" ;;
    esac
    local wkey whdr="/tmp/.lt_pws_$$"
    wkey=$(head -c 16 /dev/urandom | base64)
    curl -s -i -N --http1.1 --max-time 4 \
        -H "Connection: Upgrade" -H "Upgrade: websocket" \
        -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: $wkey" \
        "$PUBLIC_BASE/ws" > "$whdr" 2>/dev/null || true
    if head -1 "$whdr" 2>/dev/null | grep -q "101"; then
      c_ok "  ✓ 公网 WebSocket 101 正常（联机走自建中继）"
    elif head -1 "$whdr" 2>/dev/null | grep -q "404"; then
      c_bad "  ✗ 公网 /ws 返回 404 —— 联机会退回公共 MQTT 中转（往返 600ms 起，这就是卡的原因之一）"
    elif [ "$pc" != "000" ]; then
      c_bad "  ✗ 公网 /ws 没有回 101（不是 404，可能是 502：后端没起或端口不对）"
    else
      c_info "  · 公网 /ws 未测（同上，域名不可达）"
    fi
    rm -f "$whdr"
  fi

  [ "$ping_ok$ver_ok$ws_ok" = "111" ]
}

# ---------- 回滚 ----------
do_rollback() {
  need_root; check_env
  local last bver
  last=$(ls -1t "$BACKUP_DIR"/index.html.* 2>/dev/null | head -1 || true)
  [ -n "$last" ] || die "$BACKUP_DIR 里没有备份可回滚"
  bver=$(grep -o 'v1\.[0-9][0-9.]*' "$last" 2>/dev/null | head -1 || true)
  c_info "回滚到：$last（备份里的版本 ${bver:-未知}）"
  ls -1 "$BACKUP_DIR" | sed 's/^/    可用备份: /'
  install -m 644 "${OWN[@]}" "$last" "$APP_DIR/index.html"
  if [ -f "${last}.server.py" ]; then
    c_info "同时回滚 server.py 并重启服务"
    install -m 644 "${OWN[@]}" "${last}.server.py" "$APP_DIR/server.py"
    systemctl restart "$SVC"
    sleep 2
  fi
  health && c_ok "回滚完成" || die "回滚后体检仍不通过，手工看日志：journalctl -u $SVC -n 80"
}

# ---------- 补丁 ----------
do_update() {
  local pkg="$1"
  need_root; check_env
  [ -f "$pkg" ] || die "找不到安装包：$pkg"

  local tmp
  tmp=$(mktemp -d)
  trap 'rm -rf "${tmp:-}"' EXIT
  c_info "解包 $pkg"
  tar -xzf "$pkg" -C "$tmp" || die "解包失败（包坏了？）"

  local src
  src=$(find "$tmp" -maxdepth 2 -name index.html -type f | head -1)
  [ -n "$src" ] || die "包里没有 index.html"

  # 完整性：太小说明不是完整文件；能不能读出菜单和版本号
  local size newver
  size=$(stat -c%s "$src")
  [ "$size" -gt 500000 ] || die "index.html 只有 ${size} 字节，明显不完整（正常约 1 MB）"
  grep -q 'id="btnBot"' "$src" || die "index.html 里找不到开局按钮，文件不对"
  newver=$(grep -o 'v1\.[0-9][0-9.]*' "$src" | head -1 || true)
  c_ok "新版本：${newver:-未知}（$size 字节）"

  # 备份
  mkdir -p "$BACKUP_DIR"
  local stamp
  stamp=$(date +%Y%m%d-%H%M%S)
  cp -a "$APP_DIR/index.html" "$BACKUP_DIR/index.html.$stamp"
  c_ok "已备份旧版 → $BACKUP_DIR/index.html.$stamp"

  local restart=0
  if [ -f "$src" ] && [ -f "$(dirname "$src")/server.py" ]; then
    local a b
    a=$(md5sum "$(dirname "$src")/server.py" | cut -d' ' -f1)
    b=$(md5sum "$APP_DIR/server.py" 2>/dev/null | cut -d' ' -f1 || echo none)
    if [ "$a" != "$b" ]; then
      c_info "server.py 有变化 → 需要重启服务"
      cp -a "$APP_DIR/server.py" "$BACKUP_DIR/index.html.$stamp.server.py"
      install -m 644 "${OWN[@]}" "$(dirname "$src")/server.py" "$APP_DIR/server.py"
      restart=1
    else
      c_ok "server.py 无变化，不用重启"
    fi
  fi

  # 换静态文件（nginx alias 直接读磁盘，不用 reload）
  install -m 644 "${OWN[@]}" "$src" "$APP_DIR/index.html"
  c_ok "index.html 已替换"

  # 文档一起更新（有就拷）
  for f in DEPLOY.md README.md; do
    [ -f "$(dirname "$src")/$f" ] && install -m 644 "${OWN[@]}" "$(dirname "$src")/$f" "$APP_DIR/$f"
  done

  if [ "$restart" = "1" ]; then
    systemctl restart "$SVC"; sleep 2
    systemctl is-active --quiet "$SVC" && c_ok "服务已重启并运行" || { c_bad "服务没起来"; do_rollback; }
  fi

  c_info "体检："
  if health; then
    c_ok "补丁完成 → 版本 ${newver:-未知}"
    c_info "线上还需要一步：让浏览器别用旧缓存（玩家强刷，或在 nginx 里让 index.html 不缓存）"
  else
    c_bad "体检不通过，自动回滚"
    do_rollback
    die "已回滚，看日志：journalctl -u $SVC -n 80"
  fi

  # 只留最近 KEEP 份备份
  ls -1t "$BACKUP_DIR"/index.html.* 2>/dev/null | tail -n +$((KEEP+1)) | xargs -r rm -f
}

case "${1:-}" in
  --check)   need_root; check_env; c_info "体检："; health && c_ok "一切正常" || die "有问题（见上）" ;;
  --rollback) do_rollback ;;
  "")
    # 没带参数：默认用 /tmp 里最新的安装包（上传的包一般放这里）
    pkg=$(ls -1t /tmp/lighttank-*.tar.gz 2>/dev/null | head -1 || true)
    if [ -z "$pkg" ]; then
      echo "用法: $0 [安装包路径] | --check | --rollback"
      echo "     不带参数时会在 /tmp 里找最新的 lighttank-*.tar.gz"
      exit 1
    fi
    c_info "使用 /tmp 里最新的包：$pkg"
    do_update "$pkg"
    ;;
  *)         do_update "$1" ;;
esac
