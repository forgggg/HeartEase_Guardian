/**
 * 聊天流 hook：发送消息后按“深度思考 → 逐字流式输出”的方式追加 AI 回复。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import type { AgentId, ChatMessage } from "../types";
import { replyFor } from "./chat";

let seq = 0;

function nowText(): string {
  return new Date().toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

export interface UseChat {
  messages: ChatMessage[];
  streaming: boolean;
  send: (text: string) => void;
  append: (message: Omit<ChatMessage, "id" | "time" | "done">) => void;
  clear: () => void;
}

export function useChat(agent: AgentId, initialQuestion?: string): UseChat {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const timerRef = useRef<number | null>(null);
  const sendRef = useRef<(text: string) => void>(() => undefined);

  const stopStream = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const append = useCallback((message: Omit<ChatMessage, "id" | "time" | "done">) => {
    seq += 1;
    setMessages((prev) => [
      ...prev,
      { ...message, id: `msg_${seq}`, time: nowText(), done: true },
    ]);
  }, []);

  const streamReply = useCallback(
    (input: string) => {
      const reply = replyFor(agent, input);
      seq += 1;
      const replyId = `msg_${seq}`;
      setMessages((prev) => [
        ...prev,
        {
          id: replyId,
          role: "agent",
          agent,
          text: "",
          time: nowText(),
          thinkingSeconds: reply.thinkingSeconds,
          actions: reply.actions,
          done: false,
        },
      ]);
      setStreaming(true);

      const full = reply.text;
      let index = 0;
      timerRef.current = window.setInterval(() => {
        index = Math.min(full.length, index + 2 + Math.floor(Math.random() * 3));
        setMessages((prev) =>
          prev.map((m) =>
            m.id === replyId
              ? { ...m, text: full.slice(0, index), done: index >= full.length }
              : m,
          ),
        );
        if (index >= full.length) {
          stopStream();
          setStreaming(false);
        }
      }, 30);
    },
    [agent, stopStream],
  );

  const send = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || streaming) return;
      append({ role: "user", text: trimmed });
      streamReply(trimmed);
    },
    [append, streamReply, streaming],
  );
  sendRef.current = send;

  const clear = useCallback(() => {
    stopStream();
    setStreaming(false);
    setMessages([]);
  }, [stopStream]);

  // 从长风流转过来时携带的问题：进入页面后自动发送一次
  const initialSent = useRef(false);
  useEffect(() => {
    if (initialQuestion && !initialSent.current) {
      initialSent.current = true;
      const timer = window.setTimeout(() => sendRef.current(initialQuestion), 400);
      return () => window.clearTimeout(timer);
    }
  }, [initialQuestion]);

  useEffect(
    () => () => {
      stopStream();
    },
    [stopStream],
  );

  return { messages, streaming, send, append, clear };
}
