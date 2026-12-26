# 光影坦克 · 部署与运维手册

| 项目 | 值 |
|---|---|
| 版本 | **v1.0.0** |
| 访问地址 | `https://games.okppt.cc/arcade/lighttank/` |
| 服务器系统 | Ubuntu 26.04 LTS |
| 运行用户 | `okppt` |
| 安装目录 | `/opt/app/games/lighttank` |
| 应用端口 | `127.0.0.1:8888`（**只监听回环，禁止公网直连**） |
| 反向代理 | nginx（TLS 在此终结） |
| 数据文件 | `/opt/app/games/lighttank/tank.db`（SQLite，WAL 模式） |
| 运行时依赖 | Python 3 标准库 + nginx + openssl，**无第三方 Python 包** |

---

## 一、整体结构

```
浏览器 ──https──▶ nginx (443, games.okppt.cc)
                    ├─ /arcade/lighttank/            → 静态 index.html（整个游戏就这一个文件）
                    ├─ /arcade/lighttank/ws          → 反代 127.0.0.1:8888/ws   （WebSocket 房间中继）
                    └─ /arcade/lighttank/api/*       → 反代 127.0.0.1:8888/api/*（房间心跳 / 战绩）
                                                        │
                                          server.py (8888, 用户 okppt)
                                                        └─ tank.db
```

三个要点，后面所有配置都围绕它们：

1. **游戏本体只有一个自包含的 `index.html`**（HTML/CSS/JS/音效全部内联），没有外部 js/css/字体资源，所以静态服务只需要放行这一个文件。
2. **前端会自动按“当前页面路径”拼接口地址**：页面在 `/arcade/lighttank/` 下，请求的就是
   `/arcade/lighttank/ws` 和 `/arcade/lighttank/api/ping`。nginx 只要把这两个前缀转给 server.py，代码不用改。
3. **server.py 挂了游戏也能玩**：前端发现连不上本地 WS / API，会自动退回公共 MQTT 大厅（延迟高一些，但功能齐全）。所以它属于“体验增强件”，不是硬依赖——出故障时页面不会白屏。

---

## 二、前置准备（一次性）

### 1. 装依赖

```bash
sudo apt update
sudo apt install -y python3 nginx openssl sqlite3 curl
python3 --version        # Ubuntu 26.04 自带 3.13+，够用
```

### 2. 建运行用户

```bash
# 已有 okppt 用户就跳过
id okppt || sudo useradd --system --create-home --shell /usr/sbin/nologin okppt
```

> 用 `--system` 建的是系统账号，不能登录。如果 `okppt` 已经是你的普通运维账号，直接用它，但注意**别给它 sudo 之外的多余权限**。

### 3. 建目录

```bash
sudo mkdir -p /opt/app/games/lighttank/logs
sudo chown -R okppt:okppt /opt/app/games/lighttank
sudo chmod 750 /opt/app/games/lighttank
```

---

## 三、安装应用

把发布包解开到安装目录：

```bash
# 方式 A：用打好的包
sudo -u okppt tar -xzf lighttank-v1.0.0.tar.gz -C /tmp
sudo -u okppt cp -a /tmp/lighttank/. /opt/app/games/lighttank/

# 方式 B：直接上传两个文件
#   index.html、server.py  →  /opt/app/games/lighttank/
sudo -u okppt install -m 640 index.html /opt/app/games/lighttank/index.html
sudo -u okppt install -m 640 server.py  /opt/app/games/lighttank/server.py
```

**装完先手工跑一次**，确认权限和依赖没问题再上 systemd：

```bash
sudo -u okppt bash -c 'cd /opt/app/games/lighttank && python3 server.py --host 127.0.0.1 --port 8888 --http'
```

另开一个终端验证：

```bash
curl -s http://127.0.0.1:8888/api/ping
# 期望：{"ok": 1, "ts": 1766xxxxxx}
```

看到 `ok:1` 就 `Ctrl+C` 停掉，交给 systemd 托管。

> 第一次运行会在安装目录生成 `tank.db`（含 `-wal`/`-shm` 两个旁文件），属主必须是 `okppt`，否则后面写入会报 `unable to open database file`。

---

## 四、systemd 服务

```bash
sudo cp /opt/app/games/lighttank/deploy/lighttank.service /etc/systemd/system/lighttank.service
sudo systemctl daemon-reload
sudo systemctl enable --now lighttank
sudo systemctl status lighttank --no-pager
```

unit 文件已经在 `/opt/app/games/lighttank/deploy/lighttank.service`，关键几行：

| 配置 | 作用 |
|---|---|
| `--host 127.0.0.1 --port 8888 --http` | 只监听回环、只跑明文 HTTP（TLS 交给 nginx）；不加 `--http` 会额外起一个 8889 自签 HTTPS，公网部署没必要 |
| `ReadWritePaths=/opt/app/games/lighttank` | 配合 `ProtectSystem=strict`，只允许写安装目录（tank.db、logs） |
| `Restart=always` + `StartLimitBurst=5` | 崩了自动拉起；60 秒内崩 5 次就不再重试（避免端口被占时刷屏） |
| `StandardOutput=append:.../logs/server.log` | 日志落到文件，方便轮转和排查 |

常用命令：

```bash
sudo systemctl start   lighttank
sudo systemctl stop    lighttank
sudo systemctl restart lighttank
sudo systemctl status  lighttank --no-pager -l
journalctl -u lighttank -n 100 --no-pager
tail -f /opt/app/games/lighttank/logs/server.log
```

---

## 五、nginx 反向代理

### 1. 放片段

```bash
sudo cp /opt/app/games/lighttank/deploy/lighttank-nginx.conf /etc/nginx/snippets/lighttank.conf
```

### 2. 在 games.okppt.cc 的 server 块里 include

```nginx
server {
    listen 443 ssl http2;
    server_name games.okppt.cc;

    ssl_certificate     /etc/letsencrypt/live/games.okppt.cc/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/games.okppt.cc/privkey.pem;

    # ↓ 加这一行（放在其他 location 之外、server 块之内）
    include /etc/nginx/snippets/lighttank.conf;

    # …你原有的其他 location…
}
```

片段里做了 5 件事，逐条说明**为什么**：

| location | 作用 | 不写会怎样 |
|---|---|---|
| `= /arcade/lighttank` | 301 到带斜杠的地址 | 页面里 api 走的是相对路径，少个斜杠就会请求到 `/arcade/api/...` → 404 |
| `= /arcade/lighttank/` → `index.html` | 目录访问落到游戏页 | 目录 403 / 自动索引 |
| `= /arcade/lighttank/index.html` | `alias` 到真实文件 | 404 |
| `= /arcade/lighttank/ws` | 反代到 `8888/ws`，带 `Upgrade`/`Connection` 头、超时 3600s | 握手失败 → 前端退回 MQTT，房主权威同步延迟明显变高 |
| `/arcade/lighttank/api/` | 反代到 `8888/api/` | 房间心跳/战绩上报不到服务器，`/api/rooms` 永远空 |
| `/arcade/lighttank/` | 其余子路径 `return 404` | **`server.py` 源码和 `tank.db` 会被直接下载**（严重信息泄露） |

### 3. 校验并生效

```bash
sudo nginx -t && sudo systemctl reload nginx
```

> `nginx -t` 报 `duplicate location` 说明你原来的 server 块里已经有 `/arcade/` 相关规则，需要合并，别硬套。

---

## 六、HTTPS 证书

域名 `games.okppt.cc` 若已有证书，跳过本节，只确认 `nginx -t` 通过即可。

