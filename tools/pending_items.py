#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日次更新の未確認の項目を1件1問で持ち、「前回の裏取り」の文を作る。

データは tools/pending_items.json（サイトには配信されないが、リポジトリは公開）。手で書き換えず、このスクリプトで変える。
項目の名前を毎日書き直すうちに主語が落ち、別の件の記事で「解消」と誤った（2026-12-28）。それを防ぐため、
「誰の・何の話か」（subject・question・must_name）は登録したら変えない。

使い方（日次の順）：
    python tools/pending_items.py start                    # 回の始め。前回の更新の日時を控える（何度実行してもよい）
    python tools/pending_items.py list --for V1            # サブエージェントに渡す一覧（V1・V2・V3。省略で全部）
    python tools/pending_items.py close <id> --result 確定した内容 --media 媒体 --url URL --quote 原文 --about 記事が誰の何の話か
    python tools/pending_items.py withdraw <id> --reason 理由
    python tools/pending_items.py note <id> --known 途中まで分かったこと [--left 残る問い]   # 新しい資料が出たが、まだ解消しない。前の控えの後ろに足す
    python tools/pending_items.py note <id> --left 残る問い                    # 残る問いだけを直す（控えと打ち切りの扱いは変えない）
    python tools/pending_items.py note <id> --known 正しい控え --replace       # 前の控えが誤りだったときだけ、書き換える
    python tools/pending_items.py expire --write           # 発生から14日を過ぎ、今回 note の無い項目を打ち切る
    python tools/pending_items.py add <id> --subject … --question … --resolve-when … --must-name … --label … --origin … --url … --for V3
    python tools/pending_items.py add-ukmto <番号-年> --origin YYYY-MM-DD --place 場所と船種   # 例 1-27。番号は年ごとに1から始まる
    python tools/pending_items.py render --write           # 30秒カラムの行を書き換え、更新履歴の先頭に置く文を出す
    python tools/pending_items.py reopen <id>              # 今回の終了を取り消す
    python tools/pending_items.py check                    # 検査（validate_daily.py からも呼ばれる）

回の区別（opened_run・closed_run・material_run）は「その回から見た前回の更新の日時」で持つ。今回登録した項目は、次の回から行に出る。
終了コード：0＝できた／1＝受け付けなかった・検査で問題あり
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "tools" / "pending_items.json"
HTML = ROOT / "docs" / "hormuz" / "index.html"
JST = timezone(timedelta(hours=9))

EXPIRE_DAYS = 14      # 発生日からこの日数を過ぎたら打ち切る（運営者・2026-11-13）
KNOWN_SEP = "／"       # 控え（known）を足すときの区切り
KEEP_DAYS = 30        # 閉じた項目を残す日数（start のときに消す。git の履歴には残る）
TEXT_LIMIT = 250      # 全文の目安。validate_daily.py の TEXT_LIMITS_GLANCE と同じ
FROZEN = ("subject", "question", "resolve_when", "must_name", "group", "origin_date", "opened_run")
REQUIRED = ("id", "subject", "question", "resolve_when", "must_name", "label", "verifier", "origin_date",
            "source_url", "opened_run", "status")
STATUS = {"open": "継続", "resolved": "解消", "withdrawn": "取り下げ", "expired": "打ち切り"}
EVIDENCE = ("result", "media", "url", "quote", "about")
ORDER = ("resolved", "open", "withdrawn", "expired")

