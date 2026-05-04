# DatabricksVolumesBackend

[Databricks Unity Catalog Volumes](https://docs.databricks.com/en/volumes/index.html)를 대상으로 한 `BackendProtocol` 구현체입니다. [Databricks SDK](https://docs.databricks.com/en/dev-tools/sdk-python/)(`databricks-sdk`)  `FilesApi`를 사용합니다.

`dbutils`를 사용할 수 없고 FUSE 마운트가 없는 **Model Serving 컨테이너** 환경을 위해 설계되었습니다.

> **[English Documentation](README.md)**

## 특징

- **`deepagents` 의존성 제로** — 프로토콜 타입과 유틸리티가 모두 인라인된 단일 파일 모듈
- **`BackendProtocol` 완전 호환** — `deepagents==0.5.6` `create_deep_agent(backend=...)`로 검증 완료
- **REST API 기반** — 로컬 파일시스템이나 FUSE 대신 `databricks-sdk` `FilesApi` 사용
- **가상 경로 시스템** — `/file.txt` → `/Volumes/catalog/schema/volume/file.txt` 자동 변환
- **경로 트래버스 차단** — 모든 작업에서 `..` 및 `~` 차단
- **텍스트 + 바이너리 지원** — 텍스트 파일은 UTF-8, 바이너리 파일은 base64로 반환

## 요구사항

- Python >= 3.10
- `databricks-sdk`
- `wcmatch`
- `typing_extensions`

## 빠른 시작

### 단독 사용

```python
from databricks_volumes_backend import DatabricksVolumesBackend

backend = DatabricksVolumesBackend(
    volume_path="/Volumes/my_catalog/my_schema/my_volume",
)

# 파일 목록
result = backend.ls("/")
for entry in result.entries:
    print(entry["path"])

# 파일 작성
backend.write("/hello.txt", "Hello, Volumes!")

# 파일 읽기
data = backend.read("/hello.txt")
print(data.file_data["content"])

# 파일 수정 (문자열 치환)
backend.edit("/hello.txt", "Hello", "Hi")

# 텍스트 검색
matches = backend.grep("Hi", "/")

# 패턴으로 파일 찾기
files = backend.glob("*.txt")
```

### deepagents 연동

```python
from databricks_volumes_backend import DatabricksVolumesBackend
from deepagents import create_deep_agent
from langchain.chat_models import init_chat_model

backend = DatabricksVolumesBackend(
    volume_path="/Volumes/my_catalog/my_schema/my_volume",
)

llm = init_chat_model(
    "openai:databricks-claude-sonnet-4-6",
    base_url="https://<workspace-host>/serving-endpoints",
    api_key="<token>",
)

agent = create_deep_agent(
    model=llm,
    backend=backend,  # FilesystemMiddleware가 ls/read/write/edit/grep/glob 자동 바인딩
    system_prompt="당신은 파일 관리 에이전트입니다.",
)

agent.invoke({
    "messages": [{"role": "user", "content": "볼륨에 어떤 파일들이 있는지 확인해줘"}]
})
```

## API 레퍼런스

### 생성자

```python
DatabricksVolumesBackend(
    volume_path: str,                          # /Volumes/<catalog>/<schema>/<volume>
    workspace_client: WorkspaceClient = None,  # 선택적 사전 구성 클라이언트
    max_file_size_mb: int = 10,                # grep/search 최대 파일 크기
)
```

### 메서드

| 메서드 | 설명 | 반환값 |
|--------|------|--------|
| `ls(path)` | 디렉토리 내용 목록 | `LsResult` |
| `read(file_path, offset, limit)` | 파일 내용 읽기 (줄 단위 윈도우) | `ReadResult` |
| `write(file_path, content)` | 새 파일 생성 (이미 있으면 에러) | `WriteResult` |
| `edit(file_path, old_string, new_string, replace_all)` | 파일 내 문자열 치환 | `EditResult` |
| `grep(pattern, path, glob)` | 파일에서 리터럴 텍스트 검색 | `GrepResult` |
| `glob(pattern, path)` | glob 패턴으로 파일 찾기 | `GlobResult` |
| `upload_files(files)` | 바이너리 파일 업로드 | `list[FileUploadResponse]` |
| `download_files(paths)` | 바이너리 파일 다운로드 | `list[FileDownloadResponse]` |

### Databricks SDK 매핑

| Backend 메서드 | SDK 호출 |
|---------------|----------|
| `ls` | `files.list_directory_contents()` |
| `read` | `files.download()` |
| `write` | `files.get_metadata()` + `files.upload()` |
| `edit` | `files.download()` → 치환 → `files.upload()` |
| `grep` / `glob` | `files.list_directory_contents()` 재귀 순회 + 패턴 매칭 |
| `upload_files` | `files.create_directory()` + `files.upload()` |
| `download_files` | `files.download()` |

## 인증

`DatabricksVolumesBackend`는 Databricks SDK `WorkspaceClient`에 인증을 위임합니다:

| 환경 | 작동 방식 |
|------|----------|
| **Model Serving** | 자동 인증 — 설정 불필요 |
| **노트북** | 노트북 컨텍스트를 통한 자동 인증 |
| **외부 / CI** | `DATABRICKS_HOST`와 `DATABRICKS_TOKEN` 환경변수 설정 |
| **커스텀** | 사전 구성된 `WorkspaceClient` 인스턴스 전달 |

## 호환성

| 컴포넌트 | 테스트 버전 |
|-----------|----------|
| `deepagents` | 0.5.6 |
| `databricks-sdk` | 0.56+ |
| Python | 3.10, 3.12 |
| Databricks Runtime | Serverless |

## 라이선스

Apache-2.0
