import { useLocation } from "react-router-dom";
import ChatPanel from "../components/ChatPanel";
import PengchengPanels from "../components/PengchengPanels";
import TopBar from "../components/TopBar";
import { useChat } from "../lib/useChat";

/** 鹏程 · 就业支持页面（设计稿 page11-12：岗位匹配 / 历届去向 / 简历优化） */
export default function PengchengPage() {
  const location = useLocation();
  const question = (location.state as { question?: string } | null)?.question;
  const chat = useChat("鹏程", question);

  return (
    <>
      <TopBar breadcrumb="鹏程 · 就业支持" />
      <div className="content-row">
        <ChatPanel
          agent="鹏程"
          agentDesc="就业指导的领航员 · 数据赋能就业指导"
          messages={chat.messages}
          streaming={chat.streaming}
          onSend={chat.send}
          quickCommands={[
            "最近自控221班于伟同学是否完成就业签约？",
            "结合往届就业信息和近期岗位情况，推荐适合的岗位，他想在西安。",
            "帮于伟同学优化一下简历。",
          ]}
        />
        <PengchengPanels />
      </div>
    </>
  );
}
