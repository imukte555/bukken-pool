#!/usr/bin/env python3
"""公開するページを出す前に、全部を自分で確かめる。
条件違反・写真切れ・構造の壊れが1つでもあれば異常終了して公開を止める。
（shoさん指示 2026-09-14「完成したら全部確認するフックをかけとけ」）

  python3 verify_page.py docs/index.html
"""
import html as H
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import watcher as W  # noqa: E402

NG = []
OK = []


def ng(msg):
    NG.append(msg)


def ok(msg):
    OK.append(msg)


def main(path):
    h = Path(path).read_text(encoding="utf-8")
    # カードを切り出す前に、ページ末尾の「条件で落とした内訳」を外す。
    # lookahead分割だと最後のカードの断片がページ末尾まで飲み込み、
    # 説明文の「面積が47.01㎡未満」「築20年以上」を物件の値として
    # 数えてしまう（verifier指摘・実際に誤検知が出た）
    body_html = h.split('<details class="rej"')[0]
    cards = re.split(r'(?=<div class="card")', body_html)[1:]
    # 最後のカードは </main> などが後ろに付くので、そこで切る
    if cards:
        cards[-1] = re.split(r'<div class="empty"|</main>', cards[-1])[0]

    # --- gitのコンフリクトマーカー（実測2026-09-25: rebaseの解決漏れで
    # 243箇所が公開され、shownが92と93の二重表示になっていた） ---
    conflicts = len(re.findall(r"^(<<<<<<< |=======$|>>>>>>> )", h, re.M))
    if conflicts:
        ng(f"gitのコンフリクトマーカーが {conflicts} 箇所残っている")

    # --- 件数の整合 ---
    _t = re.search(r"<title>物件在庫 (\d+)件", h)
    _s = re.search(r'<span id="shown">(\d+)</span>\s*/\s*(\d+)物件', h)
    _shown_tags = len(re.findall(r'id="shown"', h))
    if _shown_tags != 1:
        ng(f'id="shown" が {_shown_tags} 個ある（1個であるべき）')

    # --- 構造 ---
    if not cards:
        ng("カードが1件も無い")
    if re.search(r'<a class="card"', h):
        ng(f'旧構造 <a class="card"> が {len(re.findall(chr(60) + "a class=" + chr(34) + "card" + chr(34), h))} 件残っている')
    if len(re.findall(r"<details", h)) != len(re.findall(r"</details>", h)):
        ng("<details> の開閉数が合わない")
    bad_nest = 0
    for c in cards:
        i_a, i_d = c.find("</a>"), c.find("<details")
        if i_d != -1 and i_a != -1 and i_d < i_a:
            bad_nest += 1
    if bad_nest:
        ng(f"<a> の中に <details> が入っているカードが {bad_nest} 件")
    if _t and _s:
        nums = {int(_t.group(1)), int(_s.group(1)), int(_s.group(2)), len(cards)}
        if len(nums) != 1:
            ng(f"件数が食い違う: タイトル{_t.group(1)} / 表示{_s.group(1)} / "
               f"{_s.group(2)}物件 / 実カード{len(cards)}")
    ok(f"カード {len(cards)} 件 / 見開き {len(re.findall(chr(60) + 'details class=', h))} 件")

    # --- 画像 ---
    noimg = len(re.findall(r"class='noimg'", h))
    # 写真が1枚も無い物件（更地の土地など）は現実に存在する。
    # 1件で公開全体を止めると在庫が出せなくなるので、割合で見る。
    limit = max(2, int(len(cards) * 0.03))
    if noimg > limit:
        ng(f"画像なしのカードが {noimg} 件（許容 {limit} 件まで）")
    elif noimg:
        ok(f"画像なし {noimg} 件（許容 {limit} 件以内）")
    srcs = list(dict.fromkeys(re.findall(r"<img[^>]+src='([^']+)'", h)))
    # img.house.goo.ne.jp は他社画像の中継で、gooが弾くとブラウザでは
    # 表示できない（実測: 138枚中92枚がこれで真っ白だった）。
    # 中の実URLに開いてから出すこと
    bad_pat = re.compile(r"nophoto|noimage|no_image|/appli|bnr|banner|osusume"
                         r"|cms_image|jibun|img01\.suumo\.com/jj/"
                         r"|img\.house\.goo\.ne\.jp/|clear\.gif|/img/clear", re.I)
    banners = [u for u in srcs if bad_pat.search(u.split("?")[0])]
    if banners:
        ng(f"展開できていない中継URL/広告画像が {len(banners)} 件: "
           f"{banners[0][:80]}")
    dead = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for u, alive in zip(srcs, ex.map(W.image_alive, srcs)):
            if not alive:
                dead.append(u)
    if dead:
        ng(f"開けない画像が {len(dead)} 件: {dead[0][:90]}")
    ok(f"画像 {len(srcs)} 件すべて実際に開けた" if not dead else "")

    # 代表カードが間取り図になっていないか（sho指示: 外観写真をトップに）
    reps = []
    for c in cards:
        m = re.search(r"<div class=\"thumb\">.*?</div>", c, re.S)
        if not m:
            continue
        mi = re.search(r"src='([^']+)'", m.group(0))
        if mi:
            reps.append(H.unescape(mi.group(1)))
    sample = reps[:60]
    plans = 0
    if sample:
        with ThreadPoolExecutor(max_workers=8) as ex:
            plans = sum(1 for r in ex.map(W.image_is_floorplan, sample) if r)
        rate = plans / len(sample)
        if rate > 0.2:
            ng(f"代表カードの写真が間取り図: {plans}/{len(sample)}件 "
               f"({rate:.0%}、許容20%まで)")
        else:
            ok(f"代表カードの間取り図 {plans}/{len(sample)}件 ({rate:.0%})")

    # ページ末尾の「条件で落とした内訳」には条件の説明文が入る。
    # 物件の値として数えないよう、カード部分だけを見る
    body = "".join(cards)

    # --- リンクが開けるか（掲載終了を出さない） ---
    import subprocess as _sp
    links = list(dict.fromkeys(
        H.unescape(u) for u in re.findall(r'<a class="lnk" href="([^"]+)"', body)))

    def _code(u):
        try:
            r = _sp.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                         "-A", W.UA, "-L", "--max-time", "20", u],
                        capture_output=True, text=True, timeout=40)
            return r.stdout.strip()
        except Exception:
            return "000"
    with ThreadPoolExecutor(max_workers=4) as ex:
        codes = list(ex.map(_code, links))
    gone = [(u, c) for u, c in zip(links, codes) if c in ("404", "410")]
    if gone:
        ng(f"掲載が消えたリンクが {len(gone)} 件: {gone[0][0][:70]}")
    else:
        ok(f"リンク {len(links)} 件に404なし"
           f"（503/403は {sum(1 for c in codes if c in ('403', '503'))} 件）")

    # --- 条件 ---
    areas = [float(x) for x in re.findall(r"([\d.]+)㎡", body)]
    if areas and min(areas) <= W.AREA_MIN - 0.01:
        ng(f"面積の下限違反: 最小 {min(areas)}㎡ (下限 {W.AREA_MIN})")
    ages = [int(x) for x in re.findall(r"築(\d+)年", body)]
    if ages and max(ages) >= W.MANSION_MAX_AGE if hasattr(W, "MANSION_MAX_AGE") else False:
        pass
    if ages and max(ages) >= W.BUILT_MAX_AGE:
        ng(f"築年の違反: 最大 築{max(ages)}年 (上限 {W.BUILT_MAX_AGE}年未満)")
    # 徒歩はカードに複数駅が並ぶ（「目黒 徒歩5分 / 白金台 徒歩22分」）。
    # 対象駅ぶんだけを見る。他駅が遠いのは違反ではない
    walks = []
    for c in cards:
        st = re.search(r'data-station="([^"]+)"', c)
        if not st:
            continue
        seg = c[:c.find("</a>") if c.find("</a>") > 0 else len(c)]
        m = re.search(re.escape(st.group(1)) + r"\s*徒歩(\d+)分", seg)
        if m:
            walks.append(int(m.group(1)))
    if walks and max(walks) > W.WALK_MAX:
        ng(f"徒歩の違反: 対象駅で最大 {max(walks)}分 (上限 {W.WALK_MAX}分)")
    rents = [float(x) for x in re.findall(r"([\d.]+)万円/月", body)]
    if rents and max(rents) > W.RENT_MAX:
        ng(f"賃料の違反: 最大 {max(rents)}万円 (上限 {W.RENT_MAX}万円)")
    prices = []
    for m in re.finditer(r'class="price">(?:(\d+)億)?([\d,]*)万円(?!/月)', body):
        v = (int(m.group(1)) * 10000 if m.group(1) else 0)
        v += int(m.group(2).replace(",", "")) if m.group(2) else 0
        prices.append(v)
    outs = [p for p in prices if not (W.PRICE_MIN <= p <= W.PRICE_MAX)]
    if outs:
        ng(f"価格の違反: {len(outs)}件 (例 {outs[0]}万円 / 範囲 {W.PRICE_MIN}〜{W.PRICE_MAX})")
    ok(f"条件: 面積最小{min(areas) if areas else '-'}㎡ / 築最大{max(ages) if ages else '-'}年 / "
       f"徒歩最大{max(walks) if walks else '-'}分 / 賃料最大{max(rents) if rents else '-'}万 / "
       f"売買{min(prices) if prices else '-'}〜{max(prices) if prices else '-'}万")

    # 駐車場は「ある/ない」の2択。「記載なし」が残っていたら取りこぼし
    pk_none = len(re.findall(r'class="meta pk">駐車場記載なし', body))
    pk_unk = len(re.findall(r'class="meta pk">駐車場 未確認', body))
    if pk_none:
        ng(f"駐車場が「記載なし」のカードが {pk_none} 件（ある/ないで確定させる）")
    elif pk_unk > max(3, int(len(cards) * 0.25)):
        ng(f"駐車場が未確認のカードが {pk_unk} 件（詳細ページを読めていない）")
    elif pk_unk:
        ok(f"駐車場が未確認 {pk_unk} 件（詳細ページを読めなかったぶん）")
    else:
        ari = len(re.findall(r'data-parking="1"', body))
        ok(f"駐車場: 記載なし0件 / あり{ari}件")

    # --- 見開き用のデータ（2026-10-10 追加） ---
    mj = re.search(r'<script type="application/json" id="data">(.*?)</script>', h, re.S)
    if not mj:
        ng("見開き用のデータ(#data)が無い")
    else:
        if h.find('id="data"') < h.find("</main>"):
            ng("#data が </main> より前にある")
        try:
            data = json.loads(mj.group(1))
        except Exception as e:
            data = {}
            ng(f"#data のJSONが壊れている: {e}")
        ids = re.findall(r'data-id="([^"]+)"', body)
        if len(ids) != len(set(ids)):
            ng("data-id が重複している")
        missing = [i for i in ids if i not in data]
        if missing or len(data) != len(cards):
            ng(f"カードとデータが合わない: カード{len(cards)} / データ{len(data)} / 欠け{len(missing)}")
        hrefs = dict(zip(ids, (H.unescape(u) for u in re.findall(r'<a class="lnk" href="([^"]+)"', body))))
        diff = [i for i, u in hrefs.items() if i in data and data[i].get("url") != u]
        if diff:
            ng(f"カードのリンクと見開きのリンクが違う: {len(diff)}件")
        nophoto = [i for i in ids if i in data and not data[i].get("photos")]
        # 見開きの写真が実際に開けるか（各物件の1枚目、最大60枚）
        firsts = [data[i]["photos"][0] for i in ids if i in data and data[i].get("photos")][:60]
        with ThreadPoolExecutor(max_workers=8) as ex:
            dead_p = [u for u, a in zip(firsts, ex.map(W.image_alive, firsts)) if not a]
        if firsts and len(dead_p) > max(2, len(firsts) * 0.1):
            ng(f"見開きの写真が開けない: {len(dead_p)}/{len(firsts)}件 例 {dead_p[0][:80]}")
        ok(f"見開き: データ{len(data)}件 / 写真なし{len(nophoto)}件 / "
           f"1枚目の写真 {len(firsts) - len(dead_p)}/{len(firsts)}件 表示可")

    # 一覧のサムネ・見開きの写真に、物件でない写真（店舗外観・周辺施設・ロゴ）が出ていないか
    _bad = re.compile(r"(/shop/img/|_s\d+[ot]\.jpg|_s\d+\.jpg|brand\.png|/logo|noimage|no_image|nophoto|no_photo|Dummy_Photo)", re.I)
    _thumbs = [H.unescape(u) for u in re.findall(r"<div class=\"thumb\"><img[^>]*src='([^']+)'", h)]
    _bt = [u for u in _thumbs if _bad.search(u)]
    if _bt:
        ng(f"一覧のサムネに物件でない写真: {len(_bt)}件 例 {_bt[0][:80]}")
    if mj:
        _bp = sum(1 for d in data.values() for u in (d.get("photos") or []) if _bad.search(u))
        if _bp:
            ng(f"見開きの写真に物件でない写真: {_bp}枚")

    # --- 間取り: 2LDK未満は載せない（sho指示 2026-12-05）---
    if mj:
        _small = [i for i, d in data.items() if d.get("type") != "land"
                  and not W.layout_is_2ldk_or_more(d.get("layout") or "")]
        if _small:
            ng(f"2LDK未満が{len(_small)}件: {_small[:5]}")

    # --- 駅 ---
    tabs = re.findall(r"data-f='station' data-v='([^']+)'", h)
    want = W.PRIORITY_STATIONS + [s for s in W.STATIONS
                                  if s not in W.PRIORITY_STATIONS]
    extra = [t for t in tabs if t not in W.STATIONS]
    if extra:
        ng(f"指定外の駅がタブにある: {extra}")
    if tabs != [w for w in want if w in tabs]:
        ng(f"駅タブの並びが指定と違う: {tabs}")
    ok(f"駅タブ {len(tabs)}個 {tabs}")

    print("=" * 60)
    for o in OK:
        if o:
            print("  OK  " + o)
    for n in NG:
        print("  NG  " + n)
    print("=" * 60)
    if NG:
        print(f"検証 失敗: {len(NG)}件の問題。公開を中止します", file=sys.stderr)
        return 1
    print("検証 合格: 公開してよい")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "docs/index.html"))
