# 下载小鹅通（xiaoeknow）「妙课 / 直播回放」视频。
# 子命令：xiaoeknow
# 示例：
#   bdt xiaoeknow "https://zg371.xetslk.com/sl/MQGuC"
#   bdt xiaoeknow "https://app8aplieli4282.h5.xiaoeknow.com/v4/course/alive/l_6b20b061e4b0694c356685bb"
#   bdt xiaoeknow <url> --m3u8 "https://encrypt-k-vod.xet.tech/.../playlist_eof.m3u8?sign=..."
# 说明：小鹅通回放视频的 m3u8 带一次性签名（sign 有效期约 1 天），由前端 JS 生成。
#       默认用无头浏览器打开课程页、抓包拿到签名 m3u8，再并发下载分段并 ffmpeg 转封装。
import os
import re
import json
from os import path
import urllib.parse
import requests
from .util import (
    default_hdrs, request_retry, cookie_dict_to_str, fname_escape, safe_mkdir,
    plrt_create_driver,
)
from .ext_cookie import extract_cookies_multi_browsers
from . import hls

_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36'


def get_xeknow_cookies(args):
    if args.cookie:
        return cookie_str_to_header(args.cookie)
    cookies = extract_cookies_multi_browsers("xiaoeknow.com")
    hdr = cookie_dict_to_str(cookies)
    if not hdr:
        raise SystemExit("获取小鹅通 Cookie 失败：请提供 -c，或在浏览器登录小鹅通后重试")
    print(f"[xiaoeknow] 已从本机浏览器提取 Cookie: {sorted(cookies)}")
    return hdr


def cookie_str_to_header(s):
    # 允许用户传入 "k=v; k2=v2" 形式
    return s.strip()


def resolve_resource_id(url, cookie):
    """输入短链或小鹅通课程 URL，返回 (host, resource_id, final_url, title_hint)。"""
    hdr = default_hdrs | {"Cookie": cookie}
    r = requests.get(url, headers=hdr, allow_redirects=True, timeout=60)
    final = r.url
    m = re.search(r"/(v[234])/course/alive/(l_[0-9a-f]+)", final) or \
        re.search(r"resource_id=(l_[0-9a-f]+)", final) or \
        re.search(r"=/(l_[0-9a-f]+)", final) or \
        re.search(r"(l_[0-9a-f]{20,})", final)
    if not m:
        raise ValueError(f"无法从 URL 解析小鹅通 resource_id(l_...): {final}")
    rid = m.group(1)
    host = urllib.parse.urlsplit(final).netloc
    return host, rid, final


def _get_title(host, rid, cookie):
    try:
        api = f"https://{host}/_alive/v3/base_info?resource_id={rid}&type=12&is_direct=1&file_tag=1"
        d = request_retry("GET", api, 5, headers=default_hdrs | {"Cookie": cookie}).json()
        return d.get("data", {}).get("alive_info", {}).get("title") or rid
    except Exception:
        return rid


def capture_m3u8(url, host, cookie, workers=None, headless=True, timeout=60_000):
    """用无头浏览器打开课程页，抓包返回加密 VOD 的签名 m3u8 URL。"""
    from http.cookies import SimpleCookie
    with plrt_create_driver(headless=headless, timeout=timeout) as (_b, ctx, page):
        # 注入 Cookie
        ck = SimpleCookie(cookie)
        add = []
        for k, v in ck.items():
            add.append({"name": k, "value": v.value, "domain": host, "path": "/"})
        if add:
            ctx.add_cookies(add)

        found = []

        def on_response(resp):
            u = resp.url
            if "m3u8" in u or ".ts?" in u:
                if "xet.tech" in u or "encrypt-k-vod" in u or "xiaoe-live" in u or "liveplay" in u:
                    if u not in found:
                        found.append(u)

        page.on("response", lambda r: on_response(r))
        page.goto(url, wait_until="domcontentloaded")
        # 回放通常需要点击“点击重试/播放”才拉取 m3u8，轮询直到抓到
        for _ in range(40):
            if found:
                break
            page.wait_for_timeout(1500)
        if not found:
            raise RuntimeError("浏览器未捕获到 VOD m3u8（可能需要登录，或视频未就绪）")
        # 优先返回 playlist(m3u8)，其次 m3u8，再 .ts
        m3u8 = next((u for u in found if "playlist" in u or u.endswith("m3u8") or ".m3u8?" in u or "m3u8" in u), found[0])
        return m3u8


def download_xiaoeknow(args):
    cookie = get_xeknow_cookies(args)
    host, rid, final_url = resolve_resource_id(args.url, cookie)
    title = _get_title(host, rid, cookie) if not getattr(args, "m3u8", "") else "xiaoeknow"

    if getattr(args, "probe", False):
        m3u8 = args.m3u8 or ("(需浏览器抓包获取)" if not getattr(args, "no_headless", False) else "")
        print(f"[xiaoeknow] 标题: {title}")
        print(f"[xiaoeknow] resource_id: {rid}")
        print(f"[xiaoeknow] 课程页: {final_url}")
        print(f"[xiaoeknow] m3u8: {m3u8 or '(未提供)'}")
        return m3u8

    if getattr(args, "m3u8", ""):
        m3u8 = args.m3u8
        print(f"[xiaoeknow] 使用提供的 m3u8: {m3u8[:80]}...")
    else:
        m3u8 = capture_m3u8(final_url, host, cookie, headless=not getattr(args, "no_headless", False))
        print(f"[xiaoeknow] 捕获 m3u8: {m3u8[:100]}...")

    safe = fname_escape(title) or rid
    outdir = args.outdir
    safe_mkdir(outdir)
    out_mp4 = path.join(outdir, f"{safe}.mp4")
    seg_out = path.join(outdir, rid + "_segs")

    n, _sd, concat = hls.download_hls(
        m3u8, seg_out, ua=_UA,
        referer=f"https://{host}/", cookie=cookie, workers=args.workers,
    )
    if args.keep:
        print(f"[xiaoeknow] 已保留分段于 {seg_out}")
    else:
        hls.remux_hls_to_mp4(concat, out_mp4, seg_dir=path.join(seg_out, "segs"),
                              delete_segments=not args.keep)
        print(f"[xiaoeknow] 完成 {n} 段 -> {out_mp4}")
    return out_mp4


def reg_subparser(subparsers):
    p = subparsers.add_parser("xiaoeknow", help="下载小鹅通课程/直播回放视频")
    p.add_argument("url", help="小鹅通课程 URL 或分享短链（如 xetslk）")
    p.add_argument("-c", "--cookie", default=os.environ.get("XIAOECOM_COOKIE", ""),
                   help="小鹅通 Cookie（默认从本机浏览器提取）")
    p.add_argument("-o", "--outdir", default="xiaoeknow", help="输出目录")
    p.add_argument("-t", "--workers", type=int, default=16, help="HLS 并发线程数")
    p.add_argument("--m3u8", default="", help="直接指定带签名的 m3u8 URL（跳过浏览器抓包）")
    p.add_argument("-k", "--keep", action="store_true", help="保留 HLS 分段，不转封装")
    p.add_argument("--no-headless", dest="no_headless", action="store_true", help="使用有头浏览器")
    p.add_argument("-P", "--probe", action="store_true", help="只解析并打印课程/资源信息，不下载")
    p.set_defaults(func=download_xiaoeknow)
