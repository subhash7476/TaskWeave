"""Conversation linking (docs/architecture/thread-linking-plan.md, P0.4): ChatGPT's per-chat key groups a
chat's threads under one heading and never merges them, so carried context never crosses between a chat's
separate tasks. Off by default; only a salted HMAC of the key is kept."""

import json
import os
import sys

import pytest
from conftest import wait_for
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Implementation
from test_folder_registry import setup  # noqa: F401 - fixture

from taskweave_mcp import config as cfg
from taskweave_mcp import conversations
from taskweave_mcp.jobs import JobError, JobManager
from taskweave_mcp.viewer import group_threads, list_sections, summarize

CHAT_A = "chat-A-session-SECRET-0123456789"
CHAT_B = "chat-B-session-SECRET-9876543210"
CHATGPT = {"name": "openai-mcp", "version": "1.0.0"}


# ---------------------------------------------------------------- the key

def test_only_openai_session_from_openai_mcp_is_a_chat_key():
    assert conversations.key_from_request({"openai/session": CHAT_A}, CHATGPT) == CHAT_A
    assert conversations.key_from_request({"openai/session": CHAT_A}, {"name": "mcp", "version": "0.1"}) is None
    # The user and the organization are the same in every chat; they must never link jobs.
    assert conversations.key_from_request({"openai/subject": "u", "openai/organization": "o"}, CHATGPT) is None
    for bad in ("", "   ", 42, None, ["x"], {"a": 1}, "x" * (conversations.MAX_KEY_CHARS + 1)):
        assert conversations.key_from_request({"openai/session": bad}, CHATGPT) is None
    assert conversations.key_from_request(None, CHATGPT) is None
    assert conversations.key_from_request({"openai/session": CHAT_A}, None) is None


