#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""国会会議録から、ペルシャ湾内の日本関係船舶の隻数の発言を探す。読み取り専用。

日次更新の SHIP_CONFIG（地図の「日本関連船」の欄）の確認で、fetch_mlit_kaiken.py と並べて使う。
大臣が会見で触れない間も、国会では政府が隻数を答えていることがある。2026-10-08・10-27・10-30 の
「残る3隻」は会見要旨に無く、12/21 に「9/18 の会見が最後の公表」と誤って表示した。

取得元：国立国会図書館「国会会議録検索システム」の公開 API（ログイン・キー不要）
  - 会議から載るまで日数がかかる（2026-12-21 の時点で最新は 12/11 の会議）。そのため既定で60日さかのぼる
  - 国会の閉会中は新しい会議録が増えない

使い方：
    python tools/fetch_kokkai_ships.py                    # 直近60日
    python tools/fetch_kokkai_ships.py --since 2026-07-01 # この日以降

終了コード：0＝読めた（該当0件を含む）／2＝読めなかった（「発言なし」と書かない）
"""
import argparse
import datetime
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://kokkai.ndl.go.jp/api/"
USER_AGENT = "chokepointlab-daily/1.0 (+https://chokepointlab.com/contact/)"
JST = datetime.timezone(datetime.timedelta(hours=9))
QUERIES = ["日本関係船 隻", "日本関連船 隻", "湾内 隻"]  # 空白区切りは AND
SHIPS = re.compile("日本関係船|日本関連船|湾内")


def search(kind, key, **params):
    """1つの検索の結果を、次のページが無くなるまで集める。"""
    records, start = [], 1
    while start:
        query = dict(params, startRecord=start, maximumRecords=100, recordPacking="json")
        req = urllib.request.Request(API + kind + "?" + urllib.parse.urlencode(query),
                                     headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as res:
            data = json.loads(res.read().decode("utf-8"))
        if "numberOfRecords" not in data:
            raise ValueError("応答に件数が無い（API の形が変わった可能性）：{}".format(data.get("message", "")))
        records += data.get(key) or []
        start = data.get("nextRecordPosition")
    return records


def ship_sentences(speech):
    """日本関係船・湾内に触れた発言から、「隻」を含む文をすべて抜き出す。

    「日本関係船舶についてお答えします。現在は二隻です。」のように、船の語と隻数が別の文に分かれる答弁がある。
    同じ文にあることを条件にすると隻数を黙って落とすので、関係の薄い隻数が混じっても全部出す。
    """
    if not SHIPS.search(speech):
        return []
    return [s.strip() for s in speech.split("。") if "隻" in s]


def main():
    ap = argparse.ArgumentParser(description="国会会議録から日本関係船舶の隻数の発言を探す（読み取り専用）")
    ap.add_argument("--days", type=int, default=60, help="直近◯日の会議を読む（既定 60）")
    ap.add_argument("--since", type=datetime.date.fromisoformat, help="この日以降の会議を読む（YYYY-MM-DD。--days より優先）")
    args = ap.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    today = datetime.datetime.now(JST).date()
    since = args.since or today - datetime.timedelta(days=args.days)
    period = {"from": since.isoformat(), "until": today.isoformat()}
    try:
        meetings = search("meeting_list", "meetingRecord", **period)
        speeches = {r["speechURL"]: r for q in QUERIES for r in search("speech", "speechRecord", any=q, **period)}
        latest = max((m["date"] for m in meetings), default=None)
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        print("国会会議録を取得できなかった：{}（{}）".format(e, API), file=sys.stderr)
        return 2

    hits = 0
    for r in sorted(speeches.values(), key=lambda r: r["date"], reverse=True):
        found = ship_sentences(r["speech"])
        if not found:
            continue
        hits += 1
        print("■ {} {}{} {}（{}） {}".format(
            r["date"], r["nameOfHouse"], r["nameOfMeeting"], r["speaker"],
            r.get("speakerPosition") or "役職の記載なし＝議員の発言", r["speechURL"]))
        for s in found:
            print("  " + s + "。")
    print("【判定】{} 以降の会議 {}件・隻数の発言 {}件（載っている最新の会議は {}。それより後は未収録）".format(
        since, len(meetings), hits, latest or "なし"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
