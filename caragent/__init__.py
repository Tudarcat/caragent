"""小车 agent：多模态 LLM 看图决策，用工具开车。

分层（每层只依赖下面一层）：
    web      FastAPI + 原生 JS（只消费 Session 的事件队列）
    session  一个会话：机器人 + LLM + 工具 + 对话历史
    agent    LangGraph 状态机（agent <-> tools）
    tools    工具实现与参数 Schema
    robot    与车的连接（fake / zmq）
    llm      LLM 适配（provider 可插拔）
    config / events  基础设施
"""

__version__ = "0.1.0"