def test_refs_are_stable_in_one_jobs_folder_and_never_hold_the_key(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    ref = conversations.ref(one, CHAT_A)
    assert conversations.valid_ref(ref)
    assert conversations.ref(one, CHAT_A) == ref  # the salt is kept, so a restart keeps the grouping
    assert conversations.ref(one, CHAT_B) != ref
    assert conversations.ref(two, CHAT_A) != ref  # another server's secret
    assert CHAT_A not in (one / conversations.SALT_FILE).read_text(encoding="ascii")


def test_a_broken_salt_file_is_refused_not_guessed(tmp_path):
    (tmp_path / conversations.SALT_FILE).write_text("not a salt", encoding="ascii")
    with pytest.raises(ValueError):
        conversations.ref(tmp_path, CHAT_A)


def test_only_refs_in_the_written_shape_count():
    assert conversations.valid_ref("0" * 32)
    for bad in ("0" * 31, "A" * 32, "../" + "0" * 29, None, 7):
        assert not conversations.valid_ref(bad)


# ---------------------------------------------------------------- submit

@pytest.fixture
def manager(make_config):
    made = []

    def make(**overrides):
        m = JobManager(make_config(**overrides), poll_interval=0.05)
        made.append(m)
        return m

    yield make
    for m in made:
        m.close()


def done(m, job_id):
    assert wait_for(lambda: m.get_status(job_id)["status"] == "completed"), m.get_status(job_id)


def metadata(m, job_id):
    return json.loads((m.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))


def test_off_by_default_no_chat_is_recorded_and_nothing_is_refused(manager):
    m = manager()
    first = m.submit("x", conversation_key=CHAT_A)
    done(m, first["job_id"])
    assert "conversation_ref" not in metadata(m, first["job_id"])
    assert not (m.jobs_dir / conversations.SALT_FILE).exists()
    other = m.submit("y", thread_id=first["thread_id"], conversation_key=CHAT_B)
    assert other["thread_id"] == first["thread_id"]
    done(m, other["job_id"])


def test_a_chat_s_parallel_tasks_stay_separate_threads_under_one_chat(manager):
    # Chat A in the 2026-11-09 test: one prompt, three unrelated tasks within seconds, none with thread_id.
    m = manager(conversation_linking=True)
    jobs = [m.submit(prompt, conversation_key=CHAT_A) for prompt in ("compare", "extract the CSV", "draw")]
    assert len({j["thread_id"] for j in jobs}) == 3
    assert {(j["turn"], j["thread_source"]) for j in jobs} == {(1, "new")}
    refs = {metadata(m, j["job_id"])["conversation_ref"] for j in jobs}
    assert len(refs) == 1 and conversations.valid_ref(next(iter(refs)))
    for j in jobs:
        done(m, j["job_id"])
        assert "conversation_ref" not in j and "conversation_ref" not in m.get_status(j["job_id"])
        assert "conversation_ref" not in m.get_result(j["job_id"])["metadata"]
    assert metadata(m, jobs[0]["job_id"])["conversation_ref"] != conversations.ref(m.jobs_dir, CHAT_B)


def test_a_follow_up_from_the_same_chat_continues_its_thread(manager):
    m = manager(conversation_linking=True)
    first = m.submit("x", conversation_key=CHAT_A)
    done(m, first["job_id"])
    follow = m.submit("y", thread_id=first["thread_id"], conversation_key=CHAT_A, carry_context=True)
    assert (follow["thread_id"], follow["turn"], follow["thread_source"]) == (first["thread_id"], 2, "argument")
    assert follow["carry_context_from"] == first["job_id"]
    done(m, follow["job_id"])


def test_a_thread_from_another_chat_is_refused_before_anything_is_written(manager):
    m = manager(conversation_linking=True)
    first = m.submit("x", conversation_key=CHAT_A)
    done(m, first["job_id"])
    before = sorted(os.listdir(m.jobs_dir))
    with pytest.raises(JobError) as caught:
        m.submit("y", thread_id=first["thread_id"], conversation_key=CHAT_B, carry_context=True)
    assert caught.value.code == "thread_conversation_mismatch"
    assert "Omit thread_id" in str(caught.value)
    assert sorted(os.listdir(m.jobs_dir)) == before


def test_a_thread_with_no_chat_and_a_call_with_no_key_are_accepted(manager):
    m = manager(conversation_linking=True)
    old = m.submit("x")  # a client with no chat key, or a job from before linking was on
    done(m, old["job_id"])
    joined = m.submit("y", thread_id=old["thread_id"], conversation_key=CHAT_A)
    assert (joined["thread_id"], joined["turn"]) == (old["thread_id"], 2)
    done(m, joined["job_id"])
    plain = m.submit("z", thread_id=old["thread_id"])  # still no key: nothing to disagree with
    assert plain["turn"] == 3
    done(m, plain["job_id"])
    with pytest.raises(JobError) as caught:  # but the thread now belongs to chat A
        m.submit("w", thread_id=old["thread_id"], conversation_key=CHAT_B)
    assert caught.value.code == "thread_conversation_mismatch"


def test_after_the_operator_groups_two_chats_either_may_continue(manager):
    m = manager(conversation_linking=True)
    a = m.submit("x", conversation_key=CHAT_A)
    b = m.submit("y", conversation_key=CHAT_B)
    done(m, a["job_id"])
    done(m, b["job_id"])
    with m._lock:  # what Group does to a job record (thread_moves.py); the job keeps its own chat
        m._jobs[b["job_id"]]["thread_id"] = a["thread_id"]
    for key in (CHAT_A, CHAT_B):
        follow = m.submit("z", thread_id=a["thread_id"], conversation_key=key)
        assert follow["thread_id"] == a["thread_id"]
        done(m, follow["job_id"])


def test_turning_it_on_in_the_profile_applies_to_the_next_job(setup):  # noqa: F811
    assert cfg.ENV_CONVERSATION_LINKING in cfg.LIVE_FOLDER_ENVS
    m = setup.manager()
    first = m.submit("x", conversation_key=CHAT_A)
    assert "conversation_ref" not in metadata(m, first["job_id"])
    setup.write(conversation_linking=True)
    second = m.submit("y", conversation_key=CHAT_A)
    assert conversations.valid_ref(metadata(m, second["job_id"]).get("conversation_ref"))
    setup.write(conversation_linking=False)
    third = m.submit("z", conversation_key=CHAT_A)
    assert "conversation_ref" not in metadata(m, third["job_id"])


# ---------------------------------------------------------------- over MCP

async def test_over_stdio_a_chatgpt_chat_groups_threads_and_refuses_another_chat(tmp_path, workspace, fake_bin):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TASKWEAVE_", "CLAUDE_BRIDGE_"))}
    env.update({
        "TASKWEAVE_WORKSPACE": str(workspace),
        "TASKWEAVE_CLAUDE_BIN": fake_bin,
        "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"),
        "TASKWEAVE_CONVERSATION_LINKING": "true",
    })
    params = StdioServerParameters(command=sys.executable, args=["-m", "taskweave_mcp"], env=env)
    replies = []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, client_info=Implementation(**CHATGPT)) as session:
            await session.initialize()
            for key in (CHAT_A, CHAT_A, CHAT_B):
                result = await session.call_tool("start_task", {"prompt": "x"}, meta={"openai/session": key})
                replies.append(json.loads(result.content[0].text))
            refused = await session.call_tool("start_task", {"prompt": "y", "thread_id": replies[0]["thread_id"]},
                                              meta={"openai/session": CHAT_B})
    assert json.loads(refused.content[0].text)["error_code"] == "thread_conversation_mismatch"
    jobs_dir = tmp_path / "jobs"
    refs = [json.loads((jobs_dir / r["job_id"] / "metadata.json").read_text(encoding="utf-8"))["conversation_ref"]
            for r in replies]
    assert refs[0] == refs[1] != refs[2]
    assert len({r["thread_id"] for r in replies}) == 3
    for path in jobs_dir.rglob("*"):
        if path.is_file():
            text = path.read_bytes().decode("utf-8", "replace")
            assert CHAT_A not in text and CHAT_B not in text, path.name


