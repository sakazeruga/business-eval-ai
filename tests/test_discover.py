"""アイデアからの競合探索（/competitor/discover）と PDF からの自動入力（/autofill/pdf）のテスト。
外部APIは呼ばずスタブに差し替える。

実行: python tests/test_discover.py （リポジトリ直下から）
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


IDEA = "個人経営の居酒屋向けに、LINEで希望を集めてAIがシフトを組む「シフトくん」。月額3万円。"
PATTERNS = [
    {"type": "direct", "label": "直接競合", "queries": ["飲食店 シフト作成 アプリ"]},
    {"type": "alternative", "label": "代替手段", "queries": ["シフト表 テンプレート 飲食"]},
]
perplexity_inputs: list[str] = []
json_calls: list[dict] = []
fail_types: set[str] = set()


async def fake_search_plan(context):
    return {"profile": ["個人経営の飲食店"], "patterns": PATTERNS, "why_now": [],
            "competitors": [q for p in PATTERNS for q in p["queries"]], "dropped": 0}


async def fake_perplexity(section_key, instructions, input_text):
    perplexity_inputs.append(input_text)
    for t in fail_types:
        if M.search_gate.PATTERN_TYPES[t]["goal"] in input_text:
            raise M.SearchError("429")
    return "- 候補メモ", {"https://example.com/src": "出典"}


async def fake_json(key, system, user_content, schema, extra=None):
    json_calls.append({"key": key, "content": user_content, "extra": extra})
    if key == "discover":
        return {"summary": "まとめ", "candidates": [
            {"name": "A社", "url": "a-shift.example.com", "pattern": "直接競合", "offering": "x",
             "fit": "高", "fit_reason": "y"},
            {"name": "B社", "url": "http://localhost/x", "pattern": "代替手段", "offering": "x",
             "fit": "低", "fit_reason": "y"},
            {"name": "", "url": "", "pattern": "", "offering": "", "fit": "低", "fit_reason": ""},
        ]}
    return {"company_name": "シフトくん",
            "problem": {"value": "シフト作成に時間がかかる", "confidence": "high", "sources": ["p.1"]},
            "solution": {"value": "", "confidence": "unknown", "sources": []},
            "unexpected": {"value": "混入", "confidence": "high", "sources": []}}


M.build_search_plan = fake_search_plan
M.perplexity_agent = fake_perplexity
M.openrouter_json = fake_json
c = TestClient(M.app)
H = {"cf-access-authenticated-user-email": "t@x.com"}

# --- /competitor/discover ---
store.reset_memory_for_tests()
r = c.post("/competitor/discover", data={"idea": IDEA}, headers=H)
d = r.json()
check("discover: 200", r.status_code == 200, r.text[:300])
check("discover: 切り口ごとに Perplexity を呼ぶ", len(perplexity_inputs) == len(PATTERNS), perplexity_inputs)
check("discover: Perplexity に事業の説明を送らない",
      not any(w in x for x in perplexity_inputs for w in ["シフトくん", "3万円", "LINEで希望"]), perplexity_inputs)
check("discover: 顧客像を送る", all("個人経営の飲食店" in x for x in perplexity_inputs))
check("discover: 選び直しには事業の説明と全切り口の調査結果を渡す",
      json_calls and IDEA in json_calls[-1]["content"] and json_calls[-1]["content"].count("候補メモ") == 2,
      json_calls[-1]["content"][:400] if json_calls else "")
names = [x["name"] for x in d.get("candidates", [])]
check("discover: 名前の無い候補は捨てる", names == ["A社", "B社"], names)
check("discover: URL を正規化する", d["candidates"][0]["url"] == "https://a-shift.example.com", d["candidates"][0])
check("discover: 内部向けURLは捨てる", d["candidates"][1]["url"] == "", d["candidates"][1])
check("discover: 送った語と切り口を返す",
      d.get("queries") == ["飲食店 シフト作成 アプリ", "シフト表 テンプレート 飲食"]
      and d.get("patterns") == ["直接競合", "代替手段"] and d.get("profile") == ["個人経営の飲食店"], d)
check("discover: 調査枠を1回消費する", asyncio.run(store.get_int(M._usage_key("research", "t@x.com"))) == 1)

# 一部の切り口だけ失敗しても続ける
perplexity_inputs.clear()
fail_types.add("alternative")
r = c.post("/competitor/discover", data={"idea": IDEA}, headers=H)
check("discover: 一部の切り口が失敗しても結果を返す", r.status_code == 200 and r.json()["patterns"] == ["直接競合"],
      r.text[:300])
check("discover: 失敗した切り口を知らせる", "代替手段" in r.json().get("warning", ""), r.json().get("warning"))
fail_types.update({"direct"})
r = c.post("/competitor/discover", data={"idea": IDEA}, headers=H)
check("discover: 全切り口が失敗したら 502", r.status_code == 502, r.status_code)
fail_types.clear()

r = c.post("/competitor/discover", data={"idea": "あ" * (M.MAX_IDEA_CHARS + 1)}, headers=H)
check("discover: 長すぎる説明は 413", r.status_code == 413, r.status_code)
r = c.post("/competitor/discover", data={"idea": "  "}, headers=H)
check("discover: 空は 400", r.status_code == 400, r.status_code)

# --- /autofill/pdf ---
store.reset_memory_for_tests()
json_calls.clear()
pdf = b"%PDF-1.4\n%test\n"
r = c.post("/autofill/pdf", data={"mode": "coo"}, files={"file": ("pitch.pdf", pdf, "application/pdf")}, headers=H)
d = r.json()
check("pdf: 200", r.status_code == 200, r.text[:300])
call = json_calls[-1] if json_calls else {}
check("pdf: PDF をそのままモデルに渡す（engine=native）",
      call.get("extra") == {"plugins": [{"id": "file-parser", "pdf": {"engine": "native"}}]}, call.get("extra"))
files = [p for p in call.get("content", []) if isinstance(p, dict) and p.get("type") == "file"]
check("pdf: base64 の data URL で添付する",
      files and files[0]["file"]["file_data"].startswith("data:application/pdf;base64,"), files)
check("pdf: スキーマ外の項目は返さない", "unexpected" not in d.get("fields", {}), d.get("fields"))
check("pdf: 会社名を返す", d.get("company_name") == "シフトくん", d)
check("pdf: COO モードは Why Me 項目を求めない", "full_commit_members" not in d.get("labels", {}), d.get("labels"))

r = c.post("/autofill/pdf", data={"mode": "coo"}, files={"file": ("x.pdf", b"not a pdf", "application/pdf")}, headers=H)
check("pdf: PDF でなければ 400", r.status_code == 400, r.status_code)
big = b"%PDF" + b"0" * M.MAX_PDF_BYTES
r = c.post("/autofill/pdf", data={"mode": "coo"}, files={"file": ("big.pdf", big, "application/pdf")}, headers=H)
check("pdf: 大きすぎるPDFは 413", r.status_code == 413, r.status_code)
check("pdf: 弾いたときは回数を消費しない",
      asyncio.run(store.get_int(M._usage_key("research", "t@x.com"))) == 1)

print(f"\nfailures: {fails}")
sys.exit(1 if fails else 0)