FIRST_YEAR = 2026     # 一覧を始めた年。この年の警報だけ、id と名前に年を付けない
PAT_WARNING_ID = re.compile(r"-(?:(\d\d)-)?(\d+)$")
# 「警報281」「警報279・281」「warning 1-27」。続く番号も読む。日付や件数（1/2・1月2日・1件）は番号と読まない
_NO = r"0*[1-9]\d*(?:-(?:20)?\d\d)?(?![\d/]|-\d|\s*[月日件隻本人時分年])"
# 年は「1-27」のほか、「2027年の警報1」「警報1〜3（2027年）」の書き方も読む
PAT_WARNING_LIST = re.compile(rf"(?:(?P<before>20\d\d)年の\s*(?:ukmto\s*)?(?:の\s*)?)?(?:警報|warnings?|advisory)\s*(?:番号|no\.?)?\s*#?\s*(?P<nums>{_NO}(?:\s*[・、,と〜~]\s*{_NO})*)"
                              r"(?:\s*[（(]\s*(?P<after>20\d\d)年?\s*[）)])?")
PAT_WARNING_NO = re.compile(r"0*(?P<n>[1-9]\d*)(?:-(?:20)?(?P<y>\d\d))?")

PAT_RUN = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
PAT_LOG_DATE = re.compile(r'log-date">(\d{4})/(\d{2})/(\d{2})\s+(\d{1,2}):(\d{2})<')
PAT_ROW = re.compile(r'(<details class="glance-more" data-item="verify">.*?</details>)', re.S)
PAT_LEAD = re.compile(r'(<span class="glance-lead">)(.*?)(</span>)', re.S)
PAT_TEXT = re.compile(r'(<span class="glance-text">)(.*?)(</span>)', re.S)
PAT_LOG_TEXT = re.compile(r'<div class="log-text">(.*?)</div>', re.S)


class Refused(Exception):
    """受け付けられない操作（理由を利用者に見せる）"""


# ---- 読み書き ----------------------------------------------------------------

def load(path: Path = DATA) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_text(path: Path, text: str) -> None:
    """一時ファイルに書いてから差し替える（tools/rules/script-editing.md）"""
    raw = text.encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def save(data: dict, path: Path = DATA) -> None:
    crlf = path.exists() and b"\r\n" in path.read_bytes()
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    write_text(path, text.replace("\n", "\r\n") if crlf else text)


def git_show(rel: str) -> str | None:
    """公開済みの版（origin/main）のファイル。読めなければ None"""
    try:
        r = subprocess.run(["git", "show", f"origin/main:{rel}"], cwd=ROOT, capture_output=True, timeout=20)
        return r.stdout.decode("utf-8") if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None


def log_dates(html: str) -> list[str]:
    """更新履歴の日時（新しい順）を 'YYYY-MM-DD HH:MM' で返す"""
    return [f"{y}-{m}-{d} {int(h):02d}:{mi}" for y, m, d, h, mi in PAT_LOG_DATE.findall(html)]


def today() -> date:
    return datetime.now(JST).date()


# ---- 項目の選び方 ------------------------------------------------------------

def find(data: dict, item_id: str) -> dict:
    for it in data["items"]:
        if it["id"] == item_id:
            return it
    raise Refused(f"項目がありません：{item_id}（list で id を確かめる）")


def find_open(data: dict, item_id: str) -> dict:
    it = find(data, item_id)
    if it["status"] != "open":
        raise Refused(f"{item_id} はすでに「{STATUS[it['status']]}」です。取り消すなら reopen")
    return it


def in_row(data: dict) -> list[dict]:
    """今回の行に出す項目：前回までに登録され、いまも開いているか今回閉じたもの"""
    prev = data["run"]["prev"]
    return [i for i in data["items"]
            if i["opened_run"] < prev and (i["status"] == "open" or i.get("closed_run") == prev)]


def overdue(data: dict, on: date) -> list[dict]:
    """打ち切りの対象：発生日から14日を過ぎ、今回新しい資料が出ていない"""
    return [i for i in data["items"]
            if i["status"] == "open" and not i.get("no_expire")
            and i.get("material_run") != data["run"]["prev"]
            and (on - date.fromisoformat(i["origin_date"])).days > EXPIRE_DAYS]


def remaining(item: dict) -> str:
    """残っている問い。途中まで分かったとき（note --left）はそちら"""
    return item.get("left") or item["question"]