# ---------------------------------------------------------------- the thread list

def summary(job_id, thread_id, created, folder="alpha", chat=None, turn=1):
    return {"job_id": job_id, "thread_id": thread_id, "grouped": True, "turn": turn, "folder": folder,
            "folder_recorded": True, "status": "completed", "created_at": created, "cost_usd": None,
            "preview": job_id, "conversation_ref": chat}


def test_the_list_shows_a_chat_s_threads_together_oldest_first():
    a, b = "a" * 32, "b" * 32
    rows = [
        summary("j1", "t1", "2026-11-09T16:22:00+00:00", chat=a),
        summary("j2", "t2", "2026-11-09T16:22:05+00:00", chat=a, folder="beta"),
        summary("j3", "t3", "2026-11-09T16:30:00+00:00"),
        summary("j4", "t4", "2026-11-09T16:48:00+00:00", chat=b),
        summary("j5", "t1", "2026-11-09T16:35:00+00:00", chat=a, turn=2),
        summary("j6", "t6", "2026-11-09T16:10:00+00:00", folder="beta"),
    ]
    threads = group_threads(rows)
    assert next(t for t in threads if t["thread_id"] == "t1")["conversation_ref"] == a
    sections = list_sections(threads)
    # Newest activity first: chat B (16:48), chat A (16:35), then the folders of threads from no chat.
    assert [(s["kind"], s.get("conversation_ref") or s.get("folder")) for s in sections] == [
        ("conversation", b), ("conversation", a), ("folder", "alpha"), ("folder", "beta")]
    chat_a = sections[1]
    assert chat_a["thread_ids"] == ["t1", "t2"]  # in the order the chat started them
    assert chat_a["folders"] == ["alpha", "beta"]  # a chat may span folders; the threads never do
    assert chat_a["started_at"] == "2026-11-09T16:22:00+00:00"


def test_a_malformed_chat_in_metadata_is_ignored(tmp_path):
    job = tmp_path / ("c" * 32)
    job.mkdir()
    (job / "metadata.json").write_text(json.dumps({"thread_id": "d" * 32, "turn": 1, "status": "completed",
                                                    "conversation_ref": "<b>not a ref</b>"}), encoding="utf-8")
    (job / "prompt.txt").write_text("x", encoding="utf-8")
    assert summarize(job)["conversation_ref"] is None
