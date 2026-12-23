# 小鹅通/飞书 等 HLS(VOD) 视频下载 + ffmpeg 转封装的公共工具。
# 用法：
#   from .hls import download_hls, remux_hls_to_mp4
#   n, seg_dir, concat, base = download_hls(m3u8_url, out_dir, ...)
#   remux_hls_to_mp4(concat, out_mp4)
import os
import re
import time
import shutil
import urllib.parse
import concurrent.futures as cf
import threading
import subprocess as subp
from .util import request_retry, safe_mkdir

_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'


def _seg_ok(p):
    """判断一个 .ts 分段是否完整有效（大于 0 字节且起始码为 0x47）。"""
    if not (os.path.exists(p) and os.path.getsize(p) > 0):
        return False
    try:
        with open(p, "rb") as f:
            return f.read(1) == b"\x47"
    except OSError:
        return False


def _playlist_lines(m3u8_src):
    """m3u8_src: 本地 .m3u8 路径，或 http(s) URL。返回 (segments, base_prefix)。
    segments: 按顺序的 .ts URL 列表；base_prefix: 本地文件所在目录（以 / 结尾）。"""
    import requests
    if m3u8_src.lower().endswith(".m3u8") and os.path.exists(m3u8_src):
        text = open(m3u8_src, encoding="utf-8").read()
        ref = os.path.dirname(os.path.abspath(m3u8_src))
        base = ref.replace("\\", "/") + "/"
    else:
        r = request_retry("GET", m3u8_src, 8, headers={"User-Agent": _UA})
        text = r.text
        ref = m3u8_src.split("?")[0].rsplit("/", 1)[0] + "/"
        base = ref
    segs = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        segs.append(line if line.startswith("http") else urllib.parse.urljoin(ref, line))
    return segs, base


def download_hls(m3u8_src, out_dir, ua=_UA, referer="", cookie="", workers=16,
                 retry=5, verbose=True):
    """下载 HLS VOD 的所有分段。
    返回 (segments_total, seg_dir, concat_path)。分段保存到 <out_dir>/segs/，
    拼接清单 <out_dir>/concat.txt。支持断点续传与跳过已完成分段。"""
    import requests
    os.makedirs(out_dir, exist_ok=True)
    seg_dir = os.path.join(out_dir, "segs")
    os.makedirs(seg_dir, exist_ok=True)
    segs, _base = _playlist_lines(m3u8_src)
    n = len(segs)
    if verbose:
        print(f"[hls] segments: {n} -> {out_dir}")

    h = {"User-Agent": ua}
    if referer:
        h["Referer"] = referer
    if cookie:
        h["Cookie"] = cookie

    session = requests.Session()
    done = [0]
    lock = threading.Lock()

    def progress():
        with lock:
            done[0] += 1
            if verbose and (done[0] % 100 == 0 or done[0] == n):
                print(f"[hls] progress {done[0]}/{n}", flush=True)

    def dl(i, url):
        fn = os.path.join(seg_dir, f"{i:06d}.ts")
        if _seg_ok(fn):
            with lock:
                done[0] += 1
                if verbose and done[0] % 100 == 0:
                    print(f"[hls] progress {done[0]}/{n}", flush=True)
            return
        tmp = fn + ".part"
        for attempt in range(retry):
            try:
                pos = os.path.getsize(tmp) if os.path.exists(tmp) else 0
                hh = dict(h)
                if pos:
                    hh["Range"] = f"bytes={pos}-"
                with session.get(url, headers=hh, stream=True, timeout=120) as r:
                    if r.status_code == 416:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                        continue
                    r.raise_for_status()
                    with open(tmp, "ab" if pos else "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                os.replace(tmp, fn)
                progress()
                return
            except KeyboardInterrupt:
                raise
            except Exception as e:
                if verbose and attempt == retry - 1:
                    print(f"[hls] segment {i} failed: {e}")
                time.sleep(1 + attempt)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(dl, i, u) for i, u in enumerate(segs)]
        for f in cf.as_completed(futs):
            try:
                f.result()
            except KeyboardInterrupt:
                raise
            except Exception:
                pass
    # 重试仍缺失的分段
    missing = [i for i in range(n)
               if not _seg_ok(os.path.join(seg_dir, f"{i:06d}.ts"))]
    for i in missing:
        if verbose:
            print(f"[hls] retry missing segment {i}")
        dl(i, segs[i])
    still = [i for i in missing
             if not _seg_ok(os.path.join(seg_dir, f"{i:06d}.ts"))]
    if still:
        raise RuntimeError(f"{len(still)} segments failed: " + ", ".join(str(i) for i in still[:10]))

    concat = os.path.join(out_dir, "concat.txt")
    with open(concat, "w", encoding="utf-8") as f:
        for i in range(n):
            f.write(f"file 'segs/{i:06d}.ts'\n")
    if verbose:
        print(f"[hls] DOWNLOAD DONE {n} segments -> {out_dir}")
    return n, seg_dir, concat


def _ffmpeg():
    return shutil.which("ffmpeg") or "ffmpeg"


def remux_hls_to_mp4(concat_path, out_mp4, seg_dir=None, delete_segments=False):
    """用 ffmpeg -f concat -c copy 把分段拼成单个 mp4（不重编码，快）。
    返回输出 mp4 路径。"""
    base = os.path.dirname(concat_path)
    ffmpeg = _ffmpeg()
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
           "-i", concat_path, "-c", "copy", out_mp4]
    print("[hls] remux ->", out_mp4)
    subp.run(cmd, cwd=base, check=True)
    if delete_segments:
        shutil.rmtree(seg_dir, ignore_errors=True)
    return out_mp4
