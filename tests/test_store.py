"""店舗の研修資料（/store/training）のテスト。外部APIは呼ばずスタブに差し替える。

実行: python tests/test_store.py （リポジトリ直下から）
"""
import asyncio
import io
import os
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, ".")
os.environ.setdefault("OPEN_ACCESS", "true")

import main as M  # noqa: E402
import store  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if detail and not cond else ""))
    if not cond:
        fails += 1


NOTES = "お通しは330円。秘密のまかないレシピは門外不出。"
sent: list[dict] = []
written: list = []
fail_search = False


async def fake_perplexity(section_key, instructions, input_text):
    sent.append({"key": section_key, "instructions": instructions, "input": input_text})
    if fail_search:
        raise M.SearchError("429")
    return "- 営業時間 17-23時 (https://tori.example.jp)", {
        "https://tori.example.jp": "公式",
        "https://www.tripadvisor.com/Restaurant_Review-x": "口コミ",
        "https://tabelog.com/tokyo/A1/": "食べログ"}


truncate = False


async def fake_text(key, system, content):
    written.append({"key": key, "content": content})
    return "# とりまる スタッフ研修資料\n## 1. お店の基本" + ("\n\n" + M.TRUNCATED_NOTE if truncate else "")


M.perplexity_agent = fake_perplexity
M.llm_text = fake_text
c = TestClient(M.app)
H = {"cf-access-authenticated-user-email": "t@x.com"}
BASE = {"store_name": "炭火焼鳥 とりまる", "area": "渋谷", "urls": "tori.example.jp", "notes": NOTES}

store.reset_memory_for_tests()
r = c.post("/store/training", data=BASE, headers=H)
d = r.json()
check("200", r.status_code == 200, r.text[:300])
check("Perplexity には店名・エリア・URLを送る",
      sent and all(w in sent[-1]["input"] for w in ["炭火焼鳥 とりまる", "渋谷", "https://tori.example.jp"]),
      sent[-1]["input"] if sent else "")
check("Perplexity にオーナーのメモを送らない", sent and "まかない" not in sent[-1]["input"] and "330円" not in sent[-1]["input"])
check("口コミは集めないよう指示する", sent and "口コミ" in sent[-1]["instructions"])
check("研修資料にはメモと調査結果を渡す",
      written and isinstance(written[-1]["content"], str)
      and NOTES in written[-1]["content"] and "営業時間" in written[-1]["content"])
check("出典を末尾に付ける", "https://tori.example.jp" in d.get("markdown", ""), d.get("markdown"))
check("口コミサイトは出典に載せない", "tripadvisor" not in d.get("markdown", "") and "tabelog" not in d.get("markdown", "")
      and list(d.get("sources", {})) == ["https://tori.example.jp"], d.get("sources"))
check("途中で切れていなければ警告なし", not d.get("warning"), d.get("warning"))

check("送った内容を返す", d.get("sent") == {"store_name": "炭火焼鳥 とりまる", "area": "渋谷",
                                           "urls": ["https://tori.example.jp"]}, d.get("sent"))
check("調査枠を1回消費する", asyncio.run(store.get_int(M._usage_key("research", "t@x.com"))) == 1)
truncate = True
r = c.post("/store/training", data=BASE, headers=H)
check("途中で切れたら警告を返す", "途中で切れました" in (r.json().get("warning") or ""), r.json().get("warning"))
truncate = False

# PDF はモデルに直接渡し、Perplexity には送らない
sent.clear()
pdf = b"%PDF-1.4\n%menu\n"
r = c.post("/store/training", data=BASE, files={"file": ("menu.pdf", pdf, "application/pdf")}, headers=H)
check("PDF付き: 200", r.status_code == 200, r.text[:300])
content = written[-1]["content"]
files = [p for p in content if isinstance(p, dict) and p.get("type") == "document"] if isinstance(content, list) else []
check("PDF付き: base64 の document ブロックで添付する",
      files and files[0]["source"] == {"type": "base64", "media_type": "application/pdf",
                                       "data": M.base64.b64encode(pdf).decode()}, files)
check("PDF付き: Perplexity には PDF を送らない", sent and "menu" not in sent[-1]["input"])

# 調査が失敗しても、メモか PDF があれば作る
fail_search = True
r = c.post("/store/training", data=BASE, headers=H)
check("調査失敗+メモあり: 200 と警告", r.status_code == 200 and "失敗" in r.json().get("warning", ""), r.text[:300])
r = c.post("/store/training", data={**BASE, "notes": ""}, headers=H)
check("調査失敗+メモなし: 502", r.status_code == 502, r.status_code)
fail_search = False

# 入力の検査（回数は消費しない）
store.reset_memory_for_tests()
cases = [
    ("店名なし", {**BASE, "store_name": " "}, 400),
    ("店名が長すぎる", {**BASE, "store_name": "あ" * 61}, 400),
    ("メールアドレス", {**BASE, "store_name": "a@b.jp"}, 400),
    ("内部向けURL", {**BASE, "urls": "localhost:8000"}, 400),
    ("URLが多すぎる", {**BASE, "urls": "a.jp b.jp c.jp d.jp"}, 400),
    ("メモが長すぎる", {**BASE, "notes": "あ" * 4001}, 413),
]
for name, data, code in cases:
    r = c.post("/store/training", data=data, headers=H)
    check(f"{name}: {code}", r.status_code == code, r.status_code)
r = c.post("/store/training", data=BASE, files={"file": ("x.pdf", b"nope", "application/pdf")}, headers=H)
check("PDFでない: 400", r.status_code == 400, r.status_code)
check("弾いたときは回数を消費しない", asyncio.run(store.get_int(M._usage_key("research", "t@x.com"))) == 0)

r = c.get("/store", headers=H)
check("画面を返す", r.status_code == 200 and "研修資料" in r.text)

print(f"\nfailures: {fails}")
sys.exit(1 if fails else 0)
