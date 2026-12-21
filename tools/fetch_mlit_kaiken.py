#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""国土交通大臣の会見要旨から、日本関係船舶・ホルムズ海峡の発言を探す。読み取り専用。

日次更新の SHIP_CONFIG（地図の「日本関連船」の欄）の確認で使う。
報道にならない隻数の変化は、ニュース検索と RSS に出ない。2026-09-18 の会見の「3隻」を拾えず、
地図は 12/21 まで「4隻」のままだった。そのため公式の会見要旨を毎回直接読む。

使い方：
    python tools/fetch_mlit_kaiken.py                    # 直近14日の会見
    python tools/fetch_mlit_kaiken.py --since 2026-09-18 # この日以降の会見すべて

終了コード：0＝全部読めた（該当0件を含む）／2＝読めない会見があった（「言及なし」と書かない）
"""
import argparse
import datetime
import html
import re
import sys
import urllib.error
import urllib.request

BASE_URL = "https://www.mlit.go.jp/report/interview/"
LIST_URL = BASE_URL + "daijin.html"
USER_AGENT = "chokepointlab-daily/1.0 (+https://chokepointlab.com/contact/)"
JST = datetime.timezone(datetime.timedelta(hours=9))
KEYWORDS = re.compile("日本関係船|日本関連船|ホルムズ|ペルシャ湾")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as res:
        return res.read().decode("utf-8", "replace")


def fiscal_year(date):
    return date.year if date.month >= 4 else date.year - 1


def parse_links(listing):
    pages = {}
    for name, ymd in re.findall(r"(daijin(\d{6})[\w-]*\.html)", listing):
        try:
            pages[name] = datetime.datetime.strptime(ymd, "%y%m%d").date()
        except ValueError:
            continue
    return pages


def collect_pages(since):
    """since 以降を覆う一覧から会見のリンクを集める。

    daijin.html に載るのは今の年度だけで、前の年度は R7daijin.html（令和7年度）のような別の一覧に移る。
    4月の初めに3月の会見を落とさないよう、足りない年度の一覧も読む。
    """
    pages = parse_links(fetch(LIST_URL))
    if not pages:
        raise ValueError("一覧に会見のリンクが無い（ページの形が変わった可能性）")
    for year in range(fiscal_year(since), fiscal_year(min(pages.values()))):
        archive = parse_links(fetch("{}R{}daijin.html".format(BASE_URL, year - 2018)))
        if not archive:
            raise ValueError("{}年度の一覧に会見のリンクが無い".format(year))
        pages.update(archive)
    return pages


def to_text(page):
    page = re.sub(r"(?s)<(script|style)\b.*?</\1>", "", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", page)))


def excerpts(text, before=120, after=400):
    """語の前後を抜き出す。重なる範囲は1つにまとめる。"""
    spans = []
    for m in KEYWORDS.finditer(text):
        start, end = max(0, m.start() - before), min(len(text), m.end() + after)
        if spans and start <= spans[-1][1]:
            spans[-1][1] = end
        else:
            spans.append([start, end])
    return [text[s:e].strip() for s, e in spans]


def main():
    ap = argparse.ArgumentParser(description="国交相の会見要旨から日本関係船舶の発言を探す（読み取り専用）")
    ap.add_argument("--days", type=int, default=14, help="直近◯日の会見を読む（既定 14）")
    ap.add_argument("--since", type=datetime.date.fromisoformat, help="この日以降の会見を読む（YYYY-MM-DD。--days より優先）")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    since = args.since or datetime.datetime.now(JST).date() - datetime.timedelta(days=args.days)
    try:
        pages = collect_pages(since)
    except (urllib.error.URLError, OSError, ValueError) as e:
        print("会見の一覧を取得できなかった：{}（{}）".format(e, LIST_URL), file=sys.stderr)
        return 2

    targets = sorted(((d, n) for n, d in pages.items() if d >= since), reverse=True)
    hits = failed = 0
    for date, name in targets:
        try:
            found = excerpts(to_text(fetch(BASE_URL + name)))
        except (urllib.error.URLError, OSError) as e:
            failed += 1
            print("{} 読めなかった：{}（{}）".format(date, e, BASE_URL + name), file=sys.stderr)
            continue
        if found:
            hits += 1
            print("■ {} {}".format(date, BASE_URL + name))
            for x in found:
                print("  …{}…".format(x))
        else:
            print("- {} 言及なし".format(date))
    print("【判定】{} 以降の会見 {}回・言及あり {}回・読めず {}回（一覧の最新は {}）".format(
        since, len(targets), hits, failed, max(pages.values())))
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
