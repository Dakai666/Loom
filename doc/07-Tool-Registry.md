# Tool Registry 與工具擴充

## ToolDefinition

`loom/core/harness/registry.py` 定義 `ToolDefinition` 與 `ToolRegistry`。
每個工具至少提供 name、description、trust_level、input_schema、executor。
可另外設定 capabilities、tags、preconditions、precondition_checks、post_validator、rollback_fn、
impact_scope、scope_resolver、scope_descriptions 與 inline_only。

- `trust_level` 描述工具的政策等級；capabilities 描述 EXEC、NETWORK、MUTATES 等效果。
- `scope_resolver(call)` 應將本次實際參數解析為資源需求，避免僅以工具名稱判斷權限。
- `inline_only` 讓目的就是回傳內容的工具免於 JIT 再次外溢到 scratchpad。
- `post_validator` 驗證成功呼叫的實際效果；需要語意驗證時用 VerifierResult 表達原因。

## 最小註冊範例

以下定義純文字工具；將 register 放進你控制的 session 組裝處，原生組裝點是
`loom/core/session.py:LoomSession.start`。這段不會由目錄掃描自動發現。

~~~python
from loom.core.harness.middleware import ToolResult
from loom.core.harness.permissions import TrustLevel
from loom.core.harness.registry import ToolDefinition

async def echo(call):
    return ToolResult(
        call_id=call.id,
        tool_name=call.tool_name,
        success=True,
        output=call.args["text"],
    )

session.registry.register(ToolDefinition(
    name="echo",
    description="Return the supplied text.",
    trust_level=TrustLevel.SAFE,
    input_schema={
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    },
    executor=echo,
))
~~~

工具名稱須符合 `^[a-zA-Z0-9_-]+$`；namespace 用 `__`，不可用 `.`、`:` 或 `/`。
`get`、`list` 查 catalog；`to_anthropic_schema` 與 `to_openai_schema` 分別產生 provider 格式。
register 同名會更新該名稱的定義，擴充時應避免意外覆蓋既有工具。

## 擴充入口

內建工具 factories 主要在 `loom/platform/cli/tools.py`、`skill_tools.py`；
Discord tools 在 `loom/platform/discord/tools.py`。
外部服務使用[MCP](31b-MCP-Server-實作.md)，工具名稱為 `<server>__<tool>`。

Python Plugin／Adapter、LoomPlugin、PluginRegistry、AdapterRegistry、`@loom.tool` 與
`loom_tools.py` 掃描已移除，不是可用擴充方式。
`loom/core/config.py` 對舊 plugin/adapter 設定鍵作 keyed log-once WARNING，但不再載入它們。

新增有副作用的工具時，應一併查閱[Harness](04-Harness-概述.md)及[授權邊界](58-授權模式與技能邊界.md)，
並以 focused tests 驗證 schema、resolver、拒絕與結果路徑。