# ---- 文を作る ----------------------------------------------------------------

def number_range(nums: list[int]) -> str:
    runs: list[list[int]] = []
    for n in sorted(nums):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return "・".join(str(a) if a == b else f"{a}〜{b}" for a, b in runs)


def warning_of(item_id: str) -> tuple[int, int]:
    """警報の id から (年, 番号)。2026年は ukmto-281、2027年からは ukmto-27-1（番号は年ごとに1へ戻る）"""
    m = PAT_WARNING_ID.search(item_id)
    return 2000 + int(m[1]) if m[1] else FIRST_YEAR, int(m[2])


def group_label(data: dict, group: str, year: int, nums: list[int], question: str) -> str:
    """警報の名前。2027年からは「警報1〜3（2027年）の…」と年を添える"""
    text = number_range(nums) + (f"（{year}年）" if year != FIRST_YEAR else "")
    return data["groups"][group]["label"].replace("{range}", text).replace("{question}", question)


def names(data: dict, items: list[dict], status: str, keep: int | None = None) -> list[str]:
    """読者に見せる名前。解消は1件ずつ、ほかは group と残っている問いが同じものを番号の範囲でまとめる
    （問いの違うものを混ぜると、分かった船名が未確認に戻って見える）。
    keep を渡すと、まとめない項目を新しい順に keep 件だけ出し、残りは「ほかN件」にする"""
    out, single = [], []
    grouped: dict[tuple[str, int, str], list[int]] = {}
    for i in items:
        if i.get("group") and status != "resolved":
            year, n = warning_of(i["id"])
            grouped.setdefault((i["group"], year, remaining(i)), []).append(n)
        else:
            single.append(i)
    for (g, year, question), nums in grouped.items():
        label = group_label(data, g, year, nums, question)
        out.append(label + (f"（{len(nums)}件）" if len(nums) > 1 else ""))
    single.sort(key=lambda i: i["origin_date"], reverse=True)
    shown = single if keep is None else single[:keep]
    for i in shown:
        if status == "resolved":
            e = i.get("evidence") or {}   # 空のときは shape_problems が知らせる。ここで落とさない
            out.append(f"{i['label']}（{e.get('result', '内容なし')}・{e.get('media', '媒体なし')}）")
        elif status == "withdrawn":
            out.append(f"{i['label']}（{i['reason']}）")
        else:
            out.append(i["label"])
    if len(shown) < len(single):
        out.append(f"ほか{len(single) - len(shown)}件")
    return out


def render(data: dict) -> tuple[str, str, str]:
    """(要点, 全文, 更新履歴の先頭)。どれも素の文字列"""
    prev = data["run"]["prev"]
    d, t = prev.split(" ")
    _, m, dd = d.split("-")
    h, mi = t.split(":")
    head = f"前回（{int(m)}/{int(dd)} {int(h):02d}:{mi}）の未確認"
    items = in_row(data)
    if not items:
        return f"{head}なし", f"{head}なし", "前回分の裏取り：該当なし・"
    by = {s: [i for i in items if i["status"] == s] for s in ORDER}
    lead = f"{head}{len(items)}件→" + "・".join(f"{STATUS[s]}{len(v)}件" for s, v in by.items() if v)

    def build(keep: int | None) -> tuple[str, str]:
        full, log = lead + "。", []
        for s, v in by.items():
            if not v:
                continue
            ns = "、".join(names(data, v, s, keep if s == "open" else None))
            note = "（発生から14日・新しい資料なし）" if s == "expired" else ""
            full += f"{STATUS[s]}{note}：{ns}。"
            log.append(f"{STATUS[s]}{len(v)}件（{ns}{'。発生から14日・新しい資料なし' if s == 'expired' else ''}）")
        return full, "前回分の裏取り：" + "・".join(log) + "・"

    full, log = build(None)
    keep = sum(1 for i in by["open"] if not i.get("group"))
    while len(full) > TEXT_LIMIT and keep > 0:   # 長いときは古い項目から「ほかN件」に畳む（一覧には残っている）
        keep -= 1
        full, log = build(keep)
    return lead, full, log


