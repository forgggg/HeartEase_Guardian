"""Browser checks for buffered SSE progress. Run with pytest and Playwright Chromium."""
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
PAGE = Path(__file__).resolve().parents[2] / "Frontend" / "changfeng.html"


@pytest.fixture
def page():
    with playwright.sync_playwright() as driver:
        if not Path(driver.chromium.executable_path).exists():
            pytest.skip("需要 Playwright Chromium")
        browser = driver.chromium.launch()
        try:
            tab = browser.new_page()
            tab.route("http://chat.test/", lambda route: route.fulfill(path=PAGE, content_type="text/html"))
            tab.goto("http://chat.test/")
            yield tab
        finally:
            browser.close()


def test_analysis_stages_preempt_old_step_details(page):
    # Emit a single burst like several events arriving in one reader.read().
    shown = page.evaluate("""async () => {
        const view = addMessage("assistant", "");
        const progress = liveProgress(view);
        progress.update("正在发送提问…");
        progress.update(stepMessages.input_semantic.allowed);
        progress.update(stepMessages.intent_rules.done);
        progress.stage(stageMessages.select_evidence);
        progress.update(stepMessages.dispatch.done);
        progress.stage(stageMessages.refresh_evidence);
        progress.stage(stageMessages.compose_analysis);
        progress.stage(stageMessages.output_review);
        const seen = [];
        const until = performance.now() + 1500;
        while (performance.now() < until) {
            await new Promise(requestAnimationFrame);
            const current = view.body.textContent;
            if (seen.at(-1) !== current) seen.push(current);
            if (current === stageMessages.output_review) break;
        }
        progress.finish();
        return seen;
    }""")
    assert shown == [
        "正在核对本次讨论涉及的学生和任务…",
        "正在按学生重新查询业务资料…",
        "正在整理依据、待核实事项和跟进建议…",
        "正在审核即将发送的答复…",
    ]


def test_first_delta_cancels_queued_progress_without_waiting(page):
    result = page.evaluate("""async () => {
        const view = addMessage("assistant", "");
        const progress = liveProgress(view);
        progress.stage(stageMessages.select_evidence);
        progress.stage(stageMessages.refresh_evidence);
        progress.update(stepMessages.reply_model.running);
        progress.finish();
        view.body.textContent = "已审核的正文";
        progress.update(stepMessages.output_semantic.allowed);
        progress.finish();
        await new Promise(resolve => setTimeout(resolve, 450));
        return [view.body.textContent, view.body.hasAttribute("data-waiting"), view.body.hasAttribute("role")];
    }""")
    assert result == ["已审核的正文", False, False]
