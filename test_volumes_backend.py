# Databricks notebook source
# DBTITLE 1,제목
# MAGIC %md
# MAGIC # DatabricksVolumesBackend + Databricks LLM 통합 테스트
# MAGIC
# MAGIC Databricks Unity Catalog Volumes를 대상으로 `DatabricksVolumesBackend`의 파일 CRUD 동작을 검증하고,
# MAGIC `databricks-claude-sonnet-4-6` 모델과 `filesystem_middleware`를 결합하여 에이전트가 Volume 파일을 직접 읽고 쓸 수 있는지 확인합니다.
# MAGIC
# MAGIC | 항목 | 값 |
# MAGIC |---|---|
# MAGIC | Volume 경로 | `/Volumes/training/jhm/test/deepagent_test/` |
# MAGIC | LLM 모델 | `databricks-claude-sonnet-4-6` |
# MAGIC | Backend | `DatabricksVolumesBackend` (databricks-sdk FilesApi) |

# COMMAND ----------

# DBTITLE 1,패키지 설치
# deepagents 0.5.6: langchain-core>=1.3.2 필요
# langchain-databricks 0.1.x: langchain-core<0.4 필요 → 충돌
# → deepagents만 설치, LLM은 langchain의 init_chat_model로 연결
%pip install deepagents==0.5.6 --quiet
dbutils.library.restartPython()

# COMMAND ----------

# DBTITLE 1,sys.path 설정 및 임포트
import sys

# 같은 git 폴더를 sys.path에 추가 (databricks_volumes_backend.py 위치)
GIT_DIR = "DatabricksVolumesBackend"
if GIT_DIR not in sys.path:
    sys.path.insert(0, GIT_DIR)

# deepagents 의존성 없이 단독 임포트
from databricks_volumes_backend import DatabricksVolumesBackend
print(f"DatabricksVolumesBackend loaded OK")

# COMMAND ----------

# DBTITLE 1,Backend 인스턴스 생성
VOLUME_PATH = "/Volumes/training/jhm/test/deepagent_test"

backend = DatabricksVolumesBackend(volume_path=VOLUME_PATH)
print(f"Backend initialized: volume_path={backend.volume_path}")
print(f"SDK client type: {type(backend._client).__name__}")

# COMMAND ----------

# DBTITLE 1,Backend 기본 CRUD 테스트
import json
from datetime import datetime

results = {}

# --- 1. ls: 루트 디렉토리 목록 ---
ls_result = backend.ls("/")
results["ls"] = {"entries": len(ls_result.entries or []), "error": ls_result.error}
print(f"[ls] entries={len(ls_result.entries or [])}, error={ls_result.error}")

# --- 2. write: 테스트 파일 작성 ---
test_content = f"""Hello from DatabricksVolumesBackend!
Timestamp: {datetime.now().isoformat()}
This is a test file for backend verification."""

write_result = backend.write("/test_backend.txt", test_content)
results["write"] = {"path": write_result.path, "error": write_result.error}
print(f"[write] path={write_result.path}, error={write_result.error}")

# --- 3. read: 파일 읽기 ---
read_result = backend.read("/test_backend.txt")
if read_result.file_data:
    content = read_result.file_data["content"]
    results["read"] = {"lines": len(content.splitlines()), "error": None}
    print(f"[read] lines={len(content.splitlines())}, content preview: {content[:80]}...")
else:
    results["read"] = {"lines": 0, "error": read_result.error}
    print(f"[read] error={read_result.error}")

# --- 4. edit: 문자열 치환 ---
edit_result = backend.edit("/test_backend.txt", "Hello from", "Modified by")
results["edit"] = {"occurrences": edit_result.occurrences, "error": edit_result.error}
print(f"[edit] occurrences={edit_result.occurrences}, error={edit_result.error}")

# 수정 확인
read_after_edit = backend.read("/test_backend.txt")
if read_after_edit.file_data:
    print(f"[edit verify] first line: {read_after_edit.file_data['content'].splitlines()[0]}")

# --- 5. grep: 텍스트 검색 ---
grep_result = backend.grep("Modified by")
results["grep"] = {"matches": len(grep_result.matches or []), "error": grep_result.error}
print(f"[grep] matches={len(grep_result.matches or [])}, error={grep_result.error}")

# --- 6. glob: 패턴 매칭 ---
glob_result = backend.glob("*.txt")
results["glob"] = {"matches": len(glob_result.matches or []), "error": glob_result.error}
print(f"[glob] matches={len(glob_result.matches or [])}, error={glob_result.error}")
if glob_result.matches:
    for m in glob_result.matches:
        print(f"  -> {m['path']}")

# --- 결과 요약 ---
print("\n" + "="*60)
all_passed = all(v.get("error") is None for v in results.values())
status = "ALL PASSED" if all_passed else "SOME FAILED"
print(f"Backend CRUD Test Result: {status}")
for op, r in results.items():
    icon = "✓" if r.get("error") is None else "✗"
    print(f"  {icon} {op}: {r}")

# COMMAND ----------

# DBTITLE 1,Databricks LLM + filesystem_middleware 에이전트 통합 테스트
import os, inspect
from langchain.chat_models import init_chat_model
from deepagents import create_deep_agent

# --- 호환성 검증 ---
sig = inspect.signature(create_deep_agent)
print(f"create_deep_agent params: {list(sig.parameters.keys())}")
assert "backend" in sig.parameters, "backend param missing!"

# --- Databricks AI Gateway LLM ---
host = spark.conf.get("spark.databricks.workspaceUrl")
token = dbutils.notebook.entry_point.getDbutils().notebook().getContext().apiToken().get()

llm = init_chat_model(
    "openai:databricks-claude-sonnet-4-6",
    base_url=f"https://{host}/serving-endpoints",
    api_key=token,
    temperature=0.0,
)

# --- create_deep_agent + DatabricksVolumesBackend ---
agent = create_deep_agent(
    model=llm,
    backend=backend,
    system_prompt="당신은 Databricks Volume 파일 관리 에이전트입니다. 한국어로 답변하세요.",
    name="volumes-agent",
)

print(f"Agent: {agent.name} | Backend: {backend.volume_path}")

# --- 실행 ---
result = agent.invoke({
    "messages": [{"role": "user", "content": "볼륨에 어떤 파일들이 있는지 확인해줘"}]
})

for msg in result["messages"]:
    if getattr(msg, 'content', ''):
        print(f"[{msg.type}] {str(msg.content)[:500]}")
    if hasattr(msg, 'tool_calls') and msg.tool_calls:
        for tc in msg.tool_calls:
            print(f"  \u2192 {tc['name']}({tc['args']})")

# COMMAND ----------

# DBTITLE 1,테스트 파일 정리 (cleanup)
from databricks.sdk import WorkspaceClient

w = WorkspaceClient()
volume_base = "/Volumes/training/jhm/test/deepagent_test"

cleanup_files = [
    f"{volume_base}/test_backend.txt",
    f"{volume_base}/agent_hello.txt",
]

for f in cleanup_files:
    try:
        w.files.delete(f)
        print(f"Deleted: {f}")
    except Exception as e:
        print(f"Skip (not found or error): {f} -> {e}")

print("\nCleanup complete.")
