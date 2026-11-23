import { useState, type KeyboardEvent, type ReactNode } from "react";
import type { AgentId, ChatMessage } from "../types";

interface ChatPanelProps {
  agent: AgentId;
  agentDesc: string;
  messages: ChatMessage[];
  streaming: boolean;
  quickCommands: string[];
  placeholder?: string;
  onSend: (text: string) => void;
  extraMessage?: (message: ChatMessage) => ReactNode;
}

const AGENT_META: Record<AgentId, { cls: string; avatar: string }> = {
  长风: { cls: "changfeng", avatar: "长" },
  学海: { cls: "xuehai", avatar: "学" },
  鹏程: { cls: "pengcheng", avatar: "鹏" },
};

export default function ChatPanel({
  agent,
  agentDesc,
  messages,
  streaming,
  quickCommands,
  placeholder,
  onSend,
  extraMessage,
}: ChatPanelProps) {
  const [draft, setDraft] = useState("");

  function submit() {
    if (!draft.trim() || streaming) return;
    onSend(draft);
    setDraft("");
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  }

  return (
    <section className="chat-col">
      <div className="chat-head">
        <div className={`agent-avatar ${AGENT_META[agent].cls}`}>{AGENT_META[agent].avatar}</div>
        <div>
          <div className="agent-name">{agent}</div>
          <div className="agent-desc">{agentDesc}</div>
        </div>
        {streaming && (
          <span className="thinking-chip" style={{ marginLeft: "auto" }}>
            正在生成…
          </span>
        )}
      </div>

      <div className="chat-list">
        {messages.length === 0 && (
          <div className="empty-chat">
            <div className="big">💬</div>
            <div>有事问{agent}：辅导员每日工作的第一触点</div>
            <div style={{ fontSize: 12, marginTop: 6 }}>
              自然语言提问，自动调度响应，研判有据、处置留痕
            </div>
          </div>
        )}
        {messages.map((message) => (
          <div key={message.id}>
            <div className={`msg-row ${message.role}`}>
              {message.role === "agent" && (
                <div className={`agent-avatar ${AGENT_META[message.agent ?? agent].cls}`}>
                  {AGENT_META[message.agent ?? agent].avatar}
                </div>
              )}
              <div>
                <div
                  className={`msg-bubble${!message.done ? " stream-cursor" : ""}`}
                  data-testid="msg-text"
                >
                  {message.text}
                </div>
                <div className="msg-meta">
                  <span>
                    {message.role === "agent" ? message.agent : "辅导员"} · {message.time}
                  </span>
                  {message.role === "agent" && message.thinkingSeconds !== undefined && (
                    <span className="thinking-chip">
                      已完成深度思考 · 用时 {message.thinkingSeconds} 秒
                    </span>
                  )}
                </div>
                {message.role === "agent" && message.done && extraMessage?.(message)}
                {message.role === "agent" && message.done && message.actions && message.actions.length > 0 && (
                  <div className="msg-actions">
                    {message.actions.map((action) => (
                      <button key={action} onClick={() => onSend(action)} disabled={streaming}>
                        {action}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        ))}
      </div>

      <div className="quick-row">
        {quickCommands.map((command) => (
          <button
            key={command}
            className="quick-chip"
            onClick={() => onSend(command)}
            disabled={streaming}
          >
            {command}
          </button>
        ))}
      </div>

      <div className="input-bar">
        <textarea
          value={draft}
          placeholder={placeholder ?? "请描述学生情况或需要完成的工作…"}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
        />
        <button className="send-btn" onClick={submit} disabled={streaming || !draft.trim()}>
          发送
        </button>
      </div>
    </section>
  );
}
