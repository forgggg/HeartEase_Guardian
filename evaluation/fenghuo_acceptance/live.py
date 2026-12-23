"""Use disposable chat sessions and the configured local, read-only XH service."""

import asyncio
import json
import random
import secrets
import socket
import tempfile
from datetime import datetime
from pathlib import Path
from time import perf_counter

import httpx
import uvicorn

from Backend.changfeng.main import Settings, create_app
from . import OUT, save, stats

# Equal mix for both loads. Expected evidence is fixed before observing any replies.
QUESTIONS = [
    ("张晨这学期有学业风险吗？", ["低风险", "86.1"]),
    ("李欣悦有没有学业风险？", ["中风险", "下降 10 分"]),
    ("张晨的成绩有下降趋势吗？", ["下降 9 分", "86.1"]),
    ("张晨有没有连续挂科？", ["未见连续挂科"]),
    ("张晨的必修课还差多少学分？", ["124/128", "尚差 4 学分"]),
    ("张晨重修能赶上毕业审核吗？", ["晚 3 天", "软件项目实训"]),
    ("张晨的综合学业风险如何？", ["暂不合并定级", "低风险", "高风险"]),
    ("先查张晨适用的毕业要求，再看他会不会延毕", ["154", "还差 6 学分"]),
    ("李欣悦会不会延毕？", ["缺少可核实的累计修读进度"]),
    ("我带的学生中，哪些学生有学业风险？", ["李欣悦", "中风险"]),
    ("哪些学生需要我优先关注？为什么？", ["进度待更新", "李欣悦"]),
    ("哪些学生连续挂科？", ["暂未发现符合条件"]),
]


async def ask(client, index, session, mode, wave, repetition):
    q, expected = QUESTIONS[index]
    t = perf_counter()

    def elapsed():
        return round(1000 * (perf_counter() - t), 2)

    row = dict(
        load=mode,
        question=index + 1,
        wave=wave,
        repetition=repetition,
        first=None,
        done=None,
        status="incomplete",
        matched=False,
        stages={},
        chunks=0,
    )
    streamed = []
    try:
        async with client.stream(
            "POST",
            f"/v1/chat/sessions/{session}/messages",
            json={"message": q, "client_message_id": secrets.token_hex(12)},
        ) as r:
            r.raise_for_status()
            event = ""
            async for line in r.aiter_lines():
                if line.startswith("event:"):
                    event = line.partition(":")[2].strip()
                if not line.startswith("data:"):
                    continue
                data = json.loads(line.partition(":")[2])
                if event == "progress":
                    row["stages"].setdefault(data["stage"], elapsed())
                if event == "delta":
                    if row["first"] is None:
                        row["first"] = elapsed()
                    streamed.append(data["text"])
                if event == "done":
                    row.update(done=elapsed(), status=data["status"], chunks=len(streamed))
                    reply = data.get("reply") or {}
                    text = reply.get("text", "")
                    row["missing"] = [s for s in expected if s not in text]
                    row["consistent"] = "".join(streamed) == text
                    row["matched"] = bool(text and not row["missing"] and row["consistent"])
                    row["references"] = len(reply.get("citations", []))
                    break
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        row["status"] = type(exc).__name__
    row["elapsed"] = elapsed()
    return row


async def run():
    save(
        "chat-design.json",
        dict(
            questions=QUESTIONS,
            start=datetime.now().astimezone().isoformat(),
            repeats=5,
            loads=[1, 3],
            seed=84713,
            units="ms",
        ),
    )
    actors = {f"accept{i}": secrets.token_urlsafe(28) for i in range(3)}
    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
        conf = Settings(
            db_path=Path(tmp) / "chat.db",
            auth_mode="dev_token", dev_tokens=actors,
            academic_counselor_map={name: "teacher_003" for name in actors},
            career_base_url=None,
        )
        assert conf.env == "dev" and conf.review_provider == "ollama"
        assert conf.academic_base_url.host in ("127.0.0.1", "localhost")
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(conf), log_level="error", access_log=False))
        job = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if job.done():
                raise RuntimeError("server failed")
            await asyncio.sleep(0.1)
        clients = [
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                trust_env=False,
                headers={"Authorization": "Bearer " + token},
                timeout=72,
            )
            for token in actors.values()
        ]

        async def session(client):
            r = await client.post("/v1/chat/sessions")
            r.raise_for_status()
            return r.json()["session_id"]

        rng = random.Random(84713)
        try:
            warm = await ask(clients[0], 0, await session(clients[0]), 1, 0, 0)
            save("warmup.json", warm)
            print("warmup", warm["status"], warm["done"])
            for rep in range(1, 6):
                order = list(range(len(QUESTIONS)))
                rng.shuffle(order)
                for mode in [1, 3] if rep % 2 else [3, 1]:
                    rows = []
                    for start in range(0, len(order), mode):
                        ids = await asyncio.gather(*(session(c) for c in clients[:mode]))
                        wave = await asyncio.gather(
                            *(
                                ask(clients[n], idx, ids[n], mode, start // mode + 1, rep)
                                for n, idx in enumerate(order[start : start + mode])
                            )
                        )
                        with (OUT / "chat.jsonl").open("a", encoding="utf-8") as f:
                            for r in wave:
                                print(json.dumps(r, ensure_ascii=False), file=f)
                        rows.extend(wave)
                    print(
                        "rep",
                        rep,
                        "clients",
                        mode,
                        "matches",
                        sum(r["matched"] for r in rows),
                        stats([r["done"] for r in rows]),
                    )
        finally:
            for c in clients:
                await c.aclose()
            server.should_exit = True
            await job


if __name__ == "__main__":
    asyncio.run(run())
