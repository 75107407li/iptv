# 部署到 GitHub Actions（每日自动更新）

一次性配置，之后 GitHub 服务器每天两次自动跑聚合器，产物推到 `dist` 分支。
App 从 `dist` 分支的 raw URL 拉，永远是最新的。

## 步骤 1：建 GitHub 仓库

到 https://github.com/new 建一个仓库，可以是 private。假设叫 `my-iptv`。

## 步骤 2：push 代码

在 `iptv-aggregator/` 目录下：

```bash
cd C:\Users\Administrator\Desktop\ai\iptv-aggregator
git init
git add .
git commit -m "init"
git branch -M main
git remote add origin https://github.com/<你的用户名>/my-iptv.git
git push -u origin main
```

推的时候会让登录，用 GitHub 的 Personal Access Token（Settings → Developer settings → Tokens）。

## 步骤 3：授权 Actions 写 dist 分支

仓库 → Settings → Actions → General → Workflow permissions：
- 选中 **Read and write permissions**
- 点 Save

不改这个，Actions 推 dist 分支会 403。

## 步骤 4：手动触发第一次跑

仓库 → Actions → 选 "Update IPTV list" → Run workflow → Run。
15-30 分钟跑完（因为要 ffprobe 探测所有源）。

跑完后：
- 仓库多一个 `dist` 分支，里面有 `tv.m3u`, `tv.txt`, `report.md`
- 打开 `report.md` 看这次筛掉多少死源、留下多少活源

## 步骤 5：拿 raw URL

`dist` 分支上的 `tv.m3u` 的公开地址是：

```
https://raw.githubusercontent.com/<你的用户名>/my-iptv/dist/tv.m3u
```

如果仓库是 private，raw URL 不能匿名访问。有两个选择：
- 仓库改为 public
- 用 jsdelivr 镜像（只对 public 仓库有效）：`https://cdn.jsdelivr.net/gh/<用户名>/my-iptv@dist/tv.m3u`

## 步骤 6：改 App 内置订阅

编辑 `iptv-app/app/build.gradle.kts`，把 mirrors 数组改成：

```kotlin
val mirrors = listOf(
    "https://cdn.jsdelivr.net/gh/<你的用户名>/my-iptv@dist/tv.m3u",
    "https://raw.githubusercontent.com/<你的用户名>/my-iptv/dist/tv.m3u",
    "https://gh-proxy.com/https://raw.githubusercontent.com/<你的用户名>/my-iptv/dist/tv.m3u",
    "https://mirror.ghproxy.com/https://raw.githubusercontent.com/<你的用户名>/my-iptv/dist/tv.m3u"
).joinToString(",")
```

然后重新打 APK 装到 TV 盒子。App 每次启动 + 每 6h WorkManager 都会自动拉最新。

## 每日更新时间

`.github/workflows/update.yml` 里设的是每天两次：
- 北京时间 06:00 (UTC 22:00)
- 北京时间 18:00 (UTC 10:00)

想改频率就改 cron 表达式。

## 想改哪些源？

- 加/删上游订阅：编辑 `sources.txt`，push 到 main 会自动触发一次跑
- 分组规则 / 别名 / 黑名单 / 探测参数：编辑 `config.yaml`
- 每个频道保留几条备用源：`config.yaml` 里的 `keep.max_per_channel`
- 播不动的低码率源阈值：`config.yaml` 里的 `probe.min_bitrate_kbps`（默认 500kbps）

## 排错

- **Actions 报 403 推不到 dist**：步骤 3 没做，改成 Read and write permissions
- **跑了但产物很少**：看 `report.md`，可能上游本身都挂了。换 `sources.txt` 里的源
- **App 拉不到订阅**：raw URL 用浏览器打开验证，或用镜像地址

## 想不用 GitHub 怎么办

如果你后面想彻底不依赖 GitHub（比如担心访问不稳），把 aggregator 产物推到自己的对象存储：
- 阿里 OSS / 腾讯 COS：Actions 里加一步 `ossutil / coscmd` 上传
- Cloudflare R2：免流量费，走自己的域名
- 直接把 `iptv-aggregator/` 部署到 VPS，用 cron 每日跑，nginx 托管 tv.m3u