def replace_row(html: str, lead: str, full: str) -> str:
    m = PAT_ROW.search(html)
    if not m:
        raise Refused('30秒カラムの「前回の裏取り」の行（data-item="verify"）が見つかりません')
    row = m.group(1)
    if not PAT_LEAD.search(row) or not PAT_TEXT.search(row):
        raise Refused("「前回の裏取り」の行に要点か全文の欄がありません")
    nl = "\r\n" if "\r\n" in html else "\n"
    row = PAT_LEAD.sub(lambda x: x[1] + htmllib.escape(lead, quote=False) + x[3], row, count=1)
    row = PAT_TEXT.sub(lambda x: x[1] + nl + htmllib.escape(full, quote=False) + nl + x[3], row, count=1)
    return html[:m.start(1)] + row + html[m.end(1):]


# ---- 検査 --------------------------------------------------------------------

def norm(s: str) -> str:
    s = htmllib.unescape(re.sub(r"<[^>]+>", "", s))
    return re.sub(r"\s+", "", s).replace("\uff5e", "\u301c")


def shape_problems(data: dict) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not PAT_RUN.fullmatch(data.get("run", {}).get("prev", "")):
        out.append(("form", "run.prev が 'YYYY-MM-DD HH:MM' ではありません"))
    seen = set()
    for i in data.get("items", []):
        k = i.get("id", "（id なし）")
        if k in seen:
            out.append(("form", f"{k}：id が重なっています"))
        seen.add(k)
        lack = [f for f in REQUIRED if not i.get(f)]
        if lack:
            out.append(("form", f"{k}：空の欄があります（{'・'.join(lack)}）"))
            continue
        if i["status"] not in STATUS:
            out.append(("form", f"{k}：status が不明です（{i['status']}）"))
        if i.get("group") and (i["group"] not in data["groups"] or not PAT_WARNING_ID.search(k)):
            out.append(("form", f"{k}：group の決まりがないか、id が番号で終わっていません"))
        if i["status"] == "resolved":
            e = i.get("evidence") or {}
            lack = [f for f in EVIDENCE if not e.get(f)]
            if lack:
                out.append(("evidence", f"{k}：根拠の欄が空のまま「解消」です（{'・'.join(lack)}）"))
            elif not names_match(i, e["about"]):
                out.append(("evidence", f"{k}：根拠の記事の説明に {'・'.join(i['must_name'])} が出てきません（別の件の疑い）"))
        if i["status"] == "withdrawn" and not i.get("reason"):
            out.append(("form", f"{k}：取り下げの理由がありません"))
        if i["status"] != "open" and not i.get("closed_run"):
            out.append(("form", f"{k}：閉じた回（closed_run）がありません"))
    return out


def names_match(item: dict, about: str) -> bool:
    """記事の説明に、その件の名前が出てくるか。警報は「警報281」「warning 281-26」の形だけを認める
    （番号だけで探すと、警報1 が「12/31」や「警報281」にも当たる）"""
    low = about.lower()
    if item.get("group"):
        year, n = warning_of(item["id"])
        for run in PAT_WARNING_LIST.finditer(low):
            stated = run["after"] or run["before"]   # 書いていなければ年は問わない
            for m in PAT_WARNING_NO.finditer(run["nums"]):
                y = 2000 + int(m["y"]) if m["y"] else int(stated) if stated else year
                if int(m["n"]) == n and y == year:
                    return True
        return False
    return any(n.lower() in low for n in item["must_name"])


