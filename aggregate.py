#!/usr/bin/env python3
"""
IPTV 聚合器: 拉取公共 M3U -> 分组归一 -> 并发探测 -> 输出干净 M3U
用法: python aggregate.py
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import aiohttp
import yaml

ROOT = Path(__file__).parent
CFG_PATH = ROOT / "config.yaml"
SRC_PATH = ROOT / "sources.txt"

EXTINF_RE = re.compile(r'#EXTINF:(-?\d+)\s*(.*?),(.*)')
ATTR_RE = re.compile(r'([\w-]+)="([^"]*)"')


@dataclass
class Channel:
    name: str
    url: str
    logo: str = ""
    tvg_id: str = ""
    group: str = ""
    src: str = ""          # 上游订阅 URL (溯源)
    latency: float = 0.0   # ms, 探测得到
    bitrate: int = 0       # kbps
    ok: bool = False
    error: str = ""


def load_cfg() -> dict:
    with open(CFG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_sources() -> list[str]:
    urls = []
    for line in SRC_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        urls.append(line)
    return urls


# ---------- 抓取 & 解析 ----------

# GitHub 加速镜像 (国内环境用) - 从上到下依次尝试
GH_MIRRORS = [
    "https://gh-proxy.com/",
    "https://mirror.ghproxy.com/",
    "https://ghfast.top/",
    "",  # 空前缀 = 直连 (Actions 里跑就用这个)
]


def _mirror_variants(url: str) -> list[str]:
    """给 raw.githubusercontent.com 生成一组镜像 URL, 其他 URL 原样返回."""
    if "raw.githubusercontent.com" not in url:
        return [url]
    variants: list[str] = []
    for prefix in GH_MIRRORS:
        variants.append(f"{prefix}{url}" if prefix else url)
    # jsdelivr 换算: raw.githubusercontent.com/U/R/BRANCH/PATH -> cdn.jsdelivr.net/gh/U/R@BRANCH/PATH
    m = re.match(r"https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)", url)
    if m:
        u, r, b, p = m.groups()
        variants.insert(0, f"https://cdn.jsdelivr.net/gh/{u}/{r}@{b}/{p}")
    return variants


async def fetch_m3u(session: aiohttp.ClientSession, url: str) -> str:
    for candidate in _mirror_variants(url):
        try:
            async with session.get(candidate, timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status == 200:
                    text = await r.text(errors="ignore")
                    if text.strip():
                        if candidate != url:
                            print(f"[INFO] 走镜像 {candidate}", file=sys.stderr)
                        return text
        except Exception as e:
            print(f"[WARN] {candidate}: {e}", file=sys.stderr)
    print(f"[WARN] 所有镜像失败 {url}", file=sys.stderr)
    return ""


def parse_m3u(text: str, src: str) -> list[Channel]:
    """支持 #EXTM3U 头 和 diyp 的 '频道名,URL' 两种格式。"""
    channels: list[Channel] = []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    # diyp 简易格式
    if not lines or not lines[0].startswith("#EXTM3U"):
        cur_group = "其他"
        for ln in lines:
            if ln.endswith("#genre#"):
                cur_group = ln.split(",")[0].strip()
                continue
            if "," in ln and "://" in ln:
                name, url = ln.split(",", 1)
                channels.append(Channel(name=name.strip(), url=url.strip(),
                                        group=cur_group, src=src))
        return channels

    # 标准 M3U
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("#EXTINF"):
            m = EXTINF_RE.match(ln)
            if not m:
                i += 1
                continue
            attrs_str, title = m.group(2), m.group(3).strip()
            attrs = dict(ATTR_RE.findall(attrs_str))
            # 找下一行非注释作为 URL
            j = i + 1
            while j < len(lines) and lines[j].startswith("#"):
                j += 1
            if j < len(lines):
                ch = Channel(
                    name=title,
                    url=lines[j],
                    logo=attrs.get("tvg-logo", ""),
                    tvg_id=attrs.get("tvg-id", ""),
                    group=attrs.get("group-title", "其他"),
                    src=src,
                )
                channels.append(ch)
                i = j + 1
                continue
        i += 1
    return channels


# ---------- 归一化 & 分组 ----------

def normalize_name(raw: str, aliases: dict) -> str:
    """去除多余空格/HD/FHD 后缀，命中别名就换成标准名。"""
    n = raw.strip()
    n = re.sub(r"\s+", "", n)
    key = n.lower()
    # 别名精确匹配
    if key in aliases:
        return aliases[key]
    # 去掉常见清晰度后缀再匹配
    stripped = re.sub(r"(HD|FHD|UHD|4K|高清|超清|标清|hevc|h265)$", "", n, flags=re.I)
    if stripped.lower() in aliases:
        return aliases[stripped.lower()]
    return n


