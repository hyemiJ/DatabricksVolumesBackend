# DatabricksVolumesBackend

A standalone `BackendProtocol` implementation for [Databricks Unity Catalog Volumes](https://docs.databricks.com/en/volumes/index.html), powered by the [Databricks SDK](https://docs.databricks.com/en/dev-tools/sdk-python/) `FilesApi`.

Designed for **Model Serving containers** and other environments where `dbutils` is unavailable and FUSE mounts may not exist.

> **[한국어 문서 (Korean)](README.ko.md)**

## Features

- **Zero `deepagents` dependency** — all protocol types and utilities are inlined; works as a single-file module
- **Full `BackendProtocol` compatibility** — verified against `deepagents==0.5.6` `create_deep_agent(backend=...)`
- **REST API based** — uses `databricks-sdk` `FilesApi` instead of local filesystem or FUSE
- **Virtual path system** — maps `/file.txt` → `/Volumes/catalog/schema/volume/file.txt` automatically
- **Path traversal protection** — blocks `..` and `~` in all operations
- **Text + binary support** — text files returned as UTF-8, binary files as base64

## Requirements

- Python >= 3.10
- `databricks-sdk`
- `wcmatch`
- `typing_extensions`

## Quick Start

### Standalone Usage

```python
from databricks_volumes_backend import DatabricksVolumesBackend

backend = DatabricksVolumesBackend(
    volume_path="/Volumes/my_catalog/my_schema/my_volume",
)

# List files
result = backend.ls("/")
for entry in result.entries:
    print(entry["path"])

# Write a file
backend.write("/hello.txt", "Hello, Volumes!")

# Read a file
data = backend.read("/hello.txt")
print(data.file_data["content"])

# Edit a file (string replacement)
backend.edit("/hello.txt", "Hello", "Hi")

# Search for text
matches = backend.grep("Hi", "/")

# Find files by pattern
files = backend.glob("*.txt")
```

### With deepagents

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
    backend=backend,  # FilesystemMiddleware auto-wires ls/read/write/edit/grep/glob
    system_prompt="You are a file management assistant.",
)

agent.invoke({
    "messages": [{"role": "user", "content": "What files are in the volume?"}]
})
```

## API Reference

### Constructor

```python
DatabricksVolumesBackend(
    volume_path: str,                          # /Volumes/<catalog>/<schema>/<volume>
    workspace_client: WorkspaceClient = None,  # optional pre-configured client
    max_file_size_mb: int = 10,                # max file size for grep/search
)
```

### Methods

| Method | Description | Returns |
|--------|-------------|--------|
| `ls(path)` | List directory contents | `LsResult` |
| `read(file_path, offset, limit)` | Read file content (line-windowed) | `ReadResult` |
| `write(file_path, content)` | Create a new file (errors if exists) | `WriteResult` |
| `edit(file_path, old_string, new_string, replace_all)` | Replace text in a file | `EditResult` |
| `grep(pattern, path, glob)` | Search for literal text in files | `GrepResult` |
| `glob(pattern, path)` | Find files matching a glob pattern | `GlobResult` |
| `upload_files(files)` | Upload binary files | `list[FileUploadResponse]` |
| `download_files(paths)` | Download binary files | `list[FileDownloadResponse]` |

### Databricks SDK Mapping

| Backend Method | SDK Call |
|---------------|----------|
| `ls` | `files.list_directory_contents()` |
| `read` | `files.download()` |
| `write` | `files.get_metadata()` + `files.upload()` |
| `edit` | `files.download()` → replace → `files.upload()` |
| `grep` / `glob` | `files.list_directory_contents()` recursive + pattern matching |
| `upload_files` | `files.create_directory()` + `files.upload()` |
| `download_files` | `files.download()` |

## Authentication

`DatabricksVolumesBackend` delegates authentication to the Databricks SDK `WorkspaceClient`:

| Environment | How it works |
|------------|-------------|
| **Model Serving** | Automatic credentials — no configuration needed |
| **Notebooks** | Automatic via notebook context |
| **External / CI** | Set `DATABRICKS_HOST` and `DATABRICKS_TOKEN` env vars |
| **Custom** | Pass a pre-configured `WorkspaceClient` instance |

## Compatibility

| Component | Tested Version |
|-----------|---------------|
| `deepagents` | 0.5.6 |
| `databricks-sdk` | 0.56+ |
| Python | 3.10, 3.12 |
| Databricks Runtime | Serverless |

## License

Apache-2.0