def frozen_problems(data: dict, old: dict | None) -> list[tuple[str, str]]:
    """公開済みの版と比べ、断りなく消えた項目と、書き換えられた「誰の・何の話か」を拾う"""
    if not old:
        return []
    now = {i.get("id"): i for i in data["items"]}
    out = []
    for o in old["items"]:
        n = now.get(o["id"])
        if n is None:
            if o["status"] == "open":
                out.append(("count", f"{o['id']}：開いたままの項目が消えています。閉じるなら close・withdraw・expire を使う"))
            continue
        diff = [f for f in FROZEN if n.get(f) != o.get(f)]
        if diff:
            out.append(("form", f"{o['id']}：変えない欄が変わっています（{'・'.join(diff)}）。取り下げて登録し直す"))
    return out


def problems(data: dict, html: str, log: list | None, timeline: dict | None, base: str,
             old: dict | None = None) -> tuple[list[tuple[str, str]], str]:
    """(問題のリスト, 状態の1行)。問題は (種類, 文)。種類：evidence・count・form・text"""
    out = shape_problems(data)
    if any(kind == "form" for kind, _ in out):
        return out, "一覧の形を直す"
    out += frozen_problems(data, old)
    dates = log_dates(html)
    if len(dates) < 2:
        return out + [("form", "更新履歴の日時を2件読めず、行と照合できません")], ""
    prev, run = dates[1], data["run"]["prev"]
    if prev < data["first_run"]:
        return out, f"一覧は {data['first_run']} の次の回から使う（開いている項目 {sum(i['status'] == 'open' for i in data['items'])}件）"
    if run != prev:
        return out + [("form", f"一覧の前回が {run}、更新履歴の2件目が {prev} です。start を実行してから作り直す")], ""

    lead, full, prefix = render(data)
    row = PAT_ROW.search(html)
    page_lead = PAT_LEAD.search(row.group(1)) if row else None
    page_full = PAT_TEXT.search(row.group(1)) if row else None
    if not page_lead or not page_full:
        out.append(("form", "30秒カラムの「前回の裏取り」の行を読めません"))
    else:
        if norm(page_lead[2]) != norm(lead):
            out.append(("count", f"行の要点が一覧と違います。一覧では「{lead}」（render --write で直す）"))
        if norm(page_full[2]) != norm(full):
            out.append(("text", "行の全文が一覧から作った文と違います（render --write で直す）"))
    first = PAT_LOG_TEXT.search(html[html.find('<div class="log-recent">'):])
    bodies = [("更新履歴の先頭", first[1] if first else "")]
    if log:
        bodies.append(("update_log.json の先頭", log[0].get("text", "")))
    entries = (timeline or {}).get("entries") or []
    if entries and entries[-1].get("date") == base:
        bodies.append(("archive_timeline.json の当日分", entries[-1].get("summary", "")))
    for name, text in bodies:
        if norm(prefix) not in norm(text):
            out.append(("text", f"{name}に、一覧から作った「前回分の裏取り：」の文がありません（render の出力を貼る）"))
    late = overdue(data, date.fromisoformat(base))
    if late:
        out.append(("form", f"発生から{EXPIRE_DAYS}日を過ぎた項目が残っています：{'・'.join(i['id'] for i in late)}（expire --write）"))
    return out, f"「前回の裏取り」は一覧と一致（{len(in_row(data))}件・根拠つき）"


def published() -> dict | None:
    s = git_show("tools/pending_items.json")
    try:
        return json.loads(s) if s else None
    except ValueError:
        return None


# ---- コマンド ----------------------------------------------------------------

def need(**kw) -> None:
    lack = [k for k, v in kw.items() if not v or (isinstance(v, str) and not v.strip())]
    if lack:
        raise Refused("空の欄があります：" + "・".join(lack))


def need_url(url: str) -> None:
    if not re.match(r"https?://[^\s/]+\.[^\s/]+", url):
        raise Refused(f"URL の形ではありません：{url}")


