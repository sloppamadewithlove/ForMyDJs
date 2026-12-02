# Architecture

ForMyDJ has one Python application core, two user entrypoints, and one shared
browser UI. Dependencies point inward from entrypoints to orchestration and then
to leaf services; core modules never import the CLI or HTTP layer.

```text
app.server (stable module launcher) ─┐
                                    ├─> app.http_api ─> app.jobs ─┬─> app.audio_analysis
app.cli ────────────────────────────┘              │              └─> app.media
       ├───────────────────────────────────────────┼───────────────────┘
       └───────────────────────────────────────────┴─> app.updates

app.audio_analysis ─┐
app.media ──────────┼─> app.tooling + app.config
app.updates ────────┘
```

## Module ownership

| Module | Owns |
|---|---|
| `config.py` | Runtime constants and application paths |
| `tooling.py` | Executable discovery and subprocess execution |
| `updates.py` | Release checks and update-cache policy |
| `audio_analysis.py` | Decode, key, BPM, and waveform analysis |
| `media.py` | Source probing/download, metadata, passthrough, and conversion |
| `restoration.py` | 32-bit float unclipping, spectral cutoff scan, Audio-DLSS high-band restoration, and 24-bit `0x0001` WAV / `FORM/AIFF` export |
| `jobs.py` | Job state, worker scheduling, processing, snapshots, and report rotation |
| `http_api.py` | Static files, local JSON routes, upload handling, and HTTP startup |
| `cli.py` | Command parsing and terminal presentation |
| `server.py` | Stable `python -m app.server` launcher only |

The CLI and HTTP API share `jobs.py`; neither reaches into the other's state.
Job readers receive detached snapshots, and the service serializes metadata
rotation so concurrent workers do not expose or corrupt mutable state.

## Dependency rules

1. `config.py` and `tooling.py` are leaves.
2. Analysis, media, and update services may depend only on leaves.
3. Job orchestration may depend on services, never on presentation layers.
4. HTTP and CLI are adapters around services.
5. `server.py` remains a launcher so scripts and wrapper bundles keep one stable
   command while implementation ownership can evolve.
6. Tests import the module that owns the behavior they exercise.
7. The Python package stays flat and `app/__init__.py` stays free of application
   imports; a subpackage requires an explicit update to this architecture.

`tests/test_architecture.py` enforces the layer direction, verifies that the
Python application graph stays acyclic, rejects unclassified package modules,
and pins the launcher boundary.

## Browser UI boundary

`app/static/app.js` intentionally remains one build-free page controller. Its
network calls, state transitions, persistent DOM-node caches, and rendering
functions cooperate around one page-level state object. Splitting those sections
today would add imports and shared-state plumbing without producing reusable or
independently deployable components.

Revisit that choice when the product gains another page, reusable view modules,
or a JavaScript test/build pipeline. Until then, the stable boundary is the HTTP
JSON contract: the browser owns presentation, while Python owns media and job
behavior.

## Runtime surfaces

- `formydj ...` invokes the CLI adapter.
- `python3 -m app.server` launches the local HTTP application.
- The macOS WebKit wrapper starts that same module and displays the same static UI.
- Docker starts `formydj serve`, which reaches the same HTTP implementation.

There is no parallel desktop application or second processing engine.