def assign_group(name: str, group_rules: dict, orig_group: str) -> str:
    for group, patterns in group_rules.items():
        for pat in patterns:
            if re.search(pat, name, flags=re.I):
                return group
    return orig_group or "其他"


def filter_blacklist(ch: Channel, name_bl: list, url_bl: list) -> bool:
    low = ch.name.lower()
    for kw in name_bl:
        if kw.lower() in low:
            return False
    for kw in url_bl:
        if kw in ch.url:
            return False
    return True


# ---------- 探测 ----------

async def probe(ch: Channel, cfg: dict, sem: asyncio.Semaphore) -> None:
    """用 ffprobe 快速探测流是否可播、码率和延迟。"""
    async with sem:
        t0 = time.perf_counter()
        timeout = cfg["probe"]["timeout"]
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error",
                "-timeout", str(timeout * 1_000_000),  # 微秒
                "-rw_timeout", str(timeout * 1_000_000),
                "-show_entries", "stream=codec_type,bit_rate:format=bit_rate",
                "-of", "json",
                "-i", ch.url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout + 2)
            except asyncio.TimeoutError:
                proc.kill()
                ch.error = "timeout"
                return

            if proc.returncode != 0:
                ch.error = (err.decode(errors="ignore") or "ffprobe failed")[:80]
                return

            data = json.loads(out or b"{}")
            streams = data.get("streams", [])
            has_video = any(s.get("codec_type") == "video" for s in streams)
            if cfg["probe"]["require_video"] and not has_video:
                ch.error = "no video"
                return

            # 码率: 优先 format, 其次 video stream
            br = 0
            fmt_br = (data.get("format") or {}).get("bit_rate")
            if fmt_br and fmt_br.isdigit():
                br = int(fmt_br) // 1000
            else:
                for s in streams:
                    if s.get("codec_type") == "video" and str(s.get("bit_rate", "")).isdigit():
                        br = int(s["bit_rate"]) // 1000
                        break

            ch.bitrate = br
            ch.latency = (time.perf_counter() - t0) * 1000
            if br and br < cfg["probe"]["min_bitrate_kbps"]:
                ch.error = f"bitrate {br}kbps too low"
                return
            ch.ok = True
        except FileNotFoundError:
            print("[FATAL] 找不到 ffprobe, 请安装 ffmpeg 并加入 PATH", file=sys.stderr)
            sys.exit(1)
        except Exception as e:
            ch.error = str(e)[:80]


async def probe_all(channels: list[Channel], cfg: dict) -> None:
    sem = asyncio.Semaphore(cfg["probe"]["concurrency"])
    tasks = [probe(c, cfg, sem) for c in channels]
    total = len(tasks)
    done = 0
    for coro in asyncio.as_completed(tasks):
        await coro
        done += 1
        if done % 20 == 0 or done == total:
            ok = sum(1 for c in channels if c.ok)
            print(f"  探测进度 {done}/{total}  存活 {ok}", file=sys.stderr)


# ---------- 去重 & 排序 ----------

def dedup_and_rank(channels: list[Channel], cfg: dict) -> dict[str, list[Channel]]:
    """按频道名分桶, 每桶按策略排序, 截断到 max_per_channel."""
    buckets: dict[str, list[Channel]] = defaultdict(list)
    seen_urls: set[str] = set()
    for c in channels:
        if not c.ok and cfg["probe"]["enabled"]:
            continue
        if c.url in seen_urls:
            continue
        seen_urls.add(c.url)
        buckets[c.name].append(c)

    sort_by = cfg["keep"]["sort_by"]
    max_n = cfg["keep"]["max_per_channel"]
    for name, lst in buckets.items():
        if sort_by == "latency":
            lst.sort(key=lambda x: (x.latency or 1e9))
        elif sort_by == "bitrate":
            lst.sort(key=lambda x: -x.bitrate)
        del lst[max_n:]
    return buckets


# ---------- 输出 ----------