def cmd_start(data, a):
    if a.prev:
        prev = a.prev
        if not PAT_RUN.fullmatch(prev):
            raise Refused("--prev は 'YYYY-MM-DD HH:MM'")
    else:
        # 作業中のファイルではなく公開済みの版から読む。途中でもう一度実行しても回が進まない
        src = git_show("docs/hormuz/index.html")
        if src is None:
            raise Refused("origin/main の index.html を読めません。--prev 'YYYY-MM-DD HH:MM' で前回の更新の日時を渡す")
        prev = log_dates(src)[0]
    if prev < data["run"]["prev"]:
        raise Refused(f"前回の更新が一覧の控え（{data['run']['prev']}）より古い日時です：{prev}（git fetch をしたか）")
    moved = prev != data["run"]["prev"]
    data["run"]["prev"] = prev
    limit = (today() - timedelta(days=KEEP_DAYS)).isoformat()
    data["items"] = [i for i in data["items"]
                     if i["status"] == "open" or i.get("closed_run") == prev or i["closed"] >= limit]
    print(f"前回の更新：{prev}{'' if moved else '（変わらず）'}／今回確かめる項目：{len(in_row(data))}件")
    if prev == data["first_run"]:
        print("この回だけ、更新履歴の本文に次の1文を入れる：\n"
              "未確認の件数は、この回から警報1本・問い1つを1件と数える（当事者の主張だけのものは数えない）")
    return True


def cmd_list(data, a):
    items = [i for i in data["items"] if i["status"] == "open" and (not a.verifier or i["verifier"] == a.verifier)]
    if not items:
        print("なし")
        return False
    shared: dict[str, list[dict]] = {}
    for i in items:
        if i.get("group"):
            shared.setdefault(i["group"], []).append(i)
    for g, v in shared.items():
        print(f"■ {data['groups'][g]['title']}（{len(v)}件）解消の条件：{v[0]['resolve_when']}")
        for i in v:
            print(f"- [{i['id']}] {i['subject']}｜問い：{remaining(i)}" + (f"｜分かっていること：{i['known']}" if i.get("known") else ""))
    rest = [i for i in items if not i.get("group")]
    if rest:
        print(f"■ そのほか（{len(rest)}件）")
    for i in rest:
        print(f"- [{i['id']}] {i['subject']}（{i['origin_date']}）｜問い：{remaining(i)}｜解消の条件：{i['resolve_when']}"
              + (f"｜分かっていること：{i['known']}" if i.get("known") else ""))
    return False


def new_item(data, **f) -> None:
    if any(i["id"] == f["id"] for i in data["items"]):
        raise Refused(f"同じ id があります：{f['id']}")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", f["id"]):
        raise Refused("id は英小文字・数字とハイフン")
    need_url(f["source_url"])
    if date.fromisoformat(f["origin_date"]) > today():
        raise Refused("発生日が未来です")
    f.update(opened=today().isoformat(), opened_run=data["run"]["prev"], status="open")
    data["items"].append({k: v for k, v in f.items() if v not in (None, False, "")})
    print(f"登録：[{f['id']}] {f['label']}（行に出るのは次の回から）")


def cmd_add(data, a):
    need(subject=a.subject, question=a.question, resolve_when=a.resolve_when, label=a.label)
    new_item(data, id=a.id, subject=a.subject, question=a.question, resolve_when=a.resolve_when,
             must_name=a.must_name, label=a.label, group=None, verifier=a.verifier, origin_date=a.origin,
             source_url=a.url, known=a.known, no_expire=a.no_expire)
    return True


