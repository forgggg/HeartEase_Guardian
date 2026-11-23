import { useNavigate } from "react-router-dom";
import ChangfengPanels from "../components/ChangfengPanels";
import ChatPanel from "../components/ChatPanel";
import TopBar from "../components/TopBar";
import {
  classifyIntent,
  hitKeywords,
  INTENT_META,
  PENGCHENG_KEYWORDS,
  XUEHAI_KEYWORDS,
} from "../lib/intent";
import { useChat } from "../lib/useChat";

/**
 * 长风 · 总对话页面（核心规则）
 * 长风只是一个总对话页面：根据对话内容判定流向 ——
 *   就业类 → 鹏程（/pengcheng）；学业类 → 学海（/xuehai）；
 *   均未命中 → 留在长风继续引导。
 */
export default function ChangfengPage() {
  const navigate = useNavigate();
  const chat = useChat("长风");

  function handleSend(text: string) {
    if (chat.streaming) return;
    const intent = classifyIntent(text);

    if (intent === "unknown") {
      chat.send(text);
      return;
    }

    const meta = INTENT_META[intent];
    const keywords =
      intent === "pengcheng" ? PENGCHENG_KEYWORDS : XUEHAI_KEYWORDS;
    const hits = hitKeywords(text, keywords).slice(0, 4).join("、");
    chat.append({ role: "user", text });
    chat.append({
      role: "agent",
      agent: "长风",
      text: `意图识别：${meta.reason}（命中：${hits}）。\n已为您流转至「${meta.name}」页面 —— ${meta.hint}，正在加载对应工作台…`,
    });
    window.setTimeout(() => {
      navigate(meta.path, { state: { question: text } });
    }, 1600);
  }

  return (
    <>
      <TopBar breadcrumb="长风 · 智能问答" />
      <div className="content-row">
        <ChatPanel
          agent="长风"
          agentDesc="超级智能体入口 · 有事问长风：辅导员每日工作的第一触点"
          messages={chat.messages}
          streaming={chat.streaming}
          onSend={handleSend}
          quickCommands={[
            "最近自控221班于伟同学是否完成就业签约？",
            "帮我分析一下，结合往届就业信息推荐西安的岗位",
            "帮我查看王明鹏的基本学业情况",
            "该同学有哪些学业风险需要重点关注？",
          ]}
        />
        <ChangfengPanels />
      </div>
    </>
  );
}