def write_outputs(buckets: dict[str, list[Channel]], cfg: dict, stats: dict) -> None:
    epg = cfg.get("epg_url", "")
    out_m3u = ROOT / cfg["output"]["m3u"]
    out_txt = ROOT / cfg["output"]["txt"]
    out_report = ROOT / cfg["output"]["report"]

    # 按 group 组织顺序: 央视 > 卫视 > 港澳台 > 其他自定义组 > 地方 > 其他
    group_order = list(cfg["groups"].keys()) + ["其他"]
    grouped: dict[str, list[tuple[str, list[Channel]]]] = defaultdict(list)
    for name, lst in buckets.items():
        g = lst[0].group if lst else "其他"
        grouped[g].append((name, lst))
    for g in grouped:
        grouped[g].sort(key=lambda x: x[0])

    # M3U
    with open(out_m3u, "w", encoding="utf-8") as f:
        f.write(f'#EXTM3U x-tvg-url="{epg}"\n')
        for g in group_order:
            for name, lst in grouped.get(g, []):
                for c in lst:
                    # 保持同名多条 EXTINF, App 端做同名合并 + fallback
                    f.write(
                        f'#EXTINF:-1 tvg-id="{c.tvg_id}" tvg-name="{name}" '
                        f'tvg-logo="{c.logo}" group-title="{g}",{name}\n'
                    )
                    f.write(c.url + "\n")

    # DIYP TXT
    with open(out_txt, "w", encoding="utf-8") as f:
        for g in group_order:
            entries = grouped.get(g, [])
            if not entries:
                continue
            f.write(f"{g},#genre#\n")
            for name, lst in entries:
                for c in lst:
                    f.write(f"{name},{c.url}\n")
            f.write("\n")

    # 报告
    total_ch = sum(len(v) for v in buckets.values())
    with open(out_report, "w", encoding="utf-8") as f:
        f.write("# IPTV 聚合报告\n\n")
        f.write(f"- 生成时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"- 上游订阅: {stats['sources']} 条\n")
        f.write(f"- 抓取原始条目: {stats['raw']} 条\n")
        f.write(f"- 过滤后候选: {stats['candidate']} 条\n")
        f.write(f"- 探测存活: {stats['alive']} 条 (成功率 "
                f"{stats['alive'] / max(stats['candidate'], 1):.1%})\n")
        f.write(f"- 独立频道: {len(buckets)} 个\n")
        f.write(f"- 最终写入: {total_ch} 条源\n\n")
        f.write("## 分组统计\n\n")
        for g in group_order:
            entries = grouped.get(g, [])
            if entries:
                f.write(f"- {g}: {len(entries)} 个频道, "
                        f"{sum(len(l) for _, l in entries)} 条源\n")


# ---------- 主流程 ----------

async def main() -> None:
    cfg = load_cfg()
    sources = load_sources()
    print(f"[1/5] 读取 {len(sources)} 个上游订阅", file=sys.stderr)

    async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as sess:
        texts = await asyncio.gather(*(fetch_m3u(sess, u) for u in sources))

    raw: list[Channel] = []
    for url, text in zip(sources, texts):
        raw.extend(parse_m3u(text, url))
    print(f"[2/5] 解析出原始条目 {len(raw)} 条", file=sys.stderr)

    aliases = cfg.get("aliases", {})
    group_rules = cfg.get("groups", {})
    name_bl = cfg.get("blacklist", [])
    url_bl = cfg.get("url_blacklist", [])

    candidates: list[Channel] = []
    for c in raw:
        if not c.url.startswith(("http://", "https://", "rtmp://", "rtsp://", "udp://")):
            continue
        c.name = normalize_name(c.name, aliases)
        c.group = assign_group(c.name, group_rules, c.group)
        if not filter_blacklist(c, name_bl, url_bl):
            continue
        candidates.append(c)
    print(f"[3/5] 过滤后候选 {len(candidates)} 条", file=sys.stderr)

    if cfg["probe"]["enabled"]:
        print(f"[4/5] 开始探测 (并发 {cfg['probe']['concurrency']}, "
              f"超时 {cfg['probe']['timeout']}s)", file=sys.stderr)
        await probe_all(candidates, cfg)
    else:
        for c in candidates:
            c.ok = True
        print("[4/5] 跳过探测 (probe.enabled=false)", file=sys.stderr)

    alive = sum(1 for c in candidates if c.ok)
    buckets = dedup_and_rank(candidates, cfg)
    stats = {
        "sources": len(sources),
        "raw": len(raw),
        "candidate": len(candidates),
        "alive": alive,
    }
    write_outputs(buckets, cfg, stats)
    total_out = sum(len(v) for v in buckets.values())
    print(f"[5/5] 完成: {len(buckets)} 个频道 / {total_out} 条源 -> "
          f"{cfg['output']['m3u']}", file=sys.stderr)


if __name__ == "__main__":
    asyncio.run(main())