def cmd_add_ukmto(data, a):
    g = data["groups"]["ukmto"]
    m = re.fullmatch(r"0*([1-9]\d*)(?:-(?:20)?(\d\d))?", a.number)
    if not m:
        raise Refused("警報番号は 1-27（番号-年の下2桁）の形")
    n, origin = int(m[1]), date.fromisoformat(a.origin)
    if not m[2] and (origin - timedelta(days=1)).year != FIRST_YEAR:
        raise Refused(f"警報番号に年を付ける（例 {n}-{origin:%y}。fetch_ukmto.py の「警報 #…」のとおり）")
    if not m[2] and origin.year != FIRST_YEAR:
        raise Refused(f"年の変わり目なので、警報番号に年を付ける（{n}-26 か {n}-27。fetch_ukmto.py の「警報 #…」のとおり）")
    year = 2000 + int(m[2]) if m[2] else FIRST_YEAR
    if year not in {(origin + timedelta(days=k)).year for k in (-1, 0, 1)}:   # 発行日は JST、番号の年は現地
        raise Refused(f"警報番号の年（{year}）が発行日（{a.origin}）と合いません")
    no = str(n) if year == FIRST_YEAR else f"{n}-{year % 100:02d}"
    question = "攻撃主体" if a.known else "船名と攻撃主体"
    item_id = f"ukmto-{n}" if year == FIRST_YEAR else f"ukmto-{year % 100:02d}-{n}"
    new_item(data, id=item_id, subject=f"UKMTO 警報{no}の船（{a.place}）",
             question=question, resolve_when=g["resolve_when"],
             must_name=[no], label=group_label(data, "ukmto", year, [n], question),
             group="ukmto", verifier="V1", origin_date=a.origin, source_url=g["source_url"], known=a.known)
    return True


def cmd_close(data, a):
    it = find_open(data, a.id)
    if it["opened_run"] >= data["run"]["prev"]:
        raise Refused("今回登録した項目です。今回のうちに分かったなら withdraw で外し、本文に書く")
    need(result=a.result, media=a.media, quote=a.quote, about=a.about)
    need_url(a.url)
    print(f"項目：{it['subject']}\n問い：{it['question']}\n条件：{it['resolve_when']}\n記事：{a.about}")
    if not names_match(it, a.about):
        word = "警報" if it.get("group") else ""
        raise Refused(f"記事の説明に {word}{'・'.join(it['must_name'])} が出てきません。別の件の記事なら「継続」のままにする")
    it.update(status="resolved", closed=today().isoformat(), closed_run=data["run"]["prev"],
              evidence={k: getattr(a, k).strip() for k in EVIDENCE})
    print("→ 解消にしました。上の「項目・問い」と「記事」が同じ件か、もう一度見比べる（違えば reopen）")
    return True


def cmd_withdraw(data, a):
    it = find_open(data, a.id)
    need(reason=a.reason)
    if it["opened_run"] >= data["run"]["prev"]:
        data["items"].remove(it)      # まだ読者に出していないので残さない
        print(f"外しました（今回登録した項目）：{a.id}")
    else:
        it.update(status="withdrawn", closed=today().isoformat(), closed_run=data["run"]["prev"], reason=a.reason)
        print(f"取り下げ：{a.id}")
    return True


def add_known(old: str, new: str) -> str:
    """前の控えを残して足す。上書きすると、食い違う船名の候補が消える（警報274・2026-12-29）"""
    parts = old.split(KNOWN_SEP) if old else []
    if new in parts:
        return old
    return KNOWN_SEP.join(parts + [new])


def cmd_note(data, a):
    it = find_open(data, a.id)
    if not a.known.strip() and not a.left.strip():
        raise Refused("--known か --left のどちらかが要ります")
    if a.replace and not a.known.strip():
        raise Refused("--replace は --known と一緒に使う")
    if a.known.strip():
        old = it.get("known") or ""
        it.update(known=a.known.strip() if a.replace else add_known(old, a.known.strip()),
                  material_run=data["run"]["prev"])
        if a.replace and old:
            print(f"書き換える前の控え：{old}")
        print(f"いまの控え：{it['known']}")
    if a.left.strip():
        it["left"] = a.left
        if it.get("group"):
            year, n = warning_of(it["id"])
            it["label"] = group_label(data, it["group"], year, [n], a.left)
    print(f"控えました：{a.id}（今回は打ち切りの対象から外れる）" if a.known.strip()
          else f"残る問いを直しました：{a.id}（打ち切りの扱いは変わらない）")
    return True


