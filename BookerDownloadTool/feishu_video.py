# 下载飞书「妙记 / 会议纪要」的视频。
# 子命令：feishu-video
# 示例：
#   bdt feishu-video "https://d16rg8unadx.feishu.cn/minutes/obcnxpuo7dt2z797s1685zun"
#   bdt feishu-video <url> -c "session=...; sl_session=..."
import os
import re
import json
import time
from os import path
import urllib.parse
import requests
from .util import (
    default_hdrs, request_retry, cookie_dict_to_str, fname_escape, safe_mkdir,
)
from .ext_cookie import extract_cookies_multi_browsers
from . import hls


def _extract_bootdata(html):
    """从妙记页面里取出 window.bootDataReady("<json>") 的 baseInfo。"""
    i = html.find("window.bootDataReady(")
    if i < 0:
        raise ValueError("页面里没有 window.bootDataReady，可能不是妙记页或未登录")
    j = html.find(")", i + len("window.bootDataReady("))
    arg = html[i + len("window.bootDataReady("):j]
    try:
        inner = json.loads(arg)  # JSON 字符串字面量 -> 内层文本
    except Exception:
        inner = arg[1:-1].encode("utf-8").decode("unicode_escape", "replace")
    data = json.loads(inner)
    return data.get("baseInfo", data)


def get_feishu_cookies(args):
    if args.cookie:
        return args.cookie
    cookies = extract_cookies_multi_browsers("feishu.cn")
    cookie_str = cookie_dict_to_str(cookies)
    if not cookie_str:
        raise SystemExit("获取飞书 Cookie 失败：请提供 -c，或在浏览器中登录飞书")
    print(f"[feishu-video] 已从本机浏览器提取 Cookie: {sorted(cookies)}")
    return cookie_str


def _download_file(url, out_path, hdrs, verbose=True):
    """断点续传式整文件下载。"""
    import time
    tmp = out_path + ".part"
    for attempt in range(10):
        pos = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        hh = dict(hdrs)
        if pos:
            hh["Range"] = f"bytes={pos}-"
        try:
            with requests.get(url, headers=hh, stream=True, timeout=300) as r:
                if r.status_code == 416:            # 已完整
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    break
                r.raise_for_status()
                with open(tmp, "ab" if pos else "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
                break
        except KeyboardInterrupt:
            raise
        except Exception as e:
            if verbose:
                print(f"[feishu-video] 续传重试 {attempt}: {e}")
            time.sleep(1 + attempt)
    os.replace(tmp, out_path)
    if verbose:
        print(f"[feishu-video] 写入 {os.path.getsize(out_path)/1048576:.0f} MB -> {out_path}")
    return out_path



def download_feishu_video(args):
    cookie = get_feishu_cookies(args)
    hdrs = default_hdrs | {"Cookie": cookie, "Referer": args.url}

    html = request_retry("GET", args.url, 8, headers=hdrs).text
    base = _extract_bootdata(html)
    topic = base.get("topic", "")
    obj_token = base.get("object_token", path.basename(args.url))
    duration_ms = base.get("duration", 0)

    # 选视频源：优先可下载的全清 URL，其次 preview，最后 hls
    m3u8 = base.get("hls_video_url", "")
    direct = base.get("video_download_url") or base.get("video_url") or ""
    if not m3u8 and not direct:
        raise RuntimeError("baseInfo 里找不到 video_url / hls_video_url，无法下载")

    safe_topic = fname_escape(topic) or obj_token
    outdir = args.outdir
    safe_mkdir(outdir)

    if getattr(args, "probe", False):
        print(f"[feishu-video] 标题: {topic}")
        print(f"[feishu-video] 时长: {duration_ms/1000:.0f}s  对象: {obj_token}")
        print(f"[feishu-video] 视频源: {direct or m3u8}")
        return

    if direct and not direct.lower().endswith(".m3u8") and ".m3u8" not in direct:
        out_mp4 = path.join(outdir, f"{safe_topic}.mp4")
        print(f"[feishu-video] 直接下载: {direct}")
        _download_file(direct, out_mp4, hdrs)
        print(f"[feishu-video] 完成 -> {out_mp4}")
        return out_mp4

    # HLS：下载分段并转封装
    out_mp4 = path.join(outdir, f"{safe_topic}.mp4")
    seg_out = path.join(outdir, obj_token + "_segs")
    n, _sd, concat = hls.download_hls(m3u8, seg_out, referer=args.url,
                                      cookie=cookie, workers=args.workers)
    hls.remux_hls_to_mp4(concat, out_mp4, seg_dir=_path(seg_out, "segs"),
                         delete_segments=not args.keep)
    print(f"[feishu-video] 完成 {n} 段 -> {out_mp4}  (时长 {duration_ms/1000:.0f}s)")
    return out_mp4


def _path(d, sub):
    return os.path.join(d, sub)


def reg_subparser(subparsers):
    p = subparsers.add_parser("feishu-video", help="下载飞书妙记/会议视频")
    p.add_argument("url", help="飞书妙记 URL: https://<uid>.feishu.cn/minutes/<token>")
    p.add_argument("-c", "--cookie", default=os.environ.get("FEISHU_COOKIE", ""),
                   help="飞书 Cookie（默认从本机浏览器提取）")
    p.add_argument("-o", "--outdir", default="feishu_video", help="输出目录")
    p.add_argument("-t", "--workers", type=int, default=16, help="HLS 并发线程数")
    p.add_argument("-k", "--keep", action="store_true", help="保留 HLS 分段")
    p.add_argument("-P", "--probe", action="store_true", help="只解析并打印视频源，不下载")
    p.set_defaults(func=download_feishu_video)
