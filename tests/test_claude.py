"""Anthropic API 呼び出し（claude / claude_json / /chat）のテスト。外部APIは呼ばずスタブに差し替える。

実行: python tests/test_claude.py （リポジトリ直下から）
"""
import asyncio
import io
import os
import sys
from types import SimpleNamespace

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


calls: list[dict] = []
reply = {"text": "本文", "fail_structured": False}


def resp(text, stop="end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0),
        stop_reason=stop)


class FakeMessages:
    async def create(self, **kw):
        calls.append(kw)
        if reply["fail_structured"] and "format" in (kw.get("output_config") or {}):
            raise RuntimeError("structured output not supported")
        return resp(reply["text"], reply.get("stop", "end_turn"))


M._client = SimpleNamespace(messages=FakeMessages())

# --- 設定 ---
check("モデルIDは Anthropic の形式", M.HAIKU == "claude-haiku-5-5" and M.SONNET == "claude-sonnet-5-5")
check("オペレーションも Claude", M.MODELS["operations"] == M.HAIKU)
check("Anthropic の URL を明示する（環境変数に引きずられない）", M.ANTHROPIC_BASE_URL == "https://api.anthropic.com"
      or os.getenv("BIZEVAL_ANTHROPIC_BASE_URL"))

# --- 通常のセクション ---
out = asyncio.run(M.call_section("評価して", "vrio"))
kw = calls[-1]
check("本文だけを返す（thinking ブロックは捨てる）", out == "本文", out)
check("system は別引数で渡す", kw["system"] == M.SYSTEM_BASE and kw["messages"] == [{"role": "user", "content": "評価して"}])
check("定型セクションは推論させない", "thinking" not in kw and "output_config" not in kw, kw.keys())
check("max_tokens を渡す", kw["max_tokens"] == M.DEFAULT_MAX_TOKENS)

asyncio.run(M.call_section("統合して", "cross_swot"))
kw = calls[-1]
check("cross_swot は Sonnet・adaptive・effort medium",
      kw["model"] == M.SONNET and kw["thinking"] == {"type": "adaptive"}
      and kw["output_config"] == {"effort": "medium"}, kw)

reply["text"] = "  "
out = asyncio.run(M.call_section("評価して", "vrio"))
check("空応答は警告文にする", out.startswith("⚠️") and "end_turn" in out, out)
reply["text"] = "本文"

reply["stop"] = "max_tokens"
out = asyncio.run(M.call_section("評価して", "vrio"))
check("上限で切れたら末尾に警告を付ける", out.startswith("本文") and out.endswith(M.TRUNCATED_NOTE), out)
reply["stop"] = "end_turn"

# --- 構造化出力 ---
schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"],
          "additionalProperties": False}
reply["text"] = '{"a": "x"}'
calls.clear()
raw = asyncio.run(M.claude_json("search_plan", "sys", "入力", schema))
check("構造化出力: output_config.format に JSON スキーマ",
      calls[-1]["output_config"] == {"format": {"type": "json_schema", "schema": schema}}, calls[-1])
check("構造化出力: 生の JSON を返す", raw == '{"a": "x"}')

reply["fail_structured"] = True
calls.clear()
raw = asyncio.run(M.claude_json("search_plan", "sys", "入力", schema))
check("構造化出力が失敗したら通常出力で取り直す",
      len(calls) == 2 and "output_config" not in calls[-1] and raw == '{"a": "x"}', calls)
reply["fail_structured"] = False

# --- PDF ---
part = M.pdf_part(b"%PDF-1.4", "a.pdf")
check("PDF は document ブロック", part["type"] == "document" and part["source"]["media_type"] == "application/pdf")

# --- /chat: レポート全文をキャッシュする ---
store.reset_memory_for_tests()
reply["text"] = "回答です"
calls.clear()
c = TestClient(M.app)
r = c.post("/chat", data={"report": "# レポート", "question": "なぜ？",
                          "history": '[{"role":"user","content":"前の質問"},{"role":"assistant","content":"前の答え"}]'},
           headers={"cf-access-authenticated-user-email": "t@x.com"})
check("chat: 200", r.status_code == 200 and r.json().get("answer") == "回答です", r.text[:200])
kw = calls[-1] if calls else {}
first = (kw.get("messages") or [{}])[0]
check("chat: system は別引数", kw.get("system") == M.REPORT_CHAT_SYSTEM)
check("chat: レポート全文に cache_control を付ける",
      isinstance(first.get("content"), list) and first["content"][0].get("cache_control") == {"type": "ephemeral"}, first)
check("chat: 最後は今回の質問", kw.get("messages", [{}])[-1] == {"role": "user", "content": "なぜ？"})
roles = [m["role"] for m in kw.get("messages", [])]
check("chat: user と assistant が交互", all(a != b for a, b in zip(roles, roles[1:])), roles)

print(f"\n{'ALL PASS' if fails == 0 else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
