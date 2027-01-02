# 光影坦克 · Android APK（v1.0.50）

## 这个 APK 是怎么做的（一句话）

**薄壳 WebView，默认直接打开 `https://games.okppt.cc/arcade/lighttank/`。**
包里不存"游戏本体"，存的是**和浏览器里完全同一份代码**——所以：

- 你在线上更新一版（改数值、修同步、加内容），手机端**打开就是新版**，不用重新打包；
- 手机端和网页端**天然是同一个协议、同一个版本**，房间号联机直接互通；
- 只有完全连不上你的服务器时（断网、nginx 挂了、域名解析失败），才自动退回包里自带的那份离线副本（`assets/index.html`，就是当前 v1.0.50 单文件版），保证还能单手练习/离线看画面。

> 为什么不把游戏打进包当主界面？因为那样每次线上更新都得重新发 APK，很快就会出现"手机端和电脑端不是同一版、规则不一致、看不到对方"的经典问题。

## 安装

1. 手机上下载 `lighttank-v1.0.50.apk`；
2. 点开安装，安卓会提示"未知来源应用"，允许一次即可（这是侧载包，没上架应用商店）；
3. 打开「光影坦克」→ 自动横屏全屏进游戏。

- 包名：`cc.okppt.lighttank`
- 版本：1.0.50（versionCode 50）
- 最低系统：Android 5.0（minSdk 21）；页面是纯 ES5，老 WebView 也能跑
- 目标系统：Android 14（targetSdk 34）
- 权限只有三个：网络、网络状态、保持唤醒（不读通讯录、不读相册、不要定位）

## 壳里做了哪些"网页做不到"的事

| 项 | 做法 |
| --- | --- |
| 真全屏 | 沉浸式隐藏状态栏/导航栏（API 30+ 用 `WindowInsetsController`，旧版用 `SYSTEM_UI_FLAG_IMMERSIVE_STICKY`），窗口获得焦点时重新收一次 |
| 锁横屏 | `screenOrientation="sensorLandscape"` + `configChanges` 防止旋转重建页面 |
| 不息屏 | `FLAG_KEEP_SCREEN_ON` |
| 声音 | `setMediaPlaybackRequiresUserGesture(false)`，不用先点一下才出声 |
| 存档不丢 | `setDomStorageEnabled(true)`，昵称 / 设备号 / "上次开的房间"都能落盘 |
| 防误退 | 返回键**两次**才退出（2 秒内），第一次只弹提示"再按一次退出（对局中的进度会丢）" |
| 断网兜底 | 主文档加载失败 / 主文档 HTTP 4xx-5xx → 弹提示并切到 `file:///android_asset/index.html` |

## 重新打包

```bash
cd apk
./build-apk.sh                                  # 默认用 /tmp/sdk 与 /tmp/jdk
ANDROID_SDK=~/Library/Android/sdk ./build-apk.sh   # 换 SDK 位置
VERSION_CODE=51 VERSION_NAME=1.0.51 ./build-apk.sh # 升版本号
```

依赖：JDK 17+、Android build-tools 34、platform android-34（`aapt2` / `d8` / `zipalign` / `apksigner` 都在 build-tools 里，不需要 Gradle 和 Android Studio）。

**签名密钥 `lighttank-release.jks` 必须一直保留、一直用同一个**（口令 `lighttank2027`，别名 `lighttank`）。换了密钥，新包就不能覆盖安装旧包，用户必须先卸载——存档（localStorage）也会一起没。

## 已验证 / 未验证

**已验证（本机可复现）**
- 打包链路跑通：`aapt2 compile/link` → `javac` → `d8` → zip 入 dex → `zipalign` → `apksigner`；
- `apksigner verify --verbose`：v1 / v2 / v3 三种签名方案均 **Verifies**；
- `aapt2 dump badging`：包名 `cc.okppt.lighttank`、versionCode 50 / versionName 1.0.50、label「光影坦克」、`screenOrientation=6`（sensorLandscape）、activity `exported=true`、五项密度图标齐全、权限仅 3 项；
- dex 内字符串核对到线上地址、离线 asset 路径、`onReceivedHttpError` 钩子、UA 标记 `LightTankAPK/1.0.50`；
- 离线副本 `assets/index.html` 与 `坦克对战-M1单机切片.html` md5 一致（`b0f6584650b0566e40a01c3e18788f18`），用 `file://` 在 Chromium 里能正常起来、localStorage 可写、pageerror 0；
- 线上 `https://games.okppt.cc/arcade/lighttank/` 返回 200，内容大小 1,327,209 字节，与 v1.0.50 单文件版一致。

**未验证（如实说明）**
- **没有在真机上安装运行过**：这台构建机没有 KVM，起不了安卓模拟器，也没有实体设备可连。所以"能不能装、打开后画面/触摸/全屏是否正常"只有静态检查与壳代码层面的依据，没有实机截图。
- WebView 里的**全屏 API 与舞台旋转**没实测：游戏内部调 `requestFullscreen` 在 WebView 里可能被忽略（壳本身已全屏，理论上无影响），这一点要真机确认。
- 触摸手感是否比浏览器更好，**没量过**（预期收益来自"没有地址栏/手势条抢触摸 + 原生横屏"，但这属于经验判断，不是实测数据）。
- 部分国产 ROM 的"应用内 WebView"较老，如果打开是白屏，先升级系统 WebView / 换 Chrome 内核再试。

## 文件

| 文件 | 说明 |
| --- | --- |
| `lighttank-v1.0.50.apk` | 成品（已签名，可直接装） |
| `AndroidManifest.xml` | 清单：包名/横屏/全屏主题/权限 |
| `java/cc/okppt/lighttank/MainActivity.java` | 壳的全部代码（约 200 行，无第三方依赖） |
| `assets/index.html` | 离线兜底副本（等于 v1.0.50 单文件版） |
| `res/mipmap-*/ic_launcher.png` | 五套密度图标 |
| `icon-512.png` | 512×512 图标（放商店/文档用） |
| `lighttank-release.jks` | 签名密钥（**务必保留**） |
| `build-apk.sh` | 一键重建 |