def cmd_expire(data, a):
    items = overdue(data, today())
    if not items:
        print("打ち切る項目はありません")
        return False
    for i in items:
        print(f"[{i['id']}] {i['label']}（発生 {i['origin_date']}）")
        if a.write:
            if i["opened_run"] >= data["run"]["prev"]:
                data["items"].remove(i)
            else:
                i.update(status="expired", closed=today().isoformat(), closed_run=data["run"]["prev"])
    print(f"{len(items)}件{'を打ち切りました' if a.write else 'が対象（--write で打ち切る）'}")
    return a.write


def cmd_reopen(data, a):
    it = find(data, a.id)
    if it["status"] == "open" or it.get("closed_run") != data["run"]["prev"]:
        raise Refused("取り消せるのは今回閉じた項目だけです")
    for k in ("closed", "closed_run", "evidence", "reason"):
        it.pop(k, None)
    it["status"] = "open"
    print(f"継続に戻しました：{a.id}（render --write をやり直す）")
    return True


def cmd_render(data, a):
    lead, full, prefix = render(data)
    print(f"要点：{lead}\n\n全文（{len(full)}字）：{full}\n\n更新履歴・update_log・archive_timeline の先頭：\n{prefix}")
    if a.write:
        with open(HTML, encoding="utf-8", newline="") as f:
            html = f.read()
        out = replace_row(html, lead, full)
        if out != html:
            write_text(HTML, out)
        print(f"\n30秒カラムの行：{'書き換えました' if out != html else '変更なし'}")
    return False


def cmd_check(data, a):
    html = HTML.read_text(encoding="utf-8")
    log = json.loads((ROOT / "docs/data/update_log.json").read_text(encoding="utf-8"))
    tl = json.loads((ROOT / "docs/data/archive_timeline.json").read_text(encoding="utf-8"))
    dates = log_dates(html)
    base = dates[0][:10] if dates else today().isoformat()
    found, state = problems(data, html, log, tl, base, published())
    for kind, msg in found:
        print(f"{kind}：{msg}")
    if found:
        raise Refused(f"{len(found)}件の問題")
    print(f"問題なし。{state}")
    return False


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, fn, *args, item=False):
        s = sub.add_parser(name)
        s.set_defaults(fn=fn)
        if item:
            s.add_argument("id")
        for flag, kw in args:
            s.add_argument(flag, **kw)
        return s

    req = {"required": True}
    who = ("--for", {"dest": "verifier", "choices": ["V1", "V2", "V3"]})
    write = ("--write", {"action": "store_true"})
    cmd("start", cmd_start, ("--prev", {}))
    cmd("list", cmd_list, who)
    cmd("add", cmd_add, ("--subject", req), ("--question", req), ("--resolve-when", req),
        ("--must-name", {"required": True, "nargs": "+"}), ("--label", req), ("--origin", req), ("--url", req),
        (who[0], {**who[1], "required": True}), ("--known", {"default": ""}), ("--no-expire", {"action": "store_true"}), item=True)
    cmd("add-ukmto", cmd_add_ukmto, ("number", {"help": "番号-年の下2桁（例 1-27）"}), ("--origin", req), ("--place", req), ("--known", {"default": ""}))
    cmd("close", cmd_close, *((f"--{k}", req) for k in EVIDENCE), item=True)
    cmd("withdraw", cmd_withdraw, ("--reason", req), item=True)
    cmd("note", cmd_note, ("--known", {"default": ""}), ("--left", {"default": ""}), ("--replace", {"action": "store_true"}), item=True)
    cmd("expire", cmd_expire, write)
    cmd("reopen", cmd_reopen, item=True)
    cmd("render", cmd_render, write)
    cmd("check", cmd_check)
    a = p.parse_args(argv)
    try:
        data = load()
        if a.fn(data, a):
            save(data)
    except (Refused, ValueError, OSError) as e:
        print(f"受け付けません：{e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
