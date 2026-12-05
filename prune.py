#!/usr/bin/env python3
"""掲載終了だけを数分で外す早回し。全件取り直し(daily.yml)の代わりではない。

各物件のURLを開き、404か /library/ への転送を掲載終了とみなしてカードとJSONから消す。
判定できなかった物件(403・タイムアウト)は残す。1件も消さなければ何も書かない。
"""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from curl_cffi import requests

FILES = ["index.html", "docs/index.html"]
DATA_RE = re.compile(r'(<script type="application/json" id="data">)(.*?)(</script>)', re.S)


def status(url):
    try:
        # SUUMOは掲載終了を http:// の /library/ へ301で飛ばす。追うとタイムアウトするので先に見る
        r = requests.get(url, impersonate="chrome", timeout=25, allow_redirects=False)
        loc = r.headers.get("location", "")
        # goo住宅は掲載終了を /house/error/ へ302で飛ばす
        if "/library/" in loc or "/error/" in loc:
            return "ended"
        r = requests.get(url, impersonate="chrome", timeout=25, allow_redirects=True)
    except Exception:
        return "unknown"
    if r.status_code == 404 or "/library/" in str(r.url):
        return "ended"
    return "live" if r.status_code == 200 else "unknown"


def main():
    html = open(FILES[0], encoding="utf-8").read()
    m = DATA_RE.search(html)
    data = json.loads(m.group(2).replace("<\\/", "</"))
    with ThreadPoolExecutor(8) as ex:
        res = dict(zip(data, ex.map(lambda k: status(data[k]["url"]), data)))
    counts = {s: sum(v == s for v in res.values()) for s in ("live", "ended", "unknown")}
    print(counts)
    ended = [k for k, v in res.items() if v == "ended"]
    # 同じ部屋の別掲載(sibs)も開き、終わったものは一覧から落とす
    sib_urls = {s["url"] for k, v in data.items() if k not in ended for s in v.get("sibs", []) if s["url"] != v["url"]}
    with ThreadPoolExecutor(8) as ex:
        dead_sibs = {u for u, st in zip(sib_urls, ex.map(status, sib_urls)) if st == "ended"}
    print("dead sibs", len(dead_sibs))
    for k, v in data.items():
        if "sibs" in v:
            v["sibs"] = [s for s in v["sibs"] if s["url"] not in dead_sibs]
    # 公開前チェックで落ちる写真（物件でない・開けない代表写真）を先に外す
    import watcher as W
    bad = re.compile(r"(/shop/img/|_s\d+[ot]\.jpg|_s\d+\.jpg|brand\.png|/logo|noimage|no_image|nophoto|no_photo|Dummy_Photo)", re.I)
    for k, v in data.items():
        if v.get("photos"):
            v["photos"] = [u for u in v["photos"] if not bad.search(u)]
    thumbs = dict(re.findall(r'<div class="card"\s+data-id="([^"]+)".*?<div class="thumb"><img[^>]*src=\'([^\']+)\'', html, re.S))
    with ThreadPoolExecutor(8) as ex:
        alive = dict(zip(thumbs, ex.map(lambda k: not bad.search(thumbs[k]) and W.image_alive(thumbs[k]), thumbs)))
    bad_thumb = [k for k, a in alive.items() if not a and k in data and k not in ended]
    print("bad thumbs", bad_thumb)
    ended += bad_thumb
    # 2LDK未満は載せない（土地は間取りが無いので対象外）
    small = [k for k, v in data.items() if k not in ended and v.get("type") != "land"
             and not W.layout_is_2ldk_or_more(v.get("layout") or "")]
    print("under 2LDK", small)
    ended += small
    if not ended and not dead_sibs:
        # 写真の掃除だけでも書き戻す
        pass
    for k in ended:
        html = re.sub(r'<div class="card"\s+data-id="%s".*?(?=<div class="card"|</main>)' % re.escape(k), "", html, flags=re.S)
        del data[k]
    dump = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = DATA_RE.sub(lambda mm: mm.group(1) + dump + mm.group(3), html, count=1)
    html = re.sub(r"物件在庫 \d+件", "物件在庫 %d件" % len(data), html)
    for f in FILES:
        open(f, "w", encoding="utf-8").write(html)
    print("removed", len(ended), "->", len(data))
    print("ended ids", ended)


if __name__ == "__main__":
    sys.exit(main())
