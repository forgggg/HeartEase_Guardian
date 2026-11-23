import { useLocation } from "react-router-dom";
import ChatPanel from "../components/ChatPanel";
import TopBar from "../components/TopBar";
import XuehaiPanels from "../components/XuehaiPanels";
import { useChat } from "../lib/useChat";

/** 学海 · 学业帮扶页面（设计稿 page07-09：王明鹏学业画像 / 重点事项 / 帮扶任务） */
export default function XuehaiPage() {
  const location = useLocation();
  const question = (location.state as { question?: string } | null)?.question;
  const chat = useChat("学海", question);

  return (
    <>
      <TopBar breadcrumb="学海 · 学业分析" />
      <div className="content-row">
        <ChatPanel
          agent="学海"
          agentDesc="学业帮扶的分析师 · 数据赋能学风建设"
          messages={chat.messages}
          streaming={chat.streaming}
          onSend={chat.send}
          quickCommands={[
            "请帮我查看王明鹏的基本学业情况。",
            "我需要重点关注该同学的哪些学业情况？",
            "根据以上信息，我该如何开展工作？",
          ]}
        />
        <XuehaiPanels />
      </div>
    </>
  );
}
