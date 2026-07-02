# IPTV 聚合器

从多个公共 M3U 订阅拉取直播源，去重、分组、并发测速，输出干净的 `tv.m3u` 供 TV / Android App 订阅。

## 快速开始

```bash
# 1. 装依赖
pip install -r requirements.txt

# 2. 装 ffprobe (Windows: choco install ffmpeg, Linux: apt install ffmpeg, macOS: brew install ffmpeg)
ffprobe -version

# 3. 运行
python aggregate.py
```

输出：

- `tv.m3u`  标准 M3U，扔进任何 IPTV App
- `tv.txt`  DIYP / TVBox 格式，兼容老 App
- `report.md`  本次运行汇总

## 添加/移除上游

编辑 `sources.txt`，一行一个 M3U URL。

## 调参

编辑 `config.yaml`：

- 想快点跑完 → `probe.enabled: false`
- 网络慢 → `probe.timeout: 10`，`probe.concurrency: 16`
- 想保留更多备用源 → `keep.max_per_channel: 5`
- 想按码率排序而不是延迟 → `keep.sort_by: bitrate`

## App 端订阅

生成的 `tv.m3u` 上传到任何能公网访问的地方（GitHub raw / 对象存储 / 家里 nginx），
在 App 里填这个 URL 即可。

推荐播放器：

- Android TV: [FongMi/TV](https://github.com/FongMi/TV)、[mytv-android](https://github.com/yaoxieyoulei/mytv-android)
- 手机: [4gray/iptvnator](https://github.com/4gray/iptvnator)、DIYP、超级直播

## 自动更新（可选）

推到自己的 GitHub 仓库，`.github/workflows/update.yml` 会每 6 小时自动跑一次，
产物提交到 `dist` 分支，App 订阅
`https://raw.githubusercontent.com/<你>/<仓库>/dist/tv.m3u` 即可。