需要新签：

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d games.okppt.cc
sudo systemctl list-timers | grep certbot     # 确认自动续期定时器在
sudo certbot renew --dry-run                   # 演练续期
```

> 强制 HTTPS 的 80→443 跳转建议放在**整个站点级别**（`server { listen 80; return 301 https://$host$request_uri; }`），不要写在 lighttank 片段里，避免和其他应用的跳转规则打架。

---

## 七、验收清单（部署完逐条执行）

```bash
# 1. 服务活着
systemctl is-active lighttank                     # → active

# 2. 本机接口通
curl -s http://127.0.0.1:8888/api/ping            # → {"ok":1,...}

# 3. 走 nginx 的页面（要 200，且 Content-Type 是 text/html）
curl -sI https://games.okppt.cc/arcade/lighttank/ | head -3

# 4. 少斜杠会 301
curl -sI https://games.okppt.cc/arcade/lighttank | head -3

# 5. API 走通
curl -s https://games.okppt.cc/arcade/lighttank/api/ping
curl -s https://games.okppt.cc/arcade/lighttank/api/leaderboard | head -c 200

# 6. 源码和数据库不可下载（必须 404）
curl -s -o /dev/null -w "%{http_code}\n" https://games.okppt.cc/arcade/lighttank/server.py
curl -s -o /dev/null -w "%{http_code}\n" https://games.okppt.cc/arcade/lighttank/tank.db

# 7. WebSocket 握手（必须返回 101）
curl -i -s -N \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" \
  -H "Sec-WebSocket-Key: $(openssl rand -base64 16)" \
  https://games.okppt.cc/arcade/lighttank/ws | head -5
```

浏览器侧再验一次（这一条 curl 验证不了）：

1. 手机/电脑打开 `https://games.okppt.cc/arcade/lighttank/`
2. 进「在线房间」页，底部应显示 **本地服务器：已连接**
3. 两台设备各建一间房 → 能看到对方的房间和人数
4. 打一局，确认客端画面与房主一致、连杀大字和音效在客端也能出现

> 第 2 步若显示未连接，说明 `/api/ping` 没走通；此时游戏仍可玩（走 MQTT），但应作为故障处理，见第九节。

---

## 八、日常运维

### 1. 日志

| 位置 | 内容 |
|---|---|
| `/opt/app/games/lighttank/logs/server.log` | 启动横幅、每 5 秒一行的 WS 中继汇总（连接数、转发帧数） |
| `/opt/app/games/lighttank/logs/server.err.log` | 异常栈 |
| `journalctl -u lighttank` | systemd 侧的启停、崩溃记录 |
| `/var/log/nginx/access.log` | 访问日志（含 `/arcade/lighttank/`） |
| `/var/log/nginx/error.log` | 反代错误（502/504 会在这里） |

日志不会自动切割，建议加 logrotate：

```bash
sudo tee /etc/logrotate.d/lighttank >/dev/null <<'EOF'
/opt/app/games/lighttank/logs/*.log {
    daily
    rotate 14
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
    su okppt okppt
}
EOF
```

### 2. 备份（唯一有状态的东西就是 tank.db）

```bash
# 正确做法：用 sqlite3 的在线备份，别直接 cp（WAL 模式下会拷到不一致的快照）
sudo -u okppt sqlite3 /opt/app/games/lighttank/tank.db \
  ".backup '/opt/app/games/lighttank/backup/tank-$(date +%F).db'"
```

每日定时（`sudo crontab -u okppt -e`）：

```cron
# 每天 03:20 备份数据库，保留 14 天
20 3 * * * mkdir -p /opt/app/games/lighttank/backup && sqlite3 /opt/app/games/lighttank/tank.db ".backup '/opt/app/games/lighttank/backup/tank-$(date +\%F).db'" && find /opt/app/games/lighttank/backup -name 'tank-*.db' -mtime +14 -delete
```

> 这个库里存的是**房间心跳和对局战绩**，删了不影响开新局，但历史排行会丢。按需决定是否异地备份。

### 3. 升级前端（最常见操作，只换 index.html）

```bash
cd /opt/app/games/lighttank
sudo -u okppt cp index.html index.html.bak.$(date +%Y%m%d%H%M)

# 上传新文件后原子替换：mv 是原子的，避免用户正在加载时读到半个文件
sudo -u okppt install -m 640 /tmp/new-index.html ./index.html.new
sudo -u okppt mv -f ./index.html.new ./index.html

# 不用重启服务，刷新页面即可生效
curl -sI https://games.okppt.cc/arcade/lighttank/ | head -1
```

### 4. 升级后端（换了 server.py）

```bash
sudo -u okppt install -m 640 /tmp/new-server.py /opt/app/games/lighttank/server.py
sudo systemctl restart lighttank
sleep 1 && curl -s http://127.0.0.1:8888/api/ping
```

> 重启会断掉所有正在进行的 WS 连接。前端有重连逻辑（5 秒退避），但正在进行的那一局会掉到 MQTT 上或需要重进房间。**尽量在没人玩的时段做**。

### 5. 回滚

```bash
# 前端
sudo -u okppt mv -f index.html.bak.202601010930 index.html

# 后端：从 git 取上一个 tag
cd /opt/app/games/lighttank && sudo -u okppt git checkout v0.9.0 -- server.py
sudo systemctl restart lighttank
```

### 6. 常用巡检命令

```bash
systemctl is-active lighttank
ss -lntp | grep 8888                      # 应只有 127.0.0.1:8888
curl -s -o /dev/null -w "%{http_code} %{time_total}s\n" https://games.okppt.cc/arcade/lighttank/
sudo -u okppt sqlite3 /opt/app/games/lighttank/tank.db "select count(*) from rooms; select count(*) from matches;"
du -sh /opt/app/games/lighttank/tank.db*
```

---

## 九、故障排查

| 现象 | 先查什么 | 常见原因 / 处理 |
|---|---|---|
| 页面 404 | `curl -sI .../arcade/lighttank/` | 片段没 include；或 server 块里已有 `/arcade/` 冲突规则；`nginx -t` 看有没有 duplicate location |
| 页面 200 但一片空白 | 浏览器控制台 | 多半是 `index.html` 传坏（大小应为 1.0 MB 左右）或 `charset` 没设成 utf-8 |
| 页面能开，但一直显示「本地服务器：未连接」 | `curl .../arcade/lighttank/api/ping` | api location 没配 / `proxy_pass` 少了结尾斜杠（`/api` 与 `/api/` 差别很大）；或 server.py 没起 |
| **页面正常、`/api/ping` 却返回 nginx 的 404** | `nginx -T \| grep -n "arcade/lighttank" -A6` | nginx 只配了页面和 `/ws`，缺 `/arcade/lighttank/api/` 段（或 snippet 是旧版没 include 进来）。三条 location 缺一条就少一块功能，见下方 9.1 |
| 502 Bad Gateway | `systemctl status lighttank`、`ss -lntp \| grep 8888` | 服务没起 / 端口被占 / `ReadWritePaths` 权限不对导致启动即崩（看 `logs/server.err.log`） |
| WS 握手不是 101 | 上面第 7 条验收命令 | 少了 `Upgrade`/`Connection` 头；或上游是 https 而 proxy_pass 写了 http（反之亦然）；或中间还有一层 CDN 没开 WS |
| 联机很卡、双方不同步 | 房间页底部是否「已连接」 | WS 没通，退回公共 MQTT 了（公网 broker 排队，往返几百毫秒）。修通 WS 即恢复 |
| 手机玩一会儿黑屏 | 访问协议 | 必须 https（`https://games.okppt.cc/...`）。http 下浏览器拒绝 Wake Lock |
| 客端看不到连杀大字/音效 | 是否同一版本 | v1226p 起才修好客端连杀；确认两端都刷新到 v1.0.0（页面左下角有版本号） |
| `unable to open database file` | `ls -l tank.db*` | 属主不是 okppt；或 `ProtectSystem=strict` 但 `ReadWritePaths` 没包含安装目录 |
| `Address already in use` | `ss -lntp \| grep 8888` | 手工跑的那次还没退，或旧进程残留：`pkill -f 'server.py --host 127.0.0.1'` |

### 9.1 补齐缺的反代段（页面能开但接口/联机不通）

判断原则：`/arcade/lighttank/` 下有三条 location，各自负责一块，**少一条就少一块功能**：

| location | 管什么 | 少了会怎样 |
|---|---|---|
| `= /arcade/lighttank/index.html` | 页面本体 | 页面 404 或白屏 |
| `= /arcade/lighttank/ws` | 联机中继 | 联机退回公共 MQTT，往返 600ms 起，画面明显落后 |
| `/arcade/lighttank/api/` | 房间列表 / 战绩 / ping | `api/ping` 404，在线房间和排行榜不可用；`update.sh` 的公网体检会报警 |

补法（三分钟，不动页面和 WS 的现有配置就不会掉线）：

```bash
# 0. 先看现状，别盲改（把命中的 location 打出来）
nginx -T 2>/dev/null | grep -n "arcade/lighttank" -A 6

# 1. 备份当前配置
sudo cp /etc/nginx/snippets/lighttank.conf /root/lighttank.conf.bak.$(date +%Y%m%d-%H%M%S) 2>/dev/null || true

# 2. 用仓库里最新的片段覆盖（模板是完整的，三条 location 都有）
sudo cp /opt/app/games/lighttank/deploy/lighttank-nginx.conf /etc/nginx/snippets/lighttank.conf

# 3. 语法检查（报 duplicate location 说明 server 块里已有 /arcade/ 规则，先合并再继续）
sudo nginx -t

# 4. 只在第 3 步通过时 reload（reload 不会断已有 WS 连接，但保险起见别在开局时做）
sudo systemctl reload nginx

# 5. 验收：三个都必须是 200 / 101
curl -s -o /dev/null -w "page %{http_code}\n" https://games.okppt.cc/arcade/lighttank/
curl -s -o /dev/null -w "api  %{http_code}\n" https://games.okppt.cc/arcade/lighttank/api/ping
curl -s -i -N --max-time 3 --http1.1 \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" \
  https://games.okppt.cc/arcade/lighttank/ws | head -1      # 必须是 101
```

> `curl` 测 WS 的退出码是 28（101 之后连接不关，curl 一直等到超时），**这不代表失败**，只看第一行是不是 `101`；也不要把它放进 `set -o pipefail` 的管道里。

补完再跑一次体检确认：

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh --check
# 期望看到：✓ 公网 api/ping 正常 / ✓ 公网 WebSocket 101 正常（联机走自建中继）
```

---

## 十、监控建议

沿用你现有「每小时探测 + 每日汇总」的习惯，可以直接复用同一套探针脚本改 URL：

```bash
# 每小时跑一次；两个判据都是 200 且响应体非空才算正常
curl -s -o /dev/null -w "%{http_code} " https://games.okppt.cc/arcade/lighttank/
curl -s https://games.okppt.cc/arcade/lighttank/api/ping
```

建议纳入监控的三个点：

1. **页面 200** —— 反代和静态都正常；
2. **`/api/ping` 返回 `ok:1`** —— server.py 活着、数据库能连；
3. **WS 握手 101** —— 这条最容易悄悄坏掉（前端会静默降级到 MQTT，用户只觉得“有点卡”，不会报错）。

数据库增长很慢（一局一行），无需特别关注；真要设阈值，`tank.db` 超过 200 MB 时清理三年前的 `matches` 即可。

---

## 十一、安全清单

- [ ] `server.py` 只监听 `127.0.0.1`，公网无法直连 8888
- [ ] `/arcade/lighttank/server.py`、`/tank.db` 实测返回 **404**（第七节第 6 条）
- [ ] `tank.db` 权限 `640`，属主 `okppt:okppt`
- [ ] 全站 https，证书自动续期已演练
- [ ] systemd 已开 `NoNewPrivileges` / `ProtectSystem=strict` / `ProtectHome`
- [ ] 日志已配置轮转
- [ ] 数据库每日备份

---

## 十二、版本与变更

| 版本 | 内容 |
|---|---|
| **v1.0.1** | 设置入口补齐：主菜单 / 联机房间页 / 暂停面板都能打开设置（同一份面板按场景换挂载点）；单机 · 人机局内可改规则并立刻生效；联机房客在房间页也按只读处理，房主在房间页改规则会立刻广播给全场 |
| **v1.0.0** | 首个发布版：单机/联机对战、8+1 张地图（含补给站）、局内补给（修理/弹药/护盾/增速）、1–9 杀专属音效与连杀播报、命中反馈、房主权威快照同步、WS 中继 + MQTT 兜底、房间与战绩落库 |
| — | 更早的迭代记录见仓库 `git log`（`v1226a` ~ `v1226p`） |

部署相关的三个文件都放在 `deploy/` 下，跟着版本一起走：

```
deploy/lighttank.service        # systemd unit
deploy/lighttank-nginx.conf     # nginx 片段
DEPLOY.md                       # 本文档
```

---

## 十三、本仓库已实测 / 未实测的边界（v1.0.0）

写清楚哪些是跑出来的、哪些还要你在目标机上确认，免得照着文档踩空。

**已在测试机上实跑通过**（Ubuntu 22.04.5 / nginx 1.18.0 / Python 3.12，`server.py --http` + 本仓库 `deploy/lighttank-nginx.conf`，alias 指向模拟安装目录 `/tmp/inst`）：

| 检查项 | 结果 |
|---|---|
| `nginx -t` 语法校验（include 本片段） | 通过 |
| `GET /arcade/lighttank/` | 200，页面正常渲染，footer 显 `v1.0.0` |
| `GET /arcade/lighttank`（无斜杠） | 301 |
| `GET /arcade/lighttank/api/ping` | `{"ok": 1, "ts": …}`，反代通 |
| `GET /arcade/lighttank/ws`（裸 HTTP Upgrade 握手） | 101 Switching Protocols（带 `?x=1` 查询串同样 101） |
| 浏览器内 `new WebSocket(...)`（页面挂在 `/arcade/lighttank/` 与 `/arcade/lighttank/index.html` 两种 URL） | 均 OPEN，且都算出 `…/arcade/lighttank/ws` |
| `GET /arcade/lighttank/server.py` | 404（不泄露源码） |
| `GET /arcade/lighttank/tank.db` | 404（不泄露数据库） |
| `GET /arcade/lighttank/foo/` | 404（未知子路径兜底） |

**没有实测、需要在目标服务器上自己确认**：

1. **Ubuntu 26.04 实机**：文档里的包名（`nginx`、`certbot`、`python3-certbot-nginx`）、`systemd` 单元语义、默认 nginx 版本，均按通用写法给出，未在 26.04 上装过。装完先跑 `nginx -t` 和第七节验收清单。
2. **HTTPS / WSS**：测试机没有 `games.okppt.cc` 证书，`wss://` 只验证了「前端算出的地址正确」，TLS 握手、证书链、`Upgrade` 在真实 TLS 上的行为要靠实机。部署后务必用手机真机进房间确认底部显示「联机：局域网直连/公网中转」而不是橙色告警。
3. **systemd 权限**：`ProtectSystem=strict` 下能否写 `tank.db`（需要 `ReadWritePaths=/opt/app/games/lighttank`），已在 unit 里配好，但没在真机起过服务。
4. **反向代理长连接**：`proxy_read_timeout 3600s` 是否被运营商 / 云厂商 SLB 提前掐断，取决于你的网络链路。
5. **多房间并发**：单进程 `server.py` 是单线程 asyncio，本轮没做压测，10 人房 × 多房间同开的容量上限未测。

---

## 十四、升级 / 打补丁 / 回滚

**先记住一件事**：这个游戏的全部规则、地图、补给、连杀音效、图标都在 `index.html` 里（单文件自包含）；
`server.py` 只是 WebSocket 中继 + 战绩落库。**绝大多数补丁只换 `index.html`**，
不用停服、不用 `systemctl restart`、不用 `nginx -s reload`——nginx 是 `alias` 直接读磁盘，文件换完玩家刷新就生效。

### 14.1 用脚本（推荐）

包里有 `deploy/update.sh`，做四件事：校验 → 备份 → 按需替换 → 体检（失败自动回滚）。

```bash
cd /opt/app/games/lighttank

# ① 先体检现有环境（服务起没起、WS 通不通、跑的是哪版）
sudo ./deploy/update.sh --check

# ② 把新包上传到 /tmp（在你自己的电脑上执行）
#    scp lighttank-v1.0.1.tar.gz 你的账号@服务器IP:/tmp/
#    或者在服务器上 wget 你收到的下载链接 -O /tmp/lighttank-v1.0.1.tar.gz
#    然后：
sudo ./deploy/update.sh                  # 不带参数 = 自动用 /tmp 里最新的 lighttank-*.tar.gz
sudo ./deploy/update.sh /tmp/lighttank-v1.0.1.tar.gz   # 想指定某一个就这样写

# ③ 出问题回滚（回到 backups/ 里最近一次的 index.html）
sudo ./deploy/update.sh --rollback
```

脚本行为说明：

| 情况 | 脚本动作 |
|---|---|
| 只 `index.html` 变了（99% 的补丁） | 换文件，**不动服务**，nginx 无需 reload |
| `server.py` 也变了 | 顺手备份旧 `server.py`、替换、`systemctl restart lighttank` |
| 新文件小于 500 KB 或找不到开局按钮 | 判定为坏包，直接退出，**不动现有文件** |
| 体检不过（ping / 首页版本号 / WS 101 任一失败） | 自动回滚到升级前，并提示看日志 |
| 备份累积 | `backups/` 里只留最近 10 份，自动清理 |

升级后它会打印新版本号。`backups/index.html.<时间戳>` 就是每个版本的快照，随时可以拿回滚。

两点补充：

- 脚本**只管 `index.html` 和 `server.py`**。包里 `deploy/` 下的 systemd / nginx 配置如果这个版本有改动，
  脚本不会自动覆盖你线上的配置——先 `diff` 看一眼再决定要不要换，生产配置不该被静默替换。
- 第一次用这个脚本时，把包里的 `deploy/update.sh` 拷到安装目录（`sudo install -m 755 deploy/update.sh /opt/app/games/lighttank/deploy/`），
  以后就 `cd /opt/app/games/lighttank && sudo ./deploy/update.sh` 直接用（自动读 `/tmp`）。
- `/tmp` 在多数发行版里重启会被清空，升级完把包删掉即可，`backups/` 里的历史版本才是回滚依据：
  `rm -f /tmp/lighttank-*.tar.gz`。

### 14.2 手工升级（不想用脚本 / 想自己控制）

```bash
set -e
cd /tmp && rm -rf ltnew && mkdir ltnew && tar -xzf /tmp/lighttank-v1.0.1.tar.gz -C ltnew

# 1) 备份
sudo mkdir -p /opt/app/games/lighttank/backups
sudo cp -a /opt/app/games/lighttank/index.html \
        /opt/app/games/lighttank/backups/index.html.$(date +%Y%m%d-%H%M%S)

# 2) 换文件（属主必须是跑服务的那个账号，否则 nginx 读不到）
sudo install -m 644 -o okppt -g okppt ltnew/lighttank/index.html \
        /opt/app/games/lighttank/index.html

# 3) 只有 server.py 变了才需要重启
sudo md5sum ltnew/lighttank/server.py /opt/app/games/lighttank/server.py
# 两个 hash 一样 → 什么都不用做；不一样 → 替换并重启：
# sudo install -m 644 -o okppt -g okppt ltnew/lighttank/server.py /opt/app/games/lighttank/server.py
# sudo systemctl restart lighttank

# 4) 验收
curl -s http://127.0.0.1:8888/api/ping; echo
curl -s http://127.0.0.1:8888/ | grep -o 'v1\.[0-9][0-9.]*' | head -1     # 应打印新版本号
curl -sI https://games.okppt.cc/arcade/lighttank/ | head -3                 # 200
```

### 14.3 只换一个 HTML 的极简版（应急）

```bash
sudo cp -a /opt/app/games/lighttank/index.html /opt/app/games/lighttank/backups/index.html.$(date +%s)
sudo install -m 644 -o okppt -g okppt ./新index.html /opt/app/games/lighttank/index.html
curl -s http://127.0.0.1:8888/ | grep -o 'v1\.[0-9][0-9.]*' | head -1
```

### 14.4 玩家看到旧的怎么办（缓存）

`index.html` 换了但手机还显示旧版，是缓存。三种处理，按顺序试：

1. 让玩家下拉刷新，或关掉页面重进（大多数情况够了）。
2. 微信 / 抖音内置浏览器缓存更固执：退出小程序/容器再进，或清一次该站点数据。
3. 想彻底避免，靠响应头让浏览器每次回来校验：`deploy/lighttank-nginx.conf` 里
   `location = /arcade/lighttank/index.html` 已经带了 `add_header Cache-Control "no-cache, must-revalidate";`。
   用这份配置部署，换完文件玩家下次打开就是新版（微信/抖音容器仍可能有自己的一层缓存，那就走第 2 条）。

### 14.5 一次升级的完整时长

| 步骤 | 耗时 |
|---|---|
| 传包 + 解包 | 几秒（1.1 MB） |
| 换 index.html | 瞬间，**不断服**，在场玩家不受影响（他们刷新才拿到新版） |
| 若 `server.py` 变了要重启 | 约 1~2 秒，正在打的房间会断，建议挑没人玩的时候 |
| 体检 | 3~5 秒（WS 那条要等 2 秒超时） |

所以：**只换前端 = 零停机**，随便什么时候升。

---

## 十五、跨境链路的延迟排查与优化（v1.0.2）

### 15.1 先分清三种"卡"

很多人把三件事都叫"联机卡"，但根因完全不同，修法也不一样：

| 现象 | 根因 | 归属 |
| --- | --- | --- |
| 一直慢半拍，别人已经转弯了你这边才转 | 往返 RTT 高（服务器在国外，一跳就是 200ms+） | 物理距离，只能搬服务器 / 换传输层 |
| 一会儿好好的，一会儿卡成幻灯片甚至不动 | 有人网络差，中继被这个人的发送阻塞（TCP 队头阻塞） | 服务端代码，v1.0.2 已修 |
| 自己看到的位置和别人看到的不一样 | 双方各自本地权威 + 快照插值不足 | 参数调优，v1.0.2 已放宽 |

### 15.2 v1.0.2 在服务端改了什么

`server.py` 的 WebSocket 中继从"同步写"改成"每连接一条发送队列 + 独立写线程"：

- 谁的数据转发给谁，就只进谁的队列，房主或别人不会被某个慢连接卡住
- 队列满了丢**最旧**的一帧（快照本来就是新的有用，旧的丢掉不可惜），永远不阻塞调用方
- 握手后设 `TCP_NODELAY=1`（关掉 Nagle，小包不再攒着等）、`SO_SNDBUF=256KB`
- `pong` 走插队通道，延迟测量不会被大量快照压在后面

**改前 / 改后的实测对比**（模拟一个客端连上但不读数据 = 弱网/卡死）：

| | 房主发出的帧 | 另一个正常客端收到 | 正常客端的帧间隔 |
| --- | --- | --- | --- |
| 改前 | 312 | **8 帧（之后彻底断流）** | 只剩 8 个样本 |
| 改后 | 311 | **311 帧** | P50 22.5ms / P95 22.7ms / 最大 23.3ms |

这就是"一个人网络不好，全房间跟着卡"的可复现证据。复现条件必须把发送缓冲压小（`SO_SNDBUF=16384`）才看得出来，正常局域网带宽下手写压测看不出差异——因为数据全堆在内核缓冲里，还没轮到用户态阻塞。

### 15.3 v1.0.2 在客户端改了什么

| 改动 | 原来 | 现在 | 为什么 |
| --- | --- | --- | --- |
| 延迟估算上限 | 200ms | 400ms | 跨境单程就 100ms，200 的上限会把补偿量掐掉，客端永远差半拍 |
| 房主回滚上限 | 260ms | 500ms | 与上面的补偿量对齐（历史环 600ms，留 100ms 余量） |
| RTT 采样间隔 | 1600ms | 800ms | 跨境链路抖动大，测太疏跟不上 |
| WS 断线重连 | 4 秒巡检 / 5 秒限流 | 1.2 秒巡检 / 2 秒限流 + 断线后 300ms 立即重连 | 断线期间会退回公共 MQTT（往返 600ms 起），早回连 1 秒就少 1 秒的卡 |

### 15.4 内置网络诊断面板（新增）

网址后面加 `?net=1` 就会在左下角出现一块绿字面板，**只在本地显示，不影响别人，不需要开权限**：

```
https://games.okppt.cc/arcade/lighttank/?net=1
```

面板字段和判断阈值：

| 字段 | 含义 | 正常 | 要关注 |
| --- | --- | --- | --- |
| 通道 | WS 直连（自建服务器）/ MQTT 中转（公共 broker） | WS 直连 | 显示"MQTT 中转"说明自建中继没连上，延迟立刻翻几倍 |
| RTT / 抖动 / 峰值 | 往返时延、相邻两次的波动、历史最大 | 同城 < 60ms，抖动 < 20ms | RTT > 150ms 或抖动 > 60ms |
| 单程 | RTT/2，对端画面按这个量做补偿 | — | — |
| 快照间隔 P50/P95 | 收到快照的时间间隔 | P50 ≈ 22ms（45Hz） | P95 > 60ms 会明显一顿一顿 |
| 丢包 | 按快照序号缺口估的比例 | 0% | ≥ 5% |
| 包 | 最近一份快照的字节数 | 2 人约 1.0KB，满员约 1.2-1.5KB | — |
| FPS | 本机渲染帧率 | 55-60 | < 30 时快照发送频率也会被拖低 |
| 失联接管 | 进入"房主失联、本地接管"的次数 | 一局 0-1 次 | 一局多次说明链路频繁中断 |

**注意**：快照发送频率受房主渲染帧率限制（快照在渲染循环里发）。房主手机掉到 30fps，客端就只收到 30Hz——这是设计使然，不是 bug。

### 15.5 运维侧最大的一项：把中继服务器放到玩家附近

这一项**不改任何业务代码**，收益却最大。以深圳两个玩家为例：

| 服务器位置 | 典型往返 | 玩家感受到的滞后 |
| --- | --- | --- |
| 国外（现状） | 200-300ms | 明显慢半拍，近距离对枪吃亏 |
| 国内华东/华南 | 20-60ms | 基本跟手，能打 |

做法（任选其一）：

1. **搬机器**：把现在的服务迁到阿里云/腾讯云华南（广州）或华东节点，DNS 改指向，`/opt/app/games/lighttank` 目录结构不变，按第十四节的升级脚本反向操作即可
2. **加一台国内中继**：主站保持不动，另起一台国内小机器只跑 `server.py --port 8888`，前端 `wsUrl` 指向它（需要改前端里的 `wsBasePath`，属于代码改动，暂未做）
3. **静态资源与中继分离**：HTML 走 CDN（现在已经是），WS 只走就近的那台机器

顺带建议：这台机器**不要和 OK PPT 主站挤在同一个国外 VPS 上**，游戏 WS 是中长连接 + 高频小包，和主站抢带宽时最先受害。

### 15.6 关于"要不要做 Windows 客户端 / 安卓 APK"

结论：**换壳不解决延迟**。

- 卡顿的物理来源是"数据包要跨半个地球跑一趟"，浏览器、原生 App、Electron 壳跑的都是同一条 TCP 连接，路径一模一样，延迟一秒都不会少
- 原生客户端只有在配上**自研 UDP 协议**（自己做可靠性、乱序重组、拥塞控制）时才有实质价值，那是 1-2 个月的活
- 而浏览器里已经有现成的"UDP 解"：**WebRTC DataChannel**（SCTP over DTLS over UDP），可以配成不可靠、不保序（`maxRetransmits: 0`），丢一帧就是丢一帧，不会像 TCP 那样等着重传把后面全堵住；还能 P2P 直连，省掉服务器这一跳

所以路线优先级是：**先搬服务器（1 天，收益最大）→ 再用 v1.0.2 这版稳住（已做）→ 真还嫌不够再上 WebRTC（1-2 周）→ 最后才轮到原生客户端**。

### 15.7 本版已实测 / 未实测的边界

**已实测（本机 Linux 容器内）**：
- 中继队列化的隔离效果：慢客端不读数据时，正常客端从 8 帧恢复到 311 帧（两个独立服务进程对比，同一套压测脚本）
- 前端诊断面板：两个 Chromium 实例真实开房 / 进房 / 开局，面板读数正常（RTT 4-19ms、快照间隔 P50 34ms、包 1041B），全程无 JS 报错
- `?net=1` 开关、未联机时的提示文案

**未实测（受环境限制，必须真机确认）**：
- 真实跨境 200ms 链路下的手感改善幅度——容器内没有跨境出口，也没有 `tc netem` 权限（当前用户非 root）
- 手机端面板在竖屏旋转舞台下的可读性（面板挂在 `body` 上，不参与旋转；桌面已验证，手机待确认）
- 45Hz 快照在 60fps 真机上的实际间隔（容器内为软件渲染，FPS 只有 24-43，P50 被拉到了 34ms）

### 15.8 v1.0.3：两端画面"对不齐"的根因（已修）

**症状**：非房主的画面与房主不同步，同一辆车在两块屏幕上位置不一样。

**根因不在参数，在换算**，一共三处，前两处是真 bug：

1. **快照节拍从来没跑准过**。`netHostTick` 里原来是 `snapAcc = 0`，把超出一个周期的那部分时间扔掉了。
   60fps 下每帧 16.7ms，一帧不够 22ms、两帧 33.4ms 才发一次 → 实际永远是 30Hz，而且房主一掉帧就掉得更低。
   改成 `snapAcc -= iv`（保留余数）后，实测快照间隔 P50 从 **34ms 降到 21-22ms**（真的 45Hz 了）。
2. **房主算"客端落后多少"多算了整整一个单程**。原来用「快照序号差 × 22ms」，但序号差里混进了
   ping 自己的传播时间：客端报的是它 100ms 前收到的帧号，这个 ping 又要 100ms 才到房主。
   实测 220ms 往返被算成 253ms（多 33~100ms 不等），房主照这个数延迟渲染，两端只会越差越远。
   现在改成**客端自己算 `viewLag`（单程 + 半个快照间隔 + 平滑误差）随 ping 上报，房主直接用**；
   老页面没有这个字段时退回「序号差 × 实测间隔 − 单程」。
3. **三个上限在跨境时把补偿量掐断**：房主延迟渲染 160ms、命中回滚 260ms、客端前推 0.28s。
   全部放宽到 400 / 500 / 0.5s（历史环 600ms 容得下）。

**实测验证方法**（这次没有靠猜）：给 `server.py` 加了 `--relay-delay-ms`，在本机真实注入单程延迟，
再用两个 Chromium 实例开局、逐帧采样同一辆车的世界坐标比对：

| 场景 | 客端自报画面滞后 | 房主侧客端滞后 | 两端滞后差 | 快照间隔 P50 |
| --- | --- | --- | --- | --- |
| 本机零延迟 | 33ms | 32ms | 1ms | 21-23ms |
| 单程 100ms（往返 200ms） | 135ms | 124ms | 11ms | 21-22ms |

同一辆车在两块屏幕上的位置差（逐帧采样，200ms 往返下）：

| 谁的车 | 位置差中位数 | 说明 |
| --- | --- | --- |
| 房主自己的车 | **0.08 格** | 客端前推后基本重合，达标 |
| 机器人 | 0.50 格 | 客端落后 135ms，房主**同样延迟 135ms 画**，两块屏幕看到的是同一时刻，视觉一致 |
| 客端自己的车 | 0.50 格 | 物理必然：房主不可能预知客端 100ms 后的输入 |

> `--relay-delay-ms` **只用于排查**，正常部署绝对不要开。开了启动日志会打印
> `!! 调试模式：中继每条连接加 N ms 单程延迟`。

**仍存在的物理边界**：客端自己的车在客端屏上是实时的、在房主屏上滞后一个单程。
想消掉它只有一个办法——让客端把自己的画面整体延迟 100ms 再渲染（自己操作跟着变肉），
这属于手感取舍，没做默认开启。

### 15.9 v1.0.4：两块屏幕"看起来是两个战场"到底是什么

用户现场：服务器在国外，两个玩家同在深圳，往返 200ms 起；实际手机测到 RTT 517ms、单程 259ms、
画面滞后 289ms。用户发来三张照片说"房主和客端画面都不一样"。

**先把能查的都查了，结论如下（都是实测，不是推测）**：

1. **静态地图两端一致**。同一局里比对两端的 `MAP` 数组（20×20）：字符串完全相同。
   诊断面板新增一行 `地图 xxx · 在场 N 台`，两台设备对一眼就知道是不是同一张图。
2. **活着的车两端位置差 0.10~0.25 格**（500ms 往返链路下逐帧采样 60 组）。
   0.25 格 ≈ 50ms 位移，在 20 格的地图上肉眼基本分不出来。
3. **死者不画车体**，只有残骸，所以不存在"尸体两头不一样"。
   （排查时踩过坑：`t._dx` 记录的是"最后一次被 drawTank 画到的坐标"，
   死车不再绘制车体，读数会停在死前那一帧，看起来像"永久差一格"——已改成每帧清零。）
4. **剩下看起来不一样的三件事，全是必然**：
   - **镜头各自跟着自己**。房主在 (16.5,4.5)、客端在 (1.5,19.5)，一个在右上角一个在左下角，
     两块屏幕的构图本来就完全不同。这不是同步问题，是视角问题。
   - **自己的车在对方屏上必然滞后一个单程**。客端屏上是"我现在的样子"，
     房主屏上要 259ms 后才看到，车速 5 格/秒 → 差 1.3 格。物理决定，房主没法预知你的输入。
   - **死亡瞬间有约 259ms 的"他还活着"**：房主那边判死了，客端要等下一个快照才知道。

**相机跟随的取舍**（未改，等确认）：
想做到"两块屏幕完全一样"，只能让两端用同一个镜头中心（都跟房主 / 都看全图）。
代价是客端看不到自己的车，或者全图模式下格子变得很小。当前保留"各自跟随自己"。

**v1.0.4 实际改动**：
- 诊断面板（网址加 `?net=1`）新增 `地图名 · 在场 N 台` 和 `我 (x, y) 格`，
  以后"两边是不是同一个战场"可以自己一眼核对，不用靠感觉。
- 历史环里已阵亡的车不再参与延迟渲染（`hostLagEnter` 跳过），少画一次错位的残骸。
- 每帧清零 `_dx`（只影响调试读数，不影响画面）。

### 15.10 v1.0.5：接上 WebRTC 直连（P2P），数据不再绕国外服务器

15.8/15.9 把两头"能补的都补了"，但根子一直在链路上：**服务器在国外，两个玩家都在深圳，
数据却要出境再入境**。实测单程 259ms、往返 517ms，任何算法补偿都只是把这 259ms 摊平，不可能变快。

v1.0.5 加了一条 WebRTC DataChannel 通路：连上以后，游戏数据在两个玩家之间直连，
只有"进房/开局/名单"这些低频信令还走服务器。

#### 拓扑

房主权威（服务端就是房主的浏览器），所有流量本来就是「客端 ↔ 房主」，客端之间不通信。
所以只需要 **房主 ↔ 每个客端一条 DataChannel**，星型；3 个真人就是 2 条，不是 mesh。

```
改前：  客端 ⇄ 国外服务器 ⇄ 房主      （每份数据两趟跨境）
改后：  客端 ⇄⇄⇄⇄⇄⇄⇄⇄⇄⇄ 房主        （数据直连，信令仍走服务器）
```

#### 实现要点

- 信令（offer/answer/ICE 候选）复用现有房间通道（自己的 WS 中继，或公共 MQTT 兜底），
  **服务端零改动**，不用配 TURN。
- ICE 候选逐条 trickle 发送，不等收集完（等完要 2 秒以上，开局会明显变慢）。
- 心跳/延迟探测（ping/pong）**也走同一条路**。这点必须做：
  直连建起来后如果 ping 还从中继绕，测出来仍是 500ms，房主照样按 279ms 延迟渲染，
  直连的好处一点落不到画面上——第一版就栽在这，实测 RTT 还是 512ms。
- 中继兜底保留：任何一路没连上，那一路继续走中继，互不影响。
- 客端刷新/换 pid 后自动重建；旧连接断开 15 秒或对端已不在名单里就清理，不会越积越多。
- 同一帧可能同时从直连和中继到达（房主那边只要还有一个人没直连，就会两条路都发），
  客端按快照序号 `sq` 去重，只认第一次。
- 切换传输路径时重置丢包统计基线，否则序号跳跃会被报成 20%+ 丢包。
- 用户开关：设置面板「P2P 直连」可以自己关（手机上没有地址栏，光靠 `?p2p=0` 不方便）。
  网址加 `?p2p=0` 也可强制关闭（排查用）。

#### 实测（本机 Chromium ×2，`--relay-delay-ms 250` 模拟跨境往返 500ms）

中继对照组与真实手机现场（RTT 517ms / 滞后 289ms）吻合，说明这套模拟是可信的。

| 指标 | 中继（v1.0.4 走法） | P2P（v1.0.5） | 改善 |
|---|---|---|---|
| 客端输入 → 房主收到（单向） | 中位 **260ms**，最慢 336ms | 中位 **12ms**，最慢 55ms | 约 20 倍 |
| RTT（ping/pong） | 504ms | 3ms | — |
| 客端画面滞后 | 276ms | 25ms | 约 11 倍 |
| 快照到达间隔 P50 | 19ms | 18~20ms | 持平（未被挤压） |
| 丢包 | 0% | 0% | 持平 |

- 输入延迟样本 n=134（P2P）/ n=99（中继），用「同一份输入在两端各记一次时间戳」配对算，
  不是估算，也不是拿队列里的旧报文凑数。
- 两人对局时房主侧 `dbgSent`（走中继发出的游戏消息数）为 **0**，
  30 秒里 P2P 发了 1575 条、收了 294 条 —— 数据确实没有经过服务器。
- 3 真人（1 房主 + 2 客端）星型：房主 2 路都 `connected`，两客端各 1 路，
  三方看同一台机器人的位置差 ≤0.16 格。
- 失败回退：把客端 `RTCPeerConnection` 打成异常后，房主重试 3 次（约 16 秒）放弃、
  面板如实显示「P2P 不通，走中转」，游戏全程正常（快照 1667 帧不中断）。
- 客端刷新重进：自动重建直连，输入延迟 1~3ms。

#### 没验证到的部分（必须说清楚）

1. **真实跨公网 / 真机穿透率没测**。本机两个浏览器之间走的是内网/回环，只能证明
   通路、信令、去重、回退、重连这些逻辑是对的，**证明不了运营商 NAT 下能不能打通**。
   国内对称型 NAT / CGNAT 下 P2P 成功率一般在 70~85%，需要在深圳两张不同运营商卡上实跑。
2. **没有 TURN 兜底**。打不通就回退中继（等于 v1.0.4 的行为），不会更差，但也不会更好。
   如果实测成功率偏低，下一步是加一台国内 TURN（或直接用 coturn 架在现有服务器上，
   但服务器在国外，TURN 中继就没有意义了）。
3. **iOS Safari 未验**。mDNS 候选、后台切换断链、权限弹窗这些在真机上要单独看。
   本机 Chromium 与 Safari 的 ICE 行为差异较大。
4. 建议先在网页版让两个深圳玩家各跑一局，看诊断面板（`?net=1`）里的「P2P 已连 N 路」；
   能连上，延迟问题基本就解决了。

#### 升级

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.5.tar.gz
```

页面不用改任何配置。想确认生效：网址加 `?net=1`，面板第一行显示 `P2P 直连` 即成功。

---

### 15.11 v1.0.6：修「选了红队、进了蓝队」

#### 现象

联机玩家在"加入房间"弹窗里点了**红队**，进房后房主名单里他在**蓝队**，
界面上也显示蓝队（`总人数 2 / 10 · 蓝队 2 : 0 红队`）。

#### 根因（实测确认，不是推测）

两处缺陷叠在一起，缺一不可：

1. **心跳"补名单"把队籍猜成蓝队。**
   `onRoomMsg` 处理 `ping` 时，如果发送者还不在名单里（他的 `join` 在 QoS0 上丢了或晚到），
   会用 `addGuestToRoster(m.f, '', -1)` 把他补进名单 —— `-1` 落到"蓝队"。
   客端一进房就开始发心跳，`join` 还没落地，人就已经被写进蓝队名单了。
2. **客端报到的队读了会被覆盖的字段。**
   `join` 消息组包时用的是 `ROOM.side`，而 `ROOM.side` 表示"我界面显示哪队"——
   房主把含他（蓝队）的名单回传后，客端 `ROOM.side` 立刻被刷成 0。
   于是之后所有 `join`/重发报到都在报蓝队，**玩家选的 1 再也回不去**。

实测证据（房主侧打印 `addGuestToRoster` 的入参）：

```
[13863, 'pa8b7e979', -1]   ← 心跳先到，无依据地补进蓝队
[14313, 'pa8b7e979', 0]    ← 真正的 join 到达时，已经是 0 了
```

以及客端发出日志：`{"t":"join",...,"side":0}` —— 客端发的第一条 join 就已经是蓝队，
而 `lobbyJoin` 入口处 `LOBCFG.side` 明明是 1。

顺带发现第三处：房主处理换队请求时有 `if(cntT2 < 5)` 的硬上限
（"目标队必须不足 5 人"），是总人数上限还是 5 的时代留下的，
会把"蓝少红多"时的换队请求**静默吞掉**：点红队、界面回弹、什么都没发生。

#### 修法

| 位置 | 改动 |
|---|---|
| `addGuestToRoster(pid, nm, side, ph)` | 新增 `ph` 占位标记：心跳补进来的人 `ph=true`；真正的 `join` 到达时，若 `ph` 为真则按 `join` 带的 `side` **纠正一次**队籍并落地。老成员（`ph=false`）仍然只刷新昵称、绝不按 `join` 改队 —— 息屏重进被挪队的老问题不会回来。 |
| 心跳补名单 | `addGuestToRoster(m.f, '', side, true)`，`side` 取心跳里客端声明的队，不再是硬编码 `-1`。 |
| 客端 `ping` | 加 `side` 字段（客端本次进房选的队），让房主补名单时有依据。 |
| 客端 `join` 组包 | 改用 `ROOM.joinSide`（本次进房选的队，不会被房主回传的名单覆盖），4 处报到全部替换。 |
| `ROOM.joinSide` 同步 | `lobbyJoin` / `lobbyRejoin` / 房间页点选边 / 对局中"换边"按钮，四处都同步；`roomReset` 时清空，不带到下一间房。 |
| 换队请求 | 去掉 `cntT2 >= 5` / `cntT2 < 5` 的硬上限（换队不改总人数，不需要腾位），点哪队就是哪队。 |
| 选队偏好 | 上次选的队存 `localStorage['tank_m1_side']`，刷新/息屏重进后弹窗默认还是上次那边（只是默认值，仍可改）。 |

#### 实测（本机 Chromium，两/三页面，`server.py` 本地房间）

| 场景 | 结果 |
|---|---|
| 弹窗选红队进房 | 房主名单 `[蓝, 红]`，客端显示红队 — **PASS** |
| 房间页点蓝→点红 | 名单跟着变 `[0,0]` → `[0,1]` — **PASS** |
| 三个真人（红/蓝混选） | 三人都按自己选的队落地，`ph` 全为 false — **PASS** |
| 开局出生区 | 蓝队 x 全在左半区、红队 x 全在右半区；选红队的客端车 `team=1, x=18.5`（地图宽 21） — **PASS** |
| 选队稳定性 | 连跑 6 轮"选红队进房"，6/6 正确 — **PASS** |
| 刷新重进 | 弹窗默认仍选中红队，重进后名单 `[蓝, 红]` — **PASS** |
| 自由混战房 | 名单 team 全 0、对局正常 10 台车；与 v1.0.5 原版行为逐项一致 — **PASS** |
| 联机健康回归 | P2P `connected`、RTT 16ms、画面滞后 34ms、两端同一辆机器人坐标差 **0.05 格**、丢包 0% — **PASS** |

#### 没验证到的部分（必须说清楚）

1. **真机没测。** 上面全是本机 Chromium 多页面，键盘/鼠标操作，不是手机触摸。
   选队 UI 在手机竖屏、安卓横屏下的点击热区和滚动没验。
2. **弱网丢包下的补名单路径没有定向注入测试。** "心跳先到、join 后到"这个顺序
   在本地是偶发出现的（修复前实测抓到过，修复后靠 6 轮连跑与"心跳带 side + ph 纠正"两条
   独立保险覆盖），但没有用工具强制"只发 ping、扣住 join"做定点复现。
3. **房东视角的房主自己也选红队**这条路径测了字段（`ROOM.side` 走同一套 `LOBCFG.side`），
   但没有单独跑一轮只测它。

#### 升级

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.6.tar.gz
```

前端文件也更新了（`index.html` / `坦克对战.html`）—— 这次是纯前端改动，`server.py` 没动。

---

### 15.12 v1.0.7：五杀尾音 unbelievable 听不到

#### 现象

手机上联机打出五杀，`pentakill` 播报了，但紧接着该响的 `unbelievable` 没有响。

#### 排查过程（先证明代码没错，再找真凶）

1. 单机模式直接调 `sfxStreak(5)`：`pentakill` → 1494ms 后 `unbelievable`，两个样本解码正常，**通过**。
2. 联机房主走真实击杀链（`damage()` 连杀 5 辆）：`pentakill` → 1509ms 后 `unbelievable`，**通过**。
3. 联机客端走快照路径（房主计数 `d[18]` 下发 → 客端 `_myStreakUp`）：`pentakill` → 1505ms 后 `unbelievable`，**通过**。

也就是说：**三段代码逻辑都正常**，漏音不是"分支没走到"。

4. 于是查尾音的排法。它原来是 `setTimeout(sfxUnbelievable, 1500)`。
   做对照实验：五杀后立刻把主线程阻塞 2 秒（模拟手机上五杀瞬间渲染 + 爆炸 + 快照的高峰），
   实测尾音被推到 **2031ms** 才播（应为 1500ms）：

   | 场景 | `pentakill` 起音 | `unbelievable` 起音 |
   |---|---|---|
   | 主线程空闲 | 0ms | 1500ms |
   | 主线程阻塞 2s（修复前） | 0ms | **2031ms**（被拖后 531ms） |

   手机上这个拖延会更严重（低端机渲染、快照处理、后台节流都会叠加），
   一旦拖到 `pentakill` 早放完、甚至被后续爆炸声盖住，听起来就是"没响"。

#### 修法

尾音不再用 `setTimeout`，改成排进 **AudioContext 音频时钟**：

- `playSmp` 支持 `cfg.at`：按绝对音频时刻起音（默认仍是"立刻"）。
- 新增 `ubiQueue(delay)`：`pentakill` 成功后，把 `unbelievable` 排在
  `ctx.currentTime + 1.5` 起音。音频时钟由音频线程调度，**主线程卡死也照点响**。
- 样本还没解码完时（开局第一击就五杀）先等解码，解码后按原定时刻补，最多等 4 秒；
  已经错过时刻就立刻补，不拖。
- 只有 AudioContext 不可用（未初始化/静音）时才退回 `setTimeout` 兜底。

#### 实测

| 场景 | 结果 |
|---|---|
| 主线程阻塞 2s，修复后 | `pentakill` 延迟 0s、`unbelievable` 排程延迟 **1.500s**，不受阻塞影响 — **PASS** |
| 房主真实击杀链 5 杀 | `unbelievable` 排程延迟 1.497s — **PASS** |
| 客端快照路径 5 杀 | `unbelievable` 排程延迟 1.500s — **PASS** |
| 其他音效回归 | `firstblood`/`streak2/3/4`/`fire`/`boom` 全部延迟 0、解码正常 — **PASS** |
| 选队与联机回归 | 选红进红、房间页切队、P2P 连上、画面滞后 24ms、丢包 0% — **PASS** |

#### 没验证到的部分

1. **真机没测。** 没有在真实手机上听这声尾音；上面全部是桌面 Chromium 的调用时刻 +
   音频时钟排程延迟，能证明"排程不受主线程阻塞影响"，不能证明"手机喇叭一定响"
   （若手机把 AudioContext 挂起，任何音效都不出声，这不是本插件能解决的）。
2. **没有做听觉 A/B。** 无法用自动化判断"听起来够不够响"，只验证了起音时机与样本命中。
3. **主线程阻塞是用同步死循环模拟的**，不是真实的手机负载场景。

#### 升级

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.7.tar.gz
```

纯前端改动，`server.py` 未动。


---

### 15.13 v1.0.8：战役 · 闯关（PVE 原型，独立一级入口）

#### 为什么单开一个入口

战役要往游戏里塞新东西（波次、关卡目标、波间升级、评级存档），但**对战模式的击杀播报、连杀体系、结算流程、选队逻辑一点都不能变**。
所以不做「在对战里加个开关」，而是主菜单左栏新增 **「战 役 · 闯 关」** 一级按钮，与「人机对战 / 自由混战 / 联机」并列：

- **界面隔离**：战役的 HUD、三选一、结算都是独立的 overlay 和独立函数，PVP 那条 `<em>` 文本、`.camp` class 都不会出现在对战里。
- **数值隔离**：升级（`dmgUp` / `spdMul` / `heal` / `shield`）只写在本局坦克对象上，`P` 参数表不动；`damage()` 与 `moveTank()` 各加一个 `|| 1` 兜底，PVP 走原逻辑等价路径。
- **状态隔离**：`checkOver()` 开头 `if(mode === 'campaign'){ campCheck(); return; }` 直接短路，战役永远进不去两队列/混战的胜负判定；暂停退出会把 `mode` 复位成 `menu` 并清空 `CAM`。
- **存档隔离**：`localStorage['tank_campaign_v1']` 只存每关最好评级，和规则/个人设置存档互不影响。

#### 玩法

| 项 | 内容 |
|---|---|
| 关卡 | `1-1 接 敌`，3 波，每波 4 / 5 / 6 辆「突击型」机器人（`spdMul = 1.12`，其余复用现有 `botInput`） |
| 波间 | 清空一波 → 弹三选一（四项池：穿甲弹 +1 伤害 / 涡轮增压 +15% 移速 / 复合装甲 每波回满血 / 应急护盾 每波 3 秒），选一张再打下一波 |
| 阵亡 | 弹「阵亡」页，可 **重试本波**：从当前波重来，已选升级保留，击倒数 / 阵亡数继续累计 |
| 评级 | 0 阵亡且 ≤180 秒 = **S**；≤1 阵亡 = **A**；其余 **B**。选关卡片显示历史最好评级 |

#### 实现要点（踩过的坑）

1. **HUD 别另起一个。** 第一版自建 `#campHud` 用 `left:50%; top:6px`，手机竖屏（整页旋转 90° 模拟横屏）时跑到屏幕右侧竖排（实测 `rect [320,371,49,70]`）。改成**复用既有的倒计时浮层 `#clockTop`**，战役时加 `.camp` class 改文字 —— 它才是"横屏视角正上方"的正确锚点（实测 `[345,320,23,171]`，顶部居中）。
2. **三选一/结算要放进旋转舞台。** 玩家打的时候手机是横的，弹层若挂在 `#stage` 外（不旋转）会歪。最终结构：`#campaign`（选关页，竖屏看）在 `#stage` 外；`#wavePick` 与 `#campRes` 在 `#stage` 内（跟战场一起转）。
3. **改 CSS 时 `</style>` 只能有一个。** 用字符串替换删样式段时，`new_string` 里带 `</style>` 会让它提前闭合，后续 CSS 全变成页面上的纯文本（三选一因此完全没样式）。改完必须 `grep -c '</style>'` 验一下。
4. **重试会重建英雄对象。** `campRetryWave()` 走 `newRound()`，坦克对象全部重建，`kills` / `deaths` 会归零。所以阵亡次数累计记在 `CAM.deaths` 上，重试后把 `kills` / `deaths` 写回新英雄对象，否则结算会显示"击倒 0 辆 · 阵亡 0 次"。
5. **HUD 要能还原。** 战役分支改了 `#clockTop` 的 `<i>` 文本（"剩 X 辆"），回到对战模式时必须还原成"全场剩余"，否则 PVP 的倒计时下面挂着"剩 0 辆"（已实测踩到并修复）。

#### 实测（Chromium / Playwright）

| 项 | 结果 |
|---|---|
| 桌面 1280×760 全流程 | 菜单 → 战役 → 选关 → 3 波 → 通关，无 pageerror — **PASS** |
| 真实开炮伤害 | 普通 -1；`dmgUp=1` 时 3 → 1（-2 生效）— **PASS** |
| 真实开炮击杀记账 | `hero.kills` 0 → 1，结算"击倒 1 辆" — **PASS** |
| 涡轮增压 | 选完 `spdMul` = 1.15，重试后仍保留 1.15 — **PASS** |
| 阵亡重试 | 弹「阵亡」页 → 重试回到第 2 波、敌人 5 辆、`kills=1 deaths=1` 保留 — **PASS** |
| 评级与存档 | 阵亡 1 次通关 = A，`localStorage` 写入 `{"1-1":"A"}`，选关页显示「A · 再战」 — **PASS** |
| 手机 375×812（iPhone UA + touch） | 选关 / 战斗 / 三选一 / 阵亡页布局正常，无 pageerror — **PASS** |
| PVP 回归 | `mode='bot'`、4 车、`#clockTop` 无 `.camp`、开火正常、局末结算"总 时 间 到 · 平 局" — **PASS** |
| 语法 | 三段 `<script>` 合并 `node --check` 通过 — **PASS** |

#### 没验证到的部分

1. **真机（iPhone Safari / 安卓）没验收。** 只在桌面 Chromium 里模拟 iPhone UA + touch，没在真实手机上打过战役。
2. **手感没调。** 突击型机器人只是把 `spdMul` 调成 1.12，走位与开火节奏和现有机器人一样，难度曲线（4/5/6 这个量）没经过真人试玩，属于待调参数。
3. **只有 1 关。** 重型 / 炮台型兵种、机制型 Boss、多关卡、多人合作（房间复用 + 波次状态同步）、元进度解锁都没做。

#### 升级

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.8.tar.gz
```

纯前端改动（三份 html），`server.py` 未动。

### 15.14 v1.0.9：战役重做为关卡制（专属地图 + 兵种 + Boss 关）

v1.0.8 的战役是"分段人机对战"：同一张对战地图、敌人只有一种、只有数量递增，
玩家策略从头到尾不变。v1.0.9 补上三样东西。

#### 改动

1. **三张战役专属地图**，不复用 `MAP_TEXT` 的 9 张对战图。
   - 新增 `var CAMPAIGN_MAPS = { A:[...], B:[...], C:[...] }` 与 `buildCampMap(key)`，插在 `function buildMap(idx){` 之前。
   - 与对战图的关键差异：**`buildCampMap` 不清 `SPAWNS/SPAWN_A/SPAWN_B` 周围**（战役不用这些出生点），其他建图逻辑（墙体类型、`G.grid`）与 `buildMap` 一致。
   - 三张图的共同约束（生成脚本逐块加入 + 每次校验连通性，不连通就回滚）：
     - 全图空格单连通（BFS 可达 = 空格总数）
     - Boss 的 2×2 净空区 ≥ 30 格
     - 左右出生区各 120+ 格
   - 实测：A 空地 285 / Boss 区 156；B 309 / 204；C 329 / 243。
2. **每车半径** `tankR(t)` / `tankMoveR(t)`（无 `t.r` 回落 `TANK_R` / `MOVE_R`），改 5 处：`canOccupy`（两车半径相加）、`moveTank` clamp、`fire` 出膛、`stepBullets` 受击、`drawTank` 视觉半径。
3. **三种兵种** `CAMP_UNIT`：突击（3 血 ×1.25 速 ×0.85 射速）、重装（6 血 ×0.68 速 ×1.45 射速，`r=0.5`）、炮台（5 血 ×0.10 速 ×0.70 射速，`hold=1` 站桩 + 射程 18 格）。波次数据从数组改成 `{assault:N, heavy:M}` 对象。
4. **Boss「铁壁」** `BOSS_DEF.ironwall`：24 血、`r=0.72`、`spdMul=0.62`，按剩余血量比例切三阶段（追击 / 游走三连发 / 冲锋+召唤卫兵），`bossInput` 独立 AI（含避墙斜切），`bossVolley` 绕过弹夹直接 push 弹，`bossSummon` 召 2 名卫兵。
5. **Boss 血条** `#bossBar`（HTML 在 `#clockTop` 之后，属于 `#stage` 内跟着旋转舞台转），24 段，按 `b.hp` 点亮，`bossHudTick()` 每帧在 `updateHUD()` 之后调用。
6. **三关数据** `CAM_LEVELS`，Boss 关流程：最后一波清完 → `bossPending=1` → 「最 后 的 补 给」三选一 → 选完 `campSpawnBoss()`。
7. **Boss 外观**：`drawTank` 里 `if(t.boss)` 画四角装甲楔块 + 两根副炮 + 中央脉动红核，普通车走不到这段。

#### 踩到的坑

1. **Boss 出场 1.6 秒无敌，真实开炮打不掉血。** `makeTank` 默认 `shield:1600`，测试时第一发打中但被无敌吞掉。修法：`makeBoss` 里 `t.shield = 0`。
2. **A 图第一版 195 格不连通。** 掩体 `rect(A,4,8,5,9)` 贴着 x=6 那个缺口，把入口堵死。改用"逐块加入 + 校验回滚"生成。
3. **Boss 阵亡文案错写"倒在第 1 波"**，改成按 `CAM.bossOn` 分支。
4. **Boss 打死后重试会重刷最后那波小兵**，改成 `bossOn` 直接 `campSpawnBoss()`。
5. **`campCheck` 要优先判 Boss**：只要场上还有 Boss，就不去数小兵，否则阶段 3 召唤的卫兵会顶掉"等 Boss"的判定。

#### 实测（Chromium / Playwright）

| 项 | 结果 |
|---|---|
| 选关页三关 | `1-1 接 敌 / 1-2 废 墟 / 1-3 要 塞` — **PASS** |
| 1-1 / 1-2 全流程 | 两波 → 三选一 → 通关，评级存档写 `{"1-2":"S"}` — **PASS** |
| 1-2 兵种 | `assault:hp3:r0.42 ×2 + heavy:hp6:r0.5` — **PASS** |
| Boss 出场 | `{hp:24, max:24, r:0.72, phase:1}`，血条 24 段 100% — **PASS** |
| Boss 阶段切换 | hp 15 → phase2；hp 6 → phase3 — **PASS** |
| 齐射弹数 | 阶段 1 = 1 发，阶段 2 = 3 发 — **PASS** |
| 阶段 3 召唤 | 正好 2 名卫兵（id 960/961，hp2） — **PASS** |
| 真实开炮打 Boss | 冻结 Boss 位置连打 5 发，hp 24→19，5/5 全中 — **PASS** |
| 阵亡文案 | 「1-3 要 塞 · 倒在「铁 壁」手上 · 重试会从 Boss 重新开始」 — **PASS** |
| 重试直接打 Boss | `{boss hp24, others:0}` — **PASS** |
| 杀 Boss 结算 | 「1-3 要 塞 · 评级 S」，血条自动隐藏 — **PASS** |
| 手机 375×812 | 选关 / Boss 战 / 血条（旋转后落横屏顶部中央 308×28）/ 无 pageerror — **PASS** |
| PVP 回归 | 普通车外观无装甲块/副炮/红核、HUD「全场剩余」、无 Boss 条、开火正常 — **PASS** |
| 语法 | 三段 `<script>` 合并 `node --check` 通过 — **PASS** |

#### 没验证到的部分

1. **真机（iPhone Safari / 安卓）没验收。** 只在 Chromium 里模拟 iPhone UA + touch。
2. **Boss 血量 24 与兵种数值没经真人试玩。** 理论最短纯输出约 20 秒（受击 600ms 无敌 + 换弹），实战含走位躲避估计 40~60 秒；这三个数是拍出来的，需要真人打一轮再调。
3. **没有地形式目标。** 守点 / 破坏 / 突围没做，"赢"仍然是杀光。
4. **只有 3 关 1 个 Boss。** 元进度解锁、多人合作闯关没做。

#### 升级

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.9.tar.gz
```

纯前端改动（三份 html），`server.py` 未动。

### 15.15 v1.0.10：战役再重构（闸门推进 + 目标物），以及它修掉的真 bug

**为什么再重构**：v1.0.9 被用户否定——"还是一打三一打四"。诊断是核心循环没变（同一场地杀光 AI），
只加了兵种和 Boss。v1.0.10 换的是结构：闸门分段推进、打目标过关、分区驻守、有限备弹。

**这一轮踩到并修掉的真问题**（都有实测记录）：

| 问题 | 现象 | 根因 / 修法 |
| --- | --- | --- |
| 整批战役函数被误删 | patch 后 `campHudRefresh` 找不到 | 替换 `campSpawnWave` 的区间取到了 `function campHero(){`，把刚插入的 `campBuildGates/campGateOpen/campBuildCores/...` 一起替换掉了；整块重新插入 |
| 敌人全被搬到右侧段3 | 1-1 开局左段没敌人 | `newRound` 末尾的出生点兜底把 `team===1` 的车强行拉到右半场；条件改为 `gameMode==='team' && mode!=='campaign'` |
| 段2 敌人永不苏醒 | 玩家进段2 敌人不动 | `pd.z \| 1` 是**位或**不是默认值，把 z=2 变成了 3；改成 `(pd.z\|0) \|\| 1` |
| 段2 敌人全体提前苏醒 | 玩家在段1 时段2 敌人全挤到门口 | 用 `Math.abs(hz-z)<=1` 判定邻段，改成严格 `hz !== t.guard.z` |
| 校验脚本误报开门后不连通 | 断言失败 | BFS 把闸门格算进了可达集合；统计空格时排除 `3` |

**实测（Chromium/Playwright，`http://127.0.0.1:8930/`）**

| 项 | 结果 |
| --- | --- |
| 1-1 开局结构 | 两道门各 4 血、指挥塔 8 血 @17.5/10.5、3 个补给、7 个敌人（z1×2 / z2×3 / z3×2，仅 z1 苏醒）— **PASS** |
| 破门 | 4 发 → hp0 open1 → 0.64s 后弹三选一 → 选卡后备弹 46→58 — **PASS** |
| 分区苏醒 | 进段2 后 z2 三个敌人 wake 0→1，z3 仍 0 — **PASS** |
| 打目标过关 | 核心 8 发打掉 → 结算"通关"，**场上仍有 2 个段3 敌人存活**（证明不用杀光）— **PASS** |
| 1-2 双目标 | 打掉甲后不结算（乙未打），两台都打掉才过关 — **PASS** |
| 1-3 Boss | 铁壁 hp24 出场、分段血条、破两道门后出现 — **PASS** |
| 检查点重试 | 死在段2 → 重试从段2 重开、只第1道门开着、只刷段2/3 敌人、HUD「第 2/3 段」— **PASS** |
| 备弹池 | 打空 5 发 → 换弹抽 5（pool 46→41）；pool=0 时 reload 锁死 999999313；吃弹药箱 +15 并解锁 — **PASS** |
| 手机 375×812 | 选关 / HUD「1-1 · 第 1/3 段 / 闸门 4/4」/ 闸门与核心绘制 / 三选一 / 无 pageerror — **PASS** |
| PVP 回归 | `mode='bot'`、`G.gates`/`G.cores` 为空、HUD「全场剩余」、砖墙打碎正常、无 pageerror — **PASS** |
| 语法 | 三段 `<script>` 合并 `node --check` — **PASS** |

**没验证到的**

1. **真机没验收**：iPhone Safari / 安卓真机仍未测，只在 Chromium 里模拟 iPhone UA + touch（与前几版同一限制）。
2. **数值没经真人试玩**：备弹 46/50/60、Boss 24 血、闸门 4~5 发，都是拍的；弹尽后会不会卡死难受，得真人打一轮才知道。
3. **只有 3 关**：元进度、关卡解锁、更复杂的目标类型（守点/护送）没做。

**升级**

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.10.tar.gz
```

纯前端改动（三份 html 同源），`server.py` 未动。

### 15.16 v1.0.11：战役的"站桩狙击"与"一排靶子"

用户看 v1.0.10 的截图后指出两点：**"里边的坦克不怎么会动"**、**"只要攻破第一道门后，后面就可以远程攻击指挥中心"**。
两条都成立，而且是同一个根因：**炮弹没有射程**。

**根因**

- 没有射程 → 出生点（x=1.5）的炮可以打到 x=17.5 的核心，两道门的耐久也全在一发直线的覆盖里。
  玩家全程不用挪位置，"往里推"就没有意义，地图和守军全成了装饰。
- 没激活的守卫是 `return {x:0,y:0}` —— 字面意义上的完全静止，所以看起来像靶子。

**修法**

| 项 | 做法 |
| --- | --- |
| 射程 | `CAMP_RANGE = 7.6`，`stepBullets` 里 `b.dist > CAMP_RANGE` 自毁（只对 `mode==='campaign'` 生效，PVP 不变）。出生点最远够到 x≈9，第二道门在 x=14 |
| 核心护盾 | 核心命中前判 `campZoneOf(hero.x) < campZoneOf(core.x)`，未到段就打不动并提示，节流 1.4s |
| 守军巡逻 | 未激活时在守位周围 `sin/cos` 绕圈走 42% 速度，炮口始终朝玩家；撞墙换方向；有视线且在射程内会开火还击 |
| 交战半径 | `guard.r = 6.2`（炮台 8.5），同段但距离超了也不追 |
| leash | 6.0 → **3.4**：段宽只有 6 格，leash 给 6 等于"追到天涯"，玩家甩不掉就变成贴脸对枪 |
| 玩家血量 | 战役专用 `CAMP_HERO_HP = 8`（PVP 仍 3）。`hpMaxOf(t)` 统一血条/心形/补给上限 |
| 敌人精度 | 驻守单位 `aimAng` 加 ±0.055 弧度随机偏移、26% 概率放弃开火 |

**实测**

| 项 | 结果 |
| --- | --- |
| 出生点连打 14 发 | 只破第一道门（4→0），第二道门 4/4、核心 6/6 未动 — **PASS** |
| 段2 门口打核心 | 血量不变（护盾拦住）— **PASS** |
| 守军巡逻 | 未激活敌人 2.6s 内位置持续变化（之前完全不位移）— **PASS** |
| 1-1 机器人全流程 | 17.4 秒通关，剩 7/8 血 — **PASS** |
| 1-2 机器人全流程 | 19.7 秒通关，两台发电机清零 — **PASS** |
| 1-3 机制 | 两道门→三选一→铁壁 24 血出场→HUD 分段血条→13 血进第 2 阶段 — **PASS**（站着不动会被打死，属正常） |
| PVP 回归 | 无 gates/cores、HUD「全场剩余」、砖墙打碎正常、无 pageerror — **PASS** |
| 语法 | 三段 `<script>` 合并 `node --check` — **PASS** |

**没验证到的**

1. 真机（iPhone Safari / 安卓）仍未验收。
2. 1-2 / 1-3 只有机器人通关与机制验证，**没有真人试玩**。机器人不会绕掩体、不会利用换弹间隙拉扯，成绩只能当下限。
3. Boss 战三阶段阈值与压迫感需要真人打一轮再调。

**升级**

```bash
sudo bash /opt/app/games/lighttank/deploy/update.sh /tmp/lighttank-v1.0.11.tar.gz
```
